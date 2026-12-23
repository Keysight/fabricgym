# Documentation: the site, built by the fabricgym-docs generator
# (site, serve, check). Run as
# `just docs::<recipe>`. Recipes run from the repository root, where this
# file lives, so every path below is relative to it.

# First recipe in the module, so a bare `just docs` runs it.
[doc("List the docs recipes (also what `just docs` runs)")]
list:
    @{{just_executable()}} --list docs

# Oldest md2html the docs build accepts, and the version it installs when
# it finds nothing at least this new.
md2html_version := "v0.16.0"

# Print the path of an md2html at least md2html_version: the one on PATH,
# else the one in Go's bin directory (often not on PATH), else a fresh
# `go install` of md2html_version there. Needs Go only in the last case.
_md2html:
    #!/usr/bin/env bash
    set -euo pipefail
    want={{md2html_version}}
    new_enough() {
        local have
        have=$("$1" --version 2>/dev/null | awk '{print $2}') || return 1
        [ -n "$have" ] && [ "$(printf '%s\n%s\n' "$want" "$have" | sort -V | head -1)" = "$want" ]
    }
    gobin=""
    if command -v go >/dev/null; then
        gobin=$(go env GOBIN)
        [ -n "$gobin" ] || gobin="$(go env GOPATH)/bin"
    fi
    for candidate in "$(command -v md2html || true)" "${gobin:+$gobin/md2html}"; do
        if [ -n "$candidate" ] && [ -x "$candidate" ] && new_enough "$candidate"; then
            echo "$candidate"
            exit 0
        fi
    done
    if [ -z "$gobin" ]; then
        echo "docs: md2html $want or later is needed; install Go, or put md2html on PATH" >&2
        exit 1
    fi
    echo "docs: installing md2html $want" >&2
    go install "github.com/AdamF-G/md2html/cmd/md2html@$want" >&2
    echo "$gobin/md2html"

# The documentation gates: docstrings, versions, links, declared surfaces,
# and a full site build.
[doc("Run the documentation gates: docstrings, versions, links and a full site build")]
check:
    FABRICGYM_DOCS_MD2HTML=$({{just_executable()}} docs::_md2html) env -u FORCE_COLOR uv run python -m fabricgym_docs check
    {{just_executable()}} docs::site -o build/docs-check

# Unit tests for the site generator.
[doc("Run the site generator's unit tests")]
test *args:
    FABRICGYM_DOCS_MD2HTML=$({{just_executable()}} docs::_md2html) env -u FORCE_COLOR uv run pytest -c docs-tools/pyproject.toml docs-tools/tests {{args}}

# The public build as CI runs it: refuse an environment holding any plugin
# (a public site documents whatever is installed), then build with --public,
# which adds the fail-closed declaration check and the leak scan. A venv with
# plugins installed fails the first step; run it in a fresh clone synced with
# `just setup-exact`.
[doc("Build the public site as CI does: core only, --public, into build/docs-public")]
public:
    uv run python .github/scripts/assert_no_plugins.py
    {{just_executable()}} docs::site --public -o build/docs-public

# Build the documentation site. Defaults: shell docs/site/shell.md, output
# build/docs-site/, internal mode (every installed package, with a banner
# naming any that are not public). The publish job passes --public, --shell
# and -o; those options are a contract from v0.16.0 on.
[doc("Build the documentation site (default build/docs-site/; --public, --only, --shell, -o)")]
site *args:
    FABRICGYM_DOCS_MD2HTML=$({{just_executable()}} docs::_md2html) env -u FORCE_COLOR uv run python -m fabricgym_docs build {{args}}

# Build the site into a temporary directory and serve it, rebuilding when a
# source changes (stop with Ctrl-C). It listens on localhost unless a bind
# address is given (`just docs::serve 8000 0.0.0.0` to reach it from other
# machines). The build owns
# <tmp>/site and replaces it on every rebuild, so the server is given that
# path, never a working directory inside it.
[doc("Build the site and serve it (PORT, BIND; default 8000 on 127.0.0.1), rebuilding on change")]
serve port="8000" bind="127.0.0.1":
    #!/usr/bin/env bash
    set -euo pipefail
    port='{{port}}'
    bind='{{bind}}'
    # just arguments are positional: `just docs::serve 8111`, not port=8111.
    if ! [[ "$port" =~ ^[0-9]+$ ]] || [ "$port" -lt 1 ] || [ "$port" -gt 65535 ]; then
        echo "docs: port must be a number from 1 to 65535, got '$port' (usage: just docs::serve 8111)" >&2
        exit 2
    fi
    if [ -z "$bind" ]; then
        echo "docs: bind address must not be empty (usage: just docs::serve 8111 0.0.0.0)" >&2
        exit 2
    fi
    # An IPv6 literal needs brackets in a URL.
    host="$bind"
    case "$bind" in *:*) host="[$bind]" ;; esac
    parent=$(mktemp -d)
    out="$parent/site"
    stamp="$parent/stamp"
    server=""
    cleanup() {
        if [ -n "$server" ]; then kill "$server" 2>/dev/null || true; fi
        rm -rf "$parent"
    }
    trap cleanup EXIT
    trap 'exit 130' INT TERM
    touch "$stamp"
    # Start the server before the first build so a busy port or bad address
    # fails at once. <tmp>/site does not exist yet (the build refuses to
    # replace a directory that is not a previous build); http.server only
    # opens it per request, so until the build lands requests get a 404. A
    # socket error (port in use, unknown address) is reported as Python's
    # one-line reason, not a traceback. http.server logs each request to
    # stderr, so a foreground terminal or serve-bg's log shows the requests.
    python3 -c '
    import runpy, sys
    try:
        runpy.run_module("http.server", run_name="__main__", alter_sys=True)
    except OSError as e:
        sys.exit(f"docs: cannot serve on {sys.argv[3]} port {sys.argv[1]}: {e.strerror or e}")
    ' "$port" --bind "$bind" --directory "$out" >/dev/null &
    server=$!
    sleep 0.5
    if ! kill -0 "$server" 2>/dev/null; then
        server=""
        exit 1
    fi
    {{just_executable()}} docs::site -o "$out"
    echo "docs: serving http://$host:$port/ (Ctrl-C to stop)"
    while true; do
        # The site's styles and their plugin manifest are sources too.
        changed=$(find docs docs-tools fabricgym \( -name '*.md' -o -name '*.py' -o -name '*.css' -o -name '*.js' -o -name '*.json' \) -newer "$stamp" -print -quit 2>/dev/null || true)
        if [ -n "$changed" ]; then
            touch "$stamp"
            {{just_executable()}} docs::site -o "$out" || echo "docs: rebuild failed; the previous build is still served" >&2
        fi
        sleep 2
    done

# `serve` detached from the terminal: nohup + & with all output, starting
# with its pid, in build/docs-serve.<pid>.log, so it survives the shell
# closing. Each server has its own log, so one never overwrites another's.
# Same arguments as `serve`. A server it started that is still running is
# stopped and started again, and an argument left out keeps that server's
# value rather than the default, so a bare `just docs::serve-bg` restarts
# it as it was. build/docs-serve.state records the pid, port and bind.
[doc("Run serve in the background (PORT, BIND), restarting one already running; log in build/docs-serve.<pid>.log")]
serve-bg port="" bind="":
    #!/usr/bin/env bash
    set -euo pipefail
    mkdir -p build
    state=build/docs-serve.state
    port='{{port}}'
    bind='{{bind}}'
    pid="" old_port="" old_bind=""
    if [ -f "$state" ]; then read -r pid old_port old_bind <"$state" || true; fi
    if [ -n "$pid" ] && ps -o command= -p "$pid" 2>/dev/null | grep -q 'docs::serve'; then
        port="${port:-$old_port}"
        bind="${bind:-$old_bind}"
        {{just_executable()}} docs::serve-stop
    fi
    port="${port:-8000}"
    bind="${bind:-127.0.0.1}"
    # Job control puts the server in its own process group, so serve-stop
    # can stop just, the serve script, http.server and any build at once.
    set -m
    # The child opens its log under its own pid and reports that pid, then
    # becomes `just` (exec keeps the pid).
    nohup bash -c 'exec >"build/docs-serve.$$.log" 2>&1; echo "docs: serve pid $$ (stop: just docs::serve-stop)"; exec "$@"' _ \
        {{just_executable()}} docs::serve "$port" "$bind" >/dev/null 2>&1 </dev/null &
    pid=$!
    log="build/docs-serve.$pid.log"
    echo "$pid $port $bind" >"$state"
    # serve fails within its first half second on a bad argument or a busy
    # port; report that here rather than only in the log.
    sleep 1
    if ! kill -0 "$pid" 2>/dev/null; then
        rm -f "$state"
        cat "$log" >&2
        rm -f "$log"
        exit 1
    fi
    echo "docs: serve running in the background on port $port ($bind); log: $log"

# Stop the server serve-bg started, if it is still running, and remove its
# log. The pid is only signalled when it is still a docs::serve, not a
# process that reused it. A server that died on its own keeps its log.
[doc("Stop the server serve-bg started")]
serve-stop:
    #!/usr/bin/env bash
    set -euo pipefail
    state=build/docs-serve.state
    pid=""
    if [ -f "$state" ]; then read -r pid _ <"$state" || true; fi
    if [ -z "$pid" ] || ! ps -o command= -p "$pid" 2>/dev/null | grep -q 'docs::serve'; then
        rm -f "$state"
        echo "docs: no background server running"
        exit 0
    fi
    # A server started before serve-bg used its own process group shares
    # the caller's; signal only its pid then.
    target="$pid"
    if [ "$(ps -o pgid= -p "$pid" | tr -d ' ')" = "$pid" ]; then target="-$pid"; fi
    kill -TERM -- "$target" 2>/dev/null || true
    for _ in $(seq 50); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.1
    done
    if kill -0 "$pid" 2>/dev/null; then kill -KILL -- "$target" 2>/dev/null || true; fi
    rm -f "$state" "build/docs-serve.$pid.log"
    echo "docs: stopped background server (pid $pid)"
