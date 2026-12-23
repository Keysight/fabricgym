"""FabricGym CLI banner display."""

from rich.align import Align
from rich.console import Console, Group
from rich.panel import Panel
from rich.text import Text

from fabricgym._version import __version__

_BANNER_ART = """\
███████  █████  ██████  ██████  ██  ██████  ██████  ██    ██ ███    ███
██      ██   ██ ██   ██ ██   ██ ██ ██      ██        ██  ██  ████  ████
█████   ███████ ██████  ██████  ██ ██      ██   ███   ████   ██ ████ ██
██      ██   ██ ██   ██ ██   ██ ██ ██      ██    ██    ██    ██  ██  ██
██      ██   ██ ██████  ██   ██ ██  ██████  ██████     ██    ██      ██"""

_console = Console()


def print_banner() -> None:
    art = Align.center(Text(_BANNER_ART, style="bold cyan"))
    tag = Align.center(
        Text(
            f"Data Center Network Benchmarking Framework  ·  v{__version__}",
            style="dim cyan",
        )
    )
    _console.print(
        Panel(
            Group(art, tag),
            border_style="cyan",
            padding=(0, 2),
        )
    )
