from unittest.mock import MagicMock

import pytest

from fabricgym._infrastructure.fabric.nos.linux import LinuxAdapter
from fabricgym._infrastructure.fabric.nos_adapter import BgpdUnreachable, BgpIdentity
from fabricgym.sonic.driver import SONiCDriver


class TestBgpIdentity:
    def test_basic_construction(self):
        ident = BgpIdentity(asn=65003, router_id="10.0.0.3")
        assert ident.asn == 65003
        assert ident.router_id == "10.0.0.3"

    def test_round_trip(self):
        ident = BgpIdentity(asn=65003, router_id="10.0.0.3")
        reborn = BgpIdentity.model_validate(ident.model_dump(mode="json"))
        assert reborn == ident


class TestBgpdUnreachable:
    def test_carries_node_and_stderr(self):
        exc = BgpdUnreachable(node="spine-a", stderr="Failure to communicate[13] to bgpd")
        assert exc.node == "spine-a"
        assert "Failure to communicate" in exc.stderr

    def test_is_an_exception(self):
        assert issubclass(BgpdUnreachable, Exception)

    def test_str_includes_context(self):
        exc = BgpdUnreachable(node="spine-a", stderr="bgpd dead")
        s = str(exc)
        assert "spine-a" in s
        assert "bgpd dead" in s


class TestSONiCDiscoverBgpIdentity:
    def _executor_with_output(self, stdout: str, exit_status: int = 0, stderr: str = ""):
        ex = MagicMock()
        result = MagicMock()
        result.stdout = stdout
        result.stderr = stderr
        result.returncode = exit_status
        ex.execute_single.return_value = result
        return ex

    def test_parses_asn_and_router_id(self):
        adapter = SONiCDriver()
        out = (
            "Building configuration...\n"
            "frr version 7.5.1\n"
            "router bgp 65003\n"
            " bgp router-id 10.0.0.3\n"
            " bgp ebgp-requires-policy\n"
            "!\n"
        )
        ident = adapter.discover_bgp_identity(self._executor_with_output(out))
        assert ident == BgpIdentity(asn=65003, router_id="10.0.0.3")

    def test_returns_none_when_no_bgp_block(self):
        adapter = SONiCDriver()
        out = "Building configuration...\nfrr version 7.5.1\n!\n"
        assert adapter.discover_bgp_identity(self._executor_with_output(out)) is None

    def test_raises_on_bgpd_unreachable(self):
        adapter = SONiCDriver()
        ex = self._executor_with_output(
            stdout="",
            exit_status=2,
            stderr="line 1: Failure to communicate[13] to bgpd, line: show running-config",
        )
        with pytest.raises(BgpdUnreachable) as exc_info:
            adapter.discover_bgp_identity(ex)
        assert "Failure to communicate" in exc_info.value.stderr


class TestLinuxDiscoverBgpIdentity:
    def _executor(self, stdout, exit_status=0, stderr=""):
        ex = MagicMock()
        r = MagicMock()
        r.stdout = stdout
        r.stderr = stderr
        r.returncode = exit_status
        ex.execute_single.return_value = r
        return ex

    def test_parses_when_frr_present(self):
        out = "router bgp 65010\n bgp router-id 10.0.0.10\n!\n"
        ident = LinuxAdapter().discover_bgp_identity(self._executor(out))
        assert ident == BgpIdentity(asn=65010, router_id="10.0.0.10")

    def test_returns_none_when_no_frr(self):
        ident = LinuxAdapter().discover_bgp_identity(self._executor(""))
        assert ident is None
