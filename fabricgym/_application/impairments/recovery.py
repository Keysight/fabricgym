"""Undo impairments a dead run left behind."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Optional

from fabricgym._application.impairments.ledger import (
    Ledger,
    LedgerCorruptError,
    OwnerState,
    owner_state,
)
from fabricgym._application.impairments.manager import ImpairmentError

if TYPE_CHECKING:
    from fabricgym._application.impairments.ledger import Owner
    from fabricgym._config.fabric_paths import FabricPaths
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.impairments.registry import ImpairmentRegistry


def find_ledgers(paths: "FabricPaths") -> list[Ledger]:
    found: list[Ledger] = []
    for h in paths.hierarchies:
        d = h.fabric_dir / "impairments"
        if d.is_dir():
            found.extend(Ledger(h.fabric_dir, f.stem) for f in sorted(d.glob("*.yaml")))
    return found


def fabric_ledgers(paths: "FabricPaths", fabric_name: str) -> list[Ledger]:
    """``fabric/impairments/<fabric_name>.yaml`` in every configured hierarchy.

    What the dangling-entry preflight reads. A run writes one of these (the
    hierarchy of its topology file on the CLI, the lab-dir write target in
    ``trials.run()``), but the two surfaces can pick different hierarchies for
    the same fabric, so an entry in any of them blocks the run.
    """
    return [Ledger(h.fabric_dir, fabric_name) for h in paths.hierarchies]


def recover(
    ledger: Ledger,
    registry: "ImpairmentRegistry",
    *,
    force: bool = False,
    credential_store: "Optional[CredentialStore]" = None,
    state_of: "Callable[[Owner], OwnerState]" = owner_state,
) -> list[str]:
    """Restore and verify every entry not held by a live run, then clear it."""
    try:
        entries = ledger.entries()
    except LedgerCorruptError as exc:
        raise ImpairmentError(str(exc)) from exc
    done: list[str] = []
    for entry in entries:
        state = state_of(entry.owner)
        if state == "live":
            raise ImpairmentError(
                f"impairment '{entry.name}' is held by a live run ({entry.owner.run_id}, pid "
                f"{entry.owner.pid}); let it finish"
            )
        if state == "other_host" and not force:
            raise ImpairmentError(
                f"impairment '{entry.name}' is owned by host {entry.owner.host}, whose liveness "
                f"can't be checked from here; confirm that run is gone, then pass --force"
            )
        try:
            adapter = registry.get(entry.kind).from_restore_spec(
                entry.restore_spec, credential_store
            )
            adapter.restore()
            adapter.verify()
        except Exception as exc:
            raise ImpairmentError(
                f"recovering '{entry.name}' failed: {exc}. Fix the target by hand, then run "
                f"fabricgym impairments forget {ledger.fabric_name} {entry.name}"
            ) from exc
        ledger.remove(entry.name)
        done.append(entry.name)
    return done


def forget(ledger: Ledger, name: str) -> None:
    if not any(e.name == name for e in ledger.entries()):
        raise KeyError(f"no impairment '{name}' in {ledger.path}")
    ledger.remove(name)
