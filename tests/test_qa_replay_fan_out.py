"""The replays run a few at a time and stay apart (STU-1285)."""

import importlib
import json
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

from email_classifier import qa_bakeoff, qa_replay


def test_the_jobs_overlap(monkeypatch):
    """Each job waits for the other: run one after the other, neither would pass."""
    monkeypatch.setenv(qa_replay.CONCURRENCY_ENV, "2")
    barrier = threading.Barrier(2, timeout=5)

    qa_replay.fan_out(lambda _: barrier.wait(), [1, 2])


def test_one_at_a_time_when_asked(monkeypatch):
    monkeypatch.setenv(qa_replay.CONCURRENCY_ENV, "1")
    running = []

    def job(n):
        assert not running
        running.append(n)
        time.sleep(0.01)
        running.remove(n)

    qa_replay.fan_out(job, range(4))


def test_the_results_keep_the_jobs_order(monkeypatch):
    monkeypatch.setenv(qa_replay.CONCURRENCY_ENV, "3")

    def job(delay):
        time.sleep(delay)
        return delay

    assert qa_replay.fan_out(job, [0.1, 0.05, 0.0]) == [0.1, 0.05, 0.0]


def test_a_job_that_raises_stops_the_fan_out(monkeypatch):
    monkeypatch.setenv(qa_replay.CONCURRENCY_ENV, "1")
    started = []

    def job(n):
        started.append(n)
        time.sleep(0.05)
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        qa_replay.fan_out(job, range(20))

    assert len(started) < 20


def test_concurrent_replays_do_not_read_each_others_draft(tmp_path, monkeypatch):
    monkeypatch.setenv(qa_replay.CONCURRENCY_ENV, "2")
    barrier = threading.Barrier(2, timeout=5)
    seen = []

    def fake_run(argv, **kwargs):
        barrier.wait()  # both have written their files
        item = yaml.safe_load(Path(argv[argv.index("--input-file") + 1]).read_text())
        draft = json.loads(Path(kwargs["env"][qa_replay.DRAFT_ENV]).read_text())
        seen.append((item["thread_id"], draft["thread_id"]))
        raise qa_replay.subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(qa_replay.subprocess, "run", fake_run)
    qa_replay.fan_out(
        lambda t: qa_replay.judge({"thread_id": t}, {"thread_id": t}, tmp_path, "r", tmp_path),
        ["A", "B"],
    )

    assert sorted(seen) == [("A", "A"), ("B", "B")]


def test_the_erosion_passes_stay_with_their_case(tmp_path, monkeypatch):
    """The fan-out is flat over cases and repeats, and the report is per case."""
    script = importlib.import_module("scripts.qa_erosion")
    monkeypatch.setattr(
        script.qa_replay, "judge_passes",
        lambda *a, label, **k: qa_replay.Judgement((label,)),
    )
    out = tmp_path / "out.json"
    script.main(["--repeats", "3", "-o", str(out)])

    results = json.loads(out.read_text())["results"]
    assert len(results) > 1
    for result in results:
        assert [p["verdicts"] for p in result["passes"]] == [
            [f"{result['id']}#{n}"] for n in (1, 2, 3)
        ]


def test_the_bakeoff_verdicts_stay_with_their_arm(tmp_path, monkeypatch):
    script = importlib.import_module("scripts.qa_bakeoff")
    drafts = [
        qa_bakeoff.Draft(thread_id=t, attempt=1, item={}, draft={}) for t in "AB"
    ]
    monkeypatch.setattr(script, "drafts_from_journal", lambda _: drafts)
    monkeypatch.setattr(
        script.qa_replay, "judge",
        lambda *a, model, **k: qa_replay.Judgement(
            ("rejected" if model == "base" else "approved",)),
    )
    journal, out = tmp_path / "run.jsonl", tmp_path / "out.json"
    journal.write_text("")
    monkeypatch.setattr(sys, "argv", [
        "qa_bakeoff", str(journal), "--baseline", "base", "--candidate", "cand", "-o", str(out),
    ])
    with pytest.raises(SystemExit):
        script.main()

    result = json.loads(out.read_text())
    keys = [d.key for d in drafts]
    assert result["baseline"]["verdicts"] == dict.fromkeys(keys, "rejected")
    assert result["candidate"]["verdicts"] == dict.fromkeys(keys, "approved")


def _studio(monkeypatch, *results):
    """`studio run` answering each `(stdout, stderr)` in turn; returns the calls made."""
    calls = []

    def fake_run(argv, **kwargs):
        stdout, stderr = results[min(len(calls), len(results) - 1)]
        calls.append(argv)
        return qa_replay.subprocess.CompletedProcess(argv, 1, stdout, stderr)

    monkeypatch.setattr(qa_replay.subprocess, "run", fake_run)
    monkeypatch.setattr(qa_replay.time, "sleep", lambda _: None)
    return calls


LOCKED = ("", "Error: database is locked\n")
REJECTED = (json.dumps({
    "stages": [{"stage_name": "draft-qa", "output": {"verdict": "rejected"}}],
}), "")


def test_a_replay_that_lost_the_run_store_to_another_is_run_again(tmp_path, monkeypatch):
    calls = _studio(monkeypatch, LOCKED, REJECTED)

    assert qa_replay.judge({}, {}, tmp_path, "r", tmp_path).verdict == "rejected"
    assert len(calls) == 2


def test_a_store_that_stays_locked_ends_as_an_error(tmp_path, monkeypatch):
    calls = _studio(monkeypatch, LOCKED)

    assert qa_replay.judge({}, {}, tmp_path, "r", tmp_path).verdict == qa_replay.ERROR
    assert len(calls) == qa_replay.LOCK_ATTEMPTS


def test_any_other_failure_is_not_run_again(tmp_path, monkeypatch):
    """A gate that re-asks until it likes the answer is not a gate."""
    calls = _studio(monkeypatch, ("", "Error: something else\n"))

    assert qa_replay.judge({}, {}, tmp_path, "r", tmp_path).verdict == qa_replay.ERROR
    assert len(calls) == 1


def test_a_verdict_is_kept_whatever_the_run_store_said(tmp_path, monkeypatch):
    calls = _studio(monkeypatch, (REJECTED[0], LOCKED[1]))

    assert qa_replay.judge({}, {}, tmp_path, "r", tmp_path).verdict == "rejected"
    assert len(calls) == 1
