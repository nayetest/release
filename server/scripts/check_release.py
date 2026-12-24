#!/usr/bin/env python3
"""Check Expensify/App for a new Deploy Checklist and push an alarm via FCM.

Each release cycle starts with OSBotify opening one "Deploy Checklist" issue
labelled ``StagingDeployCash``. That new issue is the only thing that rings.
Cherry-picks only edit the version inside the open issue, so they don't ring.

Environment:
  GITHUB_TOKEN              Token for the GitHub API (Actions provides one).
  FCM_SERVICE_ACCOUNT_JSON  Firebase service-account key (JSON text).
  FCM_TOPIC                 FCM topic the app subscribes to (default: staging-releases).
  SOURCE_REPO               Repo to watch (default: Expensify/App).
  STATE_FILE                Where the last seen issue number is kept (default: state/last_checklist.txt).
  TEST_ALARM                "true" to send a test alarm and do nothing else.
  DRY_RUN                   "true" to print what would happen without sending or saving.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

SOURCE_REPO = os.environ.get("SOURCE_REPO", "Expensify/App")
STATE_FILE = Path(os.environ.get("STATE_FILE", "state/last_checklist.txt"))
FCM_TOPIC = os.environ.get("FCM_TOPIC", "staging-releases")
DRY_RUN = os.environ.get("DRY_RUN", "").lower() == "true"
TEST_ALARM = os.environ.get("TEST_ALARM", "").lower() == "true"

CHECKLIST_LABEL = "StagingDeployCash"
CHECKLIST_AUTHOR = "OSBotify"
VERSION_RE = re.compile(r"Release Version:\**\s*`?(\d+\.\d+\.\d+-\d+)")


def log(msg: str) -> None:
    print(msg, flush=True)


def set_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


def checklist_name(issue: dict) -> str:
    """The version the checklist is for, or its title if the body has none."""
    m = VERSION_RE.search(issue.get("body") or "")
    return m.group(1) if m else issue["title"]


def fetch_checklists() -> list[dict]:
    fixture = os.environ.get("CHECKLISTS_FILE")  # for local testing only
    if fixture:
        return json.loads(Path(fixture).read_text(encoding="utf-8"))
    query = urllib.parse.urlencode({
        "labels": CHECKLIST_LABEL,
        "creator": CHECKLIST_AUTHOR,
        "state": "all",
        "sort": "created",
        "direction": "desc",
        "per_page": 10,
    })
    url = f"https://api.github.com/repos/{SOURCE_REPO}/issues?{query}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "release-notifier",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def newest_checklist(issues: list[dict]) -> dict | None:
    # GitHub's issues API returns pull requests too; skip those.
    candidates = [i for i in issues if "pull_request" not in i]
    return max(candidates, key=lambda i: i["number"], default=None)


def read_state() -> int | None:
    if STATE_FILE.exists():
        value = STATE_FILE.read_text(encoding="utf-8").strip()
        return int(value) if value else None
    return None


def write_state(number: int) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(f"{number}\n", encoding="utf-8")


def fcm_access_token(service_account: dict) -> str:
    # Imported here so DRY_RUN / logic tests don't need google-auth installed.
    from google.oauth2 import service_account as sa
    from google.auth.transport.requests import Request

    creds = sa.Credentials.from_service_account_info(
        service_account,
        scopes=["https://www.googleapis.com/auth/firebase.messaging"],
    )
    creds.refresh(Request())
    return creds.token


def send_push(data: dict[str, str]) -> None:
    if DRY_RUN:
        log(f"[dry run] would push to topic '{FCM_TOPIC}': {data}")
        return
    raw = os.environ.get("FCM_SERVICE_ACCOUNT_JSON")
    if not raw:
        sys.exit("FCM_SERVICE_ACCOUNT_JSON is not set; add it as a repository secret.")
    service_account = json.loads(raw)
    project_id = service_account["project_id"]
    token = fcm_access_token(service_account)

    body = {
        "message": {
            "topic": FCM_TOPIC,
            # Data-only message: the app always gets it in onMessageReceived,
            # even in the background, and decides itself how to alarm.
            "data": data,
            "android": {"priority": "HIGH", "ttl": "3600s"},
        }
    }
    req = urllib.request.Request(
        f"https://fcm.googleapis.com/v1/projects/{project_id}/messages:send",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        log(f"FCM accepted: {resp.read().decode()}")


def main() -> None:
    set_output("changed", "false")

    if TEST_ALARM:
        log("Sending a test alarm.")
        send_push({
            "type": "test",
            "tag": "TEST ALARM",
            "url": f"https://github.com/{SOURCE_REPO}/releases",
            "published_at": "",
        })
        return

    latest = newest_checklist(fetch_checklists())
    if latest is None:
        log(f"No {CHECKLIST_LABEL} issue found.")
        return

    number = latest["number"]
    name = checklist_name(latest)
    last_seen = read_state()
    log(f"Newest checklist: #{number} for {name} (opened {latest['created_at']}); last seen: {last_seen}")

    if last_seen is None:
        # First run: remember the current checklist without ringing, so setting
        # up doesn't set off an alarm for a release that's already out.
        log("No saved state yet; saving the current checklist without alarming.")
        if not DRY_RUN:
            write_state(number)
            set_output("changed", "true")
        return

    if number <= last_seen:
        log("Nothing new.")
        return

    log(f"NEW deploy checklist: #{number} for {name}")
    send_push({
        "type": "release",
        "tag": name,
        "url": latest["html_url"],
        "published_at": latest["created_at"],
    })
    if not DRY_RUN:
        write_state(number)
        set_output("changed", "true")
    set_output("tag", name)


if __name__ == "__main__":
    main()
