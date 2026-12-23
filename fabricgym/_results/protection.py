"""
Run protection management for FabricGym results.

Tracks which runs should be protected from deletion.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from .manager import LOCAL_TZ, ResultManager, ResultRun


class ProtectionManager:
    """
    Manages run protection tracking.
    """

    def __init__(self, manager: ResultManager):
        """
        Initialize protection manager.

        Args:
            manager: ResultManager instance
        """
        self.manager = manager
        self.config_file = self.manager.results_root / "protected_runs.json"

    def _load_config(self) -> Dict[str, Any]:
        """Load protection configuration."""
        if not self.config_file.exists():
            return {"protected_runs": []}

        try:
            with open(self.config_file, "r", encoding="utf-8") as f:
                config: Dict[str, Any] = json.load(f)
            return config
        except Exception:
            return {"protected_runs": []}

    def _save_config(self, config: Dict[str, Any]) -> None:
        """Save protection configuration."""
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.config_file, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, sort_keys=True)
            f.write("\n")

    def protect_run(self, run: ResultRun, reason: str = "") -> None:
        """
        Mark a run as protected from deletion.

        Args:
            run: ResultRun to protect
            reason: Optional reason for protection
        """
        config = self._load_config()

        # Check if already protected
        for entry in config["protected_runs"]:
            if entry["timestamp"] == run.run_dir.name:
                # Update existing protection
                entry["reason"] = reason
                entry["updated_at"] = datetime.now(LOCAL_TZ).isoformat()
                self._save_config(config)
                return

        # Add new protection
        config["protected_runs"].append(
            {
                "timestamp": run.run_dir.name,
                "reason": reason,
                "protected_at": datetime.now(LOCAL_TZ).isoformat(),
            }
        )

        self._save_config(config)

    def unprotect_run(self, run: ResultRun) -> bool:
        """
        Remove protection from a run.

        Args:
            run: ResultRun to unprotect

        Returns:
            True if run was protected and is now unprotected, False otherwise
        """
        config = self._load_config()

        original_length = len(config["protected_runs"])
        config["protected_runs"] = [
            entry for entry in config["protected_runs"] if entry["timestamp"] != run.run_dir.name
        ]

        if len(config["protected_runs"]) < original_length:
            self._save_config(config)
            return True

        return False

    def is_protected(self, run: ResultRun) -> tuple[bool, Optional[str]]:
        """
        Check if a run is manually protected.

        Args:
            run: ResultRun to check

        Returns:
            Tuple of (is_protected, reason)
        """
        config = self._load_config()

        for entry in config["protected_runs"]:
            if entry["timestamp"] == run.run_dir.name:
                return True, entry.get("reason", "")

        return False, None

    def list_protected_runs(self) -> List[Dict[str, Any]]:
        """
        List all manually protected runs.

        Returns:
            List of protection entries
        """
        config = self._load_config()
        runs: List[Dict[str, Any]] = config["protected_runs"]
        return runs

    def get_aggregation_protected_runs(self) -> Set[str]:
        """
        Get set of run timestamps that are referenced in aggregations.

        Returns:
            Set of timestamp strings
        """
        protected: Set[str] = set()
        aggregations_dir = self.manager.results_root / "aggregations"

        if not aggregations_dir.exists():
            return protected

        for agg_file in aggregations_dir.glob("agg_*.json"):
            try:
                with open(agg_file, "r", encoding="utf-8") as f:
                    agg_data = json.load(f)

                for member in agg_data.get("members", []):
                    path = Path(member.get("path", ""))
                    if path.exists():
                        # Run directory is the last path component (results/runs/<timestamp>)
                        protected.add(path.name)
            except Exception:
                # Skip corrupted aggregation files
                continue

        return protected

    def get_all_protected_runs(self) -> Dict[str, List[str]]:
        """
        Get all protected runs with their protection reasons.

        Returns:
            Dictionary mapping timestamp to list of reasons
        """
        all_protected: Dict[str, List[str]] = {}

        # Manual protections
        for entry in self.list_protected_runs():
            key = entry["timestamp"]
            reason = entry.get("reason", "manually protected")
            if not reason:
                reason = "manually protected"
            all_protected.setdefault(key, []).append(reason)

        # Aggregation protections
        for timestamp in self.get_aggregation_protected_runs():
            all_protected.setdefault(timestamp, []).append("referenced in aggregation")

        return all_protected

    def clean_orphaned_aggregations(self) -> List[Path]:
        """
        Remove aggregations that reference runs that no longer exist.

        Returns:
            List of deleted aggregation file paths
        """
        deleted: List[Path] = []
        aggregations_dir = self.manager.results_root / "aggregations"

        if not aggregations_dir.exists():
            return deleted

        for agg_file in aggregations_dir.glob("agg_*.json"):
            try:
                with open(agg_file, "r", encoding="utf-8") as f:
                    agg_data = json.load(f)

                # Check if any members still exist
                has_valid_members = False
                for member in agg_data.get("members", []):
                    path = Path(member.get("path", ""))
                    if path.exists():
                        has_valid_members = True
                        break

                # If no valid members, delete the aggregation
                if not has_valid_members:
                    agg_file.unlink()
                    deleted.append(agg_file)
            except Exception:
                # Skip corrupted files
                continue

        return deleted
