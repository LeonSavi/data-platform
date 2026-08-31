# ADR-0004: Poll the share; do not watch it

- **Status:** Accepted
- **Date:** 2026-08-27

## Context

The pipeline should react when files change on the share. The standard answer is a filesystem
watcher — `inotify` on Linux, `watchdog` in Python.

The share is a Windows drive mapped into WSL through `drvfs`/9p. **Filesystem events do not
propagate reliably across that boundary.** A watcher registers successfully, reports no error,
fires correctly during testing on a local folder, and then silently misses files in production.
That failure mode — looks healthy, quietly wrong — is the worst kind for a data pipeline.

There is a second problem independent of the first. A file being copied onto a network share is
*readable and truncated* for as long as the copy takes. Ingesting it produces a short file, a
successful run, and a wrong answer that nobody questions because nothing failed.

## Decision

A **Dagster polling sensor**, with a two-poll stability check.

`SourceFS.fingerprint()` returns `{relpath: (size, mtime_ns)}`. A file is only considered settled
once it shows the **same `(size, mtime)` on two consecutive polls**. Anything still changing is
reported as "still settling" and left alone.

`RunRequest(run_key=...)` gives Dagster's built-in idempotency, so a restart mid-poll never
reprocesses a batch.

## Consequences

- Latency of up to `DP_SENSOR_INTERVAL` seconds (default 60), plus one more interval for the
  stability check. Acceptable: this is a daily-batch shape of problem, not a streaming one.
- It works identically on a local folder, a drvfs mount and an SMB share — no special-casing.
- The sensor returns a `SensorResult` carrying the cursor in *every* path, skip or run. Mixing
  `context.update_cursor()` with `SensorResult(cursor=...)` makes cursor ownership ambiguous and
  is awkward to test.
- If the share goes offline the sensor skips with a reason and leaves the cursor untouched, so
  whatever was settling resumes where it left off.

## Alternatives rejected

**inotify / watchdog.** The reason for this ADR. Silently lossy across the mount that matters.

**Ingest on first sighting.** Half the latency, and reads half-copied files.

**A checksum instead of `(size, mtime)`.** Correct, and requires reading every byte of every file
on every poll. `(size, mtime)` twice is nearly as good for a fraction of the I/O; full hashing is
reserved for the immutability proof, where the cost is justified.
