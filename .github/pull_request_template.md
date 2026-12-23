## What and why

<!-- What this changes, and the problem it solves. Link the issue: "Fixes #123". -->

## Breaking changes

<!-- "None", or what a user, plugin or stored run directory has to change. A changed
BoundTopology/BoundNode field changes the content hash: say so here. -->

## Checklist

- [ ] `just check` passes locally.
- [ ] If this touches docs, docstrings or the public API: `just check-ci` and `just docs::test` pass.
- [ ] Every new public name has a docstring with a one-line summary and a `Since:` line
      (and, for a new namespace, entry-point group or CLI command, an entry in `fabricgym/_api_meta.py`).
- [ ] If a model with a JSON schema changed: ran `just gen-schemas` and committed the result.
- [ ] If a golden changed: regenerated it with `FABRICGYM_UPDATE_GOLDEN=1`, re-ran without it,
      and reviewed the diff (the change is explained above).
- [ ] Commit messages follow Conventional Commits (`feat:`, `fix(scope):`, `docs:` ...).
- [ ] A user-visible limitation this introduces or removes is reflected in the docs.

## Testing

<!-- Tick what you ran. For anything you could not run, say why
(no Docker, no lab hardware, macOS only, ...). Reviewers rely on this. -->

- [ ] Unit (`just test-unit` or `just check`)
- [ ] Integration (`just test-integration`)
- [ ] Containerlab suite (`just test-clab`, needs Docker)
- [ ] Install tier (`just test-install`, needs Docker)
- [ ] On lab hardware (physical switches, chassis, GPUs): which, and what was run

Could not run:

<!-- e.g. "test-clab: no Docker on this machine", "physical deploy: no switches". -->
