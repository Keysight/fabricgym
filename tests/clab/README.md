# Containerlab regression suite

Deploys the shipped linux-tier example fabrics onto **real containerlab**
and validates lifecycle, addressing, BGP convergence, data plane,
desired-state convergence, and the live `fabric import` round-trip. This is
the anti-rot gate for the containerlab story; the offline build contract
lives in `tests/integration/fabric/` (goldens plus the render-then-import
self-consistency test, no Docker).

## Prerequisites

- Docker (daemon reachable). Containerlab itself is optional — the deployer
  falls back to running `ghcr.io/srl-labs/clab` via Docker.
- First run pulls `nicolaka/netshoot` and (without a clab binary) the clab
  image; allow several extra minutes.

## Running

    just test-clab                        # whole suite (~10 minutes; deploys 3 labs)
    just test-clab -k static              # one scenario (single-word -k only)
    uv run pytest tests/clab/ -m clab -k "linux_bgp or roundtrip"   # multi-word -k (just splits quoted args)
    env -u FORCE_COLOR just test-clab     # if your shell exports FORCE_COLOR

If any other pytest runs as your user while the suite is up (another
worktree's unit tests or pre-commit hook), pass a dedicated
`--basetemp=/tmp/<name>`. pytest keeps only the newest three
`pytest-of-<user>/pytest-N` dirs, so a concurrent run deletes this
suite's sandbox and `deployed.yaml` mid-session. Set
`FABRICGYM_CLAB_LAB_SUFFIX` too if another checkout may deploy the same
example lab on the same Docker daemon.

The suite is opt-in: it is not part of `test-dev` / `test-all`, and CI
runs it in its own job rather than on every MR (see [CI](#ci)). Missing
prerequisites therefore fail loudly with `pytest.exit`, not as skips.
`pytest.ini` deselects the `clab` marker, so a bare `uv run pytest`
(with or without a path) never deploys a lab; `just test-clab` passes
`-m clab`, and so must a direct pytest call.

## What it covers

Each scenario in `scenarios.py` deploys one shipped single-file spec from
`fabric/examples/` once (session-scoped fixture) and shares the lab across
all tests that use it:

- **`containerlab-linux-static`** (`routing: none`) — every node's
  container is running; fabric interfaces (eth1+) carry the IPs the address
  allocator planned; same-leaf host-to-host ping over the fabric. Cross-leaf
  ping is deliberately not asserted: `routing: none` installs no
  inter-switch routes. `test_desired_state_linux.py` also runs
  desired-state round trips (permissive and strict convergence) against
  this lab through `docker exec`.
- **`containerlab-linux-bgp`** (bird on spines and leaves) — all bird BGP
  sessions Established, leaves learn remote host subnets, then cross-leaf
  ping. Ping is asserted only after convergence, so a failure separates
  "config broken" from "not converged yet". `test_impairments_clab.py`
  flaps a leaf uplink of this lab with `clab-link`: inside its window and
  restored, recovery after a SIGKILL mid-hold, and actuation fidelity; each
  test waits for BGP to re-converge before it returns. It also caps the same
  uplink with `clab-rate` and measures that kind's actuation fidelity.
- **`link-failure-clos`** (fast-BGP Clos) — link failure run end to end as
  `fabricgym experiment create` and `run`: the experiment record, target
  resolution, a real child `experiment step`, read-back and resume.
- **Ownership labels** (on the linux-static lab) — every node carries this
  installation's `fabricgym.*` labels and containerlab's `clab-topo-file`,
  and `cleanup fabric` without `-t` lists the lab as this installation's.
- **Live import round-trip** — re-imports the `topology-data.json` the real
  containerlab wrote for the linux-bgp lab, builds the imported spec, and
  requires the same node names, roles and link-pair multiset (port numbers
  and profiles are not invariants: import renumbers ports and cannot
  recover routing). The offline tests cannot catch a containerlab release
  changing that file's format; this one does.

The SONiC tiers (`just test-clab-sonic`, see [Tiers](#tiers)):

- **`containerlab-sonic-frr`** (docker-sonic-vs, FRR) — every switch's FRR
  sessions Established (`vtysh`, since `show` needs sudo the image lacks),
  cross-leaf host ping, and the deploy's measured bandwidth at or above
  0.5 Gbit/s. No gNMI or LLDP: the image runs neither.
- **`containerlab-sonic-vm-frr`** (vrnetlab SONiC VMs) — one boot (about
  6 min) serves ordered phases in `test_sonic_vm.py`; a phase whose
  predecessor did not finish fails with "precondition: …":
  - *A, clab path:* hostnames, BGP, cross-leaf ping, LLDP peers, and gNMI
    counters from every switch through FabricGym's own collector config
    (a gnmic container on the host network, removed by name).
  - *S, switch reads:* on phase A's routed fabric (the only phase with hosts
    addressed), through `fabricgym.fabric.node_driver`. A `switch-link`
    shut of one leaf uplink: the shut port oper-down within the
    impairment's verify timeout; the restore record names the peer port
    with `peer_followed_down` false; `peer_followed_up` true and both ends
    oper-up after restore. Peer follow-down is not asserted here: the VM's
    NIC keeps link when the guest shuts a port, so the peer stays oper-up;
    the hardware 2×2 Clos ladder confirms it instead. BGP and LLDP are
    polled back before phase B. `counter_poll_intervals` must show port
    polling enabled. `tx_octets` summed over that leaf's uplinks is read
    twice over a window of 2 s (or two port-poll intervals, if longer),
    once with no traffic and once while a host pings a host on the other
    leaf (100 pkt/s of 1042-byte frames). The traffic delta must exceed
    the background delta by half the bytes the flood is sure to put in the
    window: the window less one poll interval, since a counter read can
    trail by one refresh. The phase writes both deltas to
    `phase-s-tx-octets.json` in the session sandbox. `routing_summary`
    (every fabric session Established, at least one installed next hop
    toward the far host's prefix) and `ecmp_width` (at least 1) return
    values. `port_mtus` and `ntp_synced`
    are tested on recorded output only: a VM's MTU and clock say little
    about hardware. `switch-ecn-mark-all` on one leaf port's queue 3 points
    that `QUEUE` entry at the mark-all profile and leaves another port's
    alone; after restore the leaf's whole CONFIG_DB equals the pre-inject
    dump. Bundle rejoin after `switch-link` is skipped: the topology has one
    link per leaf–spine pair, so it is left to the hardware gate.
  - *B, physical adopt:* the VMs bound as physical switches
    (`standin.py` writes the spec, a `{name, ip}` site and credentials):
    discover finds the cables, adopt reads live L3 and BGP identity, a no-op
    deploy, induced MTU drift detected, a repair deploy (which pushes
    routing) keeping each adopted ASN, cleanup restoring the recorded
    `before`, and an allocate deploy onto configured VMs halting unwritten.
  - *Reset:* the platform's own `sonic-vm` prepare commands leave the VMs
    bare (no addresses, no BGP, hostname kept); LLDP is polled back.
  - *C, physical allocate:* the deploy pushes the bound's addresses and
    BGP identity; drift clean; cleanup.

  `FABRICGYM_CLAB_KEEP=1` leaves the lab up as for the other tiers; SSH to a
  VM with the platform's `sonic-vm` login at its management address in the
  deployed file.

Conventions all tests follow:

- CLI subprocesses run from a session sandbox that is a portable installation
  of its own (`FABRICGYM_BOOTSTRAP_DIR=<sandbox>/.fabricgym`), so a
  developer's own installation and lab config cannot redirect reads or
  writes. The suite-wide per-test installation is off for these tests.
- `FORCE_COLOR` is stripped from every child environment.
- Fixtures assert on structured `BoundTopology` / `DeployedTopology`
  artifacts, never on CLI stdout; build/deploy failures surface full
  stdout/stderr.
- Convergence is polled with a deadline (no fixed sleeps), and a timeout
  message includes the last observed state.
- Teardown always runs, including after a failed deploy, unless
  `FABRICGYM_CLAB_KEEP=1`; if `fabricgym cleanup fabric` fails or no
  deployed artifact was written, the lab's containers are force-removed.

## Debugging

- `FABRICGYM_CLAB_KEEP=1 just test-clab` leaves labs deployed and artifacts
  (bound/deployed YAML, clab lab dir) under the session tmp sandbox —
  the fixture prints the path. Tear down afterwards with
  `fabricgym cleanup fabric -t <deployed.yaml> --yes`, or, when no deployed
  file was written, remove that one lab by its containerlab label:
  `docker ps -aq --filter label=containerlab=<lab> | xargs docker rm -f`.
  Never drop the `=<lab>`: without it the filter matches every containerlab
  container on the host, other users' labs included.
- Containers are named `clab-<lab>-<node>`, e.g.
  `docker exec clab-containerlab-linux-bgp-spine1 birdc show protocols`.

## CI

`.github/workflows/clab.yml` runs the suite on a GitHub-hosted
`ubuntu-24.04` runner:

- on pull requests that touch files that can affect it (`fabricgym/`,
  `tests/`, `fabric/`, `config/`, the justfile, `pyproject.toml`,
  `uv.lock`, `pytest.ini`, the workflow and the setup action), as a
  non-required check;
- on pushes to `main` that touch the same files;
- nightly, with no path filter, as a canary for environment rot;
- on demand (`workflow_dispatch`).

A hosted runner is the Docker host itself, so the checkout path is the same
for the job and for the daemon, and every bind mount the deployer and
containerlab create resolves. The job syncs the environment, pulls
`ghcr.io/srl-labs/clab` and `nicolaka/netshoot` at the versions the code
names (so a registry failure reads as one), and runs `just ci-test-clab`,
which adds `--junitxml` and puts pytest's temp root at
`./.pytest-clab-tmp` (gitignored) inside the checkout. Each run gets its
own VM, so `FABRICGYM_CLAB_LAB_SUFFIX` is not set. The suite takes about
26 minutes there; the job's timeout is 60, above the longest test's own
limit, so a stuck test fails with its output.

On a runner that runs jobs inside a container and shares the host's Docker
daemon, bind-mount sources resolve on the host, not in the job container.
Stage the checkout to a host path and run the suite in a sibling container
that mounts it at the same path, and set `FABRICGYM_CLAB_LAB_SUFFIX` so
`clab-<lab>-<node>` names cannot collide with other labs on that daemon.

Failures to tell apart: Docker unreachable (`docker info` fails), image
pulls (registry egress), and deploy timeouts (`DEPLOY_TIMEOUT` in
`harness.py`, 600 s).

## Tiers {#tiers}

`scenarios.py` tags each scenario with a tier named after the image it
needs:

| Tier | Image | Runs with | Marker |
|---|---|---|---|
| `linux` | `nicolaka/netshoot` (pulled) | `just test-clab` (and CI) | `clab` |
| `sonic` | `docker-sonic-vs:202505` | `just test-clab-sonic` | `clab_sonic` |
| `sonic-vm` | `vrnetlab/sonic_sonic-vs:202511`, plus `/dev/kvm` | `just test-clab-sonic` | `clab_sonic_vm` |

Neither SONiC image is on a public registry, so the SONiC tiers run only on
a Linux host where they are loaded. The fabric guide's
containerlab section says how to load `docker-sonic-vs` and build the
vrnetlab image. `just test-clab` and the `test:clab` CI job deselect both
SONiC markers; nothing runs them in CI yet.

    just test-clab-sonic                   # both SONiC tiers (about 13 min)
    just test-clab-sonic -m clab_sonic     # docker-sonic-vs only
    just test-clab-sonic -m clab_sonic_vm  # sonic-vm only

When collection finishes, before anything deploys, the session checks
every selected SONiC tier: its image tag, `/dev/kvm` (sonic-vm), and that
no lab of the same name already has containers on the host. It stops the
session (`pytest.exit`, not a skip) naming what is missing. Each SONiC lab
is module-scoped, so the two never run side by side. A future vrnetlab NOS gets its own image-named tier (e.g.
`nxos-vm`). Running a full `fabricgym run` workload against a clab fabric
is still deferred.
