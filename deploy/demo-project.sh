#!/bin/sh
# Live demo (#106, option A): any public GitHub project through the real hosted path.
#
#   sh deploy/demo-project.sh owner/name [docs-dir]
#
# 1. forks it into 19BROS as demo-<name> (an existing fork is reused, so it can run again),
# 2. turns off the project's own workflows and adds deploy/demo/notinspec.yml as the only one,
# 3. registers the fork with our service on the VM (`notinspec db add-project`, over SSH),
# 4. starts the run: our isolated builder, then the Action uploads the XML with OIDC.
#
# Needs gh signed in as a member of 19BROS with the `repo` and `workflow` scopes, and
# `ssh notinspec` (STU network or VPN). Uploads must be on on the VM (NOTINSPEC_UPLOADS_ENABLED).
set -eu

usage() { echo "usage: sh deploy/demo-project.sh owner/name [docs-dir]" >&2; exit 2; }
die() { echo "error: $*" >&2; exit 1; }

[ $# -ge 1 ] && [ $# -le 2 ] || usage
src=$1
docs_dir=${2:-}
# these end up in a command run with sudo on the VM: GitHub's own character sets only
printf '%s' "$src" | grep -Eqx '[A-Za-z0-9-]+/[A-Za-z0-9._-]+' || die "not owner/name: $src"

org=19BROS
name=demo-${src#*/}
fork=$org/$name
workflow=notinspec.yml
here=$(dirname "$0")

# 1. fork; GitHub creates it in the background, so wait until it answers
if ! gh api "repos/$fork" > /dev/null 2>&1; then
  gh repo fork "$src" --org "$org" --fork-name "$name" --clone=false --default-branch-only
fi
tries=0
until gh api "repos/$fork" > /dev/null 2>&1; do
  tries=$((tries + 1))
  [ "$tries" -le 30 ] || die "the fork $fork did not appear"
  sleep 2
done
# another owner/<same name> maps to the same demo-<name>: never push our workflow into it
parent=$(gh api "repos/$fork" --jq 'if .fork then .parent.full_name else "" end')
[ "$(printf '%s' "$parent" | tr 'A-Z' 'a-z')" = "$(printf '%s' "$src" | tr 'A-Z' 'a-z')" ] ||
  die "$fork exists but is not a fork of $src (parent: ${parent:-none})"
id=$(gh api "repos/$fork" --jq .id)
branch=$(gh api "repos/$fork" --jq .default_branch)
[ "$(gh api "repos/$fork" --jq .private)" = false ] || die "$fork is private; the server takes public repos only"
printf '%s' "$id" | grep -Eqx '[0-9]+' || die "unexpected repository id: $id"
printf '%s' "$branch" | grep -Eqx '[A-Za-z0-9._/-]+' || die "unexpected default branch: $branch"

# 2. our workflow. A fresh fork has every workflow off, so this push starts none of them.
current=$(gh api "repos/$fork/contents/.github/workflows/$workflow?ref=$branch" --jq .sha 2> /dev/null || true)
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

# 3. register (or update) the fork: uploads only from its id, this workflow and its default branch
ssh notinspec sudo docker exec notinspec-worker-1 notinspec db add-project "$name" \
  --repository "$fork" --repository-id "$id" --default-branch "$branch" --workflow "$workflow"

# 4. run
if [ -n "$docs_dir" ]; then
  gh workflow run "$workflow" -R "$fork" --ref "$branch" -f docs-dir="$docs_dir"
else
  gh workflow run "$workflow" -R "$fork" --ref "$branch"
fi
echo "Started: https://github.com/$fork/actions/workflows/$workflow"
echo "The Action prints the run's web URL when the server has accepted the upload."
