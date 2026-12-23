---
nav-order: 10
---
# Known Limitations

The sharp edges in shipped behaviour, so that you know what is already
known before you report it or build on it. Each row says what a user or
contributor meets and which module to open.

The **Status** column says how far to trust the row:

- **Confirmed**: the behaviour, or the absence of the code that would
  prevent it, was read in the source named.
- **Reported**: recorded when it was found and not re-checked against the
  current source. Reproduce it before relying on it.

Paths are relative to `fabricgym/` unless they start with another
top-level directory.

## Shipped without hardware validation {#unvalidated}

These paths are covered by unit tests and, where noted, by the containerlab
tier, and have not been exercised on real devices.

| Behaviour | Where | Status |
|---|---|---|
| The convergence-policy deploy (`convergence: strict` or `permissive`) has never had its acceptance run on real switches. Not exercised: a permissive deploy, re-deploy and teardown on a shared leaf with zero disruption to untouched nodes; a strict first deploy with a supplied `initial_config:`; the fallback reload; `--rebless-baseline`; the strict teardown round trip. Run these under supervision before trusting strict convergence on hardware | `_infrastructure/fabric/physical_deployer.py`, `attestation.py` | Reported |
| Whole-file attestation ignores no tables: `VOLATILE_TABLES` is empty, so the first strict run on a real switch is expected to report counter and timestamp churn as differences | `_infrastructure/fabric/attestation.py` | Confirmed |
| The live LLDP probe of traffic-generator chassis ports is not validated on hardware. A chassis fabric must list its cabling inline in `inventory.cables`, and a fabric has one chassis | `_cli/fabric.py` (`discover`) | Reported |

Physical-switch deploys, chassis fabrics, GPU impairments and live adoption
cannot run in any automated tier; see
[Testing](testing.md#style) for how to say so in a change.

## Fabric build and deploy {#fabric}

| Behaviour | Where | Status |
|---|---|---|
| A role-level `version:` or `mtu:` in a fabric spec never reaches the bound topology. `nos_version` always comes from the device profile, and `mtu` is carried only when set in the spec's `nodes:` tier. A deploy can push an MTU nobody chose. Workaround: pin `mtu` per node; none for `version` | `_application/topology_builder.py`, `_application/fabric_resolver.py` | Confirmed |
| The cross-leaf connectivity check skips a peer that has no fabric address, with no log line. When every peer is unaddressed it passes having pinged nothing | `_infrastructure/fabric/fabric_checks.py` | Confirmed |
| On a platform that does not manage addresses, a host's `fabric_ip` in the deployed record is copied from the declared interface address, not observed on the device | `_infrastructure/fabric/physical_deployer.py` | Confirmed |
| A containerlab deploy records its container list from a `containers` key in `containerlab inspect` output. Current containerlab output has no such key, so the recorded list is empty and container names fall back to `clab-<lab>-<node>`. Nothing depends on the list today | `_infrastructure/fabric/containerlab_deployer.py` | Confirmed (the read); Reported (the empty result) |
| A node with `config.mode: verbatim` is refused on a physical deploy; only containerlab boots a node from a verbatim file | `_infrastructure/fabric/physical_deployer.py` | Confirmed |
| A verbatim `config.source` path is not checked at build. A typo surfaces at deploy, when the file is read | `_application/fabric_resolver.py` | Confirmed |
| QoS vocabulary is one profile, `roce-lossless`, rendered for SONiC only. A Linux node with a `qos:` profile fails at plan time | `sonic/qos.py`, `nos/linux.py` | Confirmed |
| On Linux nodes `strict` convergence is forced convergence over the declared scope: stray configuration on owned interfaces is neither detected nor removed | `_infrastructure/fabric/nos/linux.py` | Reported |
| Linux teardown compares raw `ip -j` snapshots, including operational state and address lifetimes, and can report drift while a link is still settling | `_infrastructure/fabric/nos/linux.py` | Reported |
| SONiC round-trip verification drops `PORT` fields outside the owned set (`mtu`, `admin_status`) instead of reporting them as unowned | `sonic/state.py` | Reported |
| A malformed reply from a device reads as "nothing there": unparseable `ip -j` output becomes an empty list, and unparseable counter output becomes "not ready", which stalls the readiness poll for its full timeout | `nos/linux.py` (`_parse_json_list`), `sonic/state.py` (`counters_present`) | Confirmed |
| `fabric discover` reads LLDP for the cable plant and leaves `nos_version` and the hardware SKU at the authored value, which goes stale. The SKU selects port breakout and lossless headroom | `_cli/fabric.py` (`discover`) | Reported |
| A spec-driven `fabric build` of a physical fabric produces a bound topology with no layer-3 state and tells you to run `fabric adopt`. Adoption is file-oriented and tied to the CLI | `_cli/fabric.py` | Reported |
| Re-adopting does not remove BGP neighbours that are no longer declared | `_cli/fabric.py` (`adopt`) | Reported |
| A bound and deployed pair written before a release that added a bound-node field fails with `RunTopologyConflict` on first use. That is the drift check working. Rebuild and redeploy; do not adopt | `_domain/fabric/bound.py` (`content_hash`) | Reported |
| `fabricgym run` auto-deploys an undeployed fabric with no per-phase progress | `_cli/run_execution.py` | Reported |

Open review findings on the physical deploy path, by theme. All are
Reported; none blocks normal use.

- **Restore points.** A node's restore point is recorded after its write,
  so a crash mid-write loses it. Interrupting a long readiness wait with
  Ctrl-C loses the applied-operations journal.
- **Attestation gaps.** A strict teardown reloads the baseline and waits
  for readiness but does not re-attest. Drift in a permissive node's owned
  configuration can pass the zero-write short-circuit unattested.
- **Readiness.** After a strict teardown the readiness gate waits on the
  desired state's ports, not the restored baseline's, so a baseline with an
  owned port down stalls for the full timeout. A blanket retry also hides a
  genuine adapter bug for that long.
- **`--force` means several things.** It overrides layer-3 drift on an
  adopting platform, bypasses the stale-deploy refusal, and accepts a
  recorded-hostname mismatch. A caller cannot grant one without the others.
- **`initial_config` errors.** A missing or malformed file, or one for the
  wrong hardware SKU, surfaces as a traceback.
- **Dormant.** A platform that does not manage addresses, combined with
  Linux hosts, would remove a host's default route and fail to add the new
  one. No shipped platform has that combination.

## Platforms, access and workloads {#platforms}

| Behaviour | Where | Status |
|---|---|---|
| Device adapters exist for SONiC, Linux and IxOS only. There is no NX-OS or EOS adapter, no gNMI configuration push, and no SONiC incremental-patch apply | `_infrastructure/fabric/nos/` | Confirmed |
| A password credential cannot be used for a workload host: the workload executor runs the `ssh` binary, which cannot be handed a password, and fails at construction | `_infrastructure/workloads/executor.py` | Confirmed |
| An SSH agent credential's `agent_socket` is honoured by the managed (paramiko) executor and ignored by the workload executor | `_infrastructure/fabric/managed_ssh.py`, `_infrastructure/workloads/executor.py` | Confirmed |
| SSH to a host name that resolves to both IPv6 and IPv4 fails after a long timeout when the IPv6 path is broken; the IPv4 address is never tried. Workaround: give the host's IPv4 address in the site | `_infrastructure/fabric/managed_ssh.py` | Reported |
| A host with more than one fabric interface is deployed by its first interface only | `_infrastructure/fabric/physical_deployer.py` | Confirmed |
| Host VRFs are the operator's: FabricGym neither creates VRF devices nor checks the related sysctls | no code | Confirmed |
| `gpu-clock-lock` cannot see a clock lock that predates the run: prior state always reads as unlocked, so restore resets the clocks, and preflight cannot warn | `_infrastructure/impairments/gpu.py` (`_read_clock_state`) | Confirmed |
| Core's link impairments, `clab-link` and `clab-rate`, are containerlab-only. There is no switch port-shutdown or port-shaping adapter, so `fabricgym.link_failure` cannot run on a physical fabric with core alone | `pyproject.toml` (`fabricgym.impairments`) | Confirmed |
| `fabricgym.link_failure` sweeps leaf-spine links only | `_methodologies/link_failure/methodology.py` | Confirmed |
| Its stall resolution is 100 ms and its loss figure is TCP retransmits, not packet-level loss duration | `_methodologies/link_failure/collective.py`, `analysis.py` | Confirmed |
| Load-balancing mode is not a sweep axis of `fabricgym.link_failure` | `_methodologies/link_failure/` | Reported |
| Core's workloads move TCP traffic by default (`traffic --udp` offers a fixed rate per sender). They do not reproduce RDMA congestion behaviour | `_infrastructure/workloads/traffic.py` | Confirmed |
| A host can drive about 400G at most: one iperf3 process per flow is CPU- and PCIe-bound, so a 400G fabric port is rarely filled by one host | `_infrastructure/workloads/flows.py` | Confirmed |
| Timed flows (`pairs`, `bisection`, `incast`, connectivity) record one throughput sample for the whole flow; byte-count flows (`ring`, `all-to-all`, link-failure) record one every 100 ms. iperf3 (3.16 through 3.22.1) reads every stream's `TCP_INFO` on its main thread for each interval report, so on a fast host a timed test with interval reports overruns its `-t` by seconds, or never ends with a sub-second `-i`. A timed phase is given twice its longest duration plus 30 s | `_infrastructure/workloads/flows.py` | Confirmed |
| `traffic --pattern pairs` runs every ordered pair one at a time, so a repetition takes N(N-1) x `--duration` seconds | `_application/traffic_patterns.py` | Confirmed |
| `ring` and `all-to-all` reproduce a collective's bytes, not its step timing: every flow starts at once and nothing waits for the previous hop | `_application/traffic_patterns.py` | Confirmed |
| `bisection` splits at leaf level only: it pairs hosts under different leaves, with no regard for which spine path a flow takes. It needs hosts on at least two leaves; uneven sides leave hosts idle | `_application/traffic_patterns.py` | Confirmed |
| A workload's lossless requirement is one boolean for the whole topology, not per priority or per port | `_domain/workload.py` | Confirmed |
| `fabric import` skips a `startup-config:` that is a URL, with a loss line | `_application/clab_importer.py` | Confirmed |
| Other `fabric import` gaps against the containerlab format: a `kinds:` table keyed by a legacy kind name loses its image and startup-config tier; extended-form single-endpoint links fail the import where the brief form drops them with a loss line; a multi-line embedded `startup-config:` is read as a path; labels are not merged across tiers | `_application/clab_importer.py` | Reported |
| `fabric import` keeps a verbatim configuration's NOS, which can fail the default platform's NOS check at the next `fabric build`. Import does not warn | `_application/clab_importer.py`, `_application/fabric_resolver.py` | Reported |
| `topology: explicit` is checked for roles, dangling links and port collisions, not for a disconnected graph | `_domain/fabric/` | Reported |
| `fabric lint` scans `profiles/`, `bindings/`, `platforms/` and `credentials/` only. Fabric specs and site files get no lint; their JSON schemas still work in an editor through a `$schema` modeline | `_validation/topology_lint.py` | Confirmed |

Inherent, not defects:

- **Virtual dataplane fidelity.** Containerlab fabrics forward through
  software veth pairs: no ASIC buffers, no real PFC or ECN dynamics, and
  throughput bounded by host CPU. Virtual results validate a methodology
  and relative behaviour, not absolute performance.
- **The routing design is fixed.** ASN allocation, eBGP everywhere, ECMP
  and timers are harness defaults a fabric spec cannot vary.
- **The link model is speed-blind.** Links have no speed, breakout or LAG;
  per-role `l1_speed_mode` is the only speed setting.
- **IPv4 only.** The address planner allocates IPv4.

## Telemetry {#telemetry}

| Behaviour | Where | Status |
|---|---|---|
| After a failed export, `fabricgym telemetry export <run-id>` writes `timeseries.parquet` but does not update the manifest: `telemetry_export_status` stays `failed:` and the artifact path is not recorded | `_cli/telemetry.py` | Confirmed |
| The end-of-run export queries `run.telemetry.prometheus_url`, default `http://localhost:9090`. In attached mode the collector may be reached another way, so an embedding caller must set that field or the export targets the wrong server | `_application/orchestrator.py`, `_config/settings.py` | Confirmed |
| One device failing counter-name resolution aborts the whole generated collector configuration, instead of degrading that device | `fabricgym/sonic/telemetry.py` | Reported |
| Freshness checks do not detect a crashed collector process, polling targets have no target-state gauge, and target-health gaps surface only as a log warning | `_infrastructure/telemetry/` | Confirmed (no collector-up query); Reported (the rest) |
| `prepare_pfc_statistics` matches link-level pause counters and per-priority PFC counters with one pattern list, so tier totals may mix the two | `_reporting/prepare.py` | Confirmed |
| The gNMI prefix target is fixed per gNMI profile | `_infrastructure/telemetry/gnmi_profile.py` (`GnmiProfile.prefix_target`) | Confirmed |
| gNMI TLS works for SONiC subscribe targets only. Other subscribe kinds and the polling adapter refuse any mode but `insecure` with `GnmiConfigError`, mTLS on a profile without `supports_mtls` naming the kind; they do not downgrade | `_infrastructure/telemetry/gnmic.py` | Confirmed |
| The export waits `telemetry.watermark_poll_interval_s` (60 s by default) for the final queue-watermark window. The interval is a setting, not read from the switch: a switch that polls more slowly loses that window with no error | `_infrastructure/telemetry/exporter.py`, `_config/settings.py` | Confirmed |

Inherent: counter freshness is bounded by the device's polling cadence,
some watermark counters clear on read, and gNMI path support varies
between NOS versions.

## Results and reporting {#results}

| Behaviour | Where | Status |
|---|---|---|
| Most manifest readers do not validate: the CLI and other viewers read the parsed JSON, so a hand-edited or older manifest the model refuses still displays. Writes are validated | `_domain/schemas_v3.py` | Confirmed |
| A run's `topology.json` carries each node's `control_address`. Scrub it before results leave your network | `_domain/fabric/deployed.py` | Confirmed |
| `cables` in a site file and in discovered site facts is a list of untyped mappings, so a misspelt key is not rejected | `_domain/fabric/site.py`, `discovered.py` | Confirmed |
| A run id is the producing host's local time with no zone (`RUN_ID_FORMAT`), while `manifest.timestamp` is UTC, and a reader parses the id in its own zone. Runs made in different zones show ids hours apart and sort wrongly when copied. Workaround: set `TZ` | `_domain/run.py`, `_infrastructure/storage/filesystem.py` | Confirmed |
| A source builder that raises refuses the whole report, so one broken section blanks a report that joins independent sections | `_reporting/generate.py`, `resolve.py` | Reported |
| A run-set source builds only when it is eligible for every run. One run of another workload in the set empties every run-set table | `_reporting/resolve.py` (`build_run_set`) | Confirmed |
| When two providers fill one role in a run set, one provider's validity requirement judges the other's table. Unreachable while no installed set publishes a role twice | `_reporting/resolve.py` (`_attach_source_requirements`) | Reported |
| A source or role name has one `empty` text per process. A second declaration with different text raises `ConflictingEmptyTextError` at import, and report discovery then skips that report with a warning. Use `Chart(placeholder=...)` per chart | `_reporting/handles.py` | Confirmed |
| `Requirement.unknown` is never read by the evaluator; each requirement factory captures the policy itself. A new requirement kind that only sets the field gets no policy | `_reporting/requirements.py` | Confirmed |
| `check()` runs discovery, which registers into process-global registries with no lock. Safe sequentially; a hazard for a caller running checks from several threads | `_reporting/resolve.py`, `discovery.py` | Confirmed |
| When a callback trial returns a `WorkloadResult` from a plugin, its artifact fields are dropped with a `plugin_artifact_undeclared` warning, because promotion looks up the callback workload's definition, which declares none | `_application/orchestrator.py`, `_infrastructure/workloads/callback.py` | Reported |
| `containerlab.cleanup_after_run` is shown by `config show` and asked by the setup wizard, and nothing acts on it | `_config/settings.py` | Confirmed |

## CLI and packaging {#cli}

| Behaviour | Where | Status |
|---|---|---|
| `cleanup all` stops what is running and removes nothing from disk. That is a convention, not an enforced boundary, and there is no uninstall command for the files setup wrote | `_cli/cleanup.py` | Reported |
| `fabric init` and `build -o` accept names containing a dot or `@`. The lab layout patterns do not classify such files, so they are written and then invisible to listings | `_domain/fabric/layout.py` (`PART_PATTERN`) | Confirmed (the pattern); Reported (the write) |
| A fabric named by its label is searched for in every lab. `--lab-dir` does not narrow the search, so two labs with a spec of the same name are ambiguous | `_config/fabric_paths.py` | Reported |
| `fabric discover` prompts before enabling the LLDP peer-information feature on a chassis. Without a terminal the prompt aborts the command, and there is no `--yes` | `_cli/fabric.py` | Confirmed |
| `cleanup fabric --plan` prints clean JSON only if every logger was created after its output redirect; a logger created earlier writes into the JSON | `_cli/fabric.py` | Reported |
| The wheel includes whole directories (`fabric/examples` and others), ignored and untracked files with them. Build a release wheel from a clean checkout | `pyproject.toml` (`force-include`) | Confirmed |
| zsh completion needs two Tab presses the first time in each shell: the first only loads the completion function | `_cli/_completion.py` | Reported |
| Shell completion is the CLI's one use of Typer's private API, which bounds the supported range to `typer>=0.24,<0.28`. Raising the ceiling means running the unit suite on the new version | `_cli/_completion.py`, `pyproject.toml` | Confirmed |

## Two installations on one host {#shared-host}

FabricGym assumes one user and one installation per host. These resources
are host-wide, and a second installation or a second user meets them.

> [!NOTE]
> `fabricgym cleanup fabric` with no `--topology` destroys only the
> containerlab labs this installation deployed. It lists other users' labs,
> other installations' labs and labs FabricGym never deployed, and leaves
> them alone; `--yes` skips the confirmation for this installation's labs
> only. A lab deployed from a bootstrap directory that has since moved or
> been deleted counts as not ours: the output prints the
> `containerlab destroy -t <file>` line to remove it by hand.
>
> The managed gNMI collector and the telemetry stack are this
> installation's own too: `fabricgym-gnmic-<id8>` and the Compose project
> `fabricgym-<id8>`. A start refuses, by name and owner user, a running
> collector or stack that is not this installation's, because both hold
> fixed host ports (9116, and Prometheus on 9090). So two installations
> still cannot collect telemetry on one host at the same time; the second
> is told whose collector or stack is in the way, and nothing of the
> first's is removed.

| Resource | What happens | Where | Status |
|---|---|---|---|
| Every containerlab lab on the host | Was destroyed by `cleanup fabric` without `--topology`. Now selected by owner, as above ([the rule](design/installation.md#lab-ownership)) | `_cli/fabric.py`, `_infrastructure/fabric/lab_ownership.py` | Fixed |
| The managed gNMI collector container | Was one fixed name, `fabricgym-gnmic`, and a start removed any container of that name, another user's or an attached stack's included. Now named and labelled per installation; a start removes only its own, or another installation's whose run has ended, and refuses any other running collector by name and owner user. A managed run, `telemetry verify` and `cleanup telemetry` remove this installation's collector when they end | `_infrastructure/telemetry/managed_collector.py` | Fixed |
| Collector port 9116 | Fixed: Prometheus scrapes `host.docker.internal:9116`. One managed collector runs per host, so a second installation's telemetry is refused while the first's collector runs | `_infrastructure/telemetry/gnmic.py`, `_infrastructure/telemetry/__init__.py` | Confirmed |
| The telemetry stack's Compose project | Was `telemetry` in every workspace, so stopping it from one workspace stopped another's. Now `fabricgym-<id8>`, passed with `-p` on every call; a pre-upgrade `telemetry` stack is used until its first `down` only when it was started from this workspace | `_infrastructure/telemetry/docker_manager.py` | Fixed |
| Prometheus history | Kept in an anonymous Docker volume, so `telemetry stop` then `start` gives Prometheus a new, empty volume and the earlier history becomes unreachable (the old volume is left behind for `docker volume prune`) | `telemetry/docker-compose.yml`, `_infrastructure/telemetry/docker_manager.py` | Confirmed |
| Prometheus port 9090 | Fixed in the Compose file. The exporter takes its port from an environment variable. A start refuses while another installation's stack runs, naming its owner user | `telemetry/docker-compose.yml` | Confirmed |
| A shared results root | The run-id counter and index under `runs/` are not locked across installations; the run lock is per installation. Two installations writing one root can mint the same id or lose an index entry | `fabricgym/_results/manager.py`, `_config/installation/locks.py` | Confirmed (per-installation lock); Reported (the collision) |
| Fixed scratch paths on remote hosts: `/tmp/fabricgym_overlay.json`, `/tmp/fabricgym_config_db.json` | Two runs against the same hosts overwrite each other's files. Under another user the sticky bit makes the write fail | `_infrastructure/fabric/physical_deployer.py` | Confirmed (the paths) |
| Attached-mode telemetry: one pre-provisioned collector per test server | Two sessions overwrite each other's targets and restart the collector under each other; the first to finish stops it | `_infrastructure/telemetry/` | Reported |
| The locally built gNMI exporter image | Built once from whichever workspace needed it first and reused by all. An edit or an upgrade does not rebuild it; remove the image by hand | `telemetry/gnmi-exporter/` | Reported |
| The impairment ledger | Two installations that list the same lab checkout share one ledger safely. Two clones of one lab repository keep two, each blind to the other's impairments on the same devices | `_application/impairments/` | Reported |
| Lab devices | Nothing leases them. `run.lock` serialises runs within one installation only | `_config/installation/locks.py` | Confirmed |

For recovering from a run that left something behind, see
[Troubleshooting](../guides/troubleshooting.md).

## Non-goals {#non-goals}

- **Packet-level device qualification.** Single-device throughput, latency
  and loss characterisation with hardware traffic generators is well served
  by existing tools. FabricGym's subject is fabric-level and system-level
  behaviour under application-shaped traffic.
- **GPU workloads in core.** Core's workloads (`traffic` and
  `connectivity`) run on CPU hosts. Nothing in the architecture precludes a
  GPU workload, and core does ship GPU impairments, but a workload that
  drives GPUs is a plugin's to provide.
- **Being a scheduler.** FabricGym orchestrates runs and the experiments
  that group them. Queueing, lab-time arbitration and multi-user scheduling
  belong to whatever drives it. FabricGym ships no lock or lease on lab
  devices, so that external coordination is load-bearing.
