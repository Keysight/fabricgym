"""A run SIGKILLed while holding an impairment blocks the next run until recovered."""

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]

SCRIPT = textwrap.dedent("""
    import sys, time
    from pathlib import Path
    from fabricgym import trials
    from fabricgym._domain.impairments.registry import default_registry
    from fabricgym._domain.impairments.spec import ImpairmentSpec
    from tests.impairment_fakes import FakeImpairment, fake_definition
    from tests.unit.application.helpers import minimal_deployed

    marker = Path(sys.argv[1])
    class Marking(FakeImpairment):
        def inject(self):
            marker.write_text("down"); return super().inject()
        def restore(self):
            marker.write_text("up"); return super().restore()
    store = {}
    defn = fake_definition(adapters=store)
    defn.adapter_factory = lambda spec, c: store.setdefault("a", Marking(dict(spec.target)))
    defn.from_restore_spec = lambda s, _c=None: Marking(s["target"])
    default_registry.discover_plugins = lambda: None
    default_registry.register(defn)
    mode = sys.argv[2]
    if mode == "hold":
        trials.run(lambda: (time.sleep(60), {"jct_seconds": 1})[1], topology=minimal_deployed("t1"),
                   repetitions=1, lab_dir=Path(sys.argv[3]),
                   impairments=[ImpairmentSpec(name="a", kind="fake", target={"id": "a"},
                     trigger={"anchor": {"kind": "trial_start"}, "tolerance": 1})])
    elif mode == "run":
        trials.run(lambda: {"jct_seconds": 0.01}, topology=minimal_deployed("t1"),
                   repetitions=1, lab_dir=Path(sys.argv[3]))
    elif mode == "recover":
        from fabricgym._application.impairments.ledger import Ledger
        from fabricgym._application.impairments.recovery import recover
        print(recover(Ledger(Path(sys.argv[3]) / "fabric", "t1"), default_registry))
""")


def _env() -> dict[str, str]:
    """The child's environment: it inherits the test's installation (FABRICGYM_BOOTSTRAP_DIR)."""
    env = {k: v for k, v in os.environ.items() if k != "FORCE_COLOR"}
    return {**env, "PYTHONPATH": str(REPO)}


def _py(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", SCRIPT, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        env=_env(),
        timeout=120,
    )


def test_sigkill_then_block_then_recover(tmp_path):
    from fabricgym._config.installation.api import current

    # The lab is outside the installation's workspace (lab dirs may not nest in it), and
    # the children start in an unrelated directory.
    work = tmp_path / "work"
    lab = tmp_path / "lab-a"
    (lab / "fabric").mkdir(parents=True)
    work.mkdir()
    (current().workspace / "config" / "labs.yaml").write_text(f"lab_dirs:\n  - {lab}\n")
    marker = tmp_path / "link"
    holder = subprocess.Popen(
        [sys.executable, "-c", SCRIPT, str(marker), "hold", str(lab)],
        cwd=work,
        env=_env(),
    )
    ledger = lab / "fabric" / "impairments" / "t1.yaml"
    try:
        deadline = time.monotonic() + 60
        while not (ledger.exists() and marker.exists() and marker.read_text() == "down"):
            assert holder.poll() is None, f"holder exited early (rc={holder.returncode})"
            assert time.monotonic() < deadline, "impairment never applied"
            time.sleep(0.1)
    finally:
        holder.send_signal(signal.SIGKILL)
        holder.wait()
    # SIGKILL ran no restore: the target is still impaired and the ledger says so.
    assert marker.read_text() == "down" and ledger.exists()

    blocked = _py(work, str(marker), "run", str(lab))
    assert blocked.returncode != 0 and "impairments recover t1" in blocked.stderr, blocked.stderr

    recovered = _py(work, str(marker), "recover", str(lab))
    assert recovered.returncode == 0, recovered.stderr
    assert (
        recovered.stdout.strip() == "['a']" and marker.read_text() == "up" and not ledger.exists()
    )

    after = _py(work, str(marker), "run", str(lab))
    assert after.returncode == 0, after.stderr
