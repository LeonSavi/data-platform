"""Behaviour of the read-only door onto the source share."""

from __future__ import annotations

import ast
import contextlib
import inspect
import os
from pathlib import Path

import pytest

import dp_core.source as source_module
from dp_core.source import SourceFS, SourceViolation

# -- containment -----------------------------------------------------------


def test_resolves_inside_the_root(fs: SourceFS) -> None:
    assert fs.resolve("finance/positions.parquet").is_file()
    assert fs.relative(fs.root / "finance" / "positions.parquet") == "finance/positions.parquet"


@pytest.mark.parametrize(
    "escape",
    ["../outside.txt", "../../etc/passwd", "finance/../../elsewhere", "/etc/passwd"],
)
def test_rejects_paths_that_escape(fs: SourceFS, escape: str) -> None:
    with pytest.raises(SourceViolation, match="escapes the source root"):
        fs.resolve(escape)


def test_rejects_symlink_pointing_out(tmp_path: Path) -> None:
    root = tmp_path / "share"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("not yours")
    (root / "link.txt").symlink_to(outside)

    fs = SourceFS(root)
    with pytest.raises(SourceViolation):
        fs.read_bytes("link.txt")


def test_rejects_a_missing_root(tmp_path: Path) -> None:
    with pytest.raises(SourceViolation, match="does not exist"):
        SourceFS(tmp_path / "nope")


# -- walking ---------------------------------------------------------------


def test_walk_finds_every_seeded_file(fs: SourceFS) -> None:
    found = {s.relpath for s in fs.walk(max_depth=32)}
    assert "finance/positions.parquet" in found
    assert "mailbox/2026-08-04-corrupt.eml" in found
    assert any(p.startswith("finance/trades/dt=") for p in found)


def test_walk_filters_by_suffix(fs: SourceFS) -> None:
    emls = {s.relpath for s in fs.walk(suffixes={".eml"})}
    assert len(emls) == 4
    assert all(p.endswith(".eml") for p in emls)


def test_walk_skips_office_lock_files_and_dotfiles(tmp_path: Path) -> None:
    root = tmp_path / "share"
    (root / "sub").mkdir(parents=True)
    (root / "real.csv").write_text("a\n")
    (root / "~$real.csv").write_text("lock")
    (root / ".DS_Store").write_text("junk")
    (root / "sub" / "Thumbs.db").write_text("junk")

    assert {s.relpath for s in SourceFS(root).walk()} == {"real.csv"}


def test_walk_respects_max_depth(fs: SourceFS) -> None:
    """max_depth counts components in the relative path, so 1 == root only."""
    assert {s.relpath for s in fs.walk(max_depth=1)} == set()  # every seeded file is nested

    one_down = {s.relpath for s in fs.walk(max_depth=2)}
    assert "finance/positions.parquet" in one_down
    assert all(p.count("/") == 1 for p in one_down)

    deep = {s.relpath for s in fs.walk(max_depth=4)}
    assert any(p.startswith("finance/trades/dt=") for p in deep)


def test_walk_max_depth_one_finds_root_level_files(tmp_path: Path) -> None:
    root = tmp_path / "share"
    (root / "nested").mkdir(parents=True)
    (root / "top.csv").write_text("a\n")
    (root / "nested" / "deep.csv").write_text("b\n")

    assert {s.relpath for s in SourceFS(root).walk(max_depth=1)} == {"top.csv"}
    assert {s.relpath for s in SourceFS(root).walk(max_depth=2)} == {"top.csv", "nested/deep.csv"}


# -- integrity -------------------------------------------------------------


def test_fingerprint_and_snapshot_agree_on_the_file_set(fs: SourceFS) -> None:
    assert set(fs.fingerprint()) == set(fs.snapshot())


def test_snapshot_notices_a_changed_byte(fs: SourceFS, tmp_path: Path) -> None:
    root = tmp_path / "share"
    root.mkdir()
    target = root / "data.txt"
    target.write_text("one")

    local = SourceFS(root)
    before = local.snapshot()
    target.write_text("two")
    assert local.snapshot() != before


def test_mount_readonly_check(tmp_path: Path) -> None:
    root = tmp_path / "share"
    root.mkdir()
    fs = SourceFS(root)
    with pytest.raises(SourceViolation, match="writable by this process"):
        fs.assert_mount_readonly()


# -- tripwires -------------------------------------------------------------
#
# The two tests below exist so that *adding* a way to write to the share fails
# CI. They are deliberately blunt.


def test_public_api_is_exactly_the_read_only_surface() -> None:
    """If you add a method to SourceFS, this test makes you justify it here."""
    expected = {
        "assert_mount_readonly",
        "exists",
        "fingerprint",
        "open_bytes",
        "read_bytes",
        "read_text",
        "relative",
        "resolve",
        "root",
        "snapshot",
        "stat",
        "walk",
    }
    actual = {name for name in dir(SourceFS) if not name.startswith("_")}
    assert actual == expected, (
        "SourceFS's public surface changed. Anything that writes belongs in "
        "dp_core.paths, not here."
    )


WRITE_CALLS = {
    "chmod",
    "copy",
    "copy2",
    "copyfile",
    "copytree",
    "makedirs",
    "mkdir",
    "move",
    "remove",
    "removedirs",
    "rename",
    "replace",
    "rmdir",
    "rmtree",
    "touch",
    "unlink",
    "write",
    "write_bytes",
    "write_text",
    "writelines",
}


def test_module_contains_no_write_calls() -> None:
    """Scan the AST rather than the text, so docstrings mentioning 'write' are fine."""
    tree = ast.parse(inspect.getsource(source_module))
    offenders: list[str] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in WRITE_CALLS:
            offenders.append(f"{name}() at line {node.lineno}")
        # open()/Path.open() must be read mode
        if name == "open":
            mode = node.args[0] if node.args else None
            literal = mode.value if isinstance(mode, ast.Constant) else None
            if not (isinstance(literal, str) and literal.startswith("r")):
                offenders.append(f"open(mode={literal!r}) at line {node.lineno}")

    assert not offenders, f"dp_core.source may not write: {offenders}"


# -- the seed guard --------------------------------------------------------


def test_seed_refuses_to_write_into_a_real_share(tmp_path: Path) -> None:
    """`dp seed` is the one command that writes into a *source* directory.

    On the work machine DP_SOURCE_ROOT is the live share, and
    DP_REQUIRE_RO_MOUNT is how that machine announces itself. Writing invented
    trades in there would be the exact incident this project exists to prevent.
    """
    from dp_core.cli import main

    share = tmp_path / "share"
    share.mkdir()

    env = {
        "DP_SOURCE_ROOT": str(share),
        "DP_REQUIRE_RO_MOUNT": "true",
        "DP_WORK_ROOT": str(tmp_path / "work"),
    }
    with _environment(env):
        assert main(["seed"]) == 2
        # --force must not be a way round it
        assert main(["seed", "--force"]) == 2
    assert list(share.iterdir()) == []


def test_seed_still_works_where_it_is_meant_to(tmp_path: Path) -> None:
    from dp_core.cli import main

    target = tmp_path / "sample"
    env = {
        "DP_SOURCE_ROOT": str(target),
        "DP_REQUIRE_RO_MOUNT": "false",
        "DP_WORK_ROOT": str(tmp_path / "work"),
    }
    with _environment(env):
        assert main(["seed", "--rows", "20"]) == 0
    assert (target / "finance" / "positions.parquet").is_file()


@contextlib.contextmanager
def _environment(values: dict[str, str]):
    saved = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
