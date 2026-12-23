"""
Query utilities for filtering and searching experiment results.
"""

from typing import Any, Callable, List, Optional

from .manager import ResultManager, ResultRun


class ResultQuery:
    """
    Provides filtering and querying capabilities for experiment results.
    """

    def __init__(self, manager: ResultManager):
        """
        Initialize a ResultQuery instance.

        Args:
            manager: ResultManager instance to query
        """
        self.manager = manager

    def filter_by_metadata(self, runs: List[ResultRun], **filters: Any) -> List[ResultRun]:
        """
        Filter runs by metadata fields.

        Args:
            runs: List of ResultRun instances to filter
            **filters: Metadata field filters (field=value)

        Returns:
            Filtered list of runs

        Example:
            query.filter_by_metadata(runs, git_sha="abc1234")

        Note:
            Experiment lives under tags as of schema 0.5.0; use
            filter_by_tags(runs, experiment="baseline") for that filter.
        """
        filtered = []
        for run in runs:
            if all(run.metadata.get(k) == v for k, v in filters.items()):
                filtered.append(run)
        return filtered

    def filter_by_predicate(
        self, runs: List[ResultRun], predicate: Callable[[ResultRun], bool]
    ) -> List[ResultRun]:
        """
        Filter runs using a custom predicate function.

        Args:
            runs: List of ResultRun instances to filter
            predicate: Function that takes a ResultRun and returns bool

        Returns:
            Filtered list of runs

        Example:
            query.filter_by_predicate(
                runs,
                lambda r: r.metadata.get("prometheus_duration_ms", 0) > 60000
            )
        """
        return [run for run in runs if predicate(run)]

    def filter_by_git_sha(self, runs: List[ResultRun], sha: str) -> List[ResultRun]:
        """
        Filter runs by git SHA (supports short or full SHA).

        Args:
            runs: List of ResultRun instances to filter
            sha: Git SHA to match (can be short or full)

        Returns:
            Filtered list of runs
        """
        filtered = []
        for run in runs:
            run_sha_short = run.metadata.get("git_sha", "")
            run_sha_full = run.metadata.get("git_sha_full", "")
            if sha in [run_sha_short, run_sha_full] or run_sha_full.startswith(sha):
                filtered.append(run)
        return filtered

    def filter_with_prometheus_data(self, runs: List[ResultRun]) -> List[ResultRun]:
        """
        Filter runs that have Prometheus timestamp data.

        Args:
            runs: List of ResultRun instances to filter

        Returns:
            Filtered list of runs that have prometheus_start_ms and prometheus_stop_ms
        """
        return [run for run in runs if run.get_prometheus_timerange() is not None]

    def get_runs_by_date_range(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> List[ResultRun]:
        """
        Get runs within a date range.

        Args:
            start_date: Start date (ISO format or YYYY-MM-DD)
            end_date: End date (ISO format or YYYY-MM-DD)

        Returns:
            List of runs within the date range

        Note:
            To additionally filter by experiment, compose with filter_by_tags:
            `query.filter_by_tags(query.get_runs_by_date_range(...), experiment="baseline")`.
        """
        from datetime import datetime

        all_runs = self.manager.list_runs()

        if not start_date and not end_date:
            return all_runs

        filtered = []
        for run in all_runs:
            timestamp_str = run.metadata.get("timestamp_local", "")
            if not timestamp_str:
                continue

            try:
                run_time = datetime.fromisoformat(timestamp_str)

                if start_date:
                    start_time = datetime.fromisoformat(start_date)
                    if run_time < start_time:
                        continue

                if end_date:
                    end_time = datetime.fromisoformat(end_date)
                    if run_time > end_time:
                        continue

                filtered.append(run)
            except ValueError:
                # Skip runs with invalid timestamps
                continue

        return filtered

    def filter_by_tags(self, runs: List[ResultRun], **tag_filters: Any) -> List[ResultRun]:
        """
        Filter runs by manifest tags with support for query operators.

        Supports the following query operators (Django-style):
        - exact match: hosts=4
        - greater than or equal: hosts__gte=8
        - less than or equal: hosts__lte=16
        - greater than: hosts__gt=4
        - less than: hosts__lt=16
        - in list: fabric__in=["clos", "flat"]
        - contains (for strings): fabric__contains="clos"
        - exists: spines__exists=True (tag key exists, any value)

        Args:
            runs: List of ResultRun instances to filter
            **tag_filters: Tag field filters with optional operators

        Returns:
            Filtered list of runs

        Examples:
            # Exact match
            query.filter_by_tags(runs, hosts=4, fabric="clos")

            # Greater than or equal
            query.filter_by_tags(runs, hosts__gte=8)

            # In list
            query.filter_by_tags(runs, fabric__in=["clos", "flat"])

            # Multiple conditions (AND)
            query.filter_by_tags(runs, hosts__gte=8, fabric="clos")

            # Tag exists (find runs with enhanced tags)
            query.filter_by_tags(runs, spines__exists=True)
        """
        filtered = []

        for run in runs:
            tags = run.get_all_tags()
            if not tags:
                # No tags in manifest, skip this run
                continue

            # Check all filter conditions (AND logic)
            matches = True
            for filter_key, filter_value in tag_filters.items():
                # Parse operator from filter key
                if "__" in filter_key:
                    tag_key, operator = filter_key.rsplit("__", 1)
                else:
                    tag_key = filter_key
                    operator = "exact"

                # Get tag value
                tag_value = tags.get(tag_key)

                # Special handling for exists operator (checked before None check)
                if operator == "exists":
                    # filter_value should be True or False
                    tag_exists = tag_value is not None
                    if filter_value != tag_exists:
                        matches = False
                        break
                    # Tag existence matches expectation, continue to next filter
                    continue

                # If tag doesn't exist (and not exists operator), this run doesn't match
                if tag_value is None:
                    matches = False
                    break

                # Apply operator
                if operator == "exact":
                    if tag_value != filter_value:
                        matches = False
                        break
                elif operator == "gte":
                    if tag_value < filter_value:
                        matches = False
                        break
                elif operator == "lte":
                    if tag_value > filter_value:
                        matches = False
                        break
                elif operator == "gt":
                    if tag_value <= filter_value:
                        matches = False
                        break
                elif operator == "lt":
                    if tag_value >= filter_value:
                        matches = False
                        break
                elif operator == "in":
                    if tag_value not in filter_value:
                        matches = False
                        break
                elif operator == "contains":
                    if isinstance(tag_value, str) and filter_value not in tag_value:
                        matches = False
                        break
                    elif not isinstance(tag_value, str):
                        matches = False
                        break
                else:
                    # Unknown operator, skip this filter
                    continue

            if matches:
                filtered.append(run)

        return filtered
