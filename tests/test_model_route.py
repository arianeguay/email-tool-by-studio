"""A run's models come off the deployment's own host while it answers, else hosted ones (STU-2086)."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from email_classifier import model_route
from email_classifier.core.contract import Taxonomy
from email_classifier.core.types import EmailInput
from email_classifier.model_route import ModelRoute, environment
from email_classifier.orchestrate.pipeline import run
from email_classifier.orchestrate.report import _provenance_line
from email_classifier.orchestrate.stage2_client import StudioCliClassifier
from email_classifier.stage1.policy import Policy, load_policy
from email_classifier.stage1.rule_engine import Rule

REPO_ROOT = Path(__file__).resolve().parent.parent
TAXONOMY = Taxonomy(
    buckets=("A",), allowed_actions={"A": frozenset({"keep_visible"})},
    allowed_subtypes={"A": frozenset({"human_real"})}, clamp={"A": "keep_visible"},
)
ESCALATE = Rule("catch_all", {}, None, "low", "escalate_to_llm")
POLICY = """
deterministic_can_finalize: true
model_route:
  url: http://models.invalid:1
  model: local-model
  local: {CLASSIFY_PROVIDER: ollama, CLASSIFY_MODEL: local-model}
  fallback: {CLASSIFY_PROVIDER: claude-code, CLASSIFY_MODEL: hosted-model}
"""


@pytest.fixture(autouse=True)
def _undecided(monkeypatch):
    for name in (model_route.ROUTE_ENV, "CLASSIFY_PROVIDER", "CLASSIFY_MODEL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def host():
    """A model host: `.status` is what it answers, `.asked` the models it was asked for."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            self.server.asked.append((self.path, json.loads(body)["model"]))
            self.send_response(self.server.status)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.status, server.asked = 200, []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _route(port: int = 1) -> ModelRoute:
    return ModelRoute(
        url=f"http://127.0.0.1:{port}", model="local-model",
        local={"CLASSIFY_PROVIDER": "ollama", "CLASSIFY_MODEL": "local-model"},
        fallback={"CLASSIFY_PROVIDER": "claude-code", "CLASSIFY_MODEL": "hosted-model"},
    )


def _policy(tmp_path, text=POLICY) -> Policy:
    path = tmp_path / "policy.yaml"
    path.write_text(text)
    return load_policy(path)


def _deployment(tmp_path) -> Path:
    studio = tmp_path / ".studio"
    (studio / "agents").mkdir(parents=True)
    (studio / "config.yaml").write_text("defaults: {provider: claude-code}\n")
    (studio / "agents" / "classifier.agent.yaml").write_text(
        "provider: ${CLASSIFY_PROVIDER:-}\n")
    return tmp_path


def _studio(monkeypatch) -> list[tuple[list[str], dict]]:
    """Every `studio` call with the environment it got, each answered by a valid verdict."""
    calls = []

    def answer(cmd, env=None, **kwargs):
        calls.append((cmd, env or dict(os.environ)))
        output = {"thread_id": "t1", "bucket": "A", "subtype": "human_real",
                  "confidence": "high", "suggested_action": "keep_visible",
                  "suggested_label": None, "reasoning": "a person wrote it"}
        record = {"stages": [{"stage_name": "classify", "status": "success", "output": output}]}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(record), "")

    monkeypatch.setattr(subprocess, "run", answer)
    return calls


def _email() -> EmailInput:
    return EmailInput(message_id="m1", thread_id="t1", from_address="a@example.com",
                      subject="Bonjour", headers={}, body_snippet="Bonjour",
                      date="2026-01-15T10:00:00Z")


class _Logger:
    run_id = "r1"

    def log(self, *args):
        pass


def test_a_host_that_answers_is_the_local_route(host):
    assert environment(_route(host.server_port)) == {
        "CLASSIFY_PROVIDER": "ollama", "CLASSIFY_MODEL": "local-model",
        model_route.ROUTE_ENV: "local"}
    assert host.asked == [("/v1/chat/completions", "local-model")]


def test_a_refused_connection_is_the_fallback_route():
    assert environment(_route())[model_route.ROUTE_ENV] == "fallback"


def test_a_host_that_lists_its_model_and_fails_to_run_it_is_the_fallback_route(host):
    host.status = 500
    assert environment(_route(host.server_port))["CLASSIFY_MODEL"] == "hosted-model"


def test_a_child_keeps_its_parents_choice(host, monkeypatch):
    monkeypatch.setenv(model_route.ROUTE_ENV, "fallback")
    assert environment(_route(host.server_port)) == {}
    assert host.asked == []


def test_no_route_adds_nothing():
    assert environment(None) == {}


def test_the_classifier_runs_on_the_local_provider_without_a_flag(host, monkeypatch, tmp_path):
    calls = _studio(monkeypatch)
    result = StudioCliClassifier(taxonomy=TAXONOMY, provider=None, cwd=_deployment(tmp_path),
                                 route=_route(host.server_port)).classify(_email())

    [(cmd, env)] = calls
    assert "--provider" not in cmd
    assert env["CLASSIFY_PROVIDER"] == "ollama"
    assert "DRAFT_PROVIDER" not in env
    assert (result.route, result.provider) == ("local", "ollama")


def test_a_refused_connection_falls_back_and_the_report_names_it(monkeypatch, tmp_path):
    calls = _studio(monkeypatch)
    stage2 = StudioCliClassifier(taxonomy=TAXONOMY, provider=None, cwd=_deployment(tmp_path),
                                 route=_route())
    report = run([_email()], [ESCALATE], _policy(tmp_path), stage2, _Logger(), {"provider": "claude-code"})

    [(_, env)] = calls
    assert env["CLASSIFY_PROVIDER"] == "claude-code"
    assert report.provenance["model_route"] == "fallback"
    assert report.provenance["provider"] == "claude-code"
    assert "model route: fallback" in _provenance_line(report.provenance)


def test_the_report_of_a_local_run_names_the_local_provider(host, monkeypatch, tmp_path):
    _studio(monkeypatch)
    stage2 = StudioCliClassifier(taxonomy=TAXONOMY, provider=None, cwd=_deployment(tmp_path),
                                 route=_route(host.server_port))
    report = run([_email()], [ESCALATE], _policy(tmp_path), stage2, _Logger(), {"provider": "claude-code"})

    assert report.provenance["provider"] == "ollama"


def test_a_provider_set_for_the_host_outranks_the_route(host, monkeypatch, tmp_path):
    calls = _studio(monkeypatch)
    StudioCliClassifier(taxonomy=TAXONOMY, provider="claude-code", cwd=_deployment(tmp_path),
                        route=_route(host.server_port)).classify(_email())

    [(cmd, env)] = calls
    assert cmd[-2:] == ["--provider", "claude-code"]
    assert "CLASSIFY_PROVIDER" not in env
    assert host.asked == []


def test_the_fallback_scope_tokenizes_all_but_a_local_run(monkeypatch, tmp_path):
    text = POLICY + "  fallback_scope: full\n"
    # Undecided is a command run outside the wrapper, on whatever provider it was given.
    assert "body_snippet" in _policy(tmp_path, text).anonymization_fields
    monkeypatch.setenv(model_route.ROUTE_ENV, "fallback")
    assert "body_snippet" in _policy(tmp_path, text).anonymization_fields
    monkeypatch.setenv(model_route.ROUTE_ENV, "local")
    assert _policy(tmp_path, text).anonymization_fields == []


def test_the_url_reads_the_environment_the_way_the_config_does(monkeypatch, tmp_path):
    text = POLICY.replace("http://models.invalid:1", "${MODEL_HOST:-http://models.invalid:1}")
    assert _policy(tmp_path, text).model_route.url == "http://models.invalid:1"
    monkeypatch.setenv("MODEL_HOST", "http://elsewhere.invalid")
    assert _policy(tmp_path, text).model_route.url == "http://elsewhere.invalid"


@pytest.mark.parametrize("extra, message", [
    ("  fallback_scope: everything\n", "unknown model_route.fallback_scope"),
    ("  retries: 3\n", "model_route in"),
    ("  fallback_scope: full\nanonymization: {scope: full}\n", "already covers the fallback"),
    ("  fallback_scope: full\nlinear_team: ABC\n", "linear_team"),
])
def test_a_route_that_cannot_hold_is_refused(tmp_path, extra, message):
    with pytest.raises(ValueError, match=message):
        _policy(tmp_path, POLICY + extra)


@pytest.mark.parametrize("line", ["", "  url: ${MODEL_HOST}\n", "  url: models.invalid\n"])
def test_a_route_with_no_address_is_refused(monkeypatch, tmp_path, line):
    monkeypatch.delenv("MODEL_HOST", raising=False)
    with pytest.raises(ValueError, match="model_route.url"):
        _policy(tmp_path, POLICY.replace("  url: http://models.invalid:1\n", line))


def test_a_route_that_is_no_block_is_refused(tmp_path):
    with pytest.raises(ValueError, match="model_route in"):
        _policy(tmp_path, "deterministic_can_finalize: true\nmodel_route: yes please\n")


def test_a_route_value_that_is_not_text_is_refused(tmp_path):
    with pytest.raises(ValueError, match="model_route.local"):
        _policy(tmp_path, POLICY.replace("CLASSIFY_PROVIDER: ollama", "CLASSIFY_PROVIDER: 1"))


@pytest.mark.parametrize("fallback_scope, scoped", [("full", True), (None, False)])
def test_the_wrapper_hands_one_choice_to_the_command(tmp_path, fallback_scope, scoped):
    (tmp_path / "rules").mkdir()
    text = POLICY + (f"  fallback_scope: {fallback_scope}\n" if fallback_scope else "")
    (tmp_path / "rules" / "policy.yaml").write_text(text)
    child = ("import os; from email_classifier import deployment; "
             "from email_classifier.stage1.policy import load_policy; "
             "p = load_policy(deployment.ROOT / 'rules' / 'policy.yaml'); "
             "print(os.environ['EMAIL_CLASSIFIER_MODEL_ROUTE'], bool(p.anonymization_fields))")
    out = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "with_model_route.py"),
         sys.executable, "-c", child],
        env={**os.environ, "EMAIL_CLASSIFIER_DEPLOYMENT_ROOT": str(tmp_path),
             "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["fallback", str(scoped)]
