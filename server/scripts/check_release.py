#!/usr/bin/env python3
"""Check Expensify/App for a new staging release and push an alarm via FCM.

A *new* staging release is a tag shaped like ``9.5.63-0-staging``: the build
number after the dash is 0. Later builds of the same version (``-1-staging``,
``-2-staging``...) are cherry-picks and are ignored.

Environment:
  GITHUB_TOKEN              Token for the GitHub API (Actions provides one).
  FCM_SERVICE_ACCOUNT_JSON  Firebase service-account key (JSON text).
  FCM_TOPIC                 FCM topic the app subscribes to (default: staging-releases).
  SOURCE_REPO               Repo to watch (default: Expensify/App).
  STATE_FILE                Where the last seen tag is kept (default: state/last_release.txt).
  TEST_ALARM                "true" to send a test alarm and do nothing else.
  DRY_RUN                   "true" to print what would happen without sending or saving.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

SOURCE_REPO = os.environ.get("SOURCE_REPO", "Expensify/App")
STATE_FILE = Path(os.environ.get("STATE_FILE", "state/last_release.txt"))
FCM_TOPIC = os.environ.get("FCM_TOPIC", "staging-releases")
DRY_RUN = os.environ.get("DRY_RUN", "").lower() == "true"
TEST_ALARM = os.environ.get("TEST_ALARM", "").lower() == "true"

NEW_STAGING_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)-0-staging$")


def log(msg: str) -> None:
    print(msg, flush=True)


def set_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


def version_key(tag: str) -> tuple[int, int, int]:
    m = NEW_STAGING_RE.match(tag)
    if not m:
        raise ValueError(f"not a new-staging tag: {tag}")
    return tuple(int(x) for x in m.groups())  # type: ignore[return-value]


def fetch_releases() -> list[dict]:
    fixture = os.environ.get("RELEASES_FILE")  # for local testing only
    if fixture:
        return json.loads(Path(fixture).read_text(encoding="utf-8"))
    url = f"https://api.github.com/repos/{SOURCE_REPO}/releases?per_page=50"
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


def newest_staging_release(releases: list[dict]) -> dict | None:
    candidates = [r for r in releases if NEW_STAGING_RE.match(r.get("tag_name", ""))]
    if not candidates:
        return None
    return max(candidates, key=lambda r: version_key(r["tag_name"]))


def read_state() -> str | None:
    if STATE_FILE.exists():
        value = STATE_FILE.read_text(encoding="utf-8").strip()
        return value or None
    return None


def write_state(tag: str) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(tag + "\n", encoding="utf-8")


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

    releases = fetch_releases()
    latest = newest_staging_release(releases)
    if latest is None:
        log("No '-0-staging' release found in the latest 50 releases.")
        return

    tag = latest["tag_name"]
    last_seen = read_state()
    log(f"Newest new-staging release: {tag} (published {latest.get('published_at')}); last seen: {last_seen}")

    if last_seen is None:
        # First run: remember the current release without ringing, so setting
        # up doesn't set off an alarm for a release that's already out.
        log("No saved state yet; saving the current release without alarming.")
        if not DRY_RUN:
            write_state(tag)
            set_output("changed", "true")
        return

    try:
        is_newer = version_key(tag) > version_key(last_seen)
    except ValueError:
        is_newer = tag != last_seen

    if not is_newer:
        log("Nothing new.")
        return

    log(f"NEW staging release: {tag}")
    send_push({
        "type": "release",
        "tag": tag,
        "url": latest.get("html_url", f"https://github.com/{SOURCE_REPO}/releases"),
        "published_at": latest.get("published_at") or "",
    })
    if not DRY_RUN:
        write_state(tag)
        set_output("changed", "true")
    set_output("tag", tag)


if __name__ == "__main__":
    main()
