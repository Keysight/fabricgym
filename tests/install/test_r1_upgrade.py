"""Route 1, upgrade and downgrade: the refresh by hash, then the older wheel refused (docs/site/contributing/design/installation.md#versions)."""

from __future__ import annotations

from pathlib import PurePosixPath

import yaml

from ._build import EDITED_FILE, UPGRADED_FILE
from ._checks import HOME, assert_found
from ._container import Container
from .conftest import UpgradeWheel, Wheels


def test_upgrade_refreshes_then_the_older_wheel_is_refused(
    installed: Container, wheels: Wheels, upgrade_wheel: UpgradeWheel
) -> None:
    installed.ok("fabricgym setup --non-interactive")
    installed.ok(f"echo '# mine' >> ~/fabricgym/{EDITED_FILE}")
    mine = installed.read(f"~/fabricgym/{EDITED_FILE}")
    installed.install(upgrade_wheel.name)

    # docs/site/contributing/design/installation.md#versions (the refresh is printed once, to standard error);
    # configuration.md, "The shipped files are copies": the two documented lines.
    r = installed.ok("cd /tmp && fabricgym results list")
    errors = r.err.splitlines()
    assert (
        "NOTICE: refreshed the workspace's shipped files: 0 added, 1 updated, 0 removed" in errors
    ), r.err
    kept = (
        f"NOTICE: kept your changed {EDITED_FILE}; the shipped version is beside it as "
        f"{PurePosixPath(EDITED_FILE).name}.shipped"
    )
    assert kept in errors, r.err
    assert installed.read(f"~/fabricgym/{UPGRADED_FILE}") == upgrade_wheel.upgraded_text
    assert installed.read(f"~/fabricgym/{EDITED_FILE}") == mine
    assert installed.read(f"~/fabricgym/{EDITED_FILE}.shipped") == upgrade_wheel.edited_text
    tracking = yaml.safe_load(installed.read("~/.fabricgym/fabricgym.yaml"))
    assert tracking["fabricgym"]["version"] == upgrade_wheel.version

    # The older wheel is refused, so the final checks run on the upgraded one.
    assert_found(
        installed,
        version=upgrade_wheel.version,
        bootstrap=f"{HOME}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="home",
    )

    installed.install(wheels.core, flags="--force-reinstall --no-deps")
    old = installed.run("cd /tmp && fabricgym results list")
    assert old.code == 1
    assert old.err.strip() == (
        f"This installation was set up by fabricgym {upgrade_wheel.version}; "
        f"this is {wheels.version}. Upgrade fabricgym, or use another installation."
    )
