from fabricgym_docs.collect_cli import collect_cli
from fabricgym_docs.render_cli_config import cli_pages, config_pages
from md2html_check import assert_renders_cleanly


def test_cli_tree():
    root = collect_cli()
    top = {c.path: c for c in root.commands}
    assert "fabricgym run" in top
    assert top["fabricgym run"].commands  # run has subcommands
    assert "fabricgym help" not in top  # hidden even from --help-all


def test_the_advanced_groups_are_collected_and_marked():
    top = {c.path: c for c in collect_cli().commands}
    advanced = {path for path, cmd in top.items() if cmd.advanced}
    assert advanced == {"fabricgym config", "fabricgym telemetry", "fabricgym version"}
    assert [c.advanced for c in collect_cli().commands][-3:] == [True, True, True]  # listed last
    assert top["fabricgym telemetry"].commands  # their subcommands come too
    assert all("help" not in sub.path.split() for sub in top["fabricgym telemetry"].commands)


def test_advanced_pages_say_so_and_others_do_not():
    pages, errors = cli_pages(collect_cli())
    assert errors == []
    note = "Hidden from `fabricgym --help`; `fabricgym --help-all` lists it."
    for name in ("config", "telemetry", "version"):
        assert note in pages[f"cli/{name}.md"], name
        assert "[advanced]{.chip}" in pages[f"cli/{name}.md"], name
    assert note not in pages["cli/run.md"]
    index = pages["cli/index.md"]
    assert "(telemetry.md) [advanced]{.chip}" in index
    assert "(run.md) [advanced]{.chip}" not in index


def test_cli_pages():
    pages, errors = cli_pages(collect_cli())
    assert errors == []
    assert "cli/index.md" in pages and "cli/run.md" in pages
    assert "[stable]{.chip .stability-stable} [since v1.0.0]{.chip .since}" in pages["cli/run.md"]
    assert "[experimental]{.chip .stability-experimental}" in pages["cli/experiment.md"]
    # the `fabric list profiles` heading appears after the `fabric list` heading
    fabric = pages["cli/fabric.md"]
    assert "## `fabricgym fabric list`" in fabric or "### `fabricgym fabric list`" in fabric
    listed = fabric.split("fabricgym fabric list`", 1)[1]
    assert "`fabricgym fabric list profiles`" in listed


def test_config_pages_cover_every_format(tmp_path):
    pages = config_pages()
    for slug in (
        "fabric",
        "site",
        "profile",
        "platform",
        "fabricgym-yaml",
        "impairments",
        "experiment",
    ):
        assert f"config/{slug}.md" in pages, slug
    pages.update(cli_pages(collect_cli())[0])
    pages["reference/fabric/CredentialStore.md"] = "# CredentialStore\n"  # the index links it
    assert_renders_cleanly(pages, tmp_path)


def test_help_lists_indented_commands_and_keeps_lists():
    from fabricgym_docs.render_cli_config import _help

    text = (
        "Summary.\n\nGet started:\n  fabricgym setup      # wizard\n  fabricgym smoke\n\n"
        "- A list item that\n  wraps.\n- Another.\n\nPlain prose\nover two lines."
    )
    assert _help(text) == (
        "Summary.\n\nGet started:\n\n- `fabricgym setup`: wizard\n- `fabricgym smoke`\n\n"
        "- A list item that\n  wraps.\n- Another.\n\nPlain prose\nover two lines."
    )


def test_help_fences_an_indented_block_that_is_not_commands():
    from fabricgym_docs.render_cli_config import _help

    assert _help("Plan file:\n  steps:\n    - a") == "Plan file:\n\n```text\nsteps:\n  - a\n```"


def test_help_joins_a_continued_command_into_one_item():
    from fabricgym_docs.render_cli_config import _help

    text = "Example:\n  fabricgym results generate r \\\n      -m a.json \\\n      -m b.json"
    assert _help(text) == "Example:\n\n- `fabricgym results generate r -m a.json -m b.json`"


def test_root_help_commands_are_a_list_in_the_real_cli():
    pages, _ = cli_pages(collect_cli())
    index = pages["cli/index.md"]
    assert "Get started:\n\n- `fabricgym setup`: First-time setup wizard\n" in index


def test_a_command_without_a_version_is_an_error():
    from fabricgym_docs.collect_cli import Command

    root = Command("fabricgym", "", commands=[Command("fabricgym nosuchcmd", "Does nothing.")])
    _, errors = cli_pages(root)
    assert errors == ["CLI command 'nosuchcmd' has no entry in fabricgym/_api_meta.py CLI_COMMANDS"]


def test_a_subcommand_with_its_own_entry_shows_its_own_chip(monkeypatch):
    from fabricgym_docs.collect_cli import Command

    from fabricgym import _api_meta

    monkeypatch.setitem(_api_meta.CLI_COMMANDS, "experiment sub", ("stable", "v0.16.0"))
    sub = Command("fabricgym experiment sub", "A subcommand.")
    root = Command(
        "fabricgym",
        "",
        commands=[Command("fabricgym experiment", "A group.", commands=[sub])],
    )
    pages, errors = cli_pages(root)
    assert errors == []
    page = pages["cli/experiment.md"]
    group_part, sub_part = page.split("## `fabricgym experiment sub`")
    assert "[experimental]{.chip .stability-experimental}" in group_part
    assert "[stable]{.chip .stability-stable}" not in group_part
    assert "[stable]{.chip .stability-stable}" in sub_part
    assert "[experimental]{.chip .stability-experimental}" not in sub_part


def test_a_hidden_option_is_left_out():
    import typer
    from fabricgym_docs.collect_cli import _walk

    from fabricgym._cli._tree import command_tree

    app = typer.Typer()

    @app.callback()
    def x(
        shown: str = typer.Option("", "--shown", help="Seen."),
        secret: str = typer.Option("", "--secret", hidden=True, help="Not seen."),
    ) -> None:
        pass

    names = [o.names for o in _walk(command_tree(app, "x"), "fabricgym x").options]
    assert names == [("--shown",)]


def test_no_config_page_shows_a_since_line():
    from fabricgym_docs.render_cli_config import config_pages

    leaking = sorted(name for name, text in config_pages().items() if "Since:" in text)
    assert leaking == []


def _run_root():
    from fabricgym_docs.collect_cli import Command, Option

    flag = Option(
        ("--collective",), "text", None, "See [Valid values](guides/usage.md#values).", False
    )
    shared = Option(("--topology",), "text", None, "The topology.", True)
    return Command(
        "fabricgym",
        "",
        commands=[
            Command(
                "fabricgym run",
                "Run a workload.",
                options=[shared],
                commands=[
                    Command("fabricgym run ccl", "OTG collectives.\n\nMore detail.", [flag]),
                    Command("fabricgym run other", "Not in the catalog.", [flag]),
                ],
            )
        ],
    )


def test_a_workload_on_the_run_page_links_to_its_plugin_rather_than_listing_flags():
    from fabricgym_docs.render_cli_config import WorkloadDocs

    docs = WorkloadDocs(
        "fabricgym-otg",
        "plugins/fabricgym-otg/index.md#workload-ccl",
        "plugins/fabricgym-otg/guides/usage.md",
    )
    pages, errors = cli_pages(_run_root(), {"ccl": docs})
    assert errors == []
    page = pages["cli/run.md"]
    ccl, other = page.split("`fabricgym run ccl` {#run-ccl}")[1].split("`fabricgym run other`")
    assert "OTG collectives." in ccl and "More detail." not in ccl
    assert (
        "From `fabricgym-otg`: [Usage guide](../plugins/fabricgym-otg/guides/usage.md)"
        " · [every flag](../plugins/fabricgym-otg/index.md#workload-ccl)." in ccl
    )
    assert "--collective" not in ccl and "guides/usage.md#values" not in ccl
    assert "`--collective`" in other  # a subcommand the catalog does not know keeps its flags
    assert "`--topology`" in page.split("`fabricgym run ccl`")[0]  # run's own flags stay


def test_a_workload_without_a_usage_guide_links_only_to_its_entry():
    from fabricgym_docs.render_cli_config import WorkloadDocs

    docs = WorkloadDocs("fabricgym", "plugins/fabricgym/index.md#workload-ccl")
    pages, _ = cli_pages(_run_root(), {"ccl": docs})
    ccl = pages["cli/run.md"].split("`fabricgym run ccl`")[1].split("`fabricgym run other`")[0]
    assert "From `fabricgym`: [every flag](../plugins/fabricgym/index.md#workload-ccl)." in ccl
    assert "Usage guide" not in ccl


def test_a_workload_heading_shows_its_optional_namespace():
    from fabricgym_docs.render_cli_config import WorkloadDocs

    docs = WorkloadDocs(
        "fabricgym-otg", "plugins/fabricgym-otg/index.md#workload-ccl", None, "otg", "ccl"
    )
    pages, _ = cli_pages(_run_root(), {"ccl": docs})
    assert "## `fabricgym run [otg.]ccl` {#run-ccl}" in pages["cli/run.md"]


def test_a_colliding_workload_heading_is_its_qualified_command_as_is():
    from fabricgym_docs.collect_cli import Command
    from fabricgym_docs.render_cli_config import WorkloadDocs

    root = _run_root()
    root.commands[0].commands[0] = Command("fabricgym run otg.ccl", "OTG collectives.")
    docs = WorkloadDocs(
        "fabricgym-otg", "plugins/fabricgym-otg/index.md#workload-ccl", None, "otg", "ccl"
    )
    pages, _ = cli_pages(root, {"otg.ccl": docs})
    assert "## `fabricgym run otg.ccl` {#run-otg.ccl}" in pages["cli/run.md"]
