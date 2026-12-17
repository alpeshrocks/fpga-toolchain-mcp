"""Authorisation for the HTTP transport: token validation and the HTTP challenge."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from fpga_mcp.auth import JwksError, JwtVerifier, build_auth, load_jwks
from fpga_mcp.client import McpError, TransportError, http_client
from fpga_mcp.config import AuthConfig, Settings
from tests.conftest import http_server

ISSUER = "https://auth.example.test"
RESOURCE = "http://127.0.0.1:8000/mcp"


class Keys:
    """A throwaway authorisation server: two signing keys and a JWKS file."""

    def __init__(self, directory: Path) -> None:
        self.rsa = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.ec = ec.generate_private_key(ec.SECP256R1())
        self.stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        rsa_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.rsa.public_key(), as_dict=True)
        ec_jwk = jwt.algorithms.ECAlgorithm.to_jwk(self.ec.public_key(), as_dict=True)
        keys = [
            {**rsa_jwk, "kid": "rsa-1", "use": "sig", "alg": "RS256"},
            {**ec_jwk, "kid": "ec-1", "use": "sig", "alg": "ES256"},
        ]
        self.path = directory / "jwks.json"
        self.path.write_text(json.dumps({"keys": keys}))

    def public_pem(self) -> bytes:
        return self.rsa.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )

    def token(
        self, *, key: Any = None, kid: str = "rsa-1", alg: str = "RS256", **claims: Any
    ) -> str:
        payload: dict[str, Any] = {
            "iss": ISSUER,
            "aud": RESOURCE,
            "sub": "user-1",
            "client_id": "client-a",
            "exp": int(time.time()) + 300,
            "scope": "fpga:run",
        }
        payload.update(claims)
        payload = {name: value for name, value in payload.items() if value is not None}
        return jwt.encode(payload, key or self.rsa, algorithm=alg, headers={"kid": kid})


@pytest.fixture(scope="module")
def keys(tmp_path_factory: pytest.TempPathFactory) -> Keys:
    return Keys(tmp_path_factory.mktemp("keys"))


def config(keys: Keys, **changes: Any) -> AuthConfig:
    values: dict[str, Any] = {"issuer": ISSUER, "resource": RESOURCE, "jwks_path": keys.path}
    values.update(changes)
    return AuthConfig(**values)


def verify(keys: Keys, token: str, **changes: Any) -> Any:
    return asyncio.run(JwtVerifier(config(keys, **changes)).verify_token(token))


def test_a_valid_token_is_accepted_with_its_scopes_and_subject(keys: Keys) -> None:
    access = verify(keys, keys.token())
    assert access is not None
    assert access.client_id == "client-a"
    assert access.scopes == ["fpga:run"]
    assert access.subject == "user-1"
    assert access.resource == RESOURCE
    assert access.claims == {"iss": ISSUER}
    assert access.expires_at > time.time()


def test_an_elliptic_curve_token_is_accepted(keys: Keys) -> None:
    assert verify(keys, keys.token(key=keys.ec, kid="ec-1", alg="ES256")) is not None


def test_scopes_may_arrive_as_a_list(keys: Keys) -> None:
    access = verify(keys, keys.token(scope=None, scp=["a", "b"]))
    assert access.scopes == ["a", "b"]
    assert verify(keys, keys.token(scope=None)).scopes == []


@pytest.mark.parametrize(
    "claims",
    [
        {"exp": int(time.time()) - 10},
        {"exp": None},
        {"aud": "https://other-service.example/mcp"},
        {"aud": None},
        {"iss": "https://evil.example"},
        {"iss": None},
        {"nbf": int(time.time()) + 600},
    ],
    ids=["expired", "no-exp", "wrong-aud", "no-aud", "wrong-iss", "no-iss", "not-yet-valid"],
)
def test_a_token_with_bad_claims_is_rejected(keys: Keys, claims: dict[str, Any]) -> None:
    assert verify(keys, keys.token(**claims)) is None


def test_an_audience_list_must_contain_this_server(keys: Keys) -> None:
    assert verify(keys, keys.token(aud=["https://other.example", RESOURCE])) is not None
    assert verify(keys, keys.token(aud=["https://other.example"])) is None


def test_a_token_signed_by_an_unknown_key_is_rejected(keys: Keys) -> None:
    assert verify(keys, keys.token(key=keys.stranger)) is None
    assert verify(keys, keys.token(kid="rsa-2")) is None
    assert verify(keys, keys.token(key=keys.ec, kid="rsa-1", alg="ES256")) is None


def b64(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def test_an_unsigned_token_is_rejected(keys: Keys) -> None:
    claims = {"iss": ISSUER, "aud": RESOURCE, "exp": int(time.time()) + 300}
    unsigned = f"{b64({'alg': 'none', 'kid': 'rsa-1', 'typ': 'JWT'})}.{b64(claims)}."
    assert verify(keys, unsigned) is None


def test_a_symmetric_token_keyed_with_the_public_key_is_rejected(keys: Keys) -> None:
    """The algorithm-confusion attack: HS256 with the published public key as the secret."""
    import hashlib
    import hmac

    claims = {"iss": ISSUER, "aud": RESOURCE, "exp": int(time.time()) + 300}
    signing_input = f"{b64({'alg': 'HS256', 'kid': 'rsa-1', 'typ': 'JWT'})}.{b64(claims)}"
    signature = hmac.new(keys.public_pem(), signing_input.encode(), hashlib.sha256).digest()
    forged = signing_input + "." + base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
    assert verify(keys, forged) is None
    # Even an operator who lists HS256 does not get it: only asymmetric algorithms are allowed.
    assert verify(keys, forged, algorithms=("HS256", "RS256")) is None


@pytest.mark.parametrize("token", ["", "garbage", "a.b.c", "....", "x" * 5000])
def test_a_malformed_token_is_rejected_without_raising(keys: Keys, token: str) -> None:
    assert verify(keys, token) is None


def test_a_verifier_needs_an_allowed_algorithm_and_a_usable_key_set(
    keys: Keys, tmp_path: Path
) -> None:
    with pytest.raises(JwksError, match="no allowed signature algorithm"):
        JwtVerifier(config(keys, algorithms=("HS256", "none")))
    with pytest.raises(JwksError, match="cannot read"):
        load_jwks(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    with pytest.raises(JwksError, match="cannot read"):
        load_jwks(broken)
    empty = tmp_path / "empty.json"
    empty.write_text('{"keys": []}')
    with pytest.raises(JwksError, match="no usable key"):
        load_jwks(empty)
    anonymous = tmp_path / "anonymous.json"
    document = json.loads(keys.path.read_text())
    for key in document["keys"]:
        del key["kid"]
    anonymous.write_text(json.dumps(document))
    with pytest.raises(JwksError, match="no key with a 'kid'"):
        load_jwks(anonymous)
    assert sorted(load_jwks(keys.path)) == ["ec-1", "rsa-1"]


def test_build_auth_is_off_without_configuration(keys: Keys) -> None:
    assert build_auth(None) == (None, None)
    settings, verifier = build_auth(config(keys, required_scopes=("fpga:run",)))
    assert settings is not None
    assert isinstance(verifier, JwtVerifier)
    assert settings.required_scopes == ["fpga:run"]
    assert str(settings.resource_server_url) == RESOURCE
    assert settings.validate_token_resource is True


def test_settings_read_the_three_auth_variables_together(keys: Keys, tmp_path: Path) -> None:
    env = {
        "FPGA_MCP_ROOT": str(tmp_path),
        "FPGA_MCP_AUTH_ISSUER": ISSUER,
        "FPGA_MCP_AUTH_RESOURCE": RESOURCE,
        "FPGA_MCP_AUTH_JWKS": str(keys.path),
        "FPGA_MCP_AUTH_SCOPES": "fpga:run fpga:admin",
    }
    settings = Settings.from_env(env)
    assert settings.auth is not None
    assert settings.auth.required_scopes == ("fpga:run", "fpga:admin")
    del env["FPGA_MCP_AUTH_JWKS"]
    with pytest.raises(ValueError, match="must be set together"):
        Settings.from_env(env)


@pytest.fixture(scope="module")
def protected(keys: Keys, tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, Keys]]:
    """A real HTTP server that requires a token with the `fpga:run` scope."""
    from tests.conftest import free_port

    port = free_port()
    resource = f"http://127.0.0.1:{port}/mcp"
    env = {
        "FPGA_MCP_AUTH_ISSUER": ISSUER,
        "FPGA_MCP_AUTH_RESOURCE": resource,
        "FPGA_MCP_AUTH_JWKS": str(keys.path),
        "FPGA_MCP_AUTH_SCOPES": "fpga:run",
    }
    root = tmp_path_factory.mktemp("protected-root")
    with http_server(root, env=env, port=port) as (url, _):
        yield url, keys


def status_of(url: str, token: str | None) -> tuple[int, dict[str, str], str]:
    client = http_client(url, token=token, timeout=20)
    try:
        client.discover()
    except TransportError as exc:
        assert client.transport.last is not None  # type: ignore[attr-defined]
        return exc.status or 0, client.transport.last.headers, exc.body  # type: ignore[attr-defined]
    return 200, client.transport.last.headers, ""  # type: ignore[attr-defined]


def test_a_request_without_a_token_is_challenged(protected: tuple[str, Keys]) -> None:
    url, _ = protected
    status, headers, _ = status_of(url, None)
    assert status == 401
    challenge = headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    metadata = url.replace("/mcp", "/.well-known/oauth-protected-resource/mcp")
    assert f'resource_metadata="{metadata}"' in challenge


def test_the_protected_resource_metadata_names_the_authorisation_server(
    protected: tuple[str, Keys],
) -> None:
    url, _ = protected
    client = http_client(url)
    status, headers, body = client.transport.get("/.well-known/oauth-protected-resource/mcp")  # type: ignore[attr-defined]
    assert status == 200
    assert headers["content-type"].startswith("application/json")
    document = json.loads(body)
    assert document["resource"] == url
    assert [server.rstrip("/") for server in document["authorization_servers"]] == [ISSUER]
    assert document["scopes_supported"] == ["fpga:run"]
    assert document["bearer_methods_supported"] == ["header"]


def test_a_valid_token_for_this_resource_is_served(protected: tuple[str, Keys]) -> None:
    url, keys = protected
    client = http_client(url, token=keys.token(aud=url))
    assert len(client.list_tools()) == 11
    workspace = client.call_tool("create_workspace", {}).structured["workspace"]
    assert workspace.startswith("ws_")


def test_bad_tokens_are_refused_with_401(protected: tuple[str, Keys]) -> None:
    url, keys = protected
    bad = {
        "garbage": "not-a-token",
        "another audience": keys.token(aud="https://other.example/mcp"),
        "expired": keys.token(aud=url, exp=int(time.time()) - 60),
        "unknown key": keys.token(aud=url, key=keys.stranger),
        "wrong issuer": keys.token(aud=url, iss="https://evil.example"),
    }
    for label, token in bad.items():
        status, headers, _ = status_of(url, token)
        assert status == 401, label
        assert "www-authenticate" in headers, label


def test_a_token_without_the_required_scope_is_forbidden(protected: tuple[str, Keys]) -> None:
    url, keys = protected
    status, headers, _ = status_of(url, keys.token(aud=url, scope="other:thing"))
    assert status == 403
    assert "insufficient_scope" in headers["www-authenticate"]


def test_a_task_is_visible_only_to_the_principal_that_created_it(
    protected: tuple[str, Keys],
) -> None:
    url, keys = protected
    alice = http_client(url, token=keys.token(aud=url, sub="alice", client_id="app"), tasks=True)
    bob = http_client(url, token=keys.token(aud=url, sub="bob", client_id="app"), tasks=True)
    workspace = alice.call_tool("create_workspace", {}).structured["workspace"]
    created = alice.call_tool(
        "place_and_route",
        {
            "workspace": workspace,
            "netlist": "build/none.json",
            "device": "hx1k",
            "package": "tq144",
        },
    )
    assert created.is_task
    task_id = created.result["taskId"]
    assert alice.wait_for_task(created.result, timeout=30)["status"] == "completed"
    for method in ("tasks/get", "tasks/cancel", "tasks/update"):
        with pytest.raises(McpError) as caught:
            bob.request(method, {"taskId": task_id})
        # Reported exactly like a task that does not exist.
        assert caught.value.code == -32602
        assert caught.value.message == "Failed to retrieve task: task not found or expired"
    assert alice.get_task(task_id)["status"] == "completed"
