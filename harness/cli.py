"""Command line: manage team members and run the server.

    buildroom add-member asha --role builder --email asha@example.com
    buildroom set-password asha
    buildroom list-members
    buildroom remove-member asha
    buildroom serve --port 8080
    buildroom check-agents

People sign in to the web dashboard with email and password. The agent token is only for VS Code (MCP).
"""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
from pathlib import Path

from .agent_policy import check_agents
from .config import ROOT_DIR, load_settings
from .pipeline import load_pipeline
from .policy import HarnessError, check_password_strength, hash_password, hash_token, new_token, normalize_email
from .store import Store


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Password: ")
        if getpass.getpass("Repeat password: ") != password:
            raise HarnessError("Passwords do not match.")
    check_password_strength(password)
    return password


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="buildroom")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add-member", help="Add a member (or update one and issue a new agent token)")
    add.add_argument("name")
    add.add_argument("--role", required=True)
    add.add_argument("--email", help="Sign-in email (required for new members)")
    add.add_argument("--password-stdin", action="store_true", help="Read the password from stdin")
    pw = sub.add_parser("set-password", help="Set a member's sign-in password and sign them out everywhere")
    pw.add_argument("name")
    pw.add_argument("--password-stdin", action="store_true")
    sub.add_parser("list-members")
    rm = sub.add_parser("remove-member")
    rm.add_argument("name")
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8080)
    check = sub.add_parser("check-agents", help="Check agent files against the tool policy in pipeline.yaml")
    check.add_argument("--agents-dir", default=str(ROOT_DIR / ".github" / "agents"))
    check.add_argument("--mcp-json", default=str(ROOT_DIR / ".vscode" / "mcp.json"))
    args = parser.parse_args(argv)

    settings = load_settings()
    if args.command == "check-agents":
        problems = check_agents(load_pipeline(settings.pipeline_file), Path(args.agents_dir), Path(args.mcp_json))
        for problem in problems:
            print(problem, file=sys.stderr)
        print("Agent files follow the tool policy." if not problems else f"{len(problems)} problem(s).")
        return 1 if problems else 0
    if args.command == "serve":
        import uvicorn

        from .api import create_app

        logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        logging.getLogger("buildroom").setLevel(os.getenv("BUILDROOM_LOG_LEVEL", "INFO").upper())
        uvicorn.run(create_app(settings), host=args.host, port=args.port)
        return 0

    pipeline = load_pipeline(settings.pipeline_file)
    store = Store(settings.db_path)
    try:
        return _member_command(args, pipeline, store)
    except HarnessError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        store.close()


def _member_command(args: argparse.Namespace, pipeline, store: Store) -> int:
    if args.command == "add-member":
        if args.role not in pipeline.roles:
            print(f"Unknown role. Choose one of: {', '.join(pipeline.roles)}", file=sys.stderr)
            return 2
        members = store.list_members()
        existing = next((m for m in members if m["name"] == args.name), None)
        email = normalize_email(args.email) if args.email else None
        if email is None and not (existing and existing["email"]):
            raise HarnessError("--email is required so the member can sign in.")
        if email and any(m["email"] == email and m["name"] != args.name for m in members):
            raise HarnessError("That email already belongs to another member.")
        password_hash = None
        if not existing or email or args.password_stdin:
            password_hash = hash_password(_read_password(args.password_stdin))
        agent = new_token("bra")
        store.upsert_member(args.name, args.role, hash_token(agent), email, password_hash)
        print(f"Member '{args.name}' ({args.role}) signs in with {email or existing['email']}.")
        print("VS Code agent token (shown once - store it safely):")
        print(f"  {agent}")
    elif args.command == "set-password":
        password_hash = hash_password(_read_password(args.password_stdin))
        print("Password updated." if store.set_password(args.name, password_hash) else "No such member.")
    elif args.command == "list-members":
        for m in store.list_members():
            print(f"{m['name']:<20} {m['role']:<16} {m['email'] or '(no email)':<32} {m['created_at']}")
    elif args.command == "remove-member":
        print("Removed." if store.remove_member(args.name) else "No such member.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
