"""SONiC ECN marking: read, set and restore which WRED profile a queue uses.

A queue's marking is its `wred_profile` field on `QUEUE|<port>|<q>` in
CONFIG_DB. "Mark all" points the queue at `WRED_FABRICGYM_MARK_ALL`, a profile
whose thresholds are 0 with drop probability 100 and ECN on, so every ECN-capable
packet is marked and none is dropped. Nothing is saved to the startup config, so
a reboot clears it.

Each write is one device command (one round trip for any number of ports).
"""

from __future__ import annotations

import re
import shlex
from typing import TYPE_CHECKING, Any

from fabricgym.sonic.reads import check_ports, run

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fabricgym.fabric import EcnMarking, NodeSession

MARK_ALL_PROFILE = "WRED_FABRICGYM_MARK_ALL"

# Field names are the ones `qos._WRED` writes for the lossless profiles.
MARK_ALL_FIELDS: dict[str, str] = {
    "ecn": "ecn_all",
    **{f"{c}_{k}_threshold": "0" for c in ("green", "yellow", "red") for k in ("min", "max")},
    **{f"{c}_drop_probability": "100" for c in ("green", "yellow", "red")},
    **{f"wred_{c}_enable": "true" for c in ("green", "yellow", "red")},
}

_CLI = "sonic-db-cli CONFIG_DB"
# A profile name as CONFIG_DB stores it: plain, or (older images) the bracketed
# table reference `[WRED_PROFILE|NAME]`. Restore writes back the string read.
_PROFILE_NAME = re.compile(
    r"^(?:[A-Za-z0-9][A-Za-z0-9_.-]*|\[[A-Za-z0-9_]+\|[A-Za-z0-9][A-Za-z0-9_.-]*\])$"
)


# Deletes the mark-all profile (ARGV[1]) unless a QUEUE entry still names it,
# plain or bracketed; prints 1 when it deleted, 0 otherwise. One script, so
# the check and the delete are atomic and one process does the whole scan.
_DROP_UNUSED_LUA = (
    'local p=ARGV[1] local b="[WRED_PROFILE|"..p.."]" '
    'for _,k in ipairs(redis.call("KEYS","QUEUE|*")) do '
    'local v=redis.call("HGET",k,"wred_profile") '
    "if v==p or v==b then return 0 end end "
    'return redis.call("DEL","WRED_PROFILE|"..p)'
)


# Reads each port's (ARGV[2..]) wred_profile on queue ARGV[1], one line each
# (empty for none), then lists every QUEUE key naming a port list or a queue
# range, which may cover a queue the per-queue key does not show.
_READ_LUA = (
    "local q=ARGV[1] local r={} "
    'for i=2,#ARGV do table.insert(r,redis.call("HGET","QUEUE|"..ARGV[i].."|"..q,"wred_profile") or "") end '
    'for _,k in ipairs(redis.call("KEYS","QUEUE|*")) do '
    'if string.find(k,",",1,true) or string.find(k,"-",1,true) then table.insert(r,k) end end '
    "return r"
)


def _covers(key: str, port: str, queue: int) -> bool:
    """Whether a `QUEUE|<ports>|<queues>` key with a list or range covers port and queue.

    A queue part that does not parse counts as covering: the read cannot tell.
    """
    ports, sep, queues = key.removeprefix("QUEUE|").rpartition("|")
    plain = "," not in ports and "," not in queues and "-" not in queues
    if not sep or plain or port not in ports.split(","):
        return False
    for item in queues.split(","):
        low, dash, high = item.partition("-")
        try:
            first = int(low)
            last = int(high) if dash else first
        except ValueError:
            return True
        if first <= queue <= last:
            return True
    return False


def _queue_key(port: str, queue: int) -> str:
    return f"QUEUE|{port}|{int(queue)}"


def _q(text: str) -> str:
    return shlex.quote(text)


def ecn_marking(session: NodeSession, ports: list[str], queue: int) -> dict[str, EcnMarking | None]:
    """Each port's `wred_profile` on *queue* as `{"wred_profile": name}`, None when it has none.

    One CONFIG_DB script reads every port. Refused (ValueError naming the
    port, the queue and the key) when a `QUEUE` key with a port list or a
    queue range, such as `QUEUE|Ethernet0|3-4`, covers a port's queue: the
    queue's marking lives there, and setting and restoring a per-queue key
    beside it could unbind the queue's scheduler and WRED profile.
    """
    check_ports(ports)
    command = f"{_CLI} EVAL '{_READ_LUA}' 0 {int(queue)} {' '.join(ports)}"
    lines = run(session, command).split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) < len(ports):
        raise RuntimeError(f"no ECN marking answer for {', '.join(ports[len(lines) :])}")
    for key in (line.strip() for line in lines[len(ports) :]):
        for port in ports:
            if key and _covers(key, port, queue):
                raise ValueError(
                    f"{port} queue {queue} is configured by {key}, which names a port list "
                    "or a queue range; ECN marking changes only a per-queue QUEUE key"
                )
    found: dict[str, EcnMarking | None] = {}
    for port, line in zip(ports, lines, strict=False):
        name = line.strip()
        if name and not _PROFILE_NAME.match(name):
            raise ValueError(f"{port} queue {queue} has an unusable profile name: {name!r}")
        found[port] = {"wred_profile": name} if name else None
    return found


def set_ecn_mark_all(session: NodeSession, ports: list[str], queue: int) -> None:
    """Create the mark-all profile if absent, then point *queue* of each port at it."""
    check_ports(ports)
    key = f"WRED_PROFILE|{MARK_ALL_PROFILE}"
    pairs = " ".join(f"{k} {v}" for k, v in MARK_ALL_FIELDS.items())
    steps = [f"{{ {_CLI} EXISTS {_q(key)} | grep -qx 1 || {_CLI} HSET {_q(key)} {pairs}; }}"]
    steps += [
        f"{_CLI} HSET {_q(_queue_key(p, queue))} wred_profile {MARK_ALL_PROFILE}" for p in ports
    ]
    run(session, " && ".join(steps))


def restore_ecn_marking(
    session: NodeSession,
    ports: list[str],
    queue: int,
    prior: Mapping[str, EcnMarking | None],
) -> None:
    """Put each port's queue back as *prior* recorded it, then drop the mark-all profile if unused.

    A port whose prior is None has its `wred_profile` field removed. The profile
    is deleted only when no `QUEUE` entry references it after the writes, so
    ports still marked keep it: one Lua script checks every `QUEUE` entry and
    deletes in the same step, so a concurrent set cannot slip between, and a
    failed check deletes nothing. Safe to repeat, and safe when the profile is
    already gone or the queues were never repointed. Removing the field emptied
    the entry on SONiC 202511, and orchagent then unbound the queue's WRED
    profile; an entry that keeps other fields is left to the hardware gate.
    """
    check_ports(ports)
    absent = [p for p in ports if p not in prior]
    if absent:
        raise ValueError(f"no prior ECN marking recorded for {', '.join(absent)}")
    steps: list[str] = []
    for p in ports:
        entry: Any = prior[p]
        key = _q(_queue_key(p, queue))
        if entry is None:
            steps.append(f"{_CLI} HDEL {key} wred_profile")
            continue
        name = entry.get("wred_profile") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not _PROFILE_NAME.match(name):
            raise ValueError(f"prior for {p} has no usable profile name: {entry!r}")
        steps.append(f"{_CLI} HSET {key} wred_profile {_q(name)}")
    steps.append(f"{_CLI} EVAL '{_DROP_UNUSED_LUA}' 0 {MARK_ALL_PROFILE}")
    run(session, " && ".join(steps))
