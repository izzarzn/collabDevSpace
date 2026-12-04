"""Command line: manage team members and run the server.

    buildroom add-member asha --role builder
    buildroom list-members
    buildroom remove-member asha
    buildroom serve --port 8080
"""

from __future__ import annotations

import argparse
import sys

from .config import load_settings
from .pipeline import load_pipeline
from .policy import hash_token, new_token
from .store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="buildroom")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add-member", help="Add a member (or issue new tokens for an existing one)")
    add.add_argument("name")
    add.add_argument("--role", required=True)
    sub.add_parser("list-members")
    rm = sub.add_parser("remove-member")
    rm.add_argument("name")
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)

    settings = load_settings()
    if args.command == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(settings), host=args.host, port=args.port)
        return 0

    pipeline = load_pipeline(settings.pipeline_file)
    store = Store(settings.db_path)
    if args.command == "add-member":
        if args.role not in pipeline.roles:
            print(f"Unknown role. Choose one of: {', '.join(pipeline.roles)}", file=sys.stderr)
            return 2
        human, agent = new_token("brh"), new_token("bra")
        store.upsert_member(args.name, args.role, hash_token(human), hash_token(agent))
        print(f"Member '{args.name}' ({args.role}). Tokens are shown once - store them safely.")
        print(f"  Web dashboard token : {human}")
        print(f"  VS Code agent token : {agent}")
    elif args.command == "list-members":
        for m in store.list_members():
            print(f"{m['name']:<20} {m['role']:<16} {m['created_at']}")
    elif args.command == "remove-member":
        print("Removed." if store.remove_member(args.name) else "No such member.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
