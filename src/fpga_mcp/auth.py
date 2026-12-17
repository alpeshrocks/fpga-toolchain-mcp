"""Resource-server side of MCP authorisation for the HTTP transport.

The server never issues tokens. It validates bearer tokens minted by an
external authorisation server and publishes OAuth 2.0 Protected Resource
Metadata (RFC 9728) so a client can find that server. The SDK supplies the
HTTP plumbing (the 401 and 403 responses, the `WWW-Authenticate` challenge and
the metadata route); this module supplies the part that is a security
decision: which tokens are accepted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jwt
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from pydantic import AnyHttpUrl

from fpga_mcp.config import AuthConfig

# Asymmetric algorithms only. Accepting a symmetric algorithm with a public
# key as the secret is the classic JWT confusion attack, and "none" is no
# signature at all.
ALLOWED_ALGORITHMS = frozenset({"RS256", "RS384", "RS512", "ES256", "ES384", "PS256"})


class JwksError(ValueError):
    """The key set file is missing, malformed or holds no usable key."""


def load_jwks(path: Path) -> dict[str, jwt.PyJWK]:
    """Read a JWK Set file into signing keys by key id."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise JwksError(f"cannot read JWKS file {path}: {exc}") from exc
    try:
        key_set = jwt.PyJWKSet.from_dict(document)
    except jwt.PyJWTError as exc:
        raise JwksError(f"JWKS file {path} holds no usable key: {exc}") from exc
    keys = {key.key_id: key for key in key_set.keys if key.key_id}
    if not keys:
        raise JwksError(f"JWKS file {path} holds no key with a 'kid'")
    return keys


def _scopes(claims: dict[str, Any]) -> list[str]:
    scope = claims.get("scope")
    if isinstance(scope, str):
        return scope.split()
    listed = claims.get("scp")
    if isinstance(listed, list):
        return [str(item) for item in listed]
    return []


class JwtVerifier(TokenVerifier):
    """Accepts a JWT only if it was signed by a known key for this server.

    Checked on every request: signature against the key named by `kid`, an
    asymmetric algorithm from the allow-list, a present and unexpired `exp`,
    the expected issuer, and this server's resource URL in `aud` (RFC 8707),
    which is what stops a token minted for another service being replayed here.
    """

    def __init__(self, config: AuthConfig) -> None:
        algorithms = [name for name in config.algorithms if name in ALLOWED_ALGORITHMS]
        if not algorithms:
            raise JwksError("no allowed signature algorithm configured")
        self._algorithms = algorithms
        self._issuer = config.issuer
        self._resource = config.resource
        self._keys = load_jwks(config.jwks_path)

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            header = jwt.get_unverified_header(token)
            key = self._keys.get(str(header.get("kid", "")))
            algorithm = header.get("alg")
            if key is None or algorithm not in self._algorithms:
                return None
            # A key is used only with the algorithm its JWK declares, so a token
            # cannot pick another algorithm for a known key.
            if key.algorithm_name is not None and algorithm != key.algorithm_name:
                return None
            claims: dict[str, Any] = jwt.decode(
                token,
                key=key.key,
                algorithms=[algorithm],
                issuer=self._issuer,
                audience=self._resource,
                options={"require": ["exp", "iss", "aud"]},
            )
        except (jwt.PyJWTError, TypeError, ValueError):
            # TypeError and ValueError: PyJWT raises them, not its own error,
            # when the key type does not fit the algorithm named in the header.
            return None
        subject = claims.get("sub")
        client = claims.get("client_id") or claims.get("azp") or subject or "unknown"
        return AccessToken(
            token=token,
            client_id=str(client),
            scopes=_scopes(claims),
            expires_at=int(claims["exp"]),
            resource=self._resource,
            subject=str(subject) if subject is not None else None,
            claims={"iss": claims["iss"]},
        )


def build_auth(config: AuthConfig | None) -> tuple[AuthSettings | None, TokenVerifier | None]:
    """SDK auth settings and a verifier, or (None, None) when auth is off."""
    if config is None:
        return None, None
    settings = AuthSettings(
        issuer_url=AnyHttpUrl(config.issuer),
        resource_server_url=AnyHttpUrl(config.resource),
        required_scopes=list(config.required_scopes) or None,
        # The verifier checks `aud` itself; this makes the SDK check it again.
        validate_token_resource=True,
    )
    return settings, JwtVerifier(config)
