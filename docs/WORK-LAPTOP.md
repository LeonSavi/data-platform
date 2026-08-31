# First run on the company device

The current milestone: point this at the real share, adapt it to real data, and produce evidence
the team can say yes to. No VPS, no deployment — a laptop.

Written so an agent (Hermes, Copilot, Claude Code) can follow it. **Read
[`../AGENTS.md`](../AGENTS.md) first**; the two rules there govern everything below.

---

## 0. Before touching anything: what must not be committed

This repository is public. The work you are about to do — describing the real share, writing
models over real tables — produces exactly the content that must not go into it.

`gitleaks` catches credentials. **It does not catch a schema.**

| Leaks | Where it belongs instead |
| --- | --- |
| dbt model with real column/table names | work-only branch |
| `sources.yml` describing the real V: layout | work-only branch |
| Internal hostname in compose/Caddyfile/systemd | work-only branch |
| Real fund, client, counterparty or colleague name | nowhere; anonymise it |
| Paths, mailbox names, share names | `.env` (already gitignored) |

**Set the work branch up first, before you write anything company-specific:**

```bash
git remote add work git@gitlab.<org>:<group>/data-platform.git
git checkout -b work/internal            # never merged back to the public remote
```

Public `main` stays generic: it knows *how* to read a folder of Parquet, never *what* is in
yours. If you find yourself typing a real name into a file tracked on `main`, stop and move it.

---

### Do not run `just seed` here

`seed` generates synthetic data **into `DP_SOURCE_ROOT`** — which on this machine is the live
share. `dp seed` refuses once `DP_REQUIRE_RO_MOUNT` is set (step 2), and `--force` does not get
past it. But `README.md`'s quickstart lists `just seed` with no caveat, so an agent following it
before step 2 is exactly the case to avoid. Set the variable first.

If you want a synthetic tree on this machine to test against, put it somewhere else:

```bash
dp seed --into ./sample
```

---

## 1. Mount the share read-only, and prove it

Layer 1 of [ADR-0002](adr/0002-read-only-source-five-layers.md). Do this before anything else.

```bash
sudo mkdir -p /mnt/v
sudo mount -t drvfs 'V:' /mnt/v -o ro,uid=1000,gid=1000
```

Persist it in `/etc/fstab`:

```
V: /mnt/v drvfs ro,uid=1000,gid=1000,metadata 0 0
```

**Prove it took. This must fail:**

```bash
touch /mnt/v/canary        # expected: Read-only file system
```

If that command *succeeds*, stop and fix the mount. Nothing below is safe until it fails.

## 2. Point the platform at it

```bash
cp .env.example .env
```

```ini
DP_SOURCE_ROOT=/mnt/v/your/folder
DP_WORK_ROOT=/home/you/dp-work        # local disk, NOT inside the share
DP_REQUIRE_RO_MOUNT=true              # hub refuses to start if it could write
```

`DP_REQUIRE_RO_MOUNT=true` is the point of step 1: the process checks at startup whether the OS
would let it write, and refuses to run if so. Leave it on from here forever.

```bash
just install-all          # dagster + dbt
just doctor               # resolved config, file count, and whether it can write
```

`doctor` should say **`writable by this process: False`**. If it says `True`, the mount is wrong.

## 3. Look before you build

The extractors are written against a synthetic tree. Real exports will differ, and guessing wastes
a day. Find out what is actually there:

```bash
uv run python -c "
from dp_core.settings import Settings
from collections import Counter
fs = Settings().source
kinds = Counter()
for s in fs.walk(max_depth=32):
    kinds[s.relpath.rsplit('.', 1)[-1].lower()] += 1
print(kinds.most_common(20))
"
```

Then, for each format that matters, read **one** file through `SourceFS` and look at its shape.
Do not sample by opening files directly — go through `SourceFS` so containment is checked and the
habit stays intact.

### Keep the assistant local

If you switch the SQL assistant on here, point `DP_LLM_BASE` at a **local** model. It sends the
schema — table and column names — to that endpoint. That leak path does not go through git, so
none of §0's protections apply to it.

## 4. Adapt the extractors

`packages/pipelines/src/dp_pipelines/extract.py`. Six assets, all of which will need adjusting:

| Asset | Likely reality |
| --- | --- |
| `bronze_trades` / `bronze_positions` | different partitioning, different column names, maybe `.xlsx` not Parquet |
| `bronze_counterparties` | encoding, delimiter, header rows above the real header |
| `bronze_emails` | `.msg` (use `extract-msg`) rather than `.eml`, attachments, non-UTF-8 |
| `bronze_documents` | scanned PDFs with no text layer — record `status='no_text'`, do not OCR yet |

### The agenda workbook

`dp_pipelines/agenda.py`, pointed at by `DP_AGENDA_RELPATH`. This one is written against the real
workbook's *shape*, so it should need less adjusting than the rest — but check four things before
trusting a number that comes out of it:

1. **The header.** Set `DP_AGENDA_COLUMNS` in `.env` to the real first sheet's header, in order.
   It is the contract every headerless sheet is read by, and the extract refuses to run — naming
   the column — if the sheet stops matching. **Put it in `.env`, never in a tracked file:** a real
   workbook's column names are the schema §0 exists to keep out of this repo. The bronze and gold
   column names are fixed and generic, so nothing downstream leaks either.
2. **Date format.** The parser assumes `dd/mm/yyyy`. Confirm against a day > 12 in the real file.
3. **Colour.** `python-calamine` reads values only. If a fill colour carries status in the real
   workbook, the parse cannot see it — find out before someone relies on the status column.
4. **New date and product forms.** Anything `resolve_due` cannot read lands with
   `status = 'unparsed_date'` and shows up in the `agenda_parses_cleanly` asset check. Run it once
   against the real file and add the formats it reports.

Everything company-specific downstream of it — models naming real index codes — goes on the work
branch.

Rules while adapting:

- **Reach the source only through `SourceFS`.** `_copy_tabular` resolves the path through it and
  then hands the validated path to DuckDB — keep that shape.
- **Quarantine, do not crash.** One bad vendor file must not fail the run. `_decode_body` is the
  pattern: return `(value, status, error)`, keep the row, record why. Counts stay reconcilable and
  the failure is visible in the mart.
- **Write only under `DP_WORK_ROOT`**, via `dp_core.paths`.
- Add a row to [`incidents/PLAYBOOK.md`](incidents/PLAYBOOK.md) for each new failure mode you hit.
  That file is what makes the next failure cheap.

Then the dbt layer in `packages/transform/models/` — **on the work branch**, since those models
will name real columns.

## 5. Prove nothing was written

The evidence the team will actually want. Hash the share, run the whole pipeline, hash again:

```bash
uv run python - <<'PY'
import hashlib
from dp_core.settings import Settings
fs = Settings().source
before = {s.relpath: hashlib.sha256(fs.read_bytes(s.relpath)).hexdigest()
          for s in fs.walk(max_depth=32)}
print(f"hashed {len(before)} files")
import json, pathlib
pathlib.Path("/tmp/before.json").write_text(json.dumps(before))
PY

just pipeline

uv run python - <<'PY'
import hashlib, json, pathlib
from dp_core.settings import Settings
fs = Settings().source
before = json.loads(pathlib.Path("/tmp/before.json").read_text())
after = {s.relpath: hashlib.sha256(fs.read_bytes(s.relpath)).hexdigest()
         for s in fs.walk(max_depth=32)}
added, removed = set(after) - set(before), set(before) - set(after)
changed = [p for p in set(before) & set(after) if before[p] != after[p]]
print(f"added={sorted(added) or 'none'} removed={sorted(removed) or 'none'} changed={changed or 'none'}")
print("VERDICT:", "share untouched" if not (added or removed or changed) else "SHARE WAS WRITTEN TO")
PY
```

A large share makes this slow — it reads every byte. Run it once, deliberately, and keep the
output. On a subset, `fs.fingerprint()` (size + mtime) is the cheap version for iterating.

Also run the suite, which includes the same proof against the synthetic tree:

```bash
just test
```

## 6. Show the team

Start it locally and walk through six things, in this order:

```bash
just demo          # hub on http://127.0.0.1:8080
```

1. **The catalog** — their own folders, as schemas and tables, with row counts. No ingestion ran;
   it read the files where they sit.
2. **A query they know the answer to.** Pick something they already compute in Excel and match
   it. Credibility comes from agreeing with a number they trust.
3. **Try to break it.** `COPY (SELECT * FROM …) TO 'exfiltrate.parquet'` → refused, with a
   readable message. Then `SELECT 'drop table' AS this_is_fine` → works, which shows the guard
   understands SQL rather than grepping for scary words.
4. **Their own agenda, as a query.** `SELECT * FROM gold.mart_agenda_by_index WHERE index_code
   = '<one they care about>' ORDER BY due_earliest` — every event touching that index, from a
   Products cell nobody can filter in Excel. Then
   `SELECT * FROM gold.mart_agenda_calendar WHERE status = 'overdue'`. This is the demo that
   lands, because it is their own work rather than a sample dataset.
5. **Download → Excel.** A real `.xlsx`, frozen header, filters on. This is the moment people
   realise they can stop asking you for extracts.
6. **The proof from step 5.** Hashes before, hashes after, byte-identical. This is what gets a
   yes from whoever owns the share.

Have [`VISION.md`](VISION.md) open for the "what about…" questions — out-of-scope items are
answered there deliberately rather than defensively.

## 7. If they approve

[`ROADMAP.md`](ROADMAP.md) step 3: `infra/`, Caddy with SSO, systemd with `ReadOnlyPaths=`.

## If something breaks

1. [`incidents/PLAYBOOK.md`](incidents/PLAYBOOK.md) — if it has happened before, the fix is
   written down.
2. [`../AGENTS.md`](../AGENTS.md) gotchas — several failure modes here look like your bug and are
   not.
3. `just doctor`, then the Dagster UI at `just dagster` → the failed asset → its logs.

Hand an agent the failing asset name, the traceback, and `AGENTS.md`. That is the whole context
it needs.
