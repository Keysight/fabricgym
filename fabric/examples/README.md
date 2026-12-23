# Fabric examples

Two kinds of file live here, paired at build time:

- **Fabric** (`*.yaml`, this directory) — WHAT to build: topology shape,
  size/graph, per-role NOS + routing. Portable across sites.
- **Site** (`sites/*.yaml`) — WHERE it lands: platform (`where:`),
  inventory/credentials for physical targets, the SSH host of a nic-host
  target, gNMI wiring.
  Containerlab fabrics don't need one — `--site` defaults to the built-in
  `local` site.

The documentation site (<https://keysight.github.io/fabricgym/>) has the
mental model under Getting Started, the design decisions behind it under
Contributing, and the full field-level reference (every FabricSpec/SiteSpec
field, its type, default, and authoring guidance) under Configuration and
Files.

### How site inventory binds to fabric nodes

Fabric node names (`spine1`, `leaf2`, ...) are canonical everywhere — in the
fabric spec, in a site's `inventory:` role lists, in `nodes:` overrides, and
in `cables:`. A site's `spines:`/`leaves:`/etc. lists bind real hosts to
those names two ways:

- **Positional** — a plain list binds fabric nodes of that role in natural
  sort order: `spines: [spine-a.example.com, spine-b.example.com]` binds
  `spine1 → spine-a.example.com`, `spine2 → spine-b.example.com` (and so on
  through `spine10` for larger fabrics).
- **Explicit map** — `{fabric_node: host}` when the order isn't obvious:
  `leaves: { leaf1: leaf-a.example.com, leaf2: leaf-b.example.com }`.

Cable (`inventory.cables`) endpoints and `nodes:` keys always use fabric
node names, never hostnames. A role-list count mismatch or an unknown node
name in `nodes:`/`cables:` fails loudly at build time with the fabric's
actual node names and a suggested fix, rather than silently binding the
wrong host.

## Scaffold new files

```
fabricgym fabric init my-clos                 # fabric/specs/my-clos.yaml (containerlab clos)
fabricgym fabric init my-lab --site           # fabric/sites/my-lab.yaml (edit `where:` + inventory)
```

## Build an example directly

```
fabricgym fabric build fabric/examples/<name>.yaml [--site <site>]
```

Containerlab examples build offline with no `--site`:

- `containerlab-sonic-bgp-bird.yaml`, `containerlab-sonic-frr.yaml`
- `containerlab-sonic-vm-frr.yaml` — SONiC as vrnetlab VMs (`sonic-vm`), configured
  over SSH, with gNMI telemetry; about 4 GB of RAM per switch
- `containerlab-linux-static.yaml`, `containerlab-linux-bgp.yaml`
- `containerlab-nxos-roce.yaml`, `flat-linux.yaml`, `p2p-linux.yaml`
- `containerlab-mixed-hosts.yaml` — per-node `nodes:` overrides on top of
  role defaults (two hosts switched to jumbo MTU)
- `link-failure-clos.yaml` — 2x2 Clos with fast BGP timers and ECMP
  (`bird-bgp-fast`), the fabric for the `fabricgym.link_failure` experiment

The SONiC examples need the `docker-sonic-vs:202505` image, which no
registry publishes. Load it once from SONiC's build server:

```bash
curl -L -o docker-sonic-vs.gz \
  'https://sonic-build.azurewebsites.net/api/sonic/artifacts?branchName=202505&platform=vs&target=target/docker-sonic-vs.gz'
docker load -i docker-sonic-vs.gz
docker tag docker-sonic-vs:latest docker-sonic-vs:202505
```

`docker-sonic-vs` runs no gNMI server. `containerlab-sonic-vm-frr` needs the
`vrnetlab/sonic_sonic-vs:202511` image instead, built with
[vrnetlab](https://github.com/srl-labs/vrnetlab)'s `sonic` directory from
SONiC's VM disk image:

```bash
curl -L -o sonic-vs.img.gz \
  'https://sonic-build.azurewebsites.net/api/sonic/artifacts?branchName=202511&platform=vs&target=target/sonic-vs.img.gz'
gunzip sonic-vs.img.gz
```

Physical and nic-host examples pair with a site under `sites/`:

- `physical-sonic-frr.yaml` + `sites/example-lab.yaml`
- `physical-l2-aresone.yaml` + `sites/example-aresone-lab.yaml`
- `nic-host-linux.yaml` + `sites/example-nic-host.yaml` — two NICs of one Linux
  host, addressed over SSH (`fabric deploy --ssh-host`)
- `hosts-only-gpu-rack.yaml` + `sites/example-gpu-rack.yaml` — a rack of GPU
  hosts with no links, for runs that impair GPUs on unmanaged switches

```
fabricgym fabric build fabric/examples/physical-sonic-frr.yaml --site fabric/examples/sites/example-lab.yaml
```

These pairs double as the contract fixtures under
`tests/integration/fabric/test_spec_contract.py` and carry a header noting
that edits require regenerating the pinned golden (`FABRICGYM_UPDATE_GOLDEN=1`).

## Import an existing containerlab lab

Already have a `clab.yml` (or a deployed lab's `topology-data.json`)? Convert
it to a fabric spec instead of hand-authoring one:

```
fabricgym fabric import path/to/clab.yml            # writes fabric/specs/<name>.yaml
fabricgym fabric import path/to/clab.yml --emit-site   # also scaffolds a containerlab site
```

Node roles are classified by `--role glob=role` override first, then the
clab `group:`, then a name pattern (`spine*`/`leaf*`/`host*`); use
`--role`/`--include node=role` to fix up anything ambiguous. Anything that
can't be carried over losslessly
(sidecar nodes, non-fabric links, remote startup-config URLs) is printed as
a "skipped" line and recorded as a comment in the written spec, never
silently dropped.

## Discovered site facts

`fabricgym fabric discover <spec> --site <site> --credentials <store>` probes
a physical site's LLDP cable plant + host VRF map and writes the result to
the visible `sites/<site>.discovered.yaml`, which the offline
`fabric build` then consumes. Commit that file to your lab repo — it's
tool-owned (re-discovery overwrites it) but not hidden.
