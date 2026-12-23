"""Unit tests for IxOSAdapter (Phase 1 stub)."""

from __future__ import annotations

from fabricgym._infrastructure.fabric.nos.ixos import IxOSAdapter
from fabricgym._infrastructure.fabric.nos_adapter import get_adapter


def test_get_adapter_returns_ixos_for_ixos_kind():
    adapter = get_adapter("ixos")
    assert isinstance(adapter, IxOSAdapter)


class TestIxOSAdapterStub:
    """Phase 1: IxOSAdapter implements the protocol but does no real work.
    The traffic generator's own controller handles port lifecycle at
    workload-run time."""

    def test_detect_version_returns_placeholder(self):
        adapter = IxOSAdapter()
        assert adapter.detect_version(None) == "26.1.0"  # type: ignore[arg-type]

    def test_validate_version_emits_no_warnings(self):
        adapter = IxOSAdapter()
        assert adapter.validate_version("26.1.0", "26.1.0") == []

    def test_discover_interfaces_returns_empty(self):
        adapter = IxOSAdapter()
        assert adapter.discover_interfaces(None) == []  # type: ignore[arg-type]

    def test_capture_interface_config_returns_empty_dict(self):
        adapter = IxOSAdapter()
        assert adapter.capture_interface_config(None, "1.1.1") == {}  # type: ignore[arg-type]

    def test_capture_global_config_returns_empty(self):
        adapter = IxOSAdapter()
        assert adapter.capture_global_config(None) == {}  # type: ignore[arg-type]

    def test_save_command_returns_none(self):
        adapter = IxOSAdapter()
        assert adapter.save_command() is None


def test_discover_hostname_not_supported():
    import pytest

    from fabricgym._infrastructure.fabric.nos_adapter import NotSupportedByDriver

    with pytest.raises(NotSupportedByDriver):
        IxOSAdapter().discover_hostname(None)  # type: ignore[arg-type]
