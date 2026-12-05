from __future__ import annotations

from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, event

from db.tables import Base

ALEMBIC_INI_PATH = Path(__file__).with_name("alembic.ini")
MIGRATIONS_DIR = Path(__file__).with_name("migrations")


def make_engine(url: str = "sqlite+pysqlite:///:memory:") -> Engine:
    engine = create_engine(url, future=True)
    if engine.dialect.name == "sqlite":
        is_memory = ":memory:" in url

        def _configure_sqlite(connection: Any, _: Any) -> None:
            # Step 1: Always enforce relational foreign-key constraints.
            connection.execute("PRAGMA foreign_keys=ON")
            # Step 2: Enable WAL concurrency and busy timeout on file-backed SQLite DBs.
            if not is_memory:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA synchronous=NORMAL")
                connection.execute("PRAGMA busy_timeout=5000")

        event.listen(engine, "connect", _configure_sqlite)
    return engine


def sqlite_url(path: str | Path) -> str:
    resolved = Path(path).resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite+pysqlite:///{resolved}"


def create_schema(engine: Engine) -> None:
    Base.metadata.create_all(engine)


def run_migrations(db_path: str | Path) -> None:
    """Apply Alembic schema upgrades to the target SQLite database."""

    config = Config(str(ALEMBIC_INI_PATH))
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", sqlite_url(db_path).replace("%", "%%"))
    command.upgrade(config, "head")
