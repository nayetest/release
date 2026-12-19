#!/usr/bin/env bash
# Start the "Check for new staging release" workflow, the same call the
# external cron service makes. Use it to check your token before pasting it
# into the cron service.
#
#   GH_DISPATCH_TOKEN=github_pat_... ./scripts/trigger.sh OWNER/REPO [ref]
#
# Prints "OK (204)" when GitHub accepted it.
set -euo pipefail

repo="${1:?usage: trigger.sh OWNER/REPO [ref]}"
ref="${2:-main}"
: "${GH_DISPATCH_TOKEN:?set GH_DISPATCH_TOKEN to your fine-grained token}"

status=$(curl -sS -o /dev/stderr -w '%{http_code}' -X POST \
  -H "Authorization: Bearer ${GH_DISPATCH_TOKEN}" \
  -H "Accept: application/vnd.github+json" \
  -H "X-GitHub-Api-Version: 2022-11-28" \
  "https://api.github.com/repos/${repo}/actions/workflows/check-release.yml/dispatches" \
  -d "{\"ref\":\"${ref}\"}")

if [ "$status" = "204" ]; then
  echo "OK (204): workflow started. See https://github.com/${repo}/actions"
else
  echo "Failed with HTTP $status" >&2
  exit 1
fi
