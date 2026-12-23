"""
CLI entry point for FabricGym.

Allows running via: python -m fabricgym

Checks environment BEFORE importing dependencies.
"""

import shutil
import sys


# Check environment before importing anything (dependencies might not be installed)
def check_environment_early():
    """Check if in venv and warn if not, before importing dependencies."""
    # Check if in virtualenv
    in_venv = hasattr(sys, "real_prefix") or (
        hasattr(sys, "base_prefix") and sys.base_prefix != sys.prefix
    )

    if not in_venv:
        print("⚠️  Not running in virtual environment!", file=sys.stderr)
        print("   Dependencies may not be installed.\n", file=sys.stderr)

        # Check if uv is available
        if shutil.which("uv"):
            print("   Quick fix with uv:", file=sys.stderr)
            print("     uv sync           # Create venv + install deps", file=sys.stderr)
            print("     bin/fabricgym   # Run in venv automatically\n", file=sys.stderr)
        else:
            print("   Install uv (fast package manager):", file=sys.stderr)
            print("     brew install uv   # macOS", file=sys.stderr)
            print("     # or: curl -LsSf https://astral.sh/uv/install.sh | sh\n", file=sys.stderr)
            print("   Then setup:", file=sys.stderr)
            print("     uv sync", file=sys.stderr)
            print("     bin/fabricgym\n", file=sys.stderr)


# Check environment first
check_environment_early()

# Now safe to import (will fail with helpful message above if deps missing)
try:
    from fabricgym._cli.main import main
except ImportError as e:
    print(f"✗ Import failed: {e}", file=sys.stderr)
    print("\nRun 'uv sync' to install dependencies.", file=sys.stderr)
    sys.exit(1)

if __name__ == "__main__":
    main()
