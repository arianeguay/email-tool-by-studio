"""Reply delays read beside the lexical bands (STU-2175)."""

from email_classifier import reply_delay
from email_classifier.draft_delta import PENDING_LABEL


def test_latest_incoming_takes_each_conversations_newest_message():
    verdicts = [
        {"thread_id": "T1", "date": "2026-10-16T08:00:00+00:00"},
        {"thread_id": "T1", "date": "2026-10-16T09:00:00Z"},
        {"thread_id": "T2", "date": "2026-10-15T20:00:00+00:00"},
        {"thread_id": "T3"},
    ]
    assert reply_delay.latest_incoming(verdicts) == {
        "T1": "2026-10-16T09:00:00Z", "T2": "2026-10-15T20:00:00+00:00"}


def test_both_delays_on_an_answered_draft_and_none_on_an_open_one():
    rows = [{"thread_id": "T1", "outcome": "rewritten"},
            {"thread_id": "T2", "outcome": PENDING_LABEL}]
    incoming = {"T1": "2026-10-16T08:00:00+00:00", "T2": "2026-10-16T08:00:00+00:00"}
    written = {"T1": "2026-10-16T09:00:00+00:00", "T2": "2026-10-16T09:00:00+00:00"}
    replies = {"T1": {"sent_at": "2026-10-16T11:30:00+00:00", "body": "Oui."}}

    reply_delay.annotate(rows, incoming, written, replies)

    assert rows[0]["incoming_to_reply_h"] == 3.5
    assert rows[0]["draft_to_reply_h"] == 2.5
    assert rows[1]["incoming_to_reply_h"] is None


def test_an_open_draft_is_counted_beside_the_median_never_as_zero():
    rows = [
        {"thread_id": "T1", "outcome": "rewritten",
         "incoming_to_reply_h": 3.5, "draft_to_reply_h": 2.5},
        {"thread_id": "T2", "outcome": "replaced",
         "incoming_to_reply_h": 10.0, "draft_to_reply_h": 9.0},
        {"thread_id": "T3", "outcome": "lightly edited",
         "incoming_to_reply_h": 1.0, "draft_to_reply_h": 0.5},
        {"thread_id": "T4", "outcome": PENDING_LABEL,
         "incoming_to_reply_h": None, "draft_to_reply_h": None},
    ]
    no_draft = [{"thread_id": "U1", "incoming_to_reply_h": 20.0},
                {"thread_id": "U2", "incoming_to_reply_h": 30.0}]

    summary = reply_delay.summarise(rows, no_draft)

    assert summary == {
        "answered": 3, "open": 1,
        "incoming_to_reply_median_h": 3.5, "draft_to_reply_median_h": 2.5,
        "no_draft_replies": 2, "no_draft_incoming_to_reply_median_h": 25.0,
    }


def test_the_baseline_keeps_only_conversations_with_a_reply():
    incoming = {"U1": "2026-10-16T08:00:00+00:00", "U2": "2026-10-16T08:00:00+00:00"}
    replies = {"U1": {"sent_at": "2026-10-17T08:00:00+00:00", "body": "Oui."}}
    assert reply_delay.baseline_rows(incoming, replies) == [
        {"thread_id": "U1", "incoming_to_reply_h": 24.0}]


def test_a_window_pools_every_runs_rows():
    outputs = [
        {"run_id": "r1", "rows": [{"outcome": "rewritten", "incoming_to_reply_h": 2.0,
                                   "draft_to_reply_h": 1.0}],
         "no_draft_rows": [{"incoming_to_reply_h": 30.0}]},
        {"run_id": "r2", "rows": [{"outcome": "replaced", "incoming_to_reply_h": 6.0,
                                   "draft_to_reply_h": 3.0},
                                  {"outcome": PENDING_LABEL}],
         "no_draft_rows": [{"incoming_to_reply_h": 10.0}]},
    ]
    window = reply_delay.window(outputs)
    assert window["runs"] == ["r1", "r2"]
    assert window["answered"] == 2 and window["open"] == 1
    assert window["incoming_to_reply_median_h"] == 4.0
    assert window["draft_to_reply_median_h"] == 2.0
    assert window["no_draft_incoming_to_reply_median_h"] == 20.0


def test_the_window_keeps_each_conversations_newest_message_inside_it():
    reports = [
        {"verdicts": [{"thread_id": "U1", "date": "2026-10-31T23:00:00+00:00"},
                      {"thread_id": "U2", "date": "2026-11-02T08:00:00+00:00"}]},
        {"verdicts": [{"thread_id": "U1", "date": "2026-11-03T08:00:00+00:00"},
                      {"thread_id": "U3", "date": "2026-12-01T08:00:00+00:00"}]},
    ]
    assert reply_delay.window_incoming(reports, "2026-11-01", "2026-12-01") == {
        "U1": "2026-11-03T08:00:00+00:00", "U2": "2026-11-02T08:00:00+00:00"}


def test_drafted_since_takes_ok_writes_from_any_run_on_or_after_the_window_start():
    journal = [
        {"run_id": "r1", "thread_id": "T1", "status": "ok",
         "timestamp": "2026-11-02T08:00:00+00:00"},
        {"run_id": "r2", "thread_id": "T2", "status": "ok",
         "timestamp": "2026-12-01T00:05:00+00:00"},
        {"run_id": "r3", "thread_id": "T3", "status": "error",
         "timestamp": "2026-11-02T08:00:00+00:00"},
        {"run_id": "r4", "thread_id": "T4", "status": "ok",
         "timestamp": "2026-10-30T08:00:00+00:00"},
    ]
    assert reply_delay.drafted_since(journal, "2026-11-01") == {"T1", "T2"}


def test_a_window_baseline_replaces_the_one_each_output_carries():
    outputs = [{"run_id": "r1", "rows": [], "no_draft_rows": [{"incoming_to_reply_h": 30.0}]}]
    no_draft = [{"incoming_to_reply_h": 2.0}, {"incoming_to_reply_h": 4.0}]
    window = reply_delay.window(outputs, no_draft)
    assert window["no_draft_replies"] == 2
    assert window["no_draft_incoming_to_reply_median_h"] == 3.0
