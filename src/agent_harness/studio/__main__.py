"""Explicit Studio migration and single-worker local service entry points."""

import argparse
import asyncio

from .settings import StudioSettings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="Apply checksummed PostgreSQL migrations explicitly")
    serve = sub.add_parser("serve", help="Run one local Studio worker")
    serve.add_argument("--port", type=int, default=8321)
    args = parser.parse_args(argv)
    settings = StudioSettings.from_environment()
    if args.command == "migrate":
        from .storage import migrate
        try:
            asyncio.run(migrate(settings.database_url))
        except Exception:
            parser.exit(1, "Studio migration failed; check PostgreSQL 17 connectivity and migration versions.\n")
        print("Studio migrations applied and checksums verified")
    else:
        import uvicorn
        from .app import create_app
        uvicorn.run(create_app(settings), host="127.0.0.1", port=args.port, workers=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
