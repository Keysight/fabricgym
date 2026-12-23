#!/usr/bin/env bash
#
# Demo: importing a messy real-world containerlab file.
#
# Real clab files accumulate things a fabric description doesn't want:
# visualizer sidecars, management-network links, NOS-specific startup-configs.
# This shows what survives, what gets dropped (loudly, never silently), and the
# build-time guardrail that refuses to deploy a fabric it would have to ignore
# part of.
# Artifacts land in demos/clab-import-messy/ and are overwritten on each run.

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="demos/clab-import-messy"   # repo-relative: keeps printed paths short
FG="$REPO/bin/fabricgym"

# Imported IN PLACE from tests/fixtures/clab/. The importer resolves a
# startup-config against the clab file's own directory, so copying the .yml
# elsewhere would orphan its configs/spine1.cfg reference.
SRC="tests/fixtures/clab/dc-lab.clab.yml"

cd "$REPO"
rm -rf "$OUT"
mkdir -p "$OUT"

step() { printf '\n\033[1;36m$ %s\033[0m\n' "$*"; }
note() { printf '\n\033[2m%s\033[0m\n' "$*"; }

note "The input — the same fixture the import regression suite pins. It has a
sidecar node, a mgmt-net link, an SR Linux startup-config, both containerlab
link syntaxes, group: role labels, and hand-assigned host-link IPs:"
cat "$SRC"

step "fabricgym fabric import dc-lab.clab.yml --directory demos/clab-import-messy"
"$FG" fabric import "$SRC" --directory "$OUT"

note "Roles came from the group: labels and node names. The host-link IPs were
lifted into an addressing section. spine1's startup-config was copied to
dc-lab.configs/ and referenced. The graphite sidecar and its mgmt-net link
aren't part of a fabric description, so they were dropped loudly — on the
console above, and again as comments in the generated spec:"
sed -n '/^nodes:/,$p' "$OUT/dc-lab.yaml"

note "Now the guardrail. The preserved config is Nokia SR Linux, but the
built-in virtual platform deploys SONiC/Linux containers, where that blob
cannot apply. Rather than deploy a fabric while ignoring part of its own
description, the build refuses and names the fix. This failure is the point of
the demo, so the script expects it:"
step "fabricgym fabric build dc-lab.yaml --output dc-lab.bound.yaml   # expected to fail"
if "$FG" fabric build "$OUT/dc-lab.yaml" --output "$OUT/dc-lab.bound.yaml" \
        > "$OUT/build-refused.txt" 2>&1; then
    echo "DEMO BROKEN: the NOS-mismatch build was supposed to fail but succeeded" >&2
    exit 1
fi
tail -3 "$OUT/build-refused.txt"

note "Re-importing for a different-NOS target drops the config — again loudly —
and the same build then succeeds:"
step "fabricgym fabric import dc-lab.clab.yml --directory demos/clab-import-messy --no-verbatim-config"
"$FG" fabric import "$SRC" --directory "$OUT" --no-verbatim-config

step "fabricgym fabric build dc-lab.yaml --output dc-lab.bound.yaml"
"$FG" fabric build "$OUT/dc-lab.yaml" --output "$OUT/dc-lab.bound.yaml"

note "Artifacts. build-refused.txt is the captured guardrail failure, and
dc-lab.configs/ is left over from the first (verbatim) import — the
--no-verbatim-config re-import above overwrote dc-lab.yaml but does not
retract the config it had already copied:"
ls -1 "$OUT"
