#!/usr/bin/env bash
# Print "true" where the push commit $1 holds the same tree as the head of the
# merged pull request that made it, changes no input of a cache, and the newest
# run of the workflow file $2 on that head passed. Print "false" otherwise.
#
# A squash merge of a pull request that holds the newest main has the tree of
# the pull request head, so a run of the same workflow on main repeats a
# result. A cache that a run on main saves is the one that each pull request
# reads, so a push that changes a cache input runs the workflow. Each API error
# prints "false", so the push runs its workflow.
set -uo pipefail

sha=$1
workflow=$2
repo=$GITHUB_REPOSITORY
# The files that the uv cache and the image layer cache take their keys from.
cache_inputs='["uv.lock", "pyproject.toml", "Dockerfile", ".dockerignore"]'

tested() {
  local head
  head=$(gh api "repos/$repo/commits/$sha/pulls" \
    --jq '[.[] | select(.merged_at != null)][0].head.sha // empty') || return 1
  [ -n "$head" ] || return 1
  local pushed held
  pushed=$(gh api "repos/$repo/git/commits/$sha" --jq .tree.sha) || return 1
  held=$(gh api "repos/$repo/git/commits/$head" --jq .tree.sha) || return 1
  [ -n "$pushed" ] && [ "$pushed" = "$held" ] || return 1
  local touched
  touched=$(gh api "repos/$repo/commits/$sha" \
    --jq "[.files[].filename | select(IN(${cache_inputs}[]))] | length") || return 1
  [ "$touched" = 0 ] || return 1
  local newest
  newest=$(gh api -X GET "repos/$repo/actions/workflows/$workflow/runs" \
    -f head_sha="$head" -f event=pull_request \
    --jq '.workflow_runs | sort_by(.created_at) | last | .conclusion // empty') \
    || return 1
  [ "$newest" = success ]
}

if tested; then
  echo true
else
  echo false
fi
