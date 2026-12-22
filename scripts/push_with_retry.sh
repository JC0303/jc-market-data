#!/usr/bin/env bash
# Push the current commit to a branch, retrying when another workflow pushed
# first. Several workflows write to main within seconds of each other (the TW
# data job triggers three more), and a single `git pull --rebase && git push`
# loses that race (rank.yml, 2026-11-25, run 45689218116).
# A rebase conflict is not retried away: after the last attempt it fails loudly.
set -uo pipefail
branch="${1:-${GITHUB_REF_NAME:-main}}"
attempts="${PUSH_RETRY_ATTEMPTS:-5}"
for ((i = 1; i <= attempts; i++)); do
  if git pull --rebase origin "$branch" && git push origin "HEAD:$branch"; then
    exit 0
  fi
  git rebase --abort >/dev/null 2>&1 || true
  echo "push to $branch failed (attempt $i/$attempts)" >&2
  if ((i < attempts)); then sleep "${PUSH_RETRY_SLEEP:-$((i * 7))}"; fi
done
echo "giving up: could not push to $branch" >&2
exit 1
