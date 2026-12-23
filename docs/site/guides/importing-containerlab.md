---
nav-order: 2
---
# Importing an Existing containerlab Lab

If you already have a containerlab topology, `fabricgym fabric import`
turns it into a FabricGym fabric file: the same nodes, roles and wiring,
written as an explicit graph. From then on the fabric file is the source of
truth, and FabricGym builds and deploys the lab itself, as in
[The Fabric Lifecycle](fabric.md).

> [!IMPORTANT]
> Import is a one-shot conversion, not adoption. FabricGym does not take
> over a lab that is already running: it deploys its own copy from the
> imported file, with its own configuration on every switch. Nor does it
> re-read the `.clab.yml` later; edit the fabric file instead.

## What import reads {#sources}

`fabric import` takes either file:

| Source | What it carries |
|---|---|
| A topology file (`*.clab.yml`) | Nodes with their kind, image, `group:` and `startup-config:`, resolved through containerlab's `defaults`, `kinds` and `groups`; links in brief or extended form, with their `ipv4` addresses. `${VAR}` and `${VAR:-default}` are expanded from the environment |
| A deployed lab's `topology-data.json` | Nodes with kind, image and group; links with their addresses. No startup-configs. Written with containerlab's default export template; one deployed with a custom `--export-template` may not import |

A topology file that uses Go template syntax (`{{ ... }}`) is refused.
Render it with containerlab first, or import the deployed lab's
`topology-data.json`. Legacy kind names such as `srl` and `ceos` are read
as their current names, before any lookup: a `kinds:` entry keyed by a
legacy name is not applied. Every node's kind must be one FabricGym has a NOS
for ([below](#nos)); any other kind stops the import and names the node.

How a node's properties are inherited:

- `kind` comes from the node, then its group, then `defaults`. A `kinds:`
  entry cannot set it.
- `image` and `startup-config` come from the node, then its group, then
  its `kinds:` entry, then `defaults`.
- `group`, `mgmt-ipv4` and `labels` are read from the node only.
- `${VAR:=default}` is read like `${VAR:-default}`: the default is used,
  but the variable is not set for later references. containerlab's own
  magic variables, such as `__clabNodeName__`, are left as written.

## Import a lab {#import}

Take a small leaf-spine lab, with a monitoring container on the side:

```yaml {caption="dc1.clab.yml"}
name: dc1
mgmt:
  ipv4-subnet: 198.51.100.0/24
topology:
  defaults:
    kind: linux
    image: nicolaka/netshoot:v0.15
  nodes:
    spine1: { group: spine }
    spine2: { group: spine }
    leaf1: { group: leaf }
    leaf2: { group: leaf }
    h1: {}
    h2: {}
    grafana: { image: grafana/grafana }
  links:
    - endpoints: ["spine1:eth1", "leaf1:eth1"]
    - endpoints: ["spine1:eth2", "leaf2:eth1"]
    - endpoints: ["spine2:eth1", "leaf1:eth2"]
    - endpoints: ["spine2:eth2", "leaf2:eth2"]
    - endpoints: ["leaf1:eth3", "h1:eth1"]
      ipv4: ["192.0.2.1/31", "192.0.2.0/31"]
    - endpoints: ["leaf2:eth3", "h2:eth1"]
      ipv4: ["192.0.2.3/31", "192.0.2.2/31"]
    - endpoints: ["grafana:eth1", "mgmt-net:gr1"]
```

Import it, with a site for containerlab alongside:

```bash
fabricgym fabric import dc1.clab.yml --emit-site
```

```text {caption="Output, paths shortened"}
imported 6 nodes, 6 links → fabric/specs/dc1.yaml
addressing: 2 link IPs preserved
site: dc1-clab scaffolded → fabric/sites/dc1-clab.yaml
  skipped: node 'grafana' has no fabric links (sidecar?) — skipped; re-run with --include grafana=<role> to keep it
  skipped: link grafana:eth1 <-> mgmt-net:gr1 is not a node-to-node fabric link — dropped
```

Without `--directory`, the files go into your lab directory's `specs/` and
`sites/`, where `fabric init` puts them, so `fabric build dc1` finds the
fabric by name. With several lab directories configured, choose one with
`--lab-dir`. `--directory <dir>` writes a flat layout under `<dir>`
instead. `--name` (`-o`) names the fabric something other than the lab.

### What the fabric file holds {#output}

```yaml {caption="fabric/specs/dc1.yaml, shortened"}
fabric: dc1
topology: explicit
graph:
  nodes:
  - name: h1
    role: host
  - name: leaf1
    role: leaf
  - name: spine1
    role: spine
  # ...
  links:
  - a: [spine1, 1]
    b: [leaf1, 1]
  - a: [leaf1, 3]
    b: [h1, 1]
  # ...
addressing:
  links:
  - a: [leaf1, 3]
    b: [h1, 1]
    a_ip: 192.0.2.1/31
    b_ip: 192.0.2.0/31
  # ...
nodes:
  h1:
    nos: linux
  leaf1:
    nos: linux
  # ...
# not carried over: node 'grafana' has no fabric links (sidecar?) — skipped; ...
```

- **Roles** come from, in order: an `--include NODE=ROLE` you pass (it
  sets the role of any node, not only a sidecar's), a `--role GLOB=ROLE`, the node's
  clab `group:` (`spine`, `superspine`, `leaf`, `rail`, `host`), then its
  name (`superspine*`, `spine*`, `rail*`, `leaf*`, `tor*`, `switch*` for
  switches; `h`, `host`, `srv` or `server` at the start for hosts). A node none of these classify stops the import
  and names the node; rerun with `--role '<node>=<role>'`.
- **NOS** comes from the node's clab kind; see [below](#nos).
- **Ports are renumbered.** Each node's links become ports 1, 2, 3 in the
  order the links appear. Interface names come from the profile at build.
- **Addresses** on clab links are kept in `addressing.links`. Links
  without one are allocated at build.
- **Startup-configs** are copied into `<fabric>.configs/<node>.cfg` and
  the node is marked `config: {mode: verbatim, ...}`: FabricGym boots it
  from that file and renders none of its own configuration for it. A
  config given as a URL is not fetched. An inline, multi-line
  `startup-config:` is read as a file path and fails with
  `startup-config not found`; move it to a file. `--no-verbatim-config`
  drops startup-configs instead.
- **The site** from `--emit-site` is a bare `where: containerlab` site;
  it carries no addressing.

### What is not carried over {#losses}

A dropped node or link is printed as a `skipped:` line and written at the
end of the fabric file as a `# not carried over:` comment. Link
attributes the fabric file has no place for (the last row) are dropped
without one.

| Not carried over | What to do |
|---|---|
| A node with no link to another node, such as a monitoring sidecar | `--include <node>=<role>` keeps it |
| A brief-form link to `mgmt-net`, `host` or `macvlan` | Nothing; FabricGym fabrics model node-to-node links only |
| An extended-form link that is not a plain two-ended link (`type: mgmt-net`, `host`, `macvlan`, `vxlan`, `dummy`) | The whole import stops, naming the link. Remove the link from a copy of the file, or rewrite it in brief form |
| A node named `host`, `mgmt-net` or `macvlan` | Every link to it reads as a link to a special endpoint and is dropped, so the node is skipped too. Rename it |
| A link to a node the file does not define | Fix the topology file |
| A startup-config given as a URL | Copy it locally and point `startup-config:` at the copy |
| The lab's `mgmt:` subnet | Nothing; containerlab assigns management addresses at deploy |
| Container runtime detail: binds, env, exec hooks, image | Not represented in a fabric file. The image comes from the platform at build |
| Link `mtu`, `ipv6` addresses, and link or endpoint `vars` and `labels` (no `skipped:` line) | Set MTU and IPv6 in the fabric file or its profiles after import |

## Each node's NOS {#nos}

Import sets every node's `nos` from its clab kind, so a lab builds with
the NOS it ran:

| clab kind | FabricGym NOS |
|---|---|
| `linux` | `linux`, or `sonic` when the image is `docker-sonic-vs` (how FabricGym itself deploys SONiC) |
| `sonic-vs`, `sonic-vm` | `sonic` |
| `cisco_n9kv` | `nxos-9500v` when the image names `9500`, otherwise `nxos-9300v` |

The example above, an all-Linux lab, builds with the `netshoot-router-bgp`
profile on its switches. Change `nos`, `routing` or `profile:` per role or
per node as in any fabric file; `fabric list profiles` shows what each NOS
and preset resolves to.

Any other kind, such as SR Linux or cEOS, stops the import with the node,
its kind and the supported kinds. FabricGym has no profile to build such a
switch with; see [Writing a NOS Plugin](../contributing/nos-adapters.md).

A verbatim config records the same NOS as its node, so the two match. If
you change a node's `nos` afterwards, the build stops until they agree:

```text {caption="fabric build output"}
✗ node 'leaf1' has a verbatim linux config but resolves to nos 'sonic'; set the
node's nos to 'linux', re-import with --no-verbatim-config to drop the config,
or re-author it
```

## Build and deploy {#deploy}

From here the imported fabric is like any other:

```bash
fabricgym fabric build dc1 --site dc1-clab
fabricgym fabric deploy -t dc1
fabricgym run traffic -t dc1
```

The containerlab lab FabricGym deploys is named after the fabric, so its
containers are `clab-dc1-<node>`, the same as the original lab's. Destroy
the original lab first, or import with `--name` to give the fabric a name
of its own.

What has been checked: the imported file builds to the same nodes, roles
and node pairs as the lab it came from, both for FabricGym's own rendered
labs (`tests/integration/fabric/test_import_self_consistency.py`) and for
the `topology-data.json` a real containerlab deploy writes
(`tests/clab/test_import_live_roundtrip.py`). Deploying an imported
fabric is not covered by a test of its own; it goes through the same
build and deploy as a fabric written by hand.

## Running against a lab FabricGym did not deploy {#not-supported}

There is no supported way to run FabricGym workloads against a running
containerlab lab that FabricGym did not deploy. A run needs a deployed
topology, the record `fabric deploy` writes with each node's address and
executor and the hash of the bound topology it came from. Writing one by
hand for someone else's lab is neither documented nor tested. Import the
lab and let FabricGym deploy it.
