# SONiC switch-read fixtures

Raw output recorded on 2026-11-24 from `leaf1` of the
`containerlab-sonic-vm-frr` example fabric (`fabric/examples/`), deployed by
the clab tier's `sonic_vm_lab` fixture, after every BGP session was
Established. `fabricgym/sonic/reads.py` parses these; `test_sonic_reads.py`
asserts on them.

Image: `vrnetlab/sonic_sonic-vs:202511`. From `show version`:
SONiC Software Version `SONiC.202511.1047064-a81e82247`, Debian 13.3, kernel
6.12.41+deb13-sonic-amd64, platform x86_64-kvm_x86_64-r0, HwSKU
Force10-S6000, ASIC vs. FRR 10.4.1 (from `show running-config`).

| Fixture | Command (as the driver runs it) | State when recorded |
|---|---|---|
| `show_interfaces_status.txt` | `show interfaces status` | after deploy: every port admin up, Ethernet0–20 oper up |
| `show_interfaces_status_shutdown.txt` | `show interfaces status` | after `sudo config interface shutdown Ethernet0,Ethernet4` |
| `show_interfaces_status_shutdown3.txt` | `show interfaces status` | after the driver's `set_admin_state` shut Ethernet0, Ethernet4, Ethernet8 |
| `counterpoll_show.txt` | `counterpoll show` | defaults |
| `counterpoll_show_watermark_disabled.txt` | `counterpoll show` | after `sudo counterpoll watermark disable` |
| `show_bgp_summary.json` | `vtysh -c "show bgp summary json"` | two eBGP sessions to the spines |
| `show_ip_route_ecmp.json` | `vtysh -c "show ip route 10.1.0.8/31 json"` | a remote leaf link, two installed next hops |
| `show_ip_route_connected.json` | `vtysh -c "show ip route 10.0.0.0/24 json"` | a connected route, one next hop |
| `show_ip_route_absent.json` | `vtysh -c "show ip route 198.51.100.0/24 json"` | prefix not in the table |
| `show_running_config.txt` | `vtysh -c "show running-config"` | `maximum-paths 64` from the frr-bgp template |
| `show_running_config_no_maximum_paths.txt` | `vtysh -c "show running-config"` | after `no maximum-paths` in the IPv4 unicast family: no line printed, two equal paths still installed |
| `show_running_config_maximum_paths_1.txt` | `vtysh -c "show running-config"` | after `maximum-paths 1`: printed, one next hop installed |
| `show_zebra.txt` | `vtysh -c "show zebra"` | `ECMP Maximum 514` (recorded as the first of two commands run together; this is its output only) |
| `port_table.json` | `sonic-cfggen -d --var-json PORT` | the PORT table (mtu 9100) |
| `out_octets.txt` | `sonic-db-cli COUNTERS_DB EVAL '<script>' 0 Ethernet0 Ethernet4 Ethernet8 Ethernet124 Ethernet999` | the script is `reads._OUT_OCTETS_LUA`; Ethernet999 does not exist |
| `chronyc_tracking_unsynced.txt` | `chronyc tracking` | no NTP server configured (the image default) |
| `chronyc_tracking_synced.txt` | `chronyc tracking` | after `sudo config ntp add` of the clab management bridge gateway |
| `ntpq_absent.stderr.txt` | `ntpq -pn` (stderr; exit 127) | the image has no ntpq |

All commands run without `sudo` as the platform mapping's SSH login;
`counterpoll show` and `portstat -j` gave identical output with and without
`sudo`.

## Sources that differ from the plan

- **Transmit octets.** The plan named `portstat -j`'s `TX_OK`. On this image
  `TX_OK` is a packet count (Ethernet0: `TX_OK` 26 against COUNTERS_DB
  `SAI_PORT_STAT_IF_OUT_UCAST_PKTS` 26 and `SAI_PORT_STAT_IF_OUT_OCTETS`
  3660), and neither `portstat -j -a` nor `portstat -l` prints an octet total.
  The driver reads `SAI_PORT_STAT_IF_OUT_OCTETS` from COUNTERS_DB (where
  portstat reads its counters), every port in one Lua script, so all ports are
  read at one instant.
- **NTP.** The image ships chrony, not ntpd: `ntpq` is absent (exit 127),
  `chronyc` is present, `chrony` is active. The driver tries `ntpq -pn` first,
  as the plan says, and falls back to `chronyc tracking`. The ntpq parser is
  tested on literal lines in ntpq's documented layout, not on recorded output.

- **ECMP width when `maximum-paths` is absent.** The plan said "absent → 1".
  FRR prints `maximum-paths` only when it differs from bgpd's default, and
  that default is the multipath limit FRR was built with
  (`--enable-multipath=514`; bgpd runs as `bgpd -A 127.0.0.1 -P 0 -M snmp`,
  no `--ecmp`). With the line removed, two equal paths stayed installed; an
  explicit `maximum-paths 1` is printed and installs one. The driver then
  reads zebra's `ECMP Maximum` (514); live, `ecmp_width` returned 514.
- **A PORT entry without `mtu`.** SONiC applies no default: after
  `config interface mtu Ethernet124 1500` and deleting the field, APPL_DB,
  STATE_DB and the netdev all kept 1500. The driver raises for such a port
  rather than guess.

## Scrubbing

No management address, lab hostname or lab name appears. Addresses are the
example fabric's own (10.0.0.x and 10.1.0.x fabric links), 127.0.0.1, and in
`chronyc_tracking_synced.txt` 172.20.20.1, containerlab's default
management-bridge gateway. The hostnames are the example's node names. The
`show version` output itself is not kept (it names the image builder).
