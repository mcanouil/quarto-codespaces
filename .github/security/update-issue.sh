#!/usr/bin/env bash
# Rewrite the pinned issue of unfixed findings.
#
# Usage: update-issue.sh <issue.md> <new-critical.txt> <run-url>
# Env:   GH_TOKEN, GITHUB_REPOSITORY
set -euo pipefail

if [ "$#" -ne 3 ]; then
  echo "usage: update-issue.sh <issue.md> <new-critical.txt> <run-url>" >&2
  exit 1
fi

body_file="$1"
critical_file="$2"
run_url="$3"
label="security-status"
assignee="mcanouil"
title="Security status: unfixed findings"

: "${GH_TOKEN:?GH_TOKEN is not set}"
: "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}"

for file in "${body_file}" "${critical_file}"; do
  if [ ! -f "${file}" ]; then
    echo "error: ${file} not found. Run findings.py first." >&2
    exit 1
  fi
done

gh label create "${label}" \
  --repo "${GITHUB_REPOSITORY}" \
  --description "Unfixed vulnerability findings" \
  --color "B60205" >/dev/null 2>&1 || true

number="$(gh issue list \
  --repo "${GITHUB_REPOSITORY}" \
  --label "${label}" \
  --state open \
  --limit 1 \
  --json number \
  --jq '.[0].number // empty')"

if [ -z "${number}" ]; then
  url="$(gh issue create \
    --repo "${GITHUB_REPOSITORY}" \
    --title "${title}" \
    --body-file "${body_file}" \
    --label "${label}" \
    --assignee "${assignee}")"
  number="${url##*/}"
  echo "Created issue #${number}."
else
  gh issue edit "${number}" \
    --repo "${GITHUB_REPOSITORY}" \
    --body-file "${body_file}"
  echo "Updated issue #${number}."
fi

if [ -s "${critical_file}" ]; then
  comment="$(mktemp)"
  {
    echo "New unfixed CRITICAL findings:"
    echo
    sed 's/^/- /' "${critical_file}"
    echo
    echo "Run: ${run_url}"
  } >"${comment}"
  gh issue comment "${number}" \
    --repo "${GITHUB_REPOSITORY}" \
    --body-file "${comment}"
  rm -f "${comment}"
fi

# The $id is a GraphQL variable, not a shell expansion.
# shellcheck disable=SC2016
pin_query='mutation($id: ID!) { pinIssue(input: {issueId: $id}) { issue { number } } }'
node_id="$(gh issue view "${number}" --repo "${GITHUB_REPOSITORY}" --json id --jq .id)"
if ! gh api graphql \
  -f query="${pin_query}" \
  -f id="${node_id}" >/dev/null; then
  echo "warning: could not pin issue #${number}. It stays unpinned." >&2
fi
