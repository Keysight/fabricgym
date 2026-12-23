#!/usr/bin/env python3
"""Probe SONiC COUNTERS_DB queue/buffer subscribe viability.

Phases:
  0. Pre-flight  - gnmic Get on COUNTERS_PORT_NAME_MAP (baseline RTT)
  1. Discover    - read COUNTERS_QUEUE/BUFFER_POOL/PG name maps, list sizes
  2. Snapshot    - one-shot Get on the first queue OID, list its counter leaves
  3. Subscribe   - stream N OIDs for D seconds, count events per value-key
  4. Post-flight - re-run baseline Get immediately, +10s, +60s — the bisect
                   crash signature is "server disposed for ~5 min", surfaced as
                   slow/failed Gets here.

Name the switch with --host and the mTLS client pair with --client-cert and
--client-key (skip-verify). Requires `gnmic` on $PATH.

This is the prerequisite for the deferred work in
docs/site/contributing/design/telemetry.md#deferred-sonic-counter-coverage
(per-queue SAI_QUEUE_STAT_* and SAI_BUFFER_POOL_STAT_*). Run it before
extending fabricgym/sonic/telemetry.py's build_subscribe_config to add queue/buffer
subscriptions.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

DEFAULT_PORT = 50051
DEFAULT_USER = "admin"
DEFAULT_PASS = "password"

# Subscribe profiles: which counter leaves to subscribe to per OID.
# Empty list = subscribe to the whole COUNTERS/oid:0x... hash.
PROFILES: dict[str, list[str]] = {
    # Narrowest viable test — only the per-queue buffer-occupancy counters
    # Section 4.3 charts. Platforms differ in which they populate, so probe
    # all three. ~256 OIDs max (32 ports × 8 q).
    "watermark": [
        "SAI_QUEUE_STAT_SHARED_WATERMARK_BYTES",
        "SAI_QUEUE_STAT_WATERMARK_BYTES",
        "SAI_QUEUE_STAT_CURR_OCCUPANCY_BYTES",
    ],
    # All per-queue SAI counters (bytes, packets, drops, watermarks, ECN).
    # Same OID count as watermark, but subscribes to whole hash so the
    # server returns all populated counters per OID per tick.
    "queue-all": [],
    # Same as queue-all, plus buffer-pool watermark OIDs and per-PG
    # (priority-group) watermark OIDs. Full ingress+egress buffer picture.
    # Path count fans out — this is the one the spec was worried about.
    "queue+buffer": [],
}

OUT_DIR = Path("/tmp")


# ---------------------------------------------------------------------------
# gnmic helpers
# ---------------------------------------------------------------------------


def gnmic_base(args: argparse.Namespace) -> list[str]:
    cert = os.path.expanduser(args.client_cert)
    key = os.path.expanduser(args.client_key)
    return [
        "gnmic",
        "-a",
        f"{args.host}:{args.port}",
        "--tls-cert",
        cert,
        "--tls-key",
        key,
        "--skip-verify",
        "-u",
        args.username,
        "-p",
        args.password,
    ]


def gnmic_get(
    args: argparse.Namespace, target: str, path: str, timeout_s: int = 15
) -> tuple[float, Any, str]:
    """Run `gnmic get`. Returns (elapsed_s, parsed_json_or_None, stderr)."""
    cmd = gnmic_base(args) + [
        "--timeout",
        f"{timeout_s}s",
        "get",
        "--target",
        target,
        "--path",
        path,
        "--encoding",
        "json_ietf",
    ]
    start = time.monotonic()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s + 5)
    except subprocess.TimeoutExpired:
        return time.monotonic() - start, None, "subprocess timeout"
    elapsed = time.monotonic() - start
    if proc.returncode != 0:
        return elapsed, None, proc.stderr.strip()
    try:
        return elapsed, json.loads(proc.stdout), proc.stderr.strip()
    except json.JSONDecodeError as e:
        return elapsed, None, f"JSON parse error: {e}; stdout[:200]={proc.stdout[:200]!r}"


def extract_map(payload: Any) -> dict[str, str]:
    """Pull the first dict-valued update out of a gnmic get response."""
    if not isinstance(payload, list):
        return {}
    for entry in payload:
        for update in entry.get("updates", []):
            values = update.get("values", {})
            for v in values.values():
                if isinstance(v, dict) and v:
                    return {str(k): str(val) for k, val in v.items()}
    return {}


# ---------------------------------------------------------------------------
# Phases
# ---------------------------------------------------------------------------


def phase_health(args: argparse.Namespace, label: str) -> float:
    """Single COUNTERS_PORT_NAME_MAP Get; return elapsed_s (-1 on failure)."""
    elapsed, payload, stderr = gnmic_get(args, "COUNTERS_DB", "COUNTERS_PORT_NAME_MAP")
    if payload is None:
        print(f"  [{label}] FAILED in {elapsed:.2f}s: {stderr[:200]}")
        return -1.0
    ports = extract_map(payload)
    print(f"  [{label}] OK in {elapsed:.2f}s — {len(ports)} ports resolved")
    return elapsed


def phase_discover(args: argparse.Namespace) -> dict[str, dict[str, str]]:
    maps_to_try = [
        "COUNTERS_QUEUE_NAME_MAP",
        "COUNTERS_QUEUE_TYPE_MAP",
        "COUNTERS_BUFFER_POOL_NAME_MAP",
        "COUNTERS_PG_NAME_MAP",
    ]
    out: dict[str, dict[str, str]] = {}
    for name in maps_to_try:
        elapsed, payload, stderr = gnmic_get(args, "COUNTERS_DB", name)
        if payload is None:
            print(f"  {name:32s} MISSING ({elapsed:.2f}s): {stderr[:120]}")
            continue
        entries = extract_map(payload)
        if not entries:
            print(f"  {name:32s} EMPTY  ({elapsed:.2f}s)")
            continue
        sample = list(entries.items())[:3]
        print(f"  {name:32s} OK     ({elapsed:.2f}s) — {len(entries)} entries")
        for k, v in sample:
            print(f"    {k} -> {v}")
        out[name] = entries
    return out


def phase_snapshot(args: argparse.Namespace, queue_map: dict[str, str]) -> None:
    if not queue_map:
        print("  SKIP — no queue OIDs to inspect")
        return
    first_key, first_oid = next(iter(queue_map.items()))
    elapsed, payload, stderr = gnmic_get(args, "COUNTERS_DB", f"COUNTERS/{first_oid}")
    if payload is None:
        print(f"  FAILED in {elapsed:.2f}s on {first_key}={first_oid}: {stderr[:200]}")
        return
    leaves = sorted(extract_map(payload).keys())
    print(f"  OK in {elapsed:.2f}s — OID {first_oid} ({first_key}) has {len(leaves)} counters")
    for n in leaves:
        print(f"    * {n}")


def _select_subscribe_paths(
    profile: str, maps: dict[str, dict[str, str]], limit: int | None
) -> list[str]:
    counter_filters = PROFILES[profile]

    queue_oids = sorted(set(maps.get("COUNTERS_QUEUE_NAME_MAP", {}).values()))
    pool_oids = sorted(set(maps.get("COUNTERS_BUFFER_POOL_NAME_MAP", {}).values()))
    pg_oids = sorted(set(maps.get("COUNTERS_PG_NAME_MAP", {}).values()))

    if limit:
        queue_oids = queue_oids[:limit]
        pool_oids = pool_oids[:limit]
        pg_oids = pg_oids[:limit]

    if profile == "watermark":
        return [f"COUNTERS/{o}/{counter_filters[0]}" for o in queue_oids]
    if profile == "queue-all":
        return [f"COUNTERS/{o}" for o in queue_oids]
    if profile == "queue+buffer":
        return (
            [f"COUNTERS/{o}" for o in queue_oids]
            + [f"COUNTERS/{o}" for o in pool_oids]
            + [f"COUNTERS/{o}" for o in pg_oids]
        )
    raise ValueError(f"unknown profile {profile!r}")


def phase_subscribe(
    args: argparse.Namespace, maps: dict[str, dict[str, str]], duration: int
) -> None:
    paths = _select_subscribe_paths(args.profile, maps, args.limit_oids)
    if not paths:
        print("  SKIP — no paths to subscribe to (no OIDs discovered)")
        return
    print(f"  profile={args.profile}  paths={len(paths)}  duration={duration}s")
    print(f"  first path: {paths[0]}")
    if len(paths) > 1:
        print(f"  last path:  {paths[-1]}")

    cmd = gnmic_base(args) + [
        "subscribe",
        "--target",
        "COUNTERS_DB",
        "--mode",
        "stream",
        "--stream-mode",
        "sample",
        "--sample-interval",
        f"{args.sample_interval}s",
        "--format",
        "event",
    ]
    for p in paths:
        cmd += ["--path", p]

    stdout_path = OUT_DIR / "probe-sonic-stdout.txt"
    stderr_path = OUT_DIR / "probe-sonic-stderr.txt"

    print(f"  starting gnmic (output → {stdout_path}, {stderr_path}) ...")
    start = time.monotonic()
    proc = subprocess.Popen(
        cmd,
        stdout=open(stdout_path, "wb"),
        stderr=open(stderr_path, "wb"),
    )
    try:
        proc.wait(timeout=duration)
        elapsed = time.monotonic() - start
        print(f"  gnmic exited early after {elapsed:.1f}s with rc={proc.returncode}")
    except subprocess.TimeoutExpired:
        elapsed = time.monotonic() - start
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        print(f"  ran ~{elapsed:.1f}s, terminated cleanly")

    # Parse captured stdout
    stdout = stdout_path.read_text(errors="replace")
    stderr = stderr_path.read_text(errors="replace")

    value_keys: Counter = Counter()
    events_parsed = 0
    decoder = json.JSONDecoder()
    idx = 0
    while idx < len(stdout):
        while idx < len(stdout) and stdout[idx] in " \t\r\n":
            idx += 1
        if idx >= len(stdout):
            break
        try:
            obj, end = decoder.raw_decode(stdout, idx)
        except json.JSONDecodeError:
            idx += 1
            continue
        idx = end
        items = obj if isinstance(obj, list) else [obj]
        for event in items:
            if not isinstance(event, dict):
                continue
            events_parsed += 1
            for k in event.get("values") or {}:
                value_keys[k] += 1

    print(f"  events: {events_parsed}  unique value-keys: {len(value_keys)}")
    if value_keys:
        # Per-counter family aggregation — strip oid:0x... so we summarize by leaf name
        family: Counter = Counter()
        for k, n in value_keys.items():
            stem = re.sub(r"oid:0x[0-9a-f]+", "oid:*", k)
            family[stem] += n
        print("  top counter families:")
        for k, n in family.most_common(10):
            print(f"    {n:6d}  {k}")

    bad_signals = []
    for sig in ("disposed", "rpc error", "context deadline exceeded", "connection refused"):
        if sig in stderr.lower():
            bad_signals.append(sig)
    if bad_signals:
        print(
            f"  ⚠ stderr contains: {bad_signals} — likely server-side trouble; inspect {stderr_path}"
        )
    else:
        print("  no obvious stream-disposal signals in stderr")


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--host", required=True, help="switch management address")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--username", default=DEFAULT_USER)
    ap.add_argument("--password", default=DEFAULT_PASS)
    ap.add_argument("--client-cert", required=True, help="mTLS client certificate")
    ap.add_argument("--client-key", required=True, help="mTLS client key")
    ap.add_argument(
        "--profile",
        choices=list(PROFILES),
        default="watermark",
        help="which counter leaves to subscribe to (default: watermark only, ~256 paths)",
    )
    ap.add_argument("--duration", type=int, default=60, help="subscribe phase duration (s)")
    ap.add_argument("--sample-interval", type=int, default=10, help="subscribe sample-interval (s)")
    ap.add_argument(
        "--limit-oids",
        type=int,
        default=None,
        help="cap OIDs subscribed (use 1-8 for narrow first runs)",
    )
    ap.add_argument(
        "--skip-subscribe",
        action="store_true",
        help="run phases 0-2 only — no subscribe stream",
    )
    args = ap.parse_args()

    if not Path(os.path.expanduser(args.client_cert)).exists():
        print(f"ERROR: client cert not found: {args.client_cert}", file=sys.stderr)
        return 1

    print(f"Target: {args.host}:{args.port}  profile={args.profile}  duration={args.duration}s")

    print("\n=== Phase 0: pre-flight health ===")
    if phase_health(args, "pre ") < 0:
        print("Aborting — switch unreachable before any test traffic.")
        return 1

    print("\n=== Phase 1: discover COUNTERS_DB name maps ===")
    maps = phase_discover(args)

    print("\n=== Phase 2: snapshot one queue OID ===")
    phase_snapshot(args, maps.get("COUNTERS_QUEUE_NAME_MAP", {}))

    if args.skip_subscribe:
        print("\nSkipping subscribe phase (--skip-subscribe).")
        return 0

    print("\n=== Phase 3: subscribe stream ===")
    phase_subscribe(args, maps, args.duration)

    print("\n=== Phase 4: post-flight health (immediate / +10s / +60s) ===")
    waits = [(0, "immediate"), (10, "+10s"), (50, "+60s")]
    for wait, label in waits:
        if wait:
            time.sleep(wait)
        phase_health(args, f"post {label}")

    print(
        "\nDone. If any post-flight phase failed/slowed, the subscribe likely "
        "hit the known SONiC failure: the stream goes silent, then the gNMI "
        "server refuses connections until its watchdog restarts it minutes later."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
