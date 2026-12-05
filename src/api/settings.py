from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DB_PATH = ".local/state.db"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_HOST_PORT = 8000
DEFAULT_DEMO_DATA_DIR = "datasets/adventureworks_demo"
DEFAULT_CONFIG_DIR = "src/domain/process/yaml/processes"
DEFAULT_WEB_DIR = "frontend"


def load_dotenv_if_present(path: Path = Path(".env")) -> None:
    """Populate unset environment variables from a local `.env` file if present."""

    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key or key in os.environ:
            continue
        cleaned = value.strip()
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {"'", '"'}:
            cleaned = cleaned[1:-1]
        os.environ[key] = cleaned


@dataclass(frozen=True)
class Settings:
    """Environment-driven configuration for the local Business Coordinator API."""

    db_path: Path
    host: str
    host_port: int
    demo_data_dir: Path
    config_dir: Path = Path(DEFAULT_CONFIG_DIR)
    web_dir: Path = Path(DEFAULT_WEB_DIR)
    upload_token: str | None = None

    @property
    def database_url(self) -> str:
        from db.engine import sqlite_url

        return sqlite_url(self.db_path)


def _env_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    if environ is None:
        load_dotenv_if_present()
        env: Mapping[str, str] = os.environ
    else:
        env = environ
    db_path = env.get("BC_DB_PATH", DEFAULT_DB_PATH).strip() or DEFAULT_DB_PATH
    host = env.get("BC_HOST", DEFAULT_HOST).strip() or DEFAULT_HOST
    demo_dir = env.get("BC_DEMO_DATA_DIR", DEFAULT_DEMO_DATA_DIR).strip() or DEFAULT_DEMO_DATA_DIR
    config_dir = env.get("BC_CONFIG_DIR", DEFAULT_CONFIG_DIR).strip() or DEFAULT_CONFIG_DIR
    web_dir = env.get("BC_WEB_DIR", DEFAULT_WEB_DIR).strip() or DEFAULT_WEB_DIR
    upload_token = env.get("BC_UPLOAD_TOKEN", "").strip() or None
    return Settings(
        db_path=Path(db_path),
        host=host,
        host_port=_env_int(env, "BC_HOST_PORT", DEFAULT_HOST_PORT),
        demo_data_dir=Path(demo_dir),
        config_dir=Path(config_dir),
        web_dir=Path(web_dir),
        upload_token=upload_token,
    )
