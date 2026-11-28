"""RCON connection settings, read from the environment or a local .env file."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from dotenv import dotenv_values

DEFAULT_PORT = 25575
ENV_FILE = Path(".env")


class ConfigError(Exception):
    """Raised when RCON settings are missing or malformed."""


@dataclass(frozen=True)
class RconConfig:
    host: str
    port: int
    password: str = field(repr=False)


def _parse_port(raw: str) -> int:
    try:
        port = int(raw)
    except ValueError as error:
        raise ConfigError(f"MC_RCON_PORT must be a number, got '{raw}'") from error
    if not 1 <= port <= 65535:
        raise ConfigError(f"MC_RCON_PORT must be between 1 and 65535, got {port}")
    return port


def load_config(env_file: Path = ENV_FILE, environ: Mapping[str, str] | None = None) -> RconConfig:
    """Real environment variables win over values in the .env file."""
    file_values = {k: v for k, v in dotenv_values(env_file).items() if v is not None}
    values = {**file_values, **(os.environ if environ is None else environ)}
    host = values.get("MC_RCON_HOST", "").strip()
    password = values.get("MC_RCON_PASSWORD", "")
    missing = [name for name, value in (("MC_RCON_HOST", host), ("MC_RCON_PASSWORD", password))
               if not value]
    if missing:
        raise ConfigError(
            f"missing {', '.join(missing)}: copy .env.example to .env and fill it in"
        )
    return RconConfig(host=host, port=_parse_port(values.get("MC_RCON_PORT", str(DEFAULT_PORT))),
                      password=password)
