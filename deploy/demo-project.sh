#!/bin/sh
# Live demo (#106, option A): any public GitHub project through the real hosted path.
#
#   sh deploy/demo-project.sh owner/name [docs-dir]
#
# 1. forks it into 19BROS as demo-<name> (an existing fork is reused and synced, so it can run again),
# 2. turns off the project's own workflows and adds deploy/demo/notinspec.yml as the only one,
# 3. registers the fork with our service on the VM as project <name> (`notinspec db add-project`),
# 4. starts the run: our isolated builder, then the Action uploads the XML with OIDC.
#
# Needs gh signed in as a member of 19BROS with the `repo` and `workflow` scopes, and
# `ssh notinspec` (STU network or VPN). Uploads must be on on the VM (NOTINSPEC_UPLOADS_ENABLED).
set -eu

usage() { echo "usage: sh deploy/demo-project.sh owner/name [docs-dir]" >&2; exit 2; }
die() { echo "error: $*" >&2; exit 1; }
# Values below end up in commands run with sudo on the VM: GitHub's own character sets only.
# `case` checks the whole string (grep -x checks each line, so a newline would slip through).
safe() { case $2 in '' | *[!A-Za-z0-9._/-]*) die "unexpected $1: $2" ;; esac; }

[ $# -ge 1 ] && [ $# -le 2 ] || usage
safe owner/name "$1"
docs_dir=${2:-}

org=19BROS
workflow=notinspec.yml
# both claim extractors (qwen, also the L2 writer, and Luna, #199), and both models under test
# (NOTINSPEC_EVALUATION_MODEL on the VM picks one, #174); add-project replaces the whole list on
# every run. Not claude-haiku-5.5-fiit: the FIIT proxy answers 400 "credit balance is too low"
# (2026-12-06), and one failed extractor fails the whole run (#164).
models="--allowed-model qwen3.8-flash-next --allowed-model gpt-6-luna-fiit --allowed-model qwen/qwen3.8-27b --allowed-model openai/gpt-oss-20b"
here=$(dirname "$0")
err=$(mktemp)
trap 'rm -f "$err"' EXIT

# the project's current owner/name: GitHub follows renames (ambv/black is psf/black) and fixes case
src=$(gh api "repos/$1" --jq .full_name)
safe "repository name" "$src"
[ "$(gh api "repos/$src" --jq .private)" = false ] || die "$src is private; the server takes public repos only"
project=${src#*/}  # the project's own name in prompts and in the web; demo- is only the fork's
fork=$org/demo-$project

# 1. fork; GitHub creates it in the background, so wait until it answers
if gh api "repos/$fork" > /dev/null 2>&1; then
  existing=true
else
  existing=false
  # shortcut: if 19BROS already had a fork of $src under another name, gh renames it to demo-<name>
  gh repo fork "$src" --org "$org" --fork-name "demo-$project" --clone=false --default-branch-only
fi
tries=0
until gh api "repos/$fork" > /dev/null 2>&1; do
  tries=$((tries + 1))
  [ "$tries" -le 30 ] || die "the fork $fork did not appear"
  sleep 2
done
# another owner/<same name> maps to the same demo-<name>: never push our workflow into it
parent=$(gh api "repos/$fork" --jq 'if .fork then .parent.full_name else "" end')
[ "$parent" = "$src" ] || die "$fork exists but is not a fork of $src (parent: ${parent:-none})"
fork=$(gh api "repos/$fork" --jq .full_name)
id=$(gh api "repos/$fork" --jq .id)
branch=$(gh api "repos/$fork" --jq .default_branch)
[ "$(gh api "repos/$fork" --jq .private)" = false ] || die "$fork is private; the server takes public repos only"
safe "fork name" "$fork"
safe "repository id" "$id"
safe "default branch" "$branch"

# 2. Actions off first, so neither the sync nor our push starts any of the project's workflows
#    (a fresh fork has them off; an earlier run that stopped half-way may have left them on)
gh api -X PUT "repos/$fork/actions/permissions" -F enabled=false > /dev/null ||
  die "could not turn off Actions in $fork"
if [ "$existing" = true ]; then
  gh api -X POST "repos/$fork/merge-upstream" -f branch="$branch" > /dev/null 2> "$err" ||
    echo "warning: could not sync $fork with $src ($(cat "$err")); the run uses the fork as it is" >&2
fi
# the file's sha when our workflow is already there; a 404 means a fresh fork, any other error stops
if ! current=$(gh api "repos/$fork/contents/.github/workflows/$workflow?ref=$branch" --jq .sha 2> "$err"); then
  grep -q 'HTTP 404' "$err" || die "could not read $workflow in $fork: $(cat "$err")"
  current=
fi
content=$(base64 < "$here/demo/notinspec.yml" | tr -d '\n')
gh api -X PUT "repos/$fork/contents/.github/workflows/$workflow" \
  -f message="NOT-IN-SPEC live demo workflow" -f content="$content" -f branch="$branch" \
  ${current:+-f sha="$current"} > /dev/null
gh api -X PUT "repos/$fork/actions/permissions" -F enabled=true > /dev/null
tries=0
until gh api -X PUT "repos/$fork/actions/workflows/$workflow/enable" > /dev/null 2>&1; do
  tries=$((tries + 1))
  [ "$tries" -le 15 ] || die "GitHub does not list $workflow in $fork yet; run the script again"
  sleep 2
done
# and every other workflow off for good: their schedules and pushes are not ours to run
# (listed first, so a failed listing stops the script under set -e; a pipe would hide it)
others=$(gh api "repos/$fork/actions/workflows" --paginate \
  --jq ".workflows[] | select(.path != \".github/workflows/$workflow\" and .state == \"active\") | .id")
for other in $others; do
  gh api -X PUT "repos/$fork/actions/workflows/$other/disable" > /dev/null
done

# 3. register (or update) the project: uploads only from the fork's id, this workflow and its
#    default branch. add-project overwrites a project of the same name, so never take another's.
# shellcheck disable=SC2029 # $project expands here on purpose, after `safe`
registered=$(ssh notinspec "sudo docker exec notinspec-postgres-1 psql -U notinspec -d notinspec -tAc \"SELECT coalesce(repository, '') FROM project WHERE slug = '$project'\"")
[ -z "$registered" ] || [ "$registered" = "$fork" ] ||
  die "project $project is registered for $registered, not $fork"
# shellcheck disable=SC2086 # $models is two flags with their values
ssh notinspec sudo docker exec notinspec-worker-1 notinspec db add-project "$project" \
  --repository "$fork" --repository-id "$id" --default-branch "$branch" --workflow "$workflow" $models

# 4. run
commit=$(gh api "repos/$fork/commits/$branch" --jq .sha)
if [ -n "$docs_dir" ]; then
  gh workflow run "$workflow" -R "$fork" --ref "$branch" -f docs-dir="$docs_dir"
else
  gh workflow run "$workflow" -R "$fork" --ref "$branch"
fi
echo "Started on $fork@$commit: https://github.com/$fork/actions/workflows/$workflow"
echo "The Action prints the run's web URL when the server has accepted the upload."
