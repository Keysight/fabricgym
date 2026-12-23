# fabricgym-docs

Builds the FabricGym documentation site from FabricGym's public API and the plugins installed alongside it: it reads docstrings and entry points, renders generated pages, stages them with the hand-written docs, and hands the result to md2html.

It is a development tool and is never shipped with `fabricgym`: it adds no command to the `fabricgym` CLI and nothing to the wheel. It expects `fabricgym` in the same environment. Run it with `just docs::site`.
