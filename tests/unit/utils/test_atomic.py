"""Tests for atomic write utilities."""

from __future__ import annotations

from pathlib import Path

import pytest

from fabricgym._utils.atomic import atomic_path, atomic_write_text


@pytest.mark.unit
class TestAtomicWriteText:
    def test_writes_content(self, tmp_path: Path) -> None:
        target = tmp_path / "manifest.json"
        atomic_write_text(target, '{"ok": true}')
        assert target.read_text() == '{"ok": true}'

    def test_creates_new_file(self, tmp_path: Path) -> None:
        target = tmp_path / "new.txt"
        assert not target.exists()
        atomic_write_text(target, "hello")
        assert target.read_text() == "hello"

    def test_replaces_existing_file(self, tmp_path: Path) -> None:
        target = tmp_path / "existing.txt"
        target.write_text("old")
        atomic_write_text(target, "new")
        assert target.read_text() == "new"

    def test_no_tmp_file_after_success(self, tmp_path: Path) -> None:
        target = tmp_path / "manifest.json"
        atomic_write_text(target, "data")
        # No stray *.tmp sibling files left behind.
        assert [p.name for p in tmp_path.iterdir()] == ["manifest.json"]


@pytest.mark.unit
class TestAtomicPath:
    def test_yields_writable_tmp_path_and_renames(self, tmp_path: Path) -> None:
        final = tmp_path / "out.parquet"
        with atomic_path(final) as tmp:
            assert tmp != final
            tmp.write_bytes(b"parquet-bytes")
            assert not final.exists()  # Not yet visible under final name
        assert final.read_bytes() == b"parquet-bytes"
        assert [p.name for p in tmp_path.iterdir()] == ["out.parquet"]

    def test_on_exception_final_file_not_created(self, tmp_path: Path) -> None:
        final = tmp_path / "out.parquet"
        with pytest.raises(RuntimeError, match="mid-write"):
            with atomic_path(final) as tmp:
                tmp.write_bytes(b"partial")
                raise RuntimeError("mid-write failure")
        assert not final.exists()
        # And the tmp file must not leak.
        assert list(tmp_path.iterdir()) == []

    def test_on_exception_preserves_previous_file(self, tmp_path: Path) -> None:
        final = tmp_path / "out.parquet"
        final.write_bytes(b"original")
        with pytest.raises(RuntimeError):
            with atomic_path(final) as tmp:
                tmp.write_bytes(b"would-replace")
                raise RuntimeError("boom")
        assert final.read_bytes() == b"original"


@pytest.mark.unit
class TestAtomicRobustness:
    """Simulate realistic failure modes that could produce truncated files."""

    def test_disk_full_during_write_preserves_previous(self, tmp_path: Path) -> None:
        """OSError (ENOSPC simulated) mid-write must leave prior file intact."""
        final = tmp_path / "manifest.json"
        final.write_text("GOOD")

        # atomic_path yields the tmp path; the writer raises OSError as if
        # the disk filled up while appending.
        with pytest.raises(OSError, match="disk full"):
            with atomic_path(final) as tmp:
                tmp.write_text("partial-w")
                raise OSError("disk full")

        assert final.read_text() == "GOOD"
        assert list(tmp_path.iterdir()) == [final]

    def test_stale_tmp_from_previous_crash_is_overwritten(self, tmp_path: Path) -> None:
        """A leftover .tmp from a prior crashed run must not prevent
        subsequent writes from succeeding. Users should never have to clean
        up .tmp files manually."""
        final = tmp_path / "manifest.json"
        stale = tmp_path / "manifest.json.tmp"
        stale.write_text("STALE-from-prior-crash")

        atomic_write_text(final, "fresh-data")

        assert final.read_text() == "fresh-data"
        # Stale tmp is replaced (os.replace on POSIX) — no leftover.
        assert not stale.exists()

    def test_partial_writer_never_visible_as_final(self, tmp_path: Path) -> None:
        """Invariant: at no point in the writer's lifetime does `final`
        contain partial content. We assert this by peeking after a
        partial write and before the context manager exits."""
        final = tmp_path / "data.bin"
        final.write_bytes(b"v1")

        snapshots: list[bytes] = []
        with atomic_path(final) as tmp:
            tmp.write_bytes(b"partial")
            # Target still has v1 here — this is the window where a
            # truncation bug would corrupt downstream loaders.
            snapshots.append(final.read_bytes())
            tmp.write_bytes(b"v2-complete")
            snapshots.append(final.read_bytes())

        # Both in-progress snapshots must show the prior value.
        assert snapshots == [b"v1", b"v1"]
        assert final.read_bytes() == b"v2-complete"

    def test_sigint_during_atomic_path_context(self, tmp_path: Path) -> None:
        """KeyboardInterrupt mid-write must clean up tmp and preserve prior.

        `atomic_path` catches BaseException (so SIGINT/KeyboardInterrupt
        is included), removes the tmp, and re-raises.
        """
        final = tmp_path / "data.bin"
        final.write_bytes(b"prior")

        with pytest.raises(KeyboardInterrupt):
            with atomic_path(final) as tmp:
                tmp.write_bytes(b"wip")
                raise KeyboardInterrupt

        assert final.read_bytes() == b"prior"
        assert list(tmp_path.iterdir()) == [final]

    def test_concurrent_reader_sees_atomic_switch(self, tmp_path: Path) -> None:
        """A reader racing the writer sees either the complete old value
        or the complete new value — never the partial write in between.

        The reader loop samples `final.read_bytes()` repeatedly while the
        writer runs; every sample must be one of the two committed values.
        """
        import threading

        final = tmp_path / "data.bin"
        OLD = b"old-committed-content"
        NEW = b"new-committed-content-and-then-some-more"
        final.write_bytes(OLD)

        done = threading.Event()
        seen: set[bytes] = set()
        reader_error: list[BaseException] = []

        def reader() -> None:
            try:
                while not done.is_set():
                    if final.exists():
                        seen.add(final.read_bytes())
            except BaseException as exc:  # noqa: BLE001
                reader_error.append(exc)

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        try:
            for _ in range(20):
                atomic_write_text(final, NEW.decode())
                atomic_write_text(final, OLD.decode())
        finally:
            done.set()
            t.join(timeout=2.0)

        assert not reader_error, f"reader errored: {reader_error}"
        # Every snapshot the reader took must be a fully committed value.
        assert seen <= {OLD, NEW}, f"saw torn write: {seen}"
