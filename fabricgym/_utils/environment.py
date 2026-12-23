"""
Environment detection and validation.

Checks if running in proper environment (uv venv) and provides helpful warnings.
"""

import shutil
import sys


def is_in_virtualenv() -> bool:
    """Check if running inside a virtual environment."""
    return hasattr(sys, "real_prefix") or (
        hasattr(sys, "base_prefix") and sys.base_prefix != sys.prefix
    )


def is_uv_available() -> bool:
    """Check if uv is installed and available."""
    return shutil.which("uv") is not None


def check_environment() -> tuple[bool, list[str]]:
    """
    Check if environment is properly set up.

    Returns:
        Tuple of (is_ok: bool, warnings: list[str])
    """
    warnings = []

    # Check if in venv
    if not is_in_virtualenv():
        warnings.append(
            "⚠️  Not running in virtual environment!\n   This may cause dependency conflicts.\n"
        )

        # Check if uv is available
        if is_uv_available():
            warnings.append(
                "   Quick fix with uv:\n"
                "     uv sync           # Create venv + install deps\n"
                "     bin/fabricgym   # Run in venv automatically\n"
            )
        else:
            warnings.append(
                "   Install uv (fast package manager):\n"
                "     brew install uv   # macOS\n"
                "     # or: curl -LsSf https://astral.sh/uv/install.sh | sh\n"
                "\n"
                "   Then setup:\n"
                "     uv sync\n"
                "     bin/fabricgym\n"
            )

    # All checks passed
    is_ok = len(warnings) == 0
    return is_ok, warnings


def warn_if_needed() -> None:
    """Print warnings if environment is not properly set up."""
    is_ok, warnings = check_environment()

    if not is_ok:
        for warning in warnings:
            print(warning, file=sys.stderr)
