"""The client-file tool (STU-2185). No network: the Linear response is recorded."""

import io
import json
import sys
from pathlib import Path

import pytest
import yaml

from email_classifier import linear_project
from email_classifier.stage1.policy import load_policy

KERNEL = Path(__file__).resolve().parents[1]
POLICY = "deterministic_can_finalize: true\n"

PROJECTS = [
    {"teams": {"nodes": [{"projects": {
        "nodes": [{"id": "p1", "name": "Boulangerie Tremplin", "description": "Site web",
                   "content": "Courriel : [Info@Tremplin.example](<mailto:Info@Tremplin.example>)\n"
                              "Début convenu : mars."}],
        "pageInfo": {"hasNextPage": True, "endCursor": "c1"}}}]}},
    {"teams": {"nodes": [{"projects": {
        "nodes": [{"id": "p2", "name": "Atelier Nordet", "description": None,
                   "content": "Contact : xinfo@tremplin.example"}],
        "pageInfo": {"hasNextPage": False, "endCursor": None}}}]}},
]
ISSUES = {"project": {"issues": {"nodes": [
    {"title": "Livrer la maquette", "dueDate": "2027-03-15", "state": {"name": "Todo"}}]}}}


def _gql(query, **variables):
    if query is linear_project.ISSUES:
        assert variables["id"] == "p1"
        return ISSUES
    assert variables["team"] == "CLI"
    return PROJECTS[1 if variables["after"] else 0]


@pytest.mark.parametrize("sender", ["info@tremplin.example", "Info Tremplin <INFO@tremplin.example>"])
def test_a_known_sender_gets_their_own_project_and_no_other(sender):
    assert linear_project.lookup(sender, "CLI", _gql) == {"projects": [{
        "source": "linear:Boulangerie Tremplin",
        "summary": "Site web",
        "description": PROJECTS[0]["teams"]["nodes"][0]["projects"]["nodes"][0]["content"],
        "open_issues": [{"title": "Livrer la maquette", "state": "Todo", "due_date": "2027-03-15"}],
    }]}


@pytest.mark.parametrize("sender", ["inconnu@ailleurs.example", "tremplin.example", "fo@tremplin.example", ""])
def test_an_unknown_sender_gets_nothing(sender):
    assert linear_project.lookup(sender, "CLI", _gql) == {"projects": []}


def test_a_team_linear_does_not_know_is_an_error_and_not_an_empty_answer():
    with pytest.raises(ValueError, match="NOPE"):
        linear_project.lookup("a@b.example", "NOPE", lambda *_, **__: {"teams": {"nodes": []}})


def test_off_without_a_team_in_the_policy(tmp_path, monkeypatch, capsys):
    policy = tmp_path / "policy.yaml"
    policy.write_text(POLICY, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["linear_project", "--policy", str(policy)])
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"sender": "info@tremplin.example"}'))
    monkeypatch.setattr(linear_project, "client", lambda: pytest.fail("reached Linear"))

    linear_project.main()

    assert json.loads(capsys.readouterr().out) == {"projects": []}


def test_the_sender_comes_from_the_run_and_never_from_the_agent():
    plugin = yaml.safe_load(
        (KERNEL / ".studio/tools/linear-project.tool.yaml").read_text(encoding="utf-8"))
    parameters = plugin["commands"][0]["parameters"]

    assert set(parameters) == {"sender"}
    assert parameters["sender"]["from_context"] == "input.from_address"


def test_the_policy_names_the_team(tmp_path):
    policy = tmp_path / "policy.yaml"
    policy.write_text(POLICY + "linear_team: CLI\n", encoding="utf-8")

    assert load_policy(policy).linear_team == "CLI"


@pytest.mark.parametrize("extra", [
    "linear_team: 3\n",
    "linear_team: CLI\nanonymization:\n  scope: full\n",
])
def test_an_unusable_team_is_refused_at_load(tmp_path, extra):
    policy = tmp_path / "policy.yaml"
    policy.write_text(POLICY + extra, encoding="utf-8")

    with pytest.raises(ValueError, match="linear_team"):
        load_policy(policy)
