# Demos

Runnable scripts for the containerlab interop story: a containerlab topology
file goes in, a portable FabricGym fabric spec comes out, and that spec builds.
Each script narrates itself, so the terminal output is the demo.

Run from anywhere — each script resolves the repo root from its own location:

```
./demos/clab-import-minimal.sh
./demos/clab-import-messy.sh
```

| Script | What it shows |
|---|---|
| `clab-import-minimal.sh` | The full round trip on the smallest case: a three-node clab file imports with one command and no flags, builds, then renders back out to containerlab YAML. Ends on a diff of the original file against the rendered one. |
| `clab-import-messy.sh` | A real-world file with a sidecar node, a mgmt-net link, an SR Linux startup-config, both clab link syntaxes, `group:` labels and hand-assigned IPs. Shows what survives, what is dropped (loudly), and the build-time guardrail that refuses a NOS-mismatched config. |

Each script writes to a same-named directory (`demos/clab-import-minimal/`,
`demos/clab-import-messy/`), wiping it first so runs are reproducible. Those
directories are gitignored — re-run a script to regenerate one, or clear them
all from this directory with:

```
just cleanup
```

What import keeps, what it drops and why is in the
[one-shot containerlab import](../docs/site/contributing/design/fabric-model.md#d-import)
decision.

## The round trip is not an identity

`clab-import-minimal.sh` ends by diffing the containerlab file it started from
against the one FabricGym renders back. They differ, by design:

- **Wiring survives.** The same links come back, in containerlab's explicit
  endpoint form.
- **Roles persist.** `group: host` / `group: leaf` — the classification import
  inferred from node names is written into the file, so a re-import doesn't
  have to guess again.
- **The platform gets applied.** Images, allocated `/31` addressing, per-node
  `exec` commands, a BIRD config. A node that went in as a bare linux container
  can come back as `docker-sonic-vs` running BGP, because the spec records the
  *role* and the platform decides what a leaf is.

The invariant the test suite pins is the graph — node names, roles, and link
pairs — not the file. See `tests/integration/fabric/test_import_self_consistency.py`.

## Notes

- `render-clab.py` is a helper, not a demo. There is no render-only CLI verb
  (`fabric deploy` renders and then deploys, which needs Docker), so it calls
  the same renderer the deployer does to produce the artifact on its own.
- `clab-import-messy.sh` contains a deliberate failure. The build refuses a fabric
  carrying a verbatim Nokia SR Linux config when the target platform deploys
  SONiC/Linux containers. The script asserts that failure happens and exits
  non-zero if the build unexpectedly succeeds, so it doubles as a regression
  check on the guardrail.
- `clab-import-messy.sh` imports the fixture in place from `tests/fixtures/clab/`.
  The importer resolves a `startup-config:` reference against the clab file's
  own directory, so copying the `.yml` somewhere else would orphan it.
- The scripts pass `--directory` on every import. Without it, `fabric import`
  writes to the configured fabric write path — `fabric/specs/`, or wherever
  `config/labs.yaml` lists, which may be a different repo entirely.
