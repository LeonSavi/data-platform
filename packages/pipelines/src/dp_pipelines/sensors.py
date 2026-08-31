"""Folder-change triggers.

**Why polling and not inotify.** Filesystem events do not propagate across
drvfs/9p for Windows drives mounted under WSL, which is exactly how the real
share is reached. A watcher looks like it works in testing and then silently
misses files in production. Polling is unglamorous and it actually works.

**Why two polls.** A file being copied onto a network share is readable and
truncated for as long as the copy takes. Ingesting it produces a short file, a
successful run and a wrong answer - the worst kind of failure. So a file must
show the same (size, mtime) on two consecutive polls before it is considered
settled.
"""

import json
from typing import Any

from dagster import (
    DefaultSensorStatus,
    RunRequest,
    SensorEvaluationContext,
    SensorResult,
    SkipReason,
    sensor,
)

from dp_pipelines.resources import SourceShare

__all__ = ["build_source_sensor"]


def build_source_sensor(share: SourceShare, interval: int, job: Any):
    @sensor(
        name="source_share_sensor",
        job=job,
        minimum_interval_seconds=interval,
        default_status=DefaultSensorStatus.STOPPED,
        description=(
            "Polls the source share and starts a run once new or changed files "
            "have settled (unchanged size and mtime across two polls)."
        ),
    )
    def source_share_sensor(context: SensorEvaluationContext) -> SensorResult:
        try:
            current = share.fs.fingerprint()
        except Exception as exc:
            # Keep the cursor untouched: when the share comes back, whatever was
            # settling before should carry on from where it left off.
            return SensorResult(
                skip_reason=SkipReason(f"Could not read the share: {exc}"),
                cursor=context.cursor,
            )

        cursor: dict[str, Any] = json.loads(context.cursor) if context.cursor else {}
        seen: dict[str, list] = cursor.get("seen", {})
        settled: dict[str, list] = cursor.get("settled", {})

        changed, still_moving = [], []
        for path, (size, mtime) in current.items():
            fingerprint = [size, mtime]
            if settled.get(path) == fingerprint:
                continue  # already ingested at this version
            if seen.get(path) == fingerprint:
                changed.append(path)  # stable across two polls
            else:
                still_moving.append(path)  # first sighting, or still being written

        removed = sorted(set(settled) - set(current))

        new_cursor = {
            "seen": {p: list(v) for p, v in current.items()},
            # Carried-over entries first, freshly-settled ones second: the
            # later spread wins. The other order looks equivalent and is not -
            # a stale fingerprint would overwrite the one just ingested, so
            # `settled` could never advance for a file that changed, and that
            # file would be reported as changed on every poll forever.
            "settled": {
                **{p: v for p, v in settled.items() if p in current},
                **{p: list(current[p]) for p in changed},
            },
        }

        if not changed and not removed:
            waiting = f", {len(still_moving)} still settling" if still_moving else ""
            return SensorResult(
                skip_reason=SkipReason(f"No settled changes across {len(current)} files{waiting}."),
                cursor=json.dumps(new_cursor),
            )

        context.log.info(
            "source change: %d settled, %d removed, %d still settling",
            len(changed),
            len(removed),
            len(still_moving),
        )
        # One run per batch of changes. run_key makes it idempotent, so a
        # restart mid-poll never reprocesses the same batch twice.
        run_key = f"{max(current[p][1] for p in changed) if changed else 'removed'}-{len(changed)}-{len(removed)}"
        return SensorResult(
            run_requests=[
                RunRequest(
                    run_key=run_key,
                    tags={
                        "dp/changed_files": str(len(changed)),
                        "dp/removed_files": str(len(removed)),
                        "dp/trigger": "source_share_sensor",
                    },
                )
            ],
            cursor=json.dumps(new_cursor),
        )

    return source_share_sensor
