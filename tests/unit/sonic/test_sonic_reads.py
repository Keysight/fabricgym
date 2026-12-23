"""SONiC switch reads, parsed from output recorded on a sonic-vm node.

The fixtures and the commands that produced them are listed in
fixtures/reads/README.md. Expected values are literals read off the fixtures.
"""

from __future__ import annotations

import subprocess
from datetime import UTC
from pathlib import Path

import pytest

from fabricgym.fabric import (
    BgpSession,
    CounterPollIntervals,
    NtpStatus,
    OctetReading,
    PortMtu,
    PortState,
)
from fabricgym.sonic import reads
from fabricgym.sonic.driver import SONiCDriver

FIXTURES = Path(__file__).parent / "fixtures" / "reads"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def done(stdout: str = "", returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class FakeSession:
    """Answers each command from `answers`; a list answers successive calls, its last repeating."""

    def __init__(
        self, answers: dict[str, subprocess.CompletedProcess | list[subprocess.CompletedProcess]]
    ) -> None:
        self.answers = answers
        self.commands: list[str] = []

    def execute_single(
        self, command: str, timeout: int | None = None
    ) -> subprocess.CompletedProcess:
        self.commands.append(command)
        if command not in self.answers:
            raise AssertionError(f"unexpected command: {command!r}")
        answer = self.answers[command]
        if isinstance(answer, list):
            return answer.pop(0) if len(answer) > 1 else answer[0]
        return answer

    def close(self) -> None:
        pass


@pytest.fixture()
def driver() -> SONiCDriver:
    return SONiCDriver()


@pytest.fixture()
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(reads.time, "sleep", slept.append)
    return slept


# --- show interfaces status ----------------------------------------------------


class TestInterfacesStatus:
    def test_parses_admin_and_oper_per_port(self) -> None:
        states = reads.parse_interfaces_status(fixture("show_interfaces_status.txt"))
        assert len(states) == 32
        assert states["Ethernet0"] == PortState("Ethernet0", admin_up=True, oper_up=True)
        assert states["Ethernet24"] == PortState("Ethernet24", admin_up=True, oper_up=False)
        assert states["Ethernet124"] == PortState("Ethernet124", admin_up=True, oper_up=False)

    def test_parses_shut_down_ports(self) -> None:
        states = reads.parse_interfaces_status(fixture("show_interfaces_status_shutdown.txt"))
        assert states["Ethernet0"] == PortState("Ethernet0", admin_up=False, oper_up=False)
        assert states["Ethernet4"] == PortState("Ethernet4", admin_up=False, oper_up=False)
        assert states["Ethernet8"] == PortState("Ethernet8", admin_up=True, oper_up=True)

    def test_oper_state_returns_ports_in_asked_order(self, driver: SONiCDriver) -> None:
        session = FakeSession(
            {"show interfaces status": done(fixture("show_interfaces_status_shutdown.txt"))}
        )
        assert driver.oper_state(session, ["Ethernet8", "Ethernet0"]) == [
            PortState("Ethernet8", admin_up=True, oper_up=True),
            PortState("Ethernet0", admin_up=False, oper_up=False),
        ]
        assert session.commands == ["show interfaces status"]

    def test_oper_state_refuses_an_unknown_port(self, driver: SONiCDriver) -> None:
        session = FakeSession(
            {"show interfaces status": done(fixture("show_interfaces_status.txt"))}
        )
        with pytest.raises(ValueError, match="Ethernet999"):
            driver.oper_state(session, ["Ethernet0", "Ethernet999"])

    def test_a_failing_command_raises_with_its_stderr(self, driver: SONiCDriver) -> None:
        session = FakeSession({"show interfaces status": done("", 1, "boom")})
        with pytest.raises(RuntimeError, match="boom"):
            driver.oper_state(session, ["Ethernet0"])

    def test_a_state_other_than_up_or_down_raises(self) -> None:
        text = fixture("show_interfaces_status.txt").replace(
            "routed      up       up", "routed      up      N/A", 1
        )
        with pytest.raises(ValueError, match="Ethernet0 Admin is 'N/A'"):
            reads.parse_interfaces_status(text)


# --- set_admin_state -------------------------------------------------------------


class TestSetAdminState:
    def test_one_shutdown_command_for_three_ports(
        self, driver: SONiCDriver, no_sleep: list[float]
    ) -> None:
        ports = ["Ethernet0", "Ethernet4", "Ethernet8"]
        session = FakeSession(
            {
                "sudo config interface shutdown Ethernet0,Ethernet4,Ethernet8": done(),
                "show interfaces status": [
                    done(fixture("show_interfaces_status.txt")),
                    done(fixture("show_interfaces_status_shutdown3.txt")),
                ],
            }
        )
        changes = driver.set_admin_state(session, ports, up=False)
        shutdowns = [c for c in session.commands if c.startswith("sudo config interface")]
        assert shutdowns == ["sudo config interface shutdown Ethernet0,Ethernet4,Ethernet8"]
        assert [c.port for c in changes] == ports
        assert all(c.completed_at.tzinfo is UTC for c in changes)
        assert no_sleep == [0.2]  # polled twice: once still up, once down

    def test_startup_completes_when_status_shows_admin_up(
        self, driver: SONiCDriver, no_sleep: list[float]
    ) -> None:
        session = FakeSession(
            {
                "sudo config interface startup Ethernet0,Ethernet4": done(),
                "show interfaces status": done(fixture("show_interfaces_status.txt")),
            }
        )
        changes = driver.set_admin_state(session, ["Ethernet0", "Ethernet4"], up=True)
        assert [c.port for c in changes] == ["Ethernet0", "Ethernet4"]
        assert session.commands == [
            "sudo config interface startup Ethernet0,Ethernet4",
            "show interfaces status",
        ]

    def test_times_out_naming_the_ports_that_never_changed(
        self, driver: SONiCDriver, no_sleep: list[float], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = iter(float(t) for t in range(100))
        monkeypatch.setattr(reads.time, "monotonic", lambda: next(clock))
        session = FakeSession(
            {
                "sudo config interface shutdown Ethernet0,Ethernet4,Ethernet8": done(),
                "show interfaces status": done(fixture("show_interfaces_status_shutdown.txt")),
            }
        )
        with pytest.raises(TimeoutError, match="Ethernet8") as info:
            driver.set_admin_state(session, ["Ethernet0", "Ethernet4", "Ethernet8"], up=False)
        assert "Ethernet0" not in str(info.value)

    def test_a_refused_command_raises(self, driver: SONiCDriver, no_sleep: list[float]) -> None:
        session = FakeSession(
            {"sudo config interface shutdown Ethernet0": done("", 2, "Error: bad port")}
        )
        with pytest.raises(RuntimeError, match="bad port"):
            driver.set_admin_state(session, ["Ethernet0"], up=False)

    def test_no_ports_sends_nothing(self, driver: SONiCDriver) -> None:
        session = FakeSession({})
        assert driver.set_admin_state(session, [], up=False) == []
        assert session.commands == []

    def test_refuses_a_port_name_the_shell_would_interpret(self, driver: SONiCDriver) -> None:
        session = FakeSession({})
        with pytest.raises(ValueError, match="port name"):
            driver.set_admin_state(session, ["Ethernet0;reboot"], up=False)
        assert session.commands == []


# --- counterpoll show ---------------------------------------------------------------


class TestCounterPoll:
    def test_parses_every_row(self) -> None:
        rows = reads.parse_counterpoll_rows(fixture("counterpoll_show.txt"))
        assert rows["PORT_STAT"] == 1000
        assert rows["QUEUE_STAT"] == 10000
        assert rows["ACL"] is None  # "10000  disable"

    def test_driver_reads_the_three_groups(self, driver: SONiCDriver) -> None:
        session = FakeSession({"counterpoll show": done(fixture("counterpoll_show.txt"))})
        assert driver.counter_poll_intervals(session) == CounterPollIntervals(
            port_ms=1000, queue_watermark_ms=60000, pg_watermark_ms=60000
        )

    def test_disabled_watermark_groups_are_none(self, driver: SONiCDriver) -> None:
        session = FakeSession(
            {"counterpoll show": done(fixture("counterpoll_show_watermark_disabled.txt"))}
        )
        assert driver.counter_poll_intervals(session) == CounterPollIntervals(
            port_ms=1000, queue_watermark_ms=None, pg_watermark_ms=None
        )

    def test_a_missing_group_raises_rather_than_reading_as_disabled(
        self, driver: SONiCDriver
    ) -> None:
        text = "".join(
            line
            for line in fixture("counterpoll_show.txt").splitlines(keepends=True)
            if not line.startswith("PORT_STAT ")
        )
        session = FakeSession({"counterpoll show": done(text)})
        with pytest.raises(ValueError, match="no row for PORT_STAT"):
            driver.counter_poll_intervals(session)

    def test_an_enabled_row_without_an_interval_raises(self) -> None:
        text = fixture("counterpoll_show.txt").replace("default (1000)", "default (n/a) ")
        with pytest.raises(ValueError, match="PORT_STAT"):
            reads.parse_counterpoll_rows(text)


# --- routing -------------------------------------------------------------------------


class TestRouting:
    def test_parses_bgp_sessions(self) -> None:
        assert reads.parse_bgp_sessions(fixture("show_bgp_summary.json")) == (
            BgpSession(peer="10.0.0.0", state="Established"),
            BgpSession(peer="10.0.0.4", state="Established"),
        )

    def test_no_bgp_means_no_sessions(self) -> None:
        assert reads.parse_bgp_sessions("{}") == ()

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("show_ip_route_ecmp.json", 2),
            ("show_ip_route_connected.json", 1),
            ("show_ip_route_absent.json", 0),
        ],
    )
    def test_counts_installed_next_hops(self, name: str, expected: int) -> None:
        assert reads.parse_installed_next_hops(fixture(name)) == expected

    def test_routing_summary_reads_sessions_and_each_prefix(self, driver: SONiCDriver) -> None:
        session = FakeSession(
            {
                'vtysh -c "show bgp summary json"': done(fixture("show_bgp_summary.json")),
                'vtysh -c "show ip route 10.1.0.8/31 json"': done(
                    fixture("show_ip_route_ecmp.json")
                ),
                'vtysh -c "show ip route 198.51.100.0/24 json"': done(
                    fixture("show_ip_route_absent.json")
                ),
            }
        )
        summary = driver.routing_summary(session, ["10.1.0.8/31", "198.51.100.0/24"])
        assert [s.peer for s in summary.sessions] == ["10.0.0.0", "10.0.0.4"]
        assert dict(summary.installed_next_hops) == {"10.1.0.8/31": 2, "198.51.100.0/24": 0}

    def test_an_ipv6_prefix_reads_the_ipv6_table(self, driver: SONiCDriver) -> None:
        session = FakeSession(
            {
                'vtysh -c "show bgp summary json"': done("{}"),
                'vtysh -c "show ipv6 route 2001:db8::/64 json"': done("{}"),
            }
        )
        assert dict(driver.routing_summary(session, ["2001:db8::/64"]).installed_next_hops) == {
            "2001:db8::/64": 0
        }

    def test_refuses_a_prefix_that_is_not_one(self, driver: SONiCDriver) -> None:
        session = FakeSession({})
        with pytest.raises(ValueError, match="not-a-prefix"):
            driver.routing_summary(session, ["not-a-prefix"])
        assert session.commands == []  # refused before any remote call

    def test_ecmp_width_from_running_config(self, driver: SONiCDriver) -> None:
        session = FakeSession(
            {'vtysh -c "show running-config"': done(fixture("show_running_config.txt"))}
        )
        assert driver.ecmp_width(session) == 64

    def test_explicit_maximum_paths_1_is_printed_and_read(self) -> None:
        assert reads.parse_maximum_paths(fixture("show_running_config_maximum_paths_1.txt")) == 1

    def test_absent_maximum_paths_reads_none_from_the_config(self) -> None:
        assert (
            reads.parse_maximum_paths(fixture("show_running_config_no_maximum_paths.txt")) is None
        )

    def test_absent_maximum_paths_is_frrs_multipath_limit(self, driver: SONiCDriver) -> None:
        # Recorded with `no maximum-paths`: FRR omits the line and still installs
        # two equal paths, so the default is not 1; zebra reports the limit.
        session = FakeSession(
            {
                'vtysh -c "show running-config"': done(
                    fixture("show_running_config_no_maximum_paths.txt")
                ),
                'vtysh -c "show zebra"': done(fixture("show_zebra.txt")),
            }
        )
        assert driver.ecmp_width(session) == 514

    def test_configured_maximum_paths_needs_no_zebra_read(self, driver: SONiCDriver) -> None:
        session = FakeSession(
            {'vtysh -c "show running-config"': done(fixture("show_running_config.txt"))}
        )
        assert driver.ecmp_width(session) == 64
        assert session.commands == ['vtysh -c "show running-config"']

    def test_zebra_without_ecmp_maximum_raises(self) -> None:
        with pytest.raises(ValueError, match="ECMP Maximum"):
            reads.parse_zebra_ecmp_maximum("OS  Linux\n")

    def test_an_indented_sub_block_exit_does_not_end_router_bgp(self) -> None:
        text = fixture("show_running_config.txt").replace(
            " !\n address-family ipv4 unicast",
            " bmp targets collector\n exit\n !\n address-family ipv4 unicast",
        )
        assert reads.parse_maximum_paths(text) == 64


# --- port MTU ------------------------------------------------------------------------


class TestPortMtus:
    def test_ip_mtu_and_frame_from_the_port_table(self, driver: SONiCDriver) -> None:
        session = FakeSession({"sonic-cfggen -d --var-json PORT": done(fixture("port_table.json"))})
        assert driver.port_mtus(session, ["Ethernet0", "Ethernet124"]) == [
            PortMtu("Ethernet0", ip_mtu=9100, max_frame=9114),
            PortMtu("Ethernet124", ip_mtu=9100, max_frame=9114),
        ]

    def test_a_port_without_mtu_raises(self) -> None:
        # Live: after `config interface mtu Ethernet124 1500` and deleting the
        # field, the port kept 1500, so an absent mtu implies no value.
        text = fixture("port_table.json").replace('"mtu": "9100",\n', "", 1)
        assert text != fixture("port_table.json")
        with pytest.raises(ValueError, match="no mtu for Ethernet0"):
            reads.parse_port_mtus(text, ["Ethernet0"])

    def test_refuses_an_unknown_port(self) -> None:
        with pytest.raises(ValueError, match="Ethernet999"):
            reads.parse_port_mtus(fixture("port_table.json"), ["Ethernet999"])


# --- NTP -----------------------------------------------------------------------------


class TestNtp:
    def test_chronyc_unsynced(self) -> None:
        assert reads.parse_chronyc_tracking(fixture("chronyc_tracking_unsynced.txt")) == NtpStatus(
            synced=False, offset_ms=None
        )

    def test_chronyc_synced(self) -> None:
        assert reads.parse_chronyc_tracking(fixture("chronyc_tracking_synced.txt")) == NtpStatus(
            synced=True, offset_ms=0.0
        )

    def test_chronyc_offset_is_negative_when_the_clock_is_slow(self) -> None:
        text = fixture("chronyc_tracking_synced.txt").replace(
            "0.000000000 seconds fast", "0.000250000 seconds slow"
        )
        assert reads.parse_chronyc_tracking(text).offset_ms == pytest.approx(-0.25)

    def test_falls_back_to_chronyc_when_ntpq_is_absent(self, driver: SONiCDriver) -> None:
        session = FakeSession(
            {
                "ntpq -pn": done("", 127, fixture("ntpq_absent.stderr.txt")),
                "chronyc tracking": done(fixture("chronyc_tracking_unsynced.txt")),
            }
        )
        assert driver.ntp_synced(session) == NtpStatus(synced=False, offset_ms=None)
        assert session.commands == ["ntpq -pn", "chronyc tracking"]

    # ntpq is absent on the recorded image; these lines follow ntpq's documented
    # `-pn` layout (remote refid st t when poll reach delay offset jitter).
    def test_ntpq_selected_peer(self, driver: SONiCDriver) -> None:
        text = (
            "     remote           refid      st t when poll reach   delay   offset  jitter\n"
            "==============================================================================\n"
            "*192.0.2.1      .GPS.            1 u   33   64  377    0.123   -0.456   0.012\n"
            "+192.0.2.2      192.0.2.1        2 u   12   64  377    0.200    0.100   0.020\n"
        )
        session = FakeSession({"ntpq -pn": done(text)})
        assert driver.ntp_synced(session) == NtpStatus(synced=True, offset_ms=-0.456)

    def test_ntpq_without_a_selected_peer(self) -> None:
        text = (
            "     remote           refid      st t when poll reach   delay   offset  jitter\n"
            "==============================================================================\n"
            " 192.0.2.1      .INIT.          16 u    -   64    0    0.000    0.000   0.000\n"
        )
        assert reads.parse_ntpq_peers(text) == NtpStatus(synced=False, offset_ms=None)

    def test_ntpq_selected_peer_line_too_short_raises(self) -> None:
        with pytest.raises(ValueError, match="peer line"):
            reads.parse_ntpq_peers("*192.0.2.1      .GPS.            1 u   33\n")

    @pytest.mark.parametrize("line", ["Stratum", "Leap status", "System time"])
    def test_chronyc_missing_line_raises(self, line: str) -> None:
        for name in ("chronyc_tracking_unsynced.txt", "chronyc_tracking_synced.txt"):
            text = "".join(
                kept
                for kept in fixture(name).splitlines(keepends=True)
                if not kept.startswith(line)
            )
            with pytest.raises(ValueError, match=line):
                reads.parse_chronyc_tracking(text)

    def test_chronyc_unreadable_offset_when_synced_raises(self) -> None:
        text = fixture("chronyc_tracking_synced.txt").replace(
            "0.000000000 seconds fast of NTP time", "unknown"
        )
        with pytest.raises(ValueError, match="System time"):
            reads.parse_chronyc_tracking(text)


# --- tx octets ----------------------------------------------------------------------


OCTETS = {"Ethernet0": 3660, "Ethernet4": 3700, "Ethernet8": 5973042, "Ethernet124": 0}


class TestTxOctets:
    def test_parses_out_octets_and_an_unknown_port(self) -> None:
        assert reads.parse_out_octets(fixture("out_octets.txt")) == OCTETS | {"Ethernet999": None}

    def test_driver_reads_every_port_in_one_command(self, driver: SONiCDriver) -> None:
        ports = list(OCTETS)
        text = fixture("out_octets.txt").replace("Ethernet999\n\n", "")
        session = FakeSession({reads.out_octets_command(ports): done(text)})
        readings = driver.tx_octets(session, ports)
        assert [(r.port, r.tx_octets) for r in readings] == list(OCTETS.items())
        assert all(isinstance(r, OctetReading) and r.read_at.tzinfo is UTC for r in readings)
        assert len({r.read_at for r in readings}) == 1
        assert len(session.commands) == 1

    def test_the_command_is_one_atomic_counters_db_script(self) -> None:
        command = reads.out_octets_command(["Ethernet0", "Ethernet4"])
        assert command.startswith("sonic-db-cli COUNTERS_DB EVAL '")
        assert "SAI_PORT_STAT_IF_OUT_OCTETS" in command
        assert command.endswith("' 0 Ethernet0 Ethernet4")

    def test_refuses_a_port_without_a_counter(self, driver: SONiCDriver) -> None:
        ports = [*OCTETS, "Ethernet999"]
        session = FakeSession({reads.out_octets_command(ports): done(fixture("out_octets.txt"))})
        with pytest.raises(ValueError, match="Ethernet999"):
            driver.tx_octets(session, ports)


# --- bundles_of --------------------------------------------------------------------

_MEMBERS_COMMAND = "sonic-db-cli CONFIG_DB KEYS 'PORTCHANNEL_MEMBER|*'"
_MEMBER_KEYS = (
    "PORTCHANNEL_MEMBER|PortChannel1|Ethernet8\n"
    "PORTCHANNEL_MEMBER|PortChannel2|Ethernet16\n"
    "PORTCHANNEL_MEMBER|PortChannel1|Ethernet0\n"
)


class TestBundlesOf:
    def test_parse_portchannel_members(self) -> None:
        assert reads.parse_portchannel_members(_MEMBER_KEYS) == {
            "PortChannel1": ["Ethernet0", "Ethernet8"],
            "PortChannel2": ["Ethernet16"],
        }
        assert reads.parse_portchannel_members("") == {}

    def test_bundles_of_filters_to_asked_ports(self, driver: SONiCDriver) -> None:
        session = FakeSession({_MEMBERS_COMMAND: done(_MEMBER_KEYS)})
        assert driver.bundles_of(session, ["Ethernet8", "Ethernet40"]) == {
            "PortChannel1": ["Ethernet0", "Ethernet8"]
        }
        assert session.commands == [_MEMBERS_COMMAND]
