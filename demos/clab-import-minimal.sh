#!/usr/bin/env bash
#
# Demo: the smallest containerlab import — one command, no flags.
#
# Takes a three-node containerlab file and turns it into a portable FabricGym
# fabric spec, then builds that spec for the built-in virtual platform. Roles
# are inferred from the node names alone (leaf1 -> leaf, h1/h2 -> host).
# Artifacts land in demos/clab-import-minimal/ and are overwritten on each run.

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="demos/clab-import-minimal"   # repo-relative: keeps printed paths short
FG="$REPO/bin/fabricgym"

cd "$REPO"
rm -rf "$OUT"
mkdir -p "$OUT"

step() { printf '\n\033[1;36m$ %s\033[0m\n' "$*"; }
note() { printf '\n\033[2m%s\033[0m\n' "$*"; }

note "A three-node containerlab topology: one leaf, two hosts, plain linux containers."
cat > "$OUT/tiny.clab.yml" <<'CLAB'
name: tiny
topology:
  defaults:
    kind: linux
  nodes:
    leaf1: {}
    h1: {}
    h2: {}
  links:
    - endpoints: ["leaf1:eth1", "h1:eth1"]
    - endpoints: ["leaf1:eth2", "h2:eth1"]
CLAB
cat "$OUT/tiny.clab.yml"

# --directory keeps the demo self-contained. Without it, import writes to the
# configured fabric write path (fabric/specs/, or wherever config/labs.yaml
# points) rather than next to the input.
step "fabricgym fabric import tiny.clab.yml --directory demos/clab-import-minimal"
"$FG" fabric import "$OUT/tiny.clab.yml" --directory "$OUT"

note "No flags, no warnings. The result is a portable fabric spec:"
cat "$OUT/tiny.yaml"

step "fabricgym fabric build tiny.yaml --output tiny.bound.yaml"
"$FG" fabric build "$OUT/tiny.yaml" --output "$OUT/tiny.bound.yaml"

note "The bound topology is where the target platform gets applied: profiles,
NOS kinds and versions, allocated IPs, per-interface config commands. None of
that was in the containerlab file — it is derived from each node's role."
grep -E '^(- name|  (role|profile|kind|nos_version|bgp_asn):)' "$OUT/tiny.bound.yaml"

# Export: render the bound topology back to containerlab YAML. There is no
# render-only CLI verb (deploy renders and then deploys), so this calls the
# same renderer the deployer uses. See demos/render-clab.py.
step "uv run python demos/render-clab.py tiny.yaml tiny.bound.yaml > tiny.rendered.clab.yml"
uv run python demos/render-clab.py "$OUT/tiny.yaml" "$OUT/tiny.bound.yaml" \
    > "$OUT/tiny.rendered.clab.yml"
cat "$OUT/tiny.rendered.clab.yml"

note "Round trip: the containerlab file we started from vs. the one FabricGym
renders back out. Same three nodes, same two links — but the fabric now carries
everything the plain topology left unsaid."
step "diff -u tiny.clab.yml tiny.rendered.clab.yml"
diff -u "$OUT/tiny.clab.yml" "$OUT/tiny.rendered.clab.yml" || true

note "Read that diff as three kinds of change:

  wiring survives  the same leaf1<->h1 and leaf1<->h2 links come back, though
                   written in containerlab's explicit endpoint form
  roles persist    group: host / group: leaf — the classification import
                   inferred from node names is now recorded in the file, so a
                   re-import does not have to guess again
  platform applied images, allocated /31 addressing, per-node exec commands and
                   a BIRD config. leaf1 went in as a bare linux container and
                   comes back as docker-sonic-vs running BGP, because the spec
                   records the ROLE and the platform decides what a leaf is.

So this is deliberately not an identity round trip. The invariant the test
suite pins is the graph — node names, roles and link pairs — not the file."

note "Artifacts:"
ls -1 "$OUT"
