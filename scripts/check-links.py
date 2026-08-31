#!/usr/bin/env python3
"""Fail if any relative markdown link points at something that is not there.

Docs rot silently: a file gets renamed, six links keep pointing at the old name,
and the next person to follow one decides the documentation is untrustworthy.
This is cheap enough to run on every lint.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

LINK = re.compile(r"\[[^\]]*\]\(([^)#]+?)(?:#[^)]*)?\)")
SKIP_DIRS = {".git", ".venv", "node_modules", "data", ".pytest_cache", ".ruff_cache", "target"}


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    broken: list[str] = []
    checked = 0

    for md in sorted(root.rglob("*.md")):
        if any(part in SKIP_DIRS for part in md.relative_to(root).parts):
            continue
        for target in LINK.findall(md.read_text(encoding="utf-8")):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            checked += 1
            if not (md.parent / target).resolve().exists():
                broken.append(f"{md.relative_to(root)} -> {target}")

    if broken:
        print(f"{len(broken)} broken link(s):", file=sys.stderr)
        for item in broken:
            print(f"  {item}", file=sys.stderr)
        return 1
    print(f"{checked} relative links, all resolve")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
