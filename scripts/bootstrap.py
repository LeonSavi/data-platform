#!/usr/bin/env python3
"""Set up a fresh clone and prove it works. Standard library only.

    python scripts/bootstrap.py              # core + hub, sample data, checks
    python scripts/bootstrap.py --pipelines  # also dagster + dbt (~300 MB)
    python scripts/bootstrap.py --check      # verify an existing setup, change nothing

Deliberately not a `just` recipe. `just` is a separate binary that a locked-down
machine may not let you install, and every other documented workflow in this
repo goes through it - so the one command that has to work on a bare clone must
not. Nothing here is needed beyond `uv` and Python 3.12.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def say(message: str) -> None:
    print(f"\n\033[1m==>\033[0m {message}", flush=True)


def run(*command: str, optional: bool = False) -> bool:
    print(f"    $ {' '.join(command)}", flush=True)
    result = subprocess.run(command, cwd=ROOT)
    if result.returncode and not optional:
        print(f"\n    failed: {' '.join(command)}", file=sys.stderr)
        raise SystemExit(result.returncode)
    return result.returncode == 0


def check_prerequisites() -> None:
    say("prerequisites")
    # ruff reads this as dead code because the project targets 3.12. It is not:
    # this script is the entry point for a bare clone and may well be run by an
    # older interpreter that is first on PATH. Telling the person that is the job.
    if sys.version_info < (3, 12):  # noqa: UP036
        print(f"    python {sys.version.split()[0]} - this project needs 3.12", file=sys.stderr)
        raise SystemExit(1)
    print(f"    python {sys.version.split()[0]}  ok")

    if shutil.which("uv") is None:
        print(
            "    uv is not installed.\n"
            "      curl -LsSf https://astral.sh/uv/install.sh | sh\n"
            "    or, if your machine blocks that:  pipx install uv  /  pip install --user uv",
            file=sys.stderr,
        )
        raise SystemExit(1)
    version = subprocess.run(["uv", "--version"], capture_output=True, text=True).stdout.strip()
    print(f"    {version}  ok")

    if shutil.which("just") is None:
        print("    just is not installed - fine, nothing here needs it.")


# Run inside the project's venv, not this interpreter. bootstrap.py is started
# by whatever python is on PATH - which is the point, since it has to work before
# anything is installed - so it cannot import the project's dependencies itself.
_PROBE = """
import sys
from dp_core.settings import Settings

settings = Settings()
print(f"    source root : {settings.source_root}")
print(f"    work root   : {settings.work_root}")
problems = 0
for problem in settings.check():
    print(f"    config: {problem}")
    problems += 1

if settings.source_root.is_dir():
    files = sum(1 for p in settings.source_root.rglob("*") if p.is_file())
    print(f"    sample data : {files} files")
    if not files:
        print("    no sample data - run: uv run dp seed")
        problems += 1
else:
    print(f"    sample data : missing ({settings.source_root})")
    problems += 1

try:
    from dp_hub.app import create_app
    print(f"    hub         : builds, {len(create_app().openapi()['paths'])} API paths")
except Exception as exc:
    print(f"    hub failed to build: {exc}")
    problems += 1

sys.exit(1 if problems else 0)
"""


def verify() -> int:
    """The claims worth checking after a setup: does it hold together?"""
    say("verifying")
    probe = subprocess.run(
        ["uv", "run", "python", "-c", _PROBE], cwd=ROOT, capture_output=True, text=True
    )
    print(probe.stdout.rstrip())
    if probe.stderr.strip() and probe.returncode:
        print(probe.stderr.strip(), file=sys.stderr)
    problems = 1 if probe.returncode else 0

    if not run("uv", "run", "python", "scripts/gen-contract.py", "--check", optional=True):
        problems += 1
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pipelines", action="store_true", help="also install dagster and dbt")
    parser.add_argument("--check", action="store_true", help="verify only; install nothing")
    args = parser.parse_args()

    if args.check:
        problems = verify()
        print(f"\n{'ok' if not problems else str(problems) + ' problem(s)'}")
        return 1 if problems else 0

    check_prerequisites()

    say("installing" + (" (with dagster + dbt)" if args.pipelines else ""))
    run("uv", "sync", *(["--group", "pipelines"] if args.pipelines else []))

    env_file = ROOT / ".env"
    if not env_file.exists():
        say("creating .env from .env.example")
        shutil.copy(ROOT / ".env.example", env_file)
        print("    edit it before pointing this at anything real")

    say("generating the synthetic sample tree")
    # Never writes into a real share: `dp seed` refuses when DP_REQUIRE_RO_MOUNT
    # is set. See rule 2 in AGENTS.md.
    run("uv", "run", "dp", "seed")

    if args.pipelines:
        say("building bronze and gold")
        work = os.environ.get("DP_WORK_ROOT", str(ROOT / "data" / "work"))
        dagster_home = Path(work).resolve() / "dagster"
        dagster_home.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "DAGSTER_HOME": str(dagster_home)}
        print("    $ dagster asset materialize --select '*' -m dp_pipelines.definitions")
        subprocess.run(
            ["uv", "run", "dagster", "asset", "materialize", "--select", "*",
             "-m", "dp_pipelines.definitions"],
            cwd=ROOT,
            env=env,
        )  # fmt: skip

    say("tests")
    run("uv", "run", "pytest", "-q", optional=True)

    problems = verify()

    say("done" if not problems else f"done, with {problems} problem(s)")
    print(
        "\n    start the console:   uv run dp-hub        -> http://127.0.0.1:8080"
        "\n    look at everything:  docs/SETUP.md, then AGENTS.md"
        + (
            ""
            if args.pipelines
            else "\n    build data:          python scripts/bootstrap.py --pipelines"
        )
    )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
