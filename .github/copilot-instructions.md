# Copilot instructions

Read **`AGENTS.md`** in the repository root before making any change. It is the
canonical context for this project and covers two rules that override
everything else:

1. The source share (`DP_SOURCE_ROOT`) is **read-only**. Reach it only through
   `dp_core.source.SourceFS`.
2. This repository is **public**, and the data it reads is not. Never commit a
   real schema, hostname, or business name — see the second section of
   `AGENTS.md` for where company-specific work belongs instead.

Then see `docs/VISION.md` for intent and `docs/ROADMAP.md` for what to do next.
