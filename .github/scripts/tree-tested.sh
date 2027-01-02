#!/usr/bin/env bash
# Print "true" where the push commit $1 holds the same tree as the head of the
# merged pull request that made it, changes no input of a cache and no research
# record, and the newest run of the workflow file $2 on that head passed. Print
# "false" otherwise.
#
# A squash merge of a pull request that holds the newest main has the tree of
# the pull request head, so a run of the same workflow on main repeats a
# result. A cache that a run on main saves is the one that each pull request
# reads, so a push that changes a cache input runs the workflow. A pull request
# that changes only research records gets the short run of ci.yml
# (short_run.py). A short run is no proof of the full suite, so a push that
# changes a research record runs the workflow too. Each API error prints
# "false", so the push runs its workflow.
set -uo pipefail

sha=$1
workflow=$2
repo=$GITHUB_REPOSITORY
# The files that the uv cache and the image layer cache take their keys from:
# each COPY source of the Dockerfile before its last layer, the Dockerfile and
# .dockerignore, and each workflow file, which sets the Python version.
# tests/test_workflow_lints.py holds the list to the Dockerfile.
cache_inputs='[
  "Dockerfile",
  ".dockerignore",
  "pyproject.toml",
  "uv.lock",
  "LICENSE",
  "LICENSE-CC-BY-SA-4.0.txt",
  "NOTICE",
  "src/image_cuts.py",
  "diagram_reader/package.json",
  "diagram_reader/package-lock.json",
  "diagram_reader/build.mjs",
  "diagram_reader/elk-stub.mjs",
  "diagram_reader/read.mjs",
  "image_decoder/Cargo.toml",
  "image_decoder/Cargo.lock",
  "image_decoder/rust-toolchain.toml",
  "image_decoder/.cargo/config.toml",
  "image_decoder/src/main.rs",
  "image_decoder/src/lockdown.rs",
  "rule_engine/Cargo.toml",
  "rule_engine/Cargo.lock",
  "rule_engine/.cargo/config.toml",
  "rule_engine/rust-toolchain.toml",
  "rule_engine/src/main.rs",
  "rule_engine/src/allow.rs",
  "rule_engine/src/memory.rs"
]'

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
  # Each page of files prints its own count, so only one "0" line passes.
  touched=$(gh api --paginate "repos/$repo/commits/$sha" \
    --jq "[.files[].filename | select(IN(${cache_inputs}[]) or startswith(\".github/workflows/\") or startswith(\"docs/research/\"))] | length") \
    || return 1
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
