"""
Core results management functionality.
"""

import json
import logging
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from .run_scope import RunScope

_logger = logging.getLogger(__name__)

# Upper bound on how far run-directory allocation will advance when
# consecutive seconds are already taken. One hour of seconds is far beyond
# any real run rate; hitting it means something is wrong, so fail loudly
# rather than spin.
_MAX_RUN_DIR_ALLOC_ATTEMPTS = 3600

# Local timezone for all timestamps (system local)
LOCAL_TZ = datetime.now().astimezone().tzinfo


class ResultRun:
    """
    Represents a single experiment run with its directory structure and metadata.
    """

    def __init__(
        self,
        run_dir: Path,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        """
        Initialize a ResultRun instance.

        Args:
            run_dir: Path to the run's base directory (results/<timestamp>)
            metadata: Optional initial metadata dictionary
        """
        self.run_dir = Path(run_dir)
        self._metadata = metadata or {}

    @property
    def path(self) -> Path:
        """Return the run directory path."""
        return self.run_dir

    @property
    def metadata(self) -> Dict[str, Any]:
        """Return the current metadata."""
        return self._metadata

    def create(self) -> None:
        """Create the directory structure for this run."""
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def set_metadata(self, key: str, value: Any) -> None:
        """
        Set a metadata field.

        Args:
            key: Metadata key
            value: Metadata value (must be JSON-serializable)
        """
        self._metadata[key] = value

    def update_metadata(self, data: Dict[str, Any]) -> None:
        """
        Update multiple metadata fields.

        Args:
            data: Dictionary of metadata to merge
        """
        self._metadata.update(data)

    def record_prometheus_start(self, timestamp_ms: Optional[int] = None) -> None:
        """
        Record the Prometheus start timestamp for this run.

        Args:
            timestamp_ms: Optional timestamp in milliseconds. If not provided,
                         uses current time.
        """
        if timestamp_ms is None:
            timestamp_ms = int(datetime.now(LOCAL_TZ).timestamp() * 1000)
        self._metadata["prometheus_start_ms"] = timestamp_ms
        self._metadata["prometheus_start_iso"] = datetime.fromtimestamp(
            timestamp_ms / 1000, tz=LOCAL_TZ
        ).isoformat()

    def record_prometheus_stop(self, timestamp_ms: Optional[int] = None) -> None:
        """
        Record the Prometheus stop timestamp for this run.

        Args:
            timestamp_ms: Optional timestamp in milliseconds. If not provided,
                         uses current time.
        """
        if timestamp_ms is None:
            timestamp_ms = int(datetime.now(LOCAL_TZ).timestamp() * 1000)
        self._metadata["prometheus_stop_ms"] = timestamp_ms
        self._metadata["prometheus_stop_iso"] = datetime.fromtimestamp(
            timestamp_ms / 1000, tz=LOCAL_TZ
        ).isoformat()

        # Calculate duration if start is available
        if "prometheus_start_ms" in self._metadata:
            duration_ms = timestamp_ms - self._metadata["prometheus_start_ms"]
            self._metadata["prometheus_duration_ms"] = duration_ms

    def load_metadata(self) -> Dict[str, Any]:
        """
        Load metadata from manifest.json.

        Returns:
            The metadata dictionary extracted from manifest
        """
        manifest_path = self.run_dir / "manifest.json"
        if not manifest_path.exists():
            return {}

        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)

        # Extract metadata fields for API compatibility. Experiment is not
        # mirrored here — it lives in manifest.tags["experiment"] (canonical
        # since schema 0.5.0), and readers should source it via get_all_tags
        # or get_tag("experiment").
        self._metadata = {
            "id": manifest.get("id"),
            "timestamp_local": manifest.get("run_id"),
            "timestamp_utc": manifest.get("timestamp"),
            "git_sha": manifest.get("git_sha"),
            "git_sha_full": manifest.get("git_sha"),
            "created_at": manifest.get("timestamp"),
        }

        # Extract telemetry timing if available
        telemetry_timing = manifest.get("telemetry_timing", {})
        if telemetry_timing:
            self._metadata["prometheus_start_ms"] = telemetry_timing.get("prometheus_start_ms")
            self._metadata["prometheus_stop_ms"] = telemetry_timing.get("prometheus_stop_ms")
            self._metadata["prometheus_duration_ms"] = telemetry_timing.get(
                "prometheus_duration_ms"
            )
            self._metadata["prometheus_start_iso"] = telemetry_timing.get("prometheus_start_iso")
            self._metadata["prometheus_stop_iso"] = telemetry_timing.get("prometheus_stop_iso")

        return self._metadata

    def get_prometheus_timerange(self) -> Optional[tuple[int, int]]:
        """
        Get the Prometheus time range for querying.

        Returns:
            Tuple of (start_ms, stop_ms) if both are available, None otherwise
        """
        start = self._metadata.get("prometheus_start_ms")
        stop = self._metadata.get("prometheus_stop_ms")
        if start is not None and stop is not None:
            return (start, stop)
        return None

    def load_manifest(self) -> Optional[Dict[str, Any]]:
        """
        Load the manifest.json file for this run.

        Returns:
            Manifest dictionary if found, None otherwise
        """
        manifest_path = self.run_dir / "manifest.json"
        if not manifest_path.exists():
            return None

        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest: Dict[str, Any] = json.load(f)
            return manifest
        except Exception:
            return None

    def get_tag(self, key: str, default: Any = None) -> Any:
        """
        Get a tag value from the manifest.

        Args:
            key: Tag key to retrieve
            default: Default value if tag not found

        Returns:
            Tag value or default

        Example:
            >>> run.get_tag("hosts")
            4
            >>> run.get_tag("fabric")
            "clos"
            >>> run.get_tag("nonexistent", "default_value")
            "default_value"
        """
        tags = self.get_all_tags()
        return tags.get(key, default)

    def has_tag(self, key: str, value: Any = None) -> bool:
        """
        Check if a tag exists (and optionally equals a specific value).

        Args:
            key: Tag key to check
            value: Optional value to match (if None, just checks existence)

        Returns:
            True if tag exists (and matches value if provided), False otherwise

        Example:
            >>> run.has_tag("hosts")
            True
            >>> run.has_tag("fabric", "clos")
            True
            >>> run.has_tag("fabric", "flat")
            False
            >>> run.has_tag("nonexistent")
            False
        """
        tags = self.get_all_tags()
        if value is None:
            return key in tags
        return bool(tags.get(key) == value)

    def get_all_tags(self) -> Dict[str, Any]:
        """
        Get all tags from the manifest.

        Returns:
            Dictionary of all tags, or empty dict if no manifest or no tags
        """
        manifest = self.load_manifest()
        if manifest is None:
            return {}

        return dict(manifest.get("tags", {}))

    def get_sweep_summary(self) -> Optional[Dict[str, Any]]:
        """
        Get sweep summary from v3.0.0 manifest.

        Returns:
            Sweep summary dict if available, None otherwise

        Example:
            >>> run.get_sweep_summary()
            {"jct_mean": 2.45, "throughput_mean_gbps": 80.0, ...}
        """
        manifest = self.load_manifest()
        if manifest is None:
            return None

        metrics = manifest.get("metrics", {})
        summary: Optional[Dict[str, Any]] = metrics.get("sweep_summary")
        return summary

    def get_environment(self) -> Optional[Dict[str, Any]]:
        """
        Get environment information from v3.0.0 manifest.

        Returns:
            Environment dict if available, None otherwise
        """
        manifest = self.load_manifest()
        if manifest is None:
            return None

        return manifest.get("environment")

    def get_context(self) -> Optional[Dict[str, Any]]:
        """
        Get experiment context from v3.0.0 manifest.

        Returns:
            Context dict if available, None otherwise
        """
        manifest = self.load_manifest()
        if manifest is None:
            return None

        return manifest.get("context")

    def is_sweep(self) -> bool:
        """
        Check if this run is a sweep (v3.0.0).

        Returns:
            True if this is a sweep run, False otherwise
        """
        manifest = self.load_manifest()
        if manifest is None:
            return False

        metrics = manifest.get("metrics", {})
        return bool(metrics.get("type") == "sweep")

    def __str__(self) -> str:
        return f"ResultRun(path={self.run_dir})"


class ResultManager:
    """
    Manages the creation and organization of experiment results.
    """

    def __init__(self, results_root: Optional[Path] = None, repo_root: Optional[Path] = None):
        """
        Initialize the ResultManager.

        Args:
            results_root: The results root, which holds ``runs/``, ``reports/``,
                     ``experiments/``, ``aggregations/`` and ``protected_runs.json``.
                     Defaults to the FABRICGYM_RESULTS_ROOT env var, then the
                     ``results.base_dir`` setting (relative to the workspace), then
                     ``<workspace>/results``.
            repo_root: The git working directory for run metadata. Defaults to the
                     workspace when the setting or default path resolved the results
                     root, else the results root.

        Raises:
            NoInstallationError: Neither ``results_root`` nor FABRICGYM_RESULTS_ROOT is
                     set and there is no FabricGym installation to place the runs in.
        """
        default_root: Optional[Path] = None
        if results_root is None:
            results_root, default_root = self._default_results_root()
        self.results_root = Path(results_root)
        """Holds ``runs/`` and its siblings: ``reports/``, ``experiments/``,
        ``aggregations/`` and ``protected_runs.json``."""
        self.runs_dir = self.results_root / "runs"
        """The run directories: ``runs/`` in the results root."""
        self.repo_root = Path(repo_root or default_root or self.results_root)

    @staticmethod
    def _default_results_root() -> tuple[Path, Optional[Path]]:
        """The results root when none is given, and the workspace if that resolved it.

        Order: the FABRICGYM_RESULTS_ROOT env var as given, the ``results.base_dir``
        setting, then the workspace default. The env var is read here first, so
        the library works on its own (the telemetry containers mount only it).
        """
        env_root = os.environ.get("FABRICGYM_RESULTS_ROOT")
        if env_root:
            return Path(env_root), None
        from fabricgym._config.installation.api import current, results_root

        return results_root(), current().workspace

    def _get_git_sha(self, short: bool = True) -> str:
        """
        Get the current git SHA.

        Args:
            short: If True, return short SHA (7 chars), otherwise full SHA

        Returns:
            Git SHA string, or 'unknown' if not in a git repo
        """
        try:
            cmd = ["git", "rev-parse"]
            if short:
                cmd.append("--short")
            cmd.append("HEAD")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=True,
                cwd=self.repo_root,
            )
            return result.stdout.strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            # Not a git repo or git not installed - just metadata, not critical
            return "unknown"

    def get_next_id(self) -> int:
        """
        Get the next stable sequential ID using counter file.

        IDs never repeat, even if runs are deleted. Counter persists
        in .id_counter file.

        Returns:
            Next ID to use (1 if counter file doesn't exist)
        """
        counter_file = self.runs_dir / ".id_counter"

        # Ensure base directory exists
        self.runs_dir.mkdir(parents=True, exist_ok=True)

        # Read current counter
        if counter_file.exists():
            try:
                current_id = int(counter_file.read_text().strip())
            except (ValueError, FileNotFoundError):
                current_id = 0
        else:
            current_id = 0

        # Increment and save
        next_id = current_id + 1
        counter_file.write_text(str(next_id))

        return next_id

    def reset_id_counter(self) -> None:
        """
        Reset the ID counter to 0.

        Should only be called when all runs are deleted (clean --all).
        """
        counter_file = self.runs_dir / ".id_counter"
        if counter_file.exists():
            counter_file.unlink()

    # ── id → timestamp_dir index ─────────────────────────────────────
    # Advisory: the manifest stays authoritative. A missing or stale
    # index must transparently fall back to the full scan, so a hand-
    # edited or rsync'd-in run remains discoverable.

    @property
    def _index_path(self) -> Path:
        return self.runs_dir / ".id_index.json"

    def _load_index(self) -> Dict[str, str]:
        """Read the id-index file. Returns {} on missing or corrupt."""
        path = self._index_path
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items()}

    def _write_index(self, index: Dict[str, str]) -> None:
        """Atomically write the id-index file (tmp + os.replace)."""
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._index_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(index, indent=2, sort_keys=True))
        os.replace(tmp, self._index_path)

    def refresh_index_entry(self, run_id: int, timestamp_dir: str) -> None:
        """Set (or overwrite) one entry and persist."""
        idx = self._load_index()
        idx[str(run_id)] = timestamp_dir
        self._write_index(idx)

    def top_runs_by_id(self, limit: Optional[int] = None) -> tuple[list[ResultRun], int]:
        """Return up to ``limit`` runs sorted by id descending, plus the
        total indexed run count.

        Index-driven: reconciles the index (a directory-listing diff
        plus manifest reads for newly-arrived dirs) and then returns
        ResultRun handles for only the top-N entries. Non-displayed
        runs cost zero further I/O, even when ``limit`` is tiny against
        a huge run set — that's the whole win over scanning every
        manifest.
        """
        idx = self.rebuild_index()
        sorted_pairs = sorted(idx.items(), key=lambda kv: int(kv[0]), reverse=True)
        total = len(sorted_pairs)
        if limit is not None:
            sorted_pairs = sorted_pairs[:limit]
        runs: list[ResultRun] = []
        for _, dir_name in sorted_pairs:
            r = ResultRun(self.runs_dir / dir_name)
            # Match list_runs(): callers expect metadata pre-loaded so
            # `run.metadata.get("id")` works without an explicit load.
            try:
                r.load_metadata()
            except Exception:
                continue
            runs.append(r)
        return runs, total

    def rebuild_index(self) -> Dict[str, str]:
        """Reconcile ``.id_index.json`` against the directories on disk.

        Trusts existing entries: an already-indexed dir is kept under
        its claimed id without re-opening its manifest. This is what
        makes the bulk rebuild cheap — only NEW directories cost a
        manifest read, and gone directories are pruned by a `stat` diff.

        Newest-first iteration plus ``setdefault`` means duplicate IDs
        resolve to the newest directory, matching
        :func:`resolve_run_by_id`'s convention.

        Returns the reconciled index dict, also written to disk.
        """
        if not self.runs_dir.exists():
            return {}

        on_disk: set[str] = {
            entry.name
            for entry in self.runs_dir.iterdir()
            if entry.is_dir() and not entry.name.startswith(".")
        }

        old_idx = self._load_index()
        # dir -> id, used to recognize already-indexed dirs without opening
        # their manifest. If two old entries point at the same dir (shouldn't
        # happen, but guard anyway), the later one wins arbitrarily.
        dir_to_claimed_id: Dict[str, str] = {v: k for k, v in old_idx.items()}

        new_idx: Dict[str, str] = {}
        # Newest dir first so setdefault preserves newest on duplicate IDs.
        for dir_name in sorted(on_disk, reverse=True):
            claimed_id = dir_to_claimed_id.get(dir_name)
            if claimed_id is not None:
                # Trust the index — the whole point of the fast path.
                new_idx.setdefault(claimed_id, dir_name)
                continue

            # New (or unindexed) dir: read manifest to discover id.
            manifest_path = self.runs_dir / dir_name / "manifest.json"
            if not manifest_path.exists():
                continue
            try:
                data = json.loads(manifest_path.read_text())
            except (OSError, ValueError):
                continue
            raw_id = data.get("id")
            if raw_id is None:
                continue
            new_idx.setdefault(str(raw_id), dir_name)

        self._write_index(new_idx)
        return new_idx

    def lookup_by_id_indexed_only(self, run_id: int) -> Optional[ResultRun]:
        """Index-only lookup: returns the run if the index hint is
        fresh (target dir exists and manifest still claims the same
        id), else None. Never falls back to the full scan — callers
        that want self-healing should use :meth:`lookup_by_id`.
        """
        idx = self._load_index()
        hint = idx.get(str(run_id))
        if not hint:
            return None
        hint_dir = self.runs_dir / hint
        if not hint_dir.is_dir():
            return None
        run = ResultRun(hint_dir)
        run.load_metadata()
        if run.metadata.get("id") != run_id:
            return None
        return run

    def lookup_by_id(self, run_id: int) -> Optional[ResultRun]:
        """Look up a run by its metadata.id with self-healing fallback.

        Tries the index first; on miss/stale, falls back to the full
        scan and rewrites the index entry with whatever the scan finds.
        Returns None if no manifest currently has the requested id.
        """
        hit = self.lookup_by_id_indexed_only(run_id)
        if hit is not None:
            return hit

        for r in self.list_runs():
            r.load_metadata()
            if r.metadata.get("id") == run_id:
                self.refresh_index_entry(run_id, r.run_dir.name)
                return r
        return None

    @property
    def _debug_dir(self) -> Path:
        """Where crash artifacts are moved: ``debug/`` in the results root."""
        return self.results_root / "debug"

    def _sweep_orphan_markers(self) -> None:
        """Finalize any runs whose RunScope.__exit__ never executed.

        Globs `.in_progress.*` marker files in runs_dir. Markers whose
        owning PID is still alive are left alone — that includes the
        current process's own marker (when called from inside a scope)
        AND any concurrently-running scope in another process. For
        markers whose owner has died:

          - target dir has valid manifest:  remove marker (committed)
          - target dir missing:             remove marker
          - target dir empty:               rmdir + remove marker
          - target dir has content, no manifest:
                                            os.rename to _debug_dir/<run_id>,
                                            remove marker, log a warning

        Conservative on ambiguous markers (empty/unreadable/malformed):
        treated as alive, so a corrupt marker lingers rather than
        risking a clobber of a real run.
        """
        from .run_scope import (
            _is_valid_manifest,
            _marker_owner_alive,
            _unique_path,
        )

        if not self.runs_dir.exists():
            return

        for marker in self.runs_dir.glob(".in_progress.*"):
            if _marker_owner_alive(marker):
                continue
            run_id = marker.name[len(".in_progress.") :]
            run_dir = self.runs_dir / run_id
            try:
                if not run_dir.exists():
                    pass  # already gone — nothing to remove
                elif _is_valid_manifest(run_dir / "manifest.json"):
                    pass  # committed normally — marker is stale
                elif not any(run_dir.iterdir()):
                    run_dir.rmdir()
                else:
                    self._debug_dir.mkdir(parents=True, exist_ok=True)
                    dest = _unique_path(self._debug_dir / run_id)
                    os.rename(run_dir, dest)
                    _logger.info(
                        "orphaned crash artifacts moved from %s to %s",
                        run_dir,
                        dest,
                    )
            finally:
                try:
                    marker.unlink()
                except FileNotFoundError:
                    pass

    def _allocate_run_dir(self, timestamp: datetime) -> Path:
        """Claim a run directory for ``timestamp``, advancing a second at a time.

        Run directory names carry second resolution, so two runs that finish
        inside the same second used to resolve to the same path: the later
        save overwrote the earlier one's manifest and ``.id_index.json`` ended
        up with two run IDs pointing at one directory, with no error raised.

        The claim is an atomic ``mkdir(exist_ok=False)`` rather than a "is
        this second free?" test followed by a create. A check-then-act would
        let two concurrent ``fabricgym run`` processes both conclude the same
        second was free and reintroduce the overwrite in a smaller window —
        and parallel runs are expected here (see ``_sweep_orphan_markers``).

        The one directory we may legitimately reuse is our own ``RunScope``'s:
        ``fabricgym run`` enters a scope that has already created
        ``<base>/<run_id>/`` before storage calls us, and ``run_scope``'s
        contract is that this call re-uses it. That directory is identified
        by its marker holding our PID, which no other process can forge.

        The name format is a contract — storage and viewers ``strptime`` it,
        and "latest" relies on lexicographic order matching chronological
        order — so only the second advances; the format itself
        is unchanged. The true wall-clock time is preserved in the run's
        ``timestamp_local``/``created_at`` metadata.
        """
        from .run_scope import _marker_owned_by_current_process

        candidate = timestamp
        for _ in range(_MAX_RUN_DIR_ALLOC_ATTEMPTS):
            run_dir = self.runs_dir / candidate.strftime("%Y-%m-%dT%H-%M-%S")

            # Our own scope already made this directory — reuse it.
            marker = self.runs_dir / f".in_progress.{run_dir.name}"
            if run_dir.is_dir() and _marker_owned_by_current_process(marker):
                return run_dir

            try:
                run_dir.mkdir(parents=True, exist_ok=False)
                return run_dir
            except FileExistsError:
                # Taken by a committed run, another live scope, or a
                # not-yet-swept orphan. Never write into it.
                candidate = candidate + timedelta(seconds=1)

        raise RuntimeError(
            f"Could not allocate a run directory: every second from "
            f"{timestamp.strftime('%Y-%m-%dT%H-%M-%S')} through "
            f"{_MAX_RUN_DIR_ALLOC_ATTEMPTS} later is already taken in "
            f"{self.runs_dir}"
        )

    def create_run(
        self,
        timestamp: Optional[datetime] = None,
        metadata: Optional[Dict[str, Any]] = None,
        id: Optional[int] = None,
    ) -> ResultRun:
        """
        Create a new experiment run with assigned ID.

        Args:
            timestamp: Optional timestamp for the run. Uses current time if not provided.
            metadata: Optional initial metadata
            id: Optional pre-allocated run ID. When provided, the internal
                counter is NOT advanced — pass this when the caller has
                already allocated an ID via ``get_next_id()``. Without
                this, the orchestrator's pre-allocation plus the
                ``create_run`` internal allocation each bump the counter,
                making run IDs advance by 2 per run.

        Returns:
            A ResultRun instance representing the new run

        Note:
            Experiment identity is no longer a positional argument. It's
            recorded by the caller in the manifest as a tag — see
            RunResults.to_manifest.
        """
        # Sweep orphan markers from prior crashes. The sweep distinguishes
        # live owners (skipped) from dead ones (finalized) by PID, so this
        # is safe whether create_run is the entry point or is being called
        # from inside an active RunScope (storage.save path).
        self._sweep_orphan_markers()

        if timestamp is None:
            timestamp = datetime.now(LOCAL_TZ)

        # Claim a directory for this run. Second-resolution names mean two
        # runs finishing inside one second would otherwise share a path.
        run_dir = self._allocate_run_dir(timestamp)

        # Use the caller's pre-allocated ID when given; otherwise advance
        # the counter ourselves.
        next_id = id if id is not None else self.get_next_id()

        # Initialize metadata with standard fields
        initial_metadata = {
            "id": next_id,
            "timestamp_local": timestamp.isoformat(),
            "timestamp_utc": timestamp.astimezone().isoformat(),
            "git_sha": self._get_git_sha(short=True),
            "git_sha_full": self._get_git_sha(short=False),
            "created_at": datetime.now(LOCAL_TZ).isoformat(),
        }

        if metadata:
            initial_metadata.update(metadata)

        run = ResultRun(run_dir, initial_metadata)
        run.create()
        # Note: Metadata now saved in manifest.json via save_to_directory()

        # Record the new id → timestamp_dir mapping in the advisory
        # index so future lookup_by_id calls skip the O(N) scan.
        self.refresh_index_entry(next_id, run_dir.name)

        return run

    def run_scope(self, run_id: str) -> RunScope:
        """Return a RunScope context manager for the given run_id.

        The scope's __enter__ creates `<runs_dir>/<run_id>/` and a sidecar
        `.in_progress.<run_id>` marker file. Its __exit__ decides whether
        to keep, rmdir, or move-to-debug the directory based on whether a
        valid manifest.json was written by the time the context exits.

        Callers are responsible for orchestrating the actual run (workload
        execution, calling FileSystemRepository.save, etc.) inside the
        `with` block. The storage layer's own create_run call inside save()
        re-uses this scope's run_dir (mkdir is exist_ok) and skips this
        run's marker during its orphan sweep.

        The directory is *claimed* here, not merely named: a `run_id` whose
        second is already taken advances to the next free one through the
        same atomic `_allocate_run_dir` path `create_run` uses. Building the
        path straight from `run_id` instead let two runs starting inside one
        second share a directory and a marker, and the later manifest
        overwrote the earlier — reachable by any two fast runs and by two
        concurrent `fabricgym run` processes.

        So callers must read the granted id back off `scope.run_dir.name`
        rather than assume the requested one; `Run.id` and the
        manifest have to name the directory the run actually owns.
        """
        try:
            requested = datetime.strptime(run_id, "%Y-%m-%dT%H-%M-%S").replace(tzinfo=LOCAL_TZ)
        except ValueError:
            # Not a timestamp, so there is no next second to advance into;
            # honor the label verbatim and leave collisions to the caller.
            run_dir = self.runs_dir / run_id
        else:
            run_dir = self._allocate_run_dir(requested)
        return RunScope(
            run_dir=run_dir,
            marker_path=self.runs_dir / f".in_progress.{run_dir.name}",
            debug_root=self._debug_dir,
        )

    def get_run(self, timestamp_str: str) -> Optional[ResultRun]:
        """
        Get an existing run by timestamp.

        Args:
            timestamp_str: Timestamp string (YYYY-MM-DDTHH-MM-SS format)

        Returns:
            ResultRun instance if found, None otherwise
        """
        run_dir = self.runs_dir / timestamp_str

        if not run_dir.exists():
            return None

        run = ResultRun(run_dir)
        run.load_metadata()
        return run

    def list_runs(self) -> list[ResultRun]:
        """
        List all runs.

        Returns:
            List of ResultRun instances, sorted by timestamp (newest first)
        """
        if not self.runs_dir.exists():
            return []

        runs = []
        for timestamp_dir in sorted(self.runs_dir.iterdir(), reverse=True):
            if not timestamp_dir.is_dir():
                continue
            # Skip hidden files (e.g. .id_counter)
            if timestamp_dir.name.startswith("."):
                continue

            run = ResultRun(timestamp_dir)

            # Try to load metadata from the manifest
            try:
                run.load_metadata()
            except Exception:
                # Skip runs with corrupted metadata
                continue

            runs.append(run)

        return runs

    def get_latest_run(self) -> Optional[ResultRun]:
        """
        Get the most recent run across all experiments.

        Returns:
            Latest ResultRun instance, or None if no runs found
        """
        runs = self.list_runs()
        return runs[0] if runs else None

    def delete_run(self, run: ResultRun) -> None:
        """
        Delete a specific run and all its artifacts.

        Args:
            run: ResultRun instance to delete
        """
        import shutil

        if run.run_dir.exists():
            shutil.rmtree(run.run_dir)

        # If the timestamp directory is now empty, remove it too
        if run.run_dir.exists() and not any(run.run_dir.iterdir()):
            run.run_dir.rmdir()

    def delete_all_runs(self, ignore_protection: bool = False) -> tuple[int, List[str]]:
        """
        Delete all runs.

        Args:
            ignore_protection: If True, delete protected runs too

        Returns:
            Tuple of (number of runs deleted, list of skipped run descriptions)
        """
        from .protection import ProtectionManager

        runs = self.list_runs()
        count = 0
        skipped = []

        if not ignore_protection:
            protection_manager = ProtectionManager(self)
            protected_runs = protection_manager.get_all_protected_runs()

        for run in runs:
            # Check protection
            if not ignore_protection:
                key = run.run_dir.name
                if key in protected_runs:
                    reasons = protected_runs[key]
                    skipped.append(f"{run.run_dir.name} ({', '.join(reasons)})")
                    continue

            try:
                self.delete_run(run)
                count += 1
            except Exception:
                # Continue deleting other runs even if one fails
                pass

        return count, skipped
