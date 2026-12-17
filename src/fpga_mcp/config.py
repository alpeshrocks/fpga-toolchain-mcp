"""Server settings, read once from the environment and passed down explicitly."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Limits(BaseModel):
    """Per-job resource ceilings. A job that crosses one is killed and reported."""

    model_config = ConfigDict(frozen=True)

    cpu_seconds: int = Field(default=120, ge=1, le=3600)
    wall_seconds: float = Field(default=180.0, gt=0, le=7200)
    memory_mb: int = Field(default=4096, ge=64, le=65536)
    output_kb: int = Field(default=4096, ge=1, le=262144)
    file_mb: int = Field(default=256, ge=1, le=16384)


class AuthConfig(BaseModel):
    """Resource-server settings for the HTTP transport."""

    model_config = ConfigDict(frozen=True)

    issuer: str
    resource: str
    jwks_path: Path
    required_scopes: tuple[str, ...] = ()
    algorithms: tuple[str, ...] = ("RS256", "ES256")


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    root: Path
    runner: Literal["local", "docker"] = "local"
    sandbox: Literal["auto", "seatbelt", "none"] = "auto"
    docker_image: str = "fpga-toolchain-mcp:latest"
    limits: Limits = Field(default_factory=Limits)
    max_source_bytes: int = Field(default=1_000_000, ge=1)
    max_workspace_files: int = Field(default=500, ge=1)
    max_diagnostics: int = Field(default=20, ge=1, le=200)
    task_ttl_ms: int = Field(default=3_600_000, ge=1000)
    task_poll_ms: int = Field(default=500, ge=10)
    auth: AuthConfig | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **overrides: object) -> Settings:
        """Build settings from `FPGA_MCP_*` variables; explicit overrides win.

        Reading the environment in one place keeps every other module free of
        hidden configuration, which is what makes the tools testable.
        """
        source = os.environ if env is None else env

        def get(name: str) -> str | None:
            value = source.get(f"FPGA_MCP_{name}")
            return value if value else None

        limits: dict[str, object] = {}
        for field, variable in (
            ("cpu_seconds", "CPU_SECONDS"),
            ("wall_seconds", "WALL_SECONDS"),
            ("memory_mb", "MEMORY_MB"),
            ("output_kb", "OUTPUT_KB"),
            ("file_mb", "FILE_MB"),
        ):
            raw = get(variable)
            if raw is not None:
                limits[field] = raw

        values: dict[str, object] = {
            "root": get("ROOT") or str(Path(tempfile.gettempdir()) / "fpga-mcp-workspaces"),
            "limits": limits,
        }
        for field, variable in (
            ("runner", "RUNNER"),
            ("sandbox", "SANDBOX"),
            ("docker_image", "DOCKER_IMAGE"),
        ):
            raw = get(variable)
            if raw is not None:
                values[field] = raw

        issuer, resource, jwks = get("AUTH_ISSUER"), get("AUTH_RESOURCE"), get("AUTH_JWKS")
        if issuer or resource or jwks:
            if not (issuer and resource and jwks):
                raise ValueError(
                    "FPGA_MCP_AUTH_ISSUER, FPGA_MCP_AUTH_RESOURCE and FPGA_MCP_AUTH_JWKS "
                    "must be set together"
                )
            scopes = tuple((get("AUTH_SCOPES") or "").split())
            values["auth"] = {
                "issuer": issuer,
                "resource": resource,
                "jwks_path": jwks,
                "required_scopes": scopes,
            }

        values.update(overrides)
        return cls.model_validate(values)
