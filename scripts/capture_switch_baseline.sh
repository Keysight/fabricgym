#!/bin/bash
# Capture a structured snapshot of fabric state from a set of physical SONiC
# switches for before/after comparison of deploy operations.
#
# Usage:
#   ./scripts/capture_switch_baseline.sh <label>
#
# Required environment variables:
#   FABRICGYM_JUMP_HOST  SSH-reachable host with sshpass installed (jumps to switches)
#   FABRICGYM_JUMP_USER  SSH user on FABRICGYM_JUMP_HOST
#   FABRICGYM_SW_PASS    SONiC admin password
#   FABRICGYM_SW_HOSTS   space-separated list of switch FQDNs (or bare names that
#                        resolve from FABRICGYM_JUMP_HOST)
#
# Optional environment variables:
#   FABRICGYM_SW_USER    SONiC admin username (default: admin)
#
# Writes to tmp/<label>-<timestamp>/ with one subset of files per switch:
#   *-frr-bgp_summary.json       vtysh: show bgp summary json
#   *-frr-ip_route.json          vtysh: show ip route json
#   *-frr-ip_bgp.json            vtysh: show ip bgp json
#   *-kernel-ip_addr.json        ip -j -4 addr
#   *-kernel-ip_route.json       ip -j -4 route
#   *-appldb-routes.txt          redis ROUTE_TABLE keys (pre-ASIC)
#   *-sonic-show_ip_interface.txt
#   *-sonic-show_interface_status.txt
#   *-fabricgym-bgp.conf          the FRR template this host rendered

set -u

: "${FABRICGYM_JUMP_HOST:?Set FABRICGYM_JUMP_HOST to the SSH-reachable host with sshpass installed}"
: "${FABRICGYM_JUMP_USER:?Set FABRICGYM_JUMP_USER to the SSH username on FABRICGYM_JUMP_HOST}"
: "${FABRICGYM_SW_PASS:?Set FABRICGYM_SW_PASS to the SONiC admin password}"
: "${FABRICGYM_SW_HOSTS:?Set FABRICGYM_SW_HOSTS to a space-separated list of switch hostnames}"

LABEL="${1:-snapshot}"
STAMP=$(date +%Y%m%d-%H%M%S)
read -ra SWITCHES <<< "$FABRICGYM_SW_HOSTS"
REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
OUT="$REPO_ROOT/tmp/${LABEL}-${STAMP}"
JUMP_HOST="$FABRICGYM_JUMP_HOST"
JUMP_USER="$FABRICGYM_JUMP_USER"
SW_USER="${FABRICGYM_SW_USER:-admin}"
SW_PASS="$FABRICGYM_SW_PASS"

mkdir -p "$OUT"
echo "capturing to: $OUT"

ssh "$JUMP_USER@$JUMP_HOST" "
  REMOTE_OUT=/tmp/fabricgym-cap-${LABEL}-${STAMP}
  mkdir -p \$REMOTE_OUT
  for sw in ${SWITCHES[*]}; do
    echo \"--- \$sw ---\"
    for pair in 'show bgp summary json:bgp_summary' 'show ip route json:ip_route' 'show ip bgp json:ip_bgp'; do
      cmd=\"\${pair%:*}\"
      label=\"\${pair#*:}\"
      sshpass -p '$SW_PASS' ssh -o StrictHostKeyChecking=accept-new $SW_USER@\$sw \"sudo vtysh -c '\$cmd'\" > \$REMOTE_OUT/\$sw-frr-\$label.json 2>&1 \
        || echo \"    (vtysh \$cmd failed)\"
    done
    sshpass -p '$SW_PASS' ssh $SW_USER@\$sw 'ip -j -4 addr'    > \$REMOTE_OUT/\$sw-kernel-ip_addr.json  2>&1
    sshpass -p '$SW_PASS' ssh $SW_USER@\$sw 'ip -j -4 route'   > \$REMOTE_OUT/\$sw-kernel-ip_route.json 2>&1
    sshpass -p '$SW_PASS' ssh $SW_USER@\$sw 'redis-cli -n 0 --no-raw KEYS \"ROUTE_TABLE:*\"' > \$REMOTE_OUT/\$sw-appldb-routes.txt 2>&1
    sshpass -p '$SW_PASS' ssh $SW_USER@\$sw 'show ip interface'     > \$REMOTE_OUT/\$sw-sonic-show_ip_interface.txt     2>&1
    sshpass -p '$SW_PASS' ssh $SW_USER@\$sw 'show interface status' > \$REMOTE_OUT/\$sw-sonic-show_interface_status.txt 2>&1
    sshpass -p '$SW_PASS' ssh $SW_USER@\$sw 'sudo cat /etc/sonic/frr/fabricgym-bgp.conf' > \$REMOTE_OUT/\$sw-fabricgym-bgp.conf 2>&1
  done
  echo captured \$(ls \$REMOTE_OUT | wc -l) files
"

rsync -az "$JUMP_USER@$JUMP_HOST:/tmp/fabricgym-cap-${LABEL}-${STAMP}/" "$OUT/"
ssh "$JUMP_USER@$JUMP_HOST" "rm -rf /tmp/fabricgym-cap-${LABEL}-${STAMP}"

echo
echo "BGP peer states:"
python3 - <<PY
import json, glob, os
for f in sorted(glob.glob(os.path.join("$OUT", "*-frr-bgp_summary.json"))):
    sw = os.path.basename(f).split('-')[0]
    try:
        d = json.load(open(f))['ipv4Unicast']
    except Exception as e:
        print(f"  {sw}: parse error ({e})"); continue
    states = {}
    for p in d['peers'].values():
        states[p['state']] = states.get(p['state'], 0) + 1
    pfx = sorted({p.get('pfxRcd', 0) for p in d['peers'].values()})
    print(f"  {sw:10s} rid={d['routerId']:8s} asn={d['as']} peers={d['totalPeers']} states={states} pfx_rx={pfx}")
PY

echo "saved to: $OUT"
