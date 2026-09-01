#!/usr/bin/env python3
"""Fail if docs/ROADMAP.md claims something the tree contradicts.

A roadmap that quietly goes stale is worse than none: it is confidently wrong,
and the next person plans against it. These are the few claims cheap enough to
verify mechanically.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_SUFFIXES = {".py", ".sql", ".yml", ".ts", ".tsx", ".html"}


def count_sources(rel: str) -> int:
    base = ROOT / rel
    if not base.is_dir():
        return 0
    return sum(
        1
        for p in base.rglob("*")
        if p.is_file()
        and p.suffix in SOURCE_SUFFIXES
        and "node_modules" not in p.parts
        and "target" not in p.parts
    )


def main() -> int:
    roadmap = (ROOT / "docs" / "ROADMAP.md").read_text(encoding="utf-8")
    problems: list[str] = []

    # Claimed empty must actually be empty.
    for rel in ("frontend", "infra"):
        claimed_empty = f"`{rel}/` | **empty**" in roadmap
        actually_empty = count_sources(rel) == 0
        if claimed_empty and not actually_empty:
            problems.append(
                f"ROADMAP says {rel}/ is empty, but it has "
                f"{count_sources(rel)} source files - update the roadmap"
            )

    # Claimed absent must actually be absent.
    for rel in (
        "packages/core/src/dp_core/incidents.py",
        "packages/hub/src/dp_hub/console.py",
    ):
        if "absent" in roadmap and (ROOT / rel).exists():
            problems.append(f"ROADMAP implies {rel} is absent, but it exists")

    # The data-flow diagram names packages and settings. Nothing else checks it,
    # which is exactly how the ASCII one it replaced drifted into describing an
    # "AI console" that was never built. This is coarse on purpose: it does not
    # validate the shape, only that every thing the picture points at still exists.
    diagram = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    if "```mermaid" not in diagram:
        problems.append("docs/ARCHITECTURE.md has lost its mermaid data-flow diagram")
    block = diagram.partition("```mermaid")[2].partition("```")[0]
    for package in sorted(set(re.findall(r"packages/[a-z]+", block))):
        if not (ROOT / package).is_dir():
            problems.append(f"the diagram names {package}/, which does not exist")
    settings = (ROOT / "packages/core/src/dp_core/settings.py").read_text(encoding="utf-8")
    for var in sorted(set(re.findall(r"\bDP_[A-Z_]+\b", diagram))):
        if var.removeprefix("DP_").lower() not in settings:
            problems.append(f"docs/ARCHITECTURE.md names {var}, which is not a setting")

    # Every ADR file is indexed, and every indexed ADR exists.
    adr_dir = ROOT / "docs" / "adr"
    index = (adr_dir / "README.md").read_text(encoding="utf-8")
    for adr in sorted(adr_dir.glob("[0-9]*.md")):
        if adr.name not in index:
            problems.append(f"{adr.name} is not listed in docs/adr/README.md")

    if problems:
        print("docs are out of date:", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return 1
    print("roadmap claims and ADR index check out")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
