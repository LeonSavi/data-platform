# Incident playbook

Known failure modes and what fixed them. The incident bundle links here, so
anything written down becomes context an agent gets for free next time.

Add an entry whenever you fix something that could recur. One heading per
failure mode, in this shape:

---

## Template — copy this

**Symptom.** The error message or behaviour, as it actually appears.

**Where.** Asset, job or model. `dp_pipelines.assets.extract_email`.

**Root cause.** What was actually wrong, not what it looked like.

**Fix.** What to change, with the file.

**Prevention.** Test, validation or guard that stops it silently recurring.

---

## Corrupt email body: `binascii.Error: Invalid base64-encoded string`

**Symptom.**

```
binascii.Error: Invalid base64-encoded string: number of data characters (28)
cannot be 1 more than a multiple of 4
```

**Where.** `dp_pipelines.assets.extract_email`, on one partition. Other
partitions in the same run succeed.

**Root cause.** A sender's export declared `Content-Transfer-Encoding: base64`
and then wrote plain text. Python's `email` parser is forgiving enough to hand
back the raw bytes without complaining, so the failure surfaces later, at
decode time, pointing at our code rather than at the bad file.

**Fix.** Decode defensively and quarantine rather than crash the run: catch
`binascii.Error`, write the raw bytes to `bronze/_quarantine/` with the source
path recorded, and emit the partition with `status='undecodable'` so the row
count still reconciles.

**Prevention.** `data/sample_source/mailbox/2026-08-04-corrupt.eml` is generated
by `dp_core.seed` specifically to reproduce this. Any change to email
extraction has to keep passing against it.

---

## Stale dbt manifest: `KeyError` on a node id you have never seen

**Symptom.**

```
KeyError: 'test.dp_transform.source_not_null_bronze_agenda_event_id.3128380c3e'
  ... dagster_dbt/core/dbt_cli_event.py, in _get_resource_props
      return manifest["nodes"][unique_id]
```

**Where.** `dp_dbt_assets`, immediately after adding a model, a source or a
test. The dbt run itself succeeds; the failure is in Dagster's handling of the
events dbt emitted.

**Root cause.** `dbt build` reads the project from disk and knows about the new
node. dagster-dbt looks each streamed event up in the manifest that was cached
when the `Definitions` were built, which predates it. `ensure_manifest` used to
regenerate only when the manifest was *missing*, and `prepare_if_dev()` only
fires under `dagster dev` — so any headless run (a test, `dagster asset
materialize`, CI) used whatever was already there.

**Fix.** `ensure_manifest` now compares the manifest's mtime against the newest
`.sql`/`.yml` in the project and re-parses when it is behind. If you hit this on
an older checkout, `rm data/work/dbt/target/manifest.json` and re-run.

**Prevention.** Nothing to seed — the staleness check is the prevention. If you
ever need to bypass it, note that the failure mode is a `KeyError` naming a node
id, which looks nothing like "your manifest is out of date".

---

## Agenda extract refuses to run: header mismatch

**Symptom.**

```
HeaderMismatch: the agenda header does not match the expected columns, so every
row would be read from the wrong column:
  - column 4: expected 'Category', found 'region'
```

**Where.** `bronze_agenda`, before anything is written.

**Root cause.** Someone inserted, removed or renamed a column in the workbook's
first sheet. Every sheet after the first has no header row and is read by
position, so the change silently shifts every value on every calendar sheet.

**Fix.** Decide which is right. If the workbook change is intended, update
`DP_AGENDA_COLUMNS` in your `.env` — the header is configuration, not code,
precisely so a real workbook's column names never land in this public repo. Do
not edit the default in `dp_core.settings`: that describes the *synthetic*
workbook, and `dp_core.seed` plus a test are pinned to it. If the change was
accidental, fix the workbook.

**This is deliberately not quarantined.** A bad row leaves the other rows
correct; a shifted header makes all of them wrong, so there is no version of
"carry on" that is not a wrong answer. See
[ADR-0012](../adr/0012-obligations-as-data.md).

**Prevention.** `tests/test_agenda.py` builds a workbook with an inserted column
and asserts the parse refuses it.

---

## Add yours below
