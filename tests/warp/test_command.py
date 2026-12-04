"""`manage.py warp`: each tool parses its own arguments."""

from __future__ import annotations

import json

import pytest

from apps.warp.management.commands.warp import Command, without_django_options


def run(capsys, *args):
    with pytest.raises(SystemExit) as stopped:
        Command().run_from_argv(["manage.py", "warp", *args])
    return stopped.value.code, capsys.readouterr()


def test_django_options_are_dropped():
    assert without_django_options(
        ["--settings", "x", "--commit", "c", "--pythonpath=p", "--all"]
    ) == ["--commit", "c", "--all"]


def test_help_lists_the_commands(capsys):
    Command().run_from_argv(["manage.py", "warp"])
    out = capsys.readouterr().out
    assert "acquire" in out and "contract" in out


def test_an_unknown_command_says_what_there_is(capsys):
    code, out = run(capsys, "frobnicate")
    assert code == 2 and "choose one of" in out.err


def test_list_and_verify_the_installed_releases(capsys, warp_release):
    code, out = run(capsys, "list")
    assert code == 0 and warp_release.commit[:12] in out.out
    code, out = run(capsys, "verify", "--all")
    assert code == 0 and "verified" in out.out


def test_groups_come_from_the_schema(capsys, warp_schema):
    code, out = run(capsys, "groups")
    assert code == 0
    for group in warp_schema.groups:
        assert group.name in out.out


def test_the_contract_holds_for_every_group(capsys, warp_schema):
    code, out = run(capsys, "contract", "--json")
    report = json.loads(out.out)
    assert code == 0 and report["ok"]
    assert [g["group"] for g in report["groups"]] == [
        g.name for g in warp_schema.groups
    ]
    code, out = run(capsys, "contract")
    assert code == 0 and "BREACHED" not in out.out
