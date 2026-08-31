"""The read-only door onto the source share.

Layer 3 of five (see docs/ARCHITECTURE.md). Layers 1, 2, 4 and 5 are the
mount, the systemd/container sandbox, DuckDB's ``read_only=True`` handle, and
the immutability test. This layer is the application-level one, and it is
deliberately small enough to audit in one sitting.

The rule it enforces has two halves:

1. Every path resolves inside ``root`` after symlinks are followed. A symlink
   in the share pointing at ``/etc`` resolves outside and is rejected.
2. **There is no write method on this class.** Not a disabled one, not one
   behind a flag - there is no code path here that opens a file for writing,
   creates a directory, or removes anything. Adding one should feel like
   vandalism, and a reviewer should be able to confirm its absence by reading
   the method list.

Anything that needs to write belongs under ``DP_WORK_ROOT``; see
``dp_core.paths``.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, NamedTuple

__all__ = ["FileStat", "SourceFS", "SourceViolation"]


class SourceViolation(Exception):
    """A path escaped the source root, or the root itself is unusable."""


class FileStat(NamedTuple):
    """Just enough about a file to notice it changed."""

    relpath: str
    size: int
    mtime_ns: int

    @property
    def key(self) -> str:
        """A stable identity for change detection and Dagster run keys."""
        return f"{self.relpath}:{self.size}:{self.mtime_ns}"


class SourceFS:
    """Read-only access to one directory tree.

    >>> fs = SourceFS("/mnt/v/exports")
    >>> [s.relpath for s in fs.walk(suffixes={".eml"})]
    ['mailbox/2026-08-01.eml']
    >>> data = fs.read_bytes("mailbox/2026-08-01.eml")
    """

    def __init__(self, root: str | os.PathLike[str], *, require_readonly: bool = False) -> None:
        resolved = Path(root).expanduser().resolve()
        if not resolved.exists():
            raise SourceViolation(f"Source root does not exist: {resolved}")
        if not resolved.is_dir():
            raise SourceViolation(f"Source root is not a directory: {resolved}")
        self._root = resolved
        if require_readonly:
            self.assert_mount_readonly()

    @property
    def root(self) -> Path:
        return self._root

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"SourceFS({str(self._root)!r})"

    # -- the containment check ---------------------------------------------

    def resolve(self, relpath: str | os.PathLike[str]) -> Path:
        """Absolute path for *relpath*, or raise if it lands outside the root.

        Symlinks are followed before the check, so a link out of the tree is a
        violation rather than a loophole.
        """
        candidate = Path(relpath)
        if candidate.is_absolute():
            # Absolute paths are allowed only if already inside the root; this
            # keeps callers that round-trip through resolve() working.
            resolved = candidate.resolve()
        else:
            resolved = (self._root / candidate).resolve()
        if resolved != self._root and self._root not in resolved.parents:
            raise SourceViolation(f"Path escapes the source root: {relpath!r} -> {resolved}")
        return resolved

    def relative(self, path: str | os.PathLike[str]) -> str:
        """POSIX-style path of *path* relative to the root."""
        return self.resolve(path).relative_to(self._root).as_posix()

    # -- reading ------------------------------------------------------------

    @contextmanager
    def open_bytes(self, relpath: str | os.PathLike[str]) -> Iterator[BinaryIO]:
        """Open a file for binary reading. The only file handle this class hands out."""
        with self.resolve(relpath).open("rb") as fh:
            yield fh

    def read_bytes(self, relpath: str | os.PathLike[str]) -> bytes:
        return self.resolve(relpath).read_bytes()

    def read_text(self, relpath: str | os.PathLike[str], encoding: str = "utf-8") -> str:
        return self.read_bytes(relpath).decode(encoding, errors="replace")

    def exists(self, relpath: str | os.PathLike[str]) -> bool:
        try:
            return self.resolve(relpath).exists()
        except SourceViolation:
            return False

    def stat(self, relpath: str | os.PathLike[str]) -> FileStat:
        path = self.resolve(relpath)
        st = path.stat()
        return FileStat(self.relative(path), st.st_size, st.st_mtime_ns)

    # -- walking ------------------------------------------------------------

    def walk(
        self,
        subpath: str | os.PathLike[str] = ".",
        *,
        suffixes: set[str] | None = None,
        max_depth: int = 8,
    ) -> Iterator[FileStat]:
        """Yield a :class:`FileStat` per file under *subpath*.

        *max_depth* counts path components in the yielded relative path, so
        ``max_depth=1`` is "files sitting directly in *subpath*" and
        ``max_depth=2`` reaches one folder down.

        Hidden files and directories are skipped - Windows shares are full of
        ``~$`` lock files and ``.DS_Store`` litter that is never data. Symlinks
        pointing outside the root are skipped rather than raising, so one bad
        link cannot abort a whole scan.
        """
        start = self.resolve(subpath)
        wanted = {s.lower() for s in suffixes} if suffixes else None
        base_depth = len(start.parts)

        for dirpath, dirnames, filenames in os.walk(start, followlinks=False):
            here = Path(dirpath)
            file_depth = len(here.parts) - base_depth + 1
            if file_depth >= max_depth:
                # Children would be deeper than the caller asked for.
                dirnames.clear()
            else:
                dirnames[:] = sorted(d for d in dirnames if not _is_noise(d))
            if file_depth > max_depth:
                continue
            for name in sorted(filenames):
                if _is_noise(name):
                    continue
                if wanted is not None and Path(name).suffix.lower() not in wanted:
                    continue
                try:
                    yield self.stat(here / name)
                except (SourceViolation, OSError):
                    continue

    # -- integrity ----------------------------------------------------------

    def fingerprint(self, subpath: str | os.PathLike[str] = ".") -> dict[str, tuple[int, int]]:
        """``{relpath: (size, mtime_ns)}`` - cheap, used by the change sensor."""
        return {s.relpath: (s.size, s.mtime_ns) for s in self.walk(subpath, max_depth=32)}

    def snapshot(self, subpath: str | os.PathLike[str] = ".") -> dict[str, str]:
        """``{relpath: sha256}`` - expensive, used by the immutability test.

        This is what turns "we promise not to write to the share" into
        something CI can fail on.
        """
        out: dict[str, str] = {}
        for stat in self.walk(subpath, max_depth=32):
            digest = hashlib.sha256()
            with self.open_bytes(stat.relpath) as fh:
                for chunk in iter(lambda fh=fh: fh.read(1 << 20), b""):
                    digest.update(chunk)
            out[stat.relpath] = digest.hexdigest()
        return out

    def assert_mount_readonly(self) -> None:
        """Raise unless the OS itself refuses writes to the root.

        Verifies layer 1 from inside the process. Off by default because the
        synthetic sample tree on a dev laptop is deliberately writable; turn it
        on with ``DP_REQUIRE_RO_MOUNT=true`` wherever the real share is mounted.
        """
        if os.access(self._root, os.W_OK):
            raise SourceViolation(
                f"{self._root} is writable by this process. The source share must be "
                f"mounted read-only (WSL: `mount -t drvfs V: /mnt/v -o ro`). "
                f"Set DP_REQUIRE_RO_MOUNT=false only if you accept that risk."
            )


def _is_noise(name: str) -> bool:
    """Office lock files, OS litter and version-control internals."""
    return name.startswith((".", "~$")) or name in {"Thumbs.db", "desktop.ini"}
