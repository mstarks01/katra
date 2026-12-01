#!/usr/bin/env bash
# Print "true" where the push commit $1 holds the same tree as the head of the
# merged pull request that made it, and each check named in $2... passed on
# that head in a GitHub Actions run. Print "false" otherwise.
#
# A squash merge of a pull request that holds the newest main has the tree of
# the pull request head, so a run of the same checks on main repeats a result.
# Each API error prints "false", so the push runs its checks.
set -uo pipefail

sha=$1
shift
repo=$GITHUB_REPOSITORY

tested() {
  local head
  head=$(gh api "repos/$repo/commits/$sha/pulls" \
    --jq '[.[] | select(.merged_at != null)][0].head.sha // empty') || return 1
  [ -n "$head" ] || return 1
  local pushed held
  pushed=$(gh api "repos/$repo/git/commits/$sha" --jq .tree.sha) || return 1
  held=$(gh api "repos/$repo/git/commits/$head" --jq .tree.sha) || return 1
  [ -n "$pushed" ] && [ "$pushed" = "$held" ] || return 1
  local name passed
  for name in "$@"; do
    passed=$(gh api -X GET "repos/$repo/commits/$head/check-runs" \
      -f check_name="$name" -f filter=all \
      --jq '[.check_runs[] | select(.app.slug == "github-actions" and .conclusion == "success")] | length') \
      || return 1
    [ "${passed:-0}" -gt 0 ] || return 1
  done
}

if tested "$@"; then
  echo true
else
  echo false
fi
