"""The FabricGym documentation site generator: collect, render, stage, build."""

import logging

# griffe logs a warning for every annotation it cannot resolve, which in a
# package this size is noise; the gates in check.py are the diagnostics.
logging.getLogger("griffe").setLevel(logging.ERROR)
