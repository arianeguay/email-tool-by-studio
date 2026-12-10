"""`linear_project-read_client` (STU-2185): the sender's client file, read from Linear.

A deployment that answers clients keeps one Linear project per client, and names that
team as `linear_team` in its policy. A project belongs to the sender when its name,
summary or description carries their address. Nothing is ever written to Linear.

The address is the run's, never the agent's (`from_context` in the tool file): a mail
that asks about another client cannot make the drafter read that client's project. A
From is forgeable, so a mail whose reply goes to another address than its From gets none:
the draft would carry one person's file to someone else.
"""

import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from email.utils import parseaddr
from pathlib import Path

from email_classifier import deployment
from email_classifier.stage1.policy import load_policy

URL = "https://api.linear.app/graphql"
TOKEN_URL = "https://api.linear.app/oauth/token"
TIMEOUT_SECONDS = 30

_ADDRESS = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")

PROJECTS = """query($team: String!, $after: String) {
  teams(filter: { key: { eq: $team } }) { nodes {
    projects(first: 50, after: $after) {
      nodes { id name description content }
      pageInfo { hasNextPage endCursor } } } } }"""

ISSUES = """query($id: String!) { project(id: $id) {
  issues(first: 100, filter: { state: { type: { nin: ["completed", "canceled", "duplicate"] } } }) {
    nodes { title dueDate state { name } } } } }"""


def _post(url: str, body: bytes, headers: dict[str, str]) -> dict:
    request = urllib.request.Request(url, body, headers)
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return json.load(response)


def _token() -> str:
    """A client-credentials token of the Linear app the environment names.

    Asking for scopes other than the app's other tokens carry replaces those tokens
    (Linear's OAuth docs), so an app shared with other scripts sets LINEAR_SCOPES to theirs.
    """
    missing = [k for k in ("LINEAR_CLIENT_ID", "LINEAR_CLIENT_SECRET") if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"[ERROR] linear_team is set but {' and '.join(missing)} is not")
    form = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": os.environ["LINEAR_CLIENT_ID"],
        "client_secret": os.environ["LINEAR_CLIENT_SECRET"],
        "scope": os.environ.get("LINEAR_SCOPES") or "read",
    }).encode()
    return _post(TOKEN_URL, form, {})["access_token"]


def client():
    """A `gql(query, **variables)` callable holding one token for the process."""
    headers = {"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"}

    def gql(query: str, **variables) -> dict:
        body = _post(URL, json.dumps({"query": query, "variables": variables}).encode(), headers)
        if body.get("errors"):
            raise RuntimeError("; ".join(e.get("message", "?") for e in body["errors"]))
        return body["data"]

    return gql


def _projects(gql, team: str) -> list[dict]:
    found, after = [], None
    while True:
        teams = gql(PROJECTS, team=team, after=after)["teams"]["nodes"]
        if not teams:
            raise ValueError(f"linear_team {team!r} names no team this app can read")
        page = teams[0]["projects"]
        found += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return found
        after = page["pageInfo"]["endCursor"]


def _names(project: dict, address: str) -> bool:
    text = "\n".join(project.get(k) or "" for k in ("name", "description", "content"))
    return address in {found.casefold() for found in _ADDRESS.findall(text)}


def lookup(sender: str, team: str, gql) -> dict:
    """The projects naming `sender`'s address, each with its open issues."""
    address = parseaddr(sender)[1].casefold()
    if not address:
        return {"projects": []}
    return {"projects": [
        {"source": f"linear:{project['name']}",
         "summary": project.get("description") or "",
         "description": project.get("content") or "",
         "open_issues": [
             {"title": i["title"], "state": i["state"]["name"], "due_date": i["dueDate"]}
             for i in gql(ISSUES, id=project["id"])["project"]["issues"]["nodes"]]}
        for project in _projects(gql, team) if _names(project, address)
    ]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--policy", default=str(deployment.ROOT / "rules/policy.yaml"))
    args = parser.parse_args()

    mail = json.load(sys.stdin)
    team = load_policy(Path(args.policy)).linear_team
    result = {"projects": []}
    if team and not mail["replies_elsewhere"]:
        result = lookup(mail["sender"], team, client())
    json.dump(result, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
