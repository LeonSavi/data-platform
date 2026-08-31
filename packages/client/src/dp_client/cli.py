"""``dphub`` - the client's command line.

Named to avoid colliding with ``dp``, which dp-core claims on the server side.
"""

from __future__ import annotations

import argparse
import sys
from getpass import getpass

from dp_client.client import Hub
from dp_client.config import config_path, load_config, save_config
from dp_client.errors import DataPlatformError


def _cmd_login(args: argparse.Namespace) -> int:
    current = load_config()
    url = args.url or input(f"Hub URL [{current.url or 'https://...'}]: ").strip() or current.url
    if not url:
        print("A hub URL is required.", file=sys.stderr)
        return 1

    # getpass so the token does not end up in shell history or on screen.
    token = args.token or getpass("API token (input hidden): ").strip()
    if not token:
        print("A token is required. Create one in the console under Tokens.", file=sys.stderr)
        return 1

    with Hub(url, token=token, allow_insecure=args.insecure) as hub:
        me = hub.whoami()

    path = save_config(url, token)
    scopes = ", ".join(me.get("scopes") or [])
    print(f"Signed in as {me['name']} ({scopes}). Saved to {path}")
    return 0


def _cmd_whoami(args: argparse.Namespace) -> int:
    with _hub(args) as hub:
        me = hub.whoami()
    print(f"  name      {me['name']}")
    print(f"  via       {me['via']}")
    print(f"  scopes    {', '.join(me.get('scopes') or [])}")
    print(f"  can write {', '.join(me.get('writable_schemas') or []) or '(nothing)'}")
    return 0


def _cmd_tables(args: argparse.Namespace) -> int:
    with _hub(args) as hub:
        for schema in hub.catalog()["schemas"]:
            print(f"\n{schema['name']}")
            for t in schema["tables"]:
                print(f"  {t['table']:38} {t['kind']:8} {t['rows']:>10,} rows")
    return 0


def _cmd_sql(args: argparse.Namespace) -> int:
    with _hub(args) as hub:
        if args.output:
            path = hub.download(args.sql, args.output, format=args.format)
            print(f"Wrote {path} ({path.stat().st_size:,} bytes)")
            return 0
        frame = hub.sql(args.sql)
    print(frame.to_string(index=False, max_rows=args.max_rows))
    return 0


def _cmd_views(args: argparse.Namespace) -> int:
    with _hub(args) as hub:
        views = hub.views()
    if not views:
        print("No saved views.")
        return 0
    for v in views:
        flag = "  (broken)" if v.get("error") else ""
        print(f"  {v['fqn']:40} {v['owner'] or '-':12}{flag}")
    return 0


def _hub(args: argparse.Namespace) -> Hub:
    return Hub(args.url, allow_insecure=args.insecure)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dphub", description="Data platform client.")
    parser.add_argument("--url", help="Hub URL (default: saved config or DP_HUB_URL).")
    parser.add_argument(
        "--insecure", action="store_true", help="Allow plain http to a remote host."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", help=f"Store a token in {config_path()}.")
    login.add_argument("--token", help="Read from a prompt if omitted.")
    login.set_defaults(func=_cmd_login)

    sub.add_parser("whoami", help="Show who the hub thinks you are.").set_defaults(func=_cmd_whoami)
    sub.add_parser("tables", help="List queryable tables.").set_defaults(func=_cmd_tables)
    sub.add_parser("views", help="List saved views.").set_defaults(func=_cmd_views)

    sql = sub.add_parser("sql", help="Run a query.")
    sql.add_argument("sql")
    sql.add_argument("-o", "--output", help="Write to a file instead of printing.")
    sql.add_argument("-f", "--format", help="Override the format inferred from the extension.")
    sql.add_argument("--max-rows", type=int, default=40)
    sql.set_defaults(func=_cmd_sql)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except DataPlatformError as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # pragma: no cover
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
