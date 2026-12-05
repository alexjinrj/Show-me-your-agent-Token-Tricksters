"""Unified local operational CLI: serve, seed, and migrate."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

from api.settings import load_dotenv_if_present, load_settings
from db.database import create_schema, make_engine, run_migrations, sqlite_url
from db.store import StateStore, seed_dataset


def _cmd_serve(args: argparse.Namespace) -> None:
    """Start the FastAPI web server using .env settings or CLI host/port overrides."""

    import uvicorn

    load_dotenv_if_present()
    settings = load_settings()
    host = args.host or settings.host
    port = args.port or settings.host_port
    uvicorn.run("api.main:app", host=host, port=port, reload=args.reload)


def _cmd_seed(args: argparse.Namespace) -> None:
    """Seed a validated CSV dataset folder into SQLite and generate its base snapshot."""

    settings = load_settings()
    db_path = Path(args.database) if args.database else settings.db_path
    data_dir = Path(args.data) if args.data else settings.demo_data_dir
    as_of = datetime.fromisoformat(args.as_of) if args.as_of else None
    engine = make_engine(sqlite_url(db_path))
    create_schema(engine)
    store = StateStore(engine, source_system="microsoft-adventureworks-demo")
    meta = seed_dataset(
        store,
        data_dir,
        as_of=as_of,
        company_id="SG-SME-001",
    )
    print(f"Seeded {db_path} from {data_dir} -> snapshot {meta.snapshot_id} ({meta.content_hash})")


def _cmd_migrate(args: argparse.Namespace) -> None:
    """Preview the target Alembic revision or apply pending migrations when --apply is set."""

    db_path = load_settings().db_path.resolve()
    print(f"Target database: {db_path}")
    print("Target revision: head (0008_custom_tables)")
    if not args.apply:
        print("Preview only. Stop API, back up this database, then rerun with --apply.")
        return
    run_migrations(db_path)
    print("Runtime database migration completed.")


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI subcommand parser."""

    parser = argparse.ArgumentParser(prog="app", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve = subparsers.add_parser("serve", help="Start the FastAPI web server")
    serve.add_argument("--host", default=None)
    serve.add_argument("--port", type=int, default=None)
    serve.add_argument("--reload", action="store_true")
    serve.set_defaults(func=_cmd_serve)

    seed = subparsers.add_parser("seed", help="Seed a CSV dataset into SQLite")
    seed.add_argument("--database", default=None)
    seed.add_argument("--data", default=None)
    seed.add_argument("--as-of", default=None, help="Optional ISO timestamp override")
    seed.set_defaults(func=_cmd_seed)

    migrate = subparsers.add_parser("migrate", help="Preview or apply Alembic DB migrations")
    migrate.add_argument(
        "--apply", action="store_true", help="Apply after stopping API and backing up DB"
    )
    migrate.set_defaults(func=_cmd_migrate)

    return parser


def main(argv: list[str] | None = None) -> None:
    """Parse CLI arguments and dispatch to the selected operational command."""

    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
