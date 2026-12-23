"""SONiC counter polling: the FLEX_COUNTER_TABLE entries deploy writes.

`counterpoll <group> interval N` writes `POLL_INTERVAL` and
`counterpoll <group> enable` writes `FLEX_COUNTER_STATUS` on one
FLEX_COUNTER_TABLE entry per group; flex-counter orchestration applies a
change at runtime. Deploy writes the same two fields, per group the spec
sets, so `counterpoll show` (`reads.counter_poll_intervals`) reads them back.

Flex-counter orchestration applies only what a SET carries. An HDEL of
`POLL_INTERVAL` or `FLEX_COUNTER_STATUS`, or a DEL of the whole entry, leaves
the running group as it was until a config reload (seen on
SONiC.202511.1047064-a81e82247: FLEX_COUNTER_DB kept deploy's interval, while
`counterpoll show` printed the default). So removing a field or an entry
never stops or resets polling. For each owned field an entry lacks, the live
read journals the value FLEX_COUNTER_DB had in effect (`<field>@in_effect`),
and cleanup writes that value back before it removes the field: CONFIG_DB
returns to the baseline and the running group to what it was before deploy.
Only a value FLEX_COUNTER_DB held is journaled: for a group or field it
lacks, cleanup just removes the field and warns, leaving polling as deploy
set it rather than writing a guess (which could switch a running group off).
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fabricgym.fabric import DesiredCounterPoll

TABLE = "FLEX_COUNTER_TABLE"

# DesiredCounterPoll field -> FLEX_COUNTER_TABLE entry.
GROUP_KEYS = MappingProxyType(
    {
        "port_ms": "PORT",
        "queue_watermark_ms": "QUEUE_WATERMARK",
        "pg_watermark_ms": "PG_WATERMARK",
    }
)

# The only fields deploy writes; the live read, owned keys and attestation are
# scoped to them (an entry can carry others, such as FLEX_COUNTER_DELAY_STATUS).
OWNED_FIELDS = ("POLL_INTERVAL", "FLEX_COUNTER_STATUS")

# Inclusive intervals in ms, as sonic-utilities' `counterpoll` command accepts
# them (counterpoll/main.py, the `click.IntRange` on each group's `interval`
# argument): `port` and `queue` 100-30000, `watermark` 1000-60000. Written from
# memory of that source, then confirmed on SONiC.202511.1047064-a81e82247
# (sonic-vs): the image's counterpoll/main.py has those IntRanges and the
# command rejects 99 and 60001; its `--help` does not print the range.
# `counterpoll watermark interval` sets
# the queue, PG and buffer-pool watermark groups together; deploy sets each
# group's entry on its own, within the same range.
RANGES_MS = MappingProxyType(
    {
        "port_ms": (100, 30000),
        "queue_watermark_ms": (1000, 60000),
        "pg_watermark_ms": (1000, 60000),
    }
)


# FLEX_COUNTER_TABLE entry -> the FLEX_COUNTER_DB group orchagent runs for it,
# keyed `FLEX_COUNTER_GROUP_TABLE:<group>` (PORT_STAT_COUNTER seen on the image
# above; the watermark names are swss's group constants).
FLEX_GROUPS = MappingProxyType(
    {
        "PORT": "PORT_STAT_COUNTER",
        "QUEUE_WATERMARK": "QUEUE_WATERMARK_STAT_COUNTER",
        "PG_WATERMARK": "PG_WATERMARK_STAT_COUNTER",
    }
)

IN_EFFECT = "@in_effect"
"""Suffix of a journaled field CONFIG_DB lacked: its value is FLEX_COUNTER_DB's."""

# One Lua script reads every asked group on three consecutive lines: whether
# the group key exists (1/0), then its POLL_INTERVAL and FLEX_COUNTER_STATUS,
# an empty line for a missing one.
_IN_EFFECT_LUA = (
    "local r={} for _,g in ipairs(ARGV) do "
    'local k="FLEX_COUNTER_GROUP_TABLE:"..g '
    'table.insert(r,redis.call("EXISTS",k)) '
    'table.insert(r,redis.call("HGET",k,"POLL_INTERVAL") or "") '
    'table.insert(r,redis.call("HGET",k,"FLEX_COUNTER_STATUS") or "") '
    "end return r"
)


def lacking(config_db: dict[str, Any], desired: DesiredCounterPoll) -> list[str]:
    """The entries `desired` sets whose CONFIG_DB entry lacks an owned field (or is absent)."""
    table = config_db.get(TABLE, {})
    return [
        key.partition("|")[2]
        for key in overlay_for(desired)
        if not set(OWNED_FIELDS) <= set(table.get(key.partition("|")[2]) or {})
    ]


def in_effect_command(entries: list[str]) -> str:
    """One FLEX_COUNTER_DB read of what `entries`' groups run with now."""
    groups = " ".join(FLEX_GROUPS[entry] for entry in entries)
    return f"sonic-db-cli FLEX_COUNTER_DB EVAL '{_IN_EFFECT_LUA}' 0 {groups}"


def parse_in_effect(text: str, entries: list[str]) -> dict[str, dict[str, str]]:
    """The read's lines -> {entry: {field: value}}, only the values FLEX_COUNTER_DB holds.

    A group the read did not find is left out, and a field it lacks is left
    out of its group: nothing is guessed, so cleanup never writes a running
    state it did not see (it removes such a field, as before deploy)."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) != 3 * len(entries):
        raise ValueError(
            f"FLEX_COUNTER_DB read printed {len(lines)} lines for {len(entries)} groups: "
            f"{text[:200]!r}"
        )
    found: dict[str, dict[str, str]] = {}
    for i, entry in enumerate(entries):
        exists, *values = (v.strip() for v in lines[3 * i : 3 * i + 3])
        if exists not in ("0", "1"):
            raise ValueError(f"FLEX_COUNTER_DB read: {FLEX_GROUPS[entry]} exists={exists!r}")
        if exists == "1":
            found[entry] = {f: v for f, v in zip(OWNED_FIELDS, values, strict=True) if v}
    return found


def with_in_effect(fields: dict[str, object] | None, in_effect: dict[str, str]) -> dict[str, str]:
    """The owned fields of an entry (None: absent), plus `<field>@in_effect` for each it
    lacks that FLEX_COUNTER_DB had a value for."""
    owned = owned_fields(fields or {})
    owned.update(
        {f + IN_EFFECT: in_effect[f] for f in OWNED_FIELDS if f not in owned and f in in_effect}
    )
    return owned


def split_in_effect(journaled: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """A journaled entry -> (its CONFIG_DB fields, what was in effect for the ones it lacked)."""
    config = {k: v for k, v in journaled.items() if not k.endswith(IN_EFFECT)}
    in_effect = {
        k.removesuffix(IN_EFFECT): v for k, v in journaled.items() if k.endswith(IN_EFFECT)
    }
    return config, in_effect


def flat_key(group_field: str) -> str:
    """The flat ``FLEX_COUNTER_TABLE|<entry>`` key for a DesiredCounterPoll field."""
    return f"{TABLE}|{GROUP_KEYS[group_field]}"


def overlay_for(desired: DesiredCounterPoll) -> dict[str, dict[str, str]]:
    """The entries deploy writes for `desired`: only the groups it sets."""
    overlay: dict[str, dict[str, str]] = {}
    for group_field in GROUP_KEYS:
        interval = getattr(desired, group_field)
        if interval is not None:
            overlay[flat_key(group_field)] = {
                "POLL_INTERVAL": str(interval),
                "FLEX_COUNTER_STATUS": "enable",
            }
    return overlay


def owned_fields(fields: dict[str, object]) -> dict[str, str]:
    """`fields` cut down to the ones deploy writes."""
    return {k: str(v) for k, v in fields.items() if k in OWNED_FIELDS}
