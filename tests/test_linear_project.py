"""The client-file tool (STU-2185). No network: the Linear response is recorded."""

import io
import json
import sys
from datetime import datetime
from email.message import EmailMessage
from email.utils import getaddresses
from pathlib import Path

import pytest
import yaml

from email_classifier import envelope, linear_project
from email_classifier.anonymize import Tokenizer
from email_classifier.core import schema
from email_classifier.core.types import EmailInput
from email_classifier.fetch.gmail import projection as gmail
from email_classifier.fetch.imap import projection as imap
from email_classifier.fetch.outlook import projection as outlook
from email_classifier.orchestrate import drafts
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


def test_a_mail_whose_reply_goes_elsewhere_gets_nothing(tmp_path, monkeypatch, capsys):
    """A client's forged From beside a stranger's Reply-To."""
    policy = tmp_path / "policy.yaml"
    policy.write_text(POLICY + "linear_team: CLI\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["linear_project", "--policy", str(policy)])
    monkeypatch.setattr(linear_project, "client", lambda: _gql)

    answers = []
    for elsewhere in (True, False):
        mail = {"sender": "info@tremplin.example", "replies_elsewhere": elsewhere}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(mail)))
        linear_project.main()
        answers.append(len(json.loads(capsys.readouterr().out)["projects"]))

    assert answers == [0, 1]


REPLY_TO = [
    ("", False),
    ("Info <INFO@tremplin.example>", False),
    ("x@ailleurs.example", True),
    ("info@tremplin.example, x@ailleurs.example", True),
    ("illisible", True),
]


@pytest.mark.parametrize("reply_to, elsewhere", REPLY_TO)
def test_each_provider_says_whether_a_reply_leaves_for_someone_else(reply_to, elsewhere):
    sender = "info@tremplin.example"
    headers = [("From", sender), *([("Reply-To", reply_to)] if reply_to else [])]
    message = EmailMessage()
    for name, value in [*headers, ("Message-ID", "<m1>")]:
        message[name] = value
    message.set_content("b")
    graph = {"id": "m1", "conversationId": "t1", "receivedDateTime": "2026-11-02T09:00:00Z",
             "from": {"emailAddress": {"address": sender}},
             "replyTo": [{"emailAddress": {"address": address}}
                         for _, address in getaddresses([reply_to]) if reply_to]}

    for item in (
        gmail.message_to_input({"id": "m1", "threadId": "t1", "internalDate": "0", "payload": {
            "headers": [{"name": n, "value": v} for n, v in headers]}}),
        imap.message_to_input(message, datetime(2026, 11, 2)),
        outlook.message_to_input(graph),
    ):
        assert schema.validate(item).replies_elsewhere is elsewhere


@pytest.mark.parametrize("override, header, elsewhere", [
    (None, False, False),
    (None, True, True),
    ("info@tremplin.example", True, False),
    ("x@ailleurs.example", False, True),
])
def test_the_drafting_item_carries_where_the_reply_goes(monkeypatch, override, header, elsewhere):
    monkeypatch.setattr(envelope, "_rewriters", [
        lambda body: envelope.Override(override, None) if override else None])
    mail = EmailInput("m1", "t1", "info@tremplin.example", "s", {}, "b",
                      "2026-11-02T09:00:00+00:00", replies_elsewhere=header)

    item = drafts.draft_item(
        mail, "body", [], Tokenizer(), [], prompt_fp="fp",
        paths={"policy": "p", "keymap": "k", "draft_journal": "j"},
        memory_index="", run_id="r", written_period="day")

    assert item["replies_elsewhere"] is elsewhere


def test_off_without_a_team_in_the_policy(tmp_path, monkeypatch, capsys):
    policy = tmp_path / "policy.yaml"
    policy.write_text(POLICY, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["linear_project", "--policy", str(policy)])
    monkeypatch.setattr(sys, "stdin", io.StringIO(
        '{"sender": "info@tremplin.example", "replies_elsewhere": false}'))
    monkeypatch.setattr(linear_project, "client", lambda: pytest.fail("reached Linear"))

    linear_project.main()

    assert json.loads(capsys.readouterr().out) == {"projects": []}


def test_the_sender_comes_from_the_run_and_never_from_the_agent():
    plugin = yaml.safe_load(
        (KERNEL / ".studio/tools/linear-project.tool.yaml").read_text(encoding="utf-8"))
    parameters = plugin["commands"][0]["parameters"]

    assert {name: p["from_context"] for name, p in parameters.items()} == {
        "sender": "input.from_address", "replies_elsewhere": "input.replies_elsewhere"}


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
