"""How long a reply took once a draft was waiting, against replies sent with none (STU-2175).

Similarity asks whether the reviewer kept our words. A reviewer can rewrite every draft
and still answer sooner because one was waiting, so the delay is read beside it: from
the incoming message to the reply, from our draft's write to the reply, and from the
incoming message to the reply on conversations the tool never drafted, the baseline.

A draft still in the folder has not been answered: it is counted as open, never as a
zero delay, which would read as the fastest reply of the window.

Pure: `reviewed` reads the mailbox, this does the arithmetic.
"""

from datetime import datetime
from statistics import median

from email_classifier.draft_delta import PENDING_LABEL


def _instant(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def hours(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    return round((_instant(end) - _instant(start)).total_seconds() / 3600, 2)


def latest_incoming(verdicts: list[dict]) -> dict[str, str]:
    """Each conversation's most recent message date in the report: the one replied to."""
    latest: dict[str, str] = {}
    for v in verdicts:
        thread_id, at = v.get("thread_id"), v.get("date")
        if thread_id and at and (thread_id not in latest
                                 or _instant(at) > _instant(latest[thread_id])):
            latest[thread_id] = at
    return latest


def annotate(rows: list[dict], incoming: dict[str, str], written: dict[str, str],
             replies: dict[str, dict]) -> None:
    """Add both delays to every row whose draft was answered."""
    for row in rows:
        sent_at = replies.get(row["thread_id"], {}).get("sent_at")
        row["incoming_to_reply_h"] = hours(incoming.get(row["thread_id"]), sent_at)
        row["draft_to_reply_h"] = hours(written.get(row["thread_id"]), sent_at)


def window_incoming(reports: list[dict], since: str, until: str | None) -> dict[str, str]:
    """Each conversation's newest message across every report, kept when its day is in
    [since, until): a conversation is read once, whichever run classified it (STU-2187)."""
    incoming = latest_incoming([v for r in reports for v in r.get("verdicts", [])])
    return {t: at for t, at in incoming.items()
            if since <= at[:10] and (until is None or at[:10] < until)}


def drafted_since(journal: list[dict], since: str) -> set[str]:
    """Conversations any run wrote a draft for on or after `since`.

    No upper bound: a message late on the window's last day drafted just after it
    still had a draft waiting, and does not belong in the baseline.
    """
    return {e["thread_id"] for e in journal
            if e.get("status") == "ok" and e.get("thread_id")
            and (e.get("timestamp") or "")[:10] >= since}


def baseline_rows(incoming: dict[str, str], replies: dict[str, dict]) -> list[dict]:
    """Conversations answered with no draft of ours, one row per reply."""
    rows = []
    for thread_id, reply in sorted(replies.items()):
        delay = hours(incoming.get(thread_id), reply.get("sent_at"))
        if delay is not None:
            rows.append({"thread_id": thread_id, "incoming_to_reply_h": delay})
    return rows


def _median(values: list[float]) -> float | None:
    return round(median(values), 2) if values else None


def summarise(rows: list[dict], no_draft: list[dict]) -> dict:
    """Medians over the answered rows; open drafts counted beside them, not in them."""
    answered = [r for r in rows if r.get("incoming_to_reply_h") is not None]
    return {
        "answered": len(answered),
        "open": sum(1 for r in rows if r.get("outcome") == PENDING_LABEL),
        "incoming_to_reply_median_h": _median([r["incoming_to_reply_h"] for r in answered]),
        "draft_to_reply_median_h": _median([r["draft_to_reply_h"] for r in answered
                                            if r.get("draft_to_reply_h") is not None]),
        "no_draft_replies": len(no_draft),
        "no_draft_incoming_to_reply_median_h":
            _median([r["incoming_to_reply_h"] for r in no_draft]),
    }


def window(outputs: list[dict], no_draft: list[dict] | None = None) -> dict:
    """The same medians over several runs' `reviewed` outputs.

    `no_draft` is the baseline read over the window's reports; without it, the
    baseline each output carries, which only covers runs that drafted.
    """
    rows = [r for out in outputs for r in out.get("rows", [])]
    if no_draft is None:
        no_draft = [r for out in outputs for r in out.get("no_draft_rows", [])]
    return {"runs": [out.get("run_id") for out in outputs], **summarise(rows, no_draft)}
