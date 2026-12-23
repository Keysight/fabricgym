# FabricGym developer task runner
# Install: brew install just
# Usage:  just --list

mod docs

# Default: show available recipes
default:
    @just --list

# ── Setup ──────────────────────────────────────────────

# Install project dependencies (dev + analysis), keeping workload plugins working
#
# Two separate hazards, hence two steps.
#
# 1. --inexact: leave alone anything in the venv that isn't in this project's
#    lockfile. A workload plugin developed beside core is installed here with
#    `uv pip install -e ../<plugin>`, and core's lockfile has no idea it
#    exists, so a default (exact) sync uninstalls it and anything only it
#    depends on. Symptom: `fabricgym run <its workload>` reports an unknown
#    workload right after a routine setup.
#
# 2. `just plugins`: --inexact is NOT sufficient on its own. protobuf and
#    grpcio ARE in core's lockfile, so the sync still moves them to core's
#    versions even when a plugin pins them exactly. The plugin survives but
#    sits on a combination it does not support. Reinstalling the plugin restores its pins.
#
# Then the clone becomes a portable installation (--portable spells
# --bootstrap-dir . --dir .: <clone>/.fabricgym, workspace the clone itself),
# which bin/fabricgym finds from any directory. Re-running keeps an existing one.
# `just init` is the one step a clone's instructions give: this plus the hooks
# and completion. This recipe never prompts, because the post-checkout hook runs it,
# and on success it prints only the plugins it restored and anything that changed,
# for the same reason. Failures still print. `bin/fabricgym setup verify` shows
# the full report.
setup:
    @uv sync --quiet --inexact --group dev --extra analysis --extra sql
    @just plugins
    @uv run --no-sync fabricgym setup --portable --non-interactive --quiet

# Setup, but prune anything not in the lockfile: the venv ends up matching
# this project exactly, and any workload plugins are gone. Reinstall them
# with `uv pip install -e ../<plugin>` if you need them back.
setup-exact:
    uv sync --group dev --extra analysis --extra sql

# Reinstall the workload plugins already present in this venv, restoring the
# vendored wheels and version pins a sync moved. Only touches plugins that
# are installed and have a sibling checkout -- it never adds a new one, so
# running it on a plugin-free venv is a no-op. Core stays the editable checkout.
# A plugin whose dependencies cannot be resolved here (one that needs a package
# from an index this venv does not use, or pins versions core's own cannot sit
# beside) is installed without them, with a warning: its entry points still
# load, which is all discovery and the docs build need, and running it needs
# its own environment.
plugins:
    #!/usr/bin/env bash
    set -euo pipefail
    found=0
    for p in $(uv pip list --python .venv/bin/python 2>/dev/null | awk '/^fabricgym-/ {print $1}'); do
        [ -d "../$p" ] || continue
        echo "→ restoring $p"
        if ! err=$(uv pip install --quiet --python .venv/bin/python -e "../$p" 2>&1); then
            # uv's cause line says why; its error line is only "No solution found".
            reason=$( { printf '%s\n' "$err" | grep -m1 'cause:' || printf '%s\n' "$err" | grep -m1 'error:' || true; } | sed -E 's/^[[:space:]]*(cause|error): *//')
            echo "  ⚠ $p: its dependencies cannot be resolved here; installed without them"
            if [ -n "$reason" ]; then echo "    $reason"; else printf '%s\n' "$err" | sed 's/^/    /'; fi
            uv pip install --quiet --python .venv/bin/python --no-deps -e "../$p"
        fi
        found=1
    done
    [ "$found" = 1 ] || { echo "no workload plugins installed in this venv — nothing to restore"; exit 0; }
    # A plugin in tag-pin form resolves fabricgym from its git tag, which replaces
    # this editable checkout; put the checkout back once every plugin is in.
    uv pip install --quiet --python .venv/bin/python --no-deps -e .

# Install pre-commit git hooks + post-merge/checkout dep-sync hooks
setup-hooks:
    #!/usr/bin/env bash
    if [ -f .git ]; then
        echo "⏭ Skipping hook install (worktree detected)"
    else
        uv run pre-commit install
        cp scripts/hooks/post-checkout .git/hooks/post-checkout
        cp scripts/hooks/post-merge .git/hooks/post-merge
    fi

# Install shell completions for bin/fabricgym wrapper
setup-completions:
    #!/usr/bin/env bash
    case "$(basename "$SHELL")" in
        zsh)  rc=~/.zshrc ;;
        bash) rc=~/.bashrc ;;
        *)    echo "⚠ Unsupported shell for auto-completion (bash/zsh only)"; exit 0 ;;
    esac
    # The line names the clone absolutely, so a shell started anywhere finds it.
    line='eval "$("{{ justfile_directory() }}/bin/fabricgym" --completions)"'
    old='eval "$(bin/fabricgym --completions)"'
    if grep -qxF "$old" "$rc" 2>/dev/null; then
        tmp="$(mktemp)"
        grep -vxF "$old" "$rc" > "$tmp" || true
        cat "$tmp" > "$rc"
        rm -f "$tmp"
    fi
    if grep -qxF "$line" "$rc" 2>/dev/null; then
        echo "✓ Shell completions already configured in $rc"
    else
        echo "$line" >> "$rc"
        echo "✓ Shell completions installed in $rc"
        echo "  To activate now, run:  $line"
    fi

# Pre-populate completion cache so first tab-press is instant
warm-completions:
    #!/usr/bin/env bash
    mkdir -p .fabricgym_comp_cache
    shell="$(basename "$SHELL")"
    case "$shell" in
        bash)
            env COMP_WORDS="bin/fabricgym " COMP_CWORD=1 \
                _FABRICGYM_COMPLETE=complete_bash uv run fabricgym 2>/dev/null \
                > .fabricgym_comp_cache/bash
            ;;
        zsh)
            env _TYPER_COMPLETE_ARGS="bin/fabricgym " \
                _FABRICGYM_COMPLETE=complete_zsh uv run fabricgym 2>/dev/null \
                > .fabricgym_comp_cache/zsh
            ;;
    esac
    echo "✓ Completion cache warmed"

# The one step for a new clone: `just setup` (deps, a working install with default
# settings) plus the git hooks and shell completion. Never prompts.
init: setup setup-hooks setup-completions warm-completions

# ── Quality Checks ─────────────────────────────────────

# Run ruff linter
lint *args='':
    uv run ruff check fabricgym/ tests/ {{ args }}

# Run ruff with auto-fix
lint-fix:
    uv run ruff check --fix fabricgym/ tests/

# Run ruff formatter check
fmt-check:
    uv run ruff format --check fabricgym/ tests/

# Run ruff formatter
fmt:
    uv run ruff format fabricgym/ tests/

# Run mypy type checker
typecheck:
    uv run mypy fabricgym/ tests/ --explicit-package-bases

# Enforce import-layer boundaries (see tach.toml)
tach:
    uv run tach check

# Fail on a NOS name (sonic, eos, ...) in core code outside the NOS packages (see tools/nos_gate.py)
nos-gate:
    uv run python tools/nos_gate.py

# ── Tests ──────────────────────────────────────────────

# Run unit tests
test-unit *args='':
    uv run pytest tests/unit/ {{ args }}

# Run unit tests with coverage (matches CI threshold)
test-unit-cov *args='':
    uv run pytest tests/unit/ \
        --cov=fabricgym \
        --cov-report=term-missing \
        --cov-report=html \
        --cov-fail-under=90 \
        {{ args }}

# Run integration tests
test-integration *args='':
    uv run pytest tests/integration/ -v {{ args }}

# Containerlab regression tests (needs Docker; NOT part of test-dev/test-all — see tests/clab/README.md).
# pytest.ini deselects the clab marker; `-m clab` here is the only opt-in. The SONiC
# tiers need images no registry publishes (and KVM), so only test-clab-sonic runs them.
test-clab *args='':
    uv run pytest tests/clab/ -m "clab and not clab_sonic and not clab_sonic_vm" -v {{ args }}

# SONiC containerlab tiers: docker-sonic-vs and sonic-vm (stand-in physical switches).
# Needs both images loaded and /dev/kvm; about 13 min. See tests/clab/README.md#tiers.
test-clab-sonic *args='':
    uv run pytest tests/clab/ -m "clab_sonic or clab_sonic_vm" -v {{ args }}

# Install tests: the built wheel and a clone in empty containers (needs Docker;
# NOT part of check, test-dev or test-all — see docs/site/contributing/testing.md#install)
test-install *args='':
    uv run pytest tests/install -m install --no-cov -v {{ args }}

# Run all test suites (with coverage — for CI)
test-all: test-unit-cov test-integration

# Run all test suites without coverage (fast, for local dev)
test-dev: test-unit test-integration

# ── Combined Checks ────────────────────────────────────

# Quick check: lint + typecheck + tach + NOS-name gate + unit tests (subset of CI — see check-ci for full gates)
check: lint typecheck tach nos-gate test-unit-cov

# Quick check: lint + typecheck + tach + NOS-name gate only (no tests)
check-quick: lint typecheck tach nos-gate

# Full CI-equivalent check: every required gate in .github/workflows/ci.yml.
# docs::public runs last because it refuses a venv with plugins installed;
# see docs/site/contributing/testing.md#before-push.
check-ci: lint fmt-check schema-check lint-fabric typecheck tach nos-gate test-all
    {{just_executable()}} docs::test
    {{just_executable()}} docs::check
    {{just_executable()}} docs::public

# Lint shipped fabric configs (profiles, bindings, platforms)
lint-fabric:
    uv run fabricgym fabric lint --no-fix

# Generate JSON schemas from Pydantic models (the docs site's configuration pages are rendered from them)
gen-schemas:
    uv run python scripts/generate_schemas.py

# Check JSON schemas and the installation description are up to date
schema-check:
    uv run python scripts/generate_schemas.py
    git diff --exit-code fabric/schemas/ config/schemas/ fabricgym-schema.json || (echo "Schemas are stale. Run: just gen-schemas" && exit 1)

# ── CI ────────────────────────────────────────────────
# Used by .github/workflows — adds CI-specific report files.

# Unit tests with coverage + CI artifacts
ci-test-unit: (test-unit-cov "--cov-report=xml --junitxml=junit.xml -v")

# Integration tests with JUnit output
ci-test-integration: (test-integration "--junitxml=junit-integration.xml")

# CI install tests (junit; .github/workflows/install.yml)
ci-test-install: (test-install "--junitxml=junit-install.xml")

# CI containerlab tests (junit; pytest's temp root inside the checkout, which the Docker daemon sees at the same path)
ci-test-clab: (test-clab "--junitxml=junit-clab.xml --basetemp=./.pytest-clab-tmp")

