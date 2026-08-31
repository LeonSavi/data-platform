"""``dp`` - the platform's command line.

Subcommands are added as phases land; today it seeds the sample tree and
reports on configuration, which is enough to verify a fresh checkout.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dp_core.paths import work_paths
from dp_core.settings import Settings


def _cmd_seed(args: argparse.Namespace) -> int:
    from dp_core.seed import seed_source

    settings = Settings()
    target = (Path(args.into) if args.into else settings.source_root).expanduser().resolve()

    # `seed` is the one command in this repo that writes synthetic data into a
    # *source* directory. On the work machine DP_SOURCE_ROOT is the live share,
    # and DP_REQUIRE_RO_MOUNT is how that machine announces itself. Writing
    # invented trades in there would be the exact incident this whole project is
    # arranged to prevent - so refuse, and do not let --force through either.
    source = settings.source_root
    if settings.require_ro_mount and (target == source or source in target.parents):
        print(
            f"Refusing to seed into {target}.\n"
            f"DP_REQUIRE_RO_MOUNT is set, which means DP_SOURCE_ROOT is a real share. "
            f"Synthetic data must never be written there.\n"
            f"Seed somewhere else with:  dp seed --into ./sample",
            file=sys.stderr,
        )
        return 2

    if target.exists() and any(target.iterdir()) and not args.force:
        print(f"{target} is not empty. Re-run with --force to overwrite.", file=sys.stderr)
        return 1
    target.mkdir(parents=True, exist_ok=True)

    created = seed_source(target, rows=args.rows)
    work_paths(settings.work_root).ensure()

    print(f"Seeded {len(created)} files into {target}")
    for rel in created:
        print(f"  {rel}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    settings = Settings()
    problems = settings.check()

    print("Configuration")
    print(f"  source root   {settings.source_root}")
    print(f"  work root     {settings.work_root}")
    print(f"  hub           {settings.host}:{settings.port}{settings.base_path or ''}")
    print(f"  assistant     {settings.llm_model or '(not configured)'}")
    print(
        f"  hermes        {'enabled ' + settings.hermes_url if settings.hermes_enabled else 'disabled'}"
    )

    print("\nSource share")
    if settings.source_root.exists():
        import os

        writable = os.access(settings.source_root, os.W_OK)
        files = sum(1 for _ in settings.source.walk(max_depth=32))
        print(f"  {files} readable files")
        print(
            f"  writable by this process: {writable}"
            + ("   <- expected on a dev laptop" if writable else "   <- correct for the real share")
        )
    else:
        print("  missing - run `dp seed`")

    if problems:
        print("\nProblems")
        for p in problems:
            print(f"  ! {p}")
        return 1
    print("\nNo problems found.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dp", description="Data platform tooling.")
    sub = parser.add_subparsers(dest="command", required=True)

    seed = sub.add_parser("seed", help="Generate the synthetic sample source tree.")
    seed.add_argument("--into", help="Target directory (default: DP_SOURCE_ROOT).")
    seed.add_argument("--rows", type=int, default=5000, help="Rows in the trades dataset.")
    seed.add_argument("--force", action="store_true", help="Overwrite a non-empty target.")
    seed.set_defaults(func=_cmd_seed)

    doctor = sub.add_parser("doctor", help="Check configuration and the source share.")
    doctor.set_defaults(func=_cmd_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
