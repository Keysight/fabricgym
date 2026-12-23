# Attached collector mode — pre-provisioned stack

## What this is

Attached collector mode lets FabricGym, running inside a `docker-sonic-mgmt`
container, use a telemetry stack it does not create. Instead of starting
Prometheus and a gNMI collector itself (as it does in "managed" mode),
FabricGym only regenerates the collector's config file and restarts the
collector container by name; a human (or a provisioning script) stands up
everything in this directory once, ahead of time.

This stack is provisioned **once per test server** — the same operational
category as the IxNetwork API server: install it, leave it running (or
gated — see [Lifecycle](#lifecycle) below), and every FabricGym session
against that server reuses it.

Why this mode exists: a collector started from inside a container that
only has the host's Docker socket cannot bind-mount its config at create
time, so the stack is created on the host ahead of time and FabricGym only
refreshes it. The telemetry design page on the documentation site has the
full reasoning.

## Setup

```bash
cp .env.example .env
# edit .env: FABRICGYM_ATTACHED_DIR, COLLECTOR_NAME, PROMETHEUS_PORT, PROMETHEUS_NAME

set -a; source .env; set +a  # export the vars .env only sets locally

mkdir -p "$FABRICGYM_ATTACHED_DIR"

docker compose --profile subscribe up -d prometheus
docker compose --profile subscribe create gnmic
```

`create`, not `up`, for the collector: created-but-stopped is the gated
resting state (see [Lifecycle](#lifecycle)). FabricGym's config refresh
path is what starts it — provisioning should not leave it running before
a FabricGym session ever exists.

For virtual DUTs (sonic-vs / vNUT), use the polling variant instead of
`subscribe`:

```bash
docker compose --profile polling up -d prometheus
docker compose --profile polling create gnmi-exporter
```

The polling variant's image, `fabricgym-gnmi-exporter:latest`, is not
published anywhere — build it once from the FabricGym repo on the test
server before the `create` above:

```bash
docker build -t fabricgym-gnmi-exporter:latest ../gnmi-exporter
```

(run from this directory; `../gnmi-exporter` is `telemetry/gnmi-exporter/`
in the FabricGym repo).

Exactly one collector profile (`subscribe` or `polling`) should be enabled
per testbed — both services share `${COLLECTOR_NAME}`, so FabricGym's
restart-by-name logic works against whichever one is provisioned without
caring which.

## docker-sonic-mgmt

When creating the `docker-sonic-mgmt` container, bind-mount the same shared
directory at the same path on both sides:

```bash
-v "$FABRICGYM_ATTACHED_DIR":"$FABRICGYM_ATTACHED_DIR"
```

Same path on both sides matters: FabricGym, running inside
docker-sonic-mgmt, writes the collector config using host-shaped paths
(`$FABRICGYM_ATTACHED_DIR/...`), and those paths only resolve for the
collector container if they're identical on the host. This `-v` flag is
a manual step.

## Env vars the embedding suite reads

The sonic-mgmt suite's `tests/fabricgym_tests/conftest.py` `fabricgym_telemetry` fixture is env-driven
(docker-sonic-mgmt has no FabricGym config tree for `get_settings()` to
walk up to). Its docstring is the authority for these; this table exists
so the two don't drift:

| Env var (embedding suite)         | Default                          | Corresponding `.env` setting here      |
| ---------------------------------- | --------------------------------- | --------------------------------------- |
| `FABRICGYM_ATTACHED_CONFIG_DIR`    | required; unset → suite skips     | must equal `FABRICGYM_ATTACHED_DIR`     |
| `FABRICGYM_ATTACHED_CONTAINER`     | `fabricgym-gnmic`                 | must equal `COLLECTOR_NAME`             |
| `FABRICGYM_ATTACHED_LIFECYCLE`     | `gated`                           | n/a (suite-side only; see Lifecycle)    |
| `FABRICGYM_PROMETHEUS_URL`         | `http://localhost:9090`           | must use `PROMETHEUS_PORT`              |
| `FABRICGYM_ATTACHED_EXPORTER_URL`  | `http://localhost:9116/metrics`   | fixed — this stack doesn't parameterize the exporter port |

The defaults above assume `docker-sonic-mgmt` shares the host's network
namespace, so `localhost` inside the container reaches Prometheus and the
exporter on the host. On a bridge-networked container, `localhost` means
the container itself — set `FABRICGYM_PROMETHEUS_URL` and
`FABRICGYM_ATTACHED_EXPORTER_URL` to a host-reachable address (the
docker-managed host gateway, or the host's LAN IP) instead, or the suite
skips with "attached stack not reachable".

`FABRICGYM_ATTACHED_CONFIG_DIR` and `FABRICGYM_ATTACHED_DIR` name the same
directory but are read on different sides: `FABRICGYM_ATTACHED_DIR` is
what this compose file and `.env` use on the host; `FABRICGYM_ATTACHED_CONFIG_DIR`
is what the pytest suite reads inside docker-sonic-mgmt. Since the
directory is bind-mounted at an identical path on both sides (see
[docker-sonic-mgmt](#docker-sonic-mgmt) above), both env vars should hold
the same string — set them together, not just by name.

## Conflicts

If a test server already runs the managed stack (or another attached
stack), `docker compose up` here will collide on container names and
ports. Set `COLLECTOR_NAME` and `PROMETHEUS_PORT` (and, if changed,
`PROMETHEUS_NAME`) in `.env` to non-conflicting values, and set the
matching `FABRICGYM_ATTACHED_CONTAINER` / `FABRICGYM_PROMETHEUS_URL` in
the embedding suite's environment so FabricGym targets the renamed
containers and port.

## Lifecycle

**Gated (default, `FABRICGYM_ATTACHED_LIFECYCLE=gated`):** the collector
container sits created-but-stopped between FabricGym sessions. FabricGym's
config refresh path starts it when a session needs telemetry and stops it
again on teardown. This exists because subscribe-mode collectors can crash
against image/DUT combinations that haven't been validated yet, and a
crash-looping collector must not be free to perturb other teams' work on a
shared test server for the whole time between FabricGym sessions. Gating
only bounds *how long* an unvalidated collector is running — it does not
make any given subscribe path safe. Per-image subscribe-path validation
is the actual mitigation; gating is a stopgap until that lands.

**Always-on (`FABRICGYM_ATTACHED_LIFECYCLE=always-on`):** the collector is
started once by an operator and left running continuously; only
`deactivate()` (the teardown call) becomes a no-op — FabricGym still
`docker restart`s the collector unconditionally every time a session
activates telemetry, to pick up the freshly-written config. Use this once
a given image/DUT combination's subscribe paths have been validated and
the exposure-window concern above no longer applies — it removes the
per-session stop-on-teardown, and keeps the collector's own restart policy
(deliberately `no` above) as the only thing standing between a crash and
needing an operator to intervene.

Gated deactivation is enforced by the pytest fixture's teardown
(`fabricgym_telemetry`'s `finally: manager.deactivate()` in
the sonic-mgmt suite's `tests/fabricgym_tests/conftest.py`), not by the orchestrator — a
CLI-driven `fabricgym run` never stops the collector, by design.
