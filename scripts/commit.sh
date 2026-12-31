#!/usr/bin/env bash
# Commit through this script so every commit says what changed.
#
# It stages everything (git add -A), builds a readable message with a type
# flag, a "What changed:" list and the changed files, runs the commit-msg
# hook and commits. Use --help for the flags:
#
#   ./scripts/commit.sh -t feat -s locations -m "sort by ping" \
#       -b "Add Lowest ping, Name (A-Z) and Default order sorting" \
#       -b "Pin Automatic (Recommended) on top without a delay badge"
#
#   -t/--type    feat | fix | docs | style | refactor | perf | test | build |
#                ci | chore | revert  (required; the flag in the subject)
#   -s/--scope   optional area, e.g. locations, tray, updater, windows, ci
#   -m/--message short imperative summary (required)
#   -b/--bullet  what changed; repeat for each point (recommended)
#   -p/--push    push the current branch to origin after committing
#
# The resulting message looks like:
#
#   feat(locations): sort by ping and pin Recommended first
#
#   What changed:
#   - Add Lowest ping, Name (A-Z) and Default order sorting
#   - Pin Automatic (Recommended) on top without a delay badge
#
#   Files:
#   - M app.py
#   - M style.css
#
#   Change-Type: feat
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

usage() { sed -n '2,28p' "$0" | sed 's/^# \{0,1\}//'; }

type=""
scope=""
summary=""
push=0
bullets=()
while [ $# -gt 0 ]; do
    case "$1" in
        -t|--type) type="${2:-}"; shift 2 ;;
        -s|--scope) scope="${2:-}"; shift 2 ;;
        -m|--message) summary="${2:-}"; shift 2 ;;
        -b|--bullet) bullets+=("${2:-}"); shift 2 ;;
        -p|--push) push=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "commit: unknown argument: $1 (try --help)" >&2; exit 2 ;;
    esac
done

types="feat fix docs style refactor perf test build ci chore revert"
case " $types " in
    *" $type "*) ;;
    *) echo "commit: -t/--type must be one of: $types" >&2; exit 2 ;;
esac
if [ -z "$summary" ]; then
    echo "commit: -m/--message is required (short summary of the change)" >&2
    exit 2
fi
summary="$(printf '%s' "$summary" | tr '\n' ' ' | sed 's/^ *//; s/ *$//')"
if [ -n "$scope" ]; then
    scope="$(printf '%s' "$scope" | tr '[:upper:] ' '[:lower:]-' | tr -cd 'a-z0-9_./-')"
    if [ -z "$scope" ]; then
        echo "commit: scope '$scope' is empty after cleaning" >&2
        exit 2
    fi
fi

# Make sure the format hook runs even on a fresh clone.
if [ "$(git config --get core.hooksPath || true)" != ".githooks" ]; then
    git config core.hooksPath .githooks
fi

git add -A
if git diff --cached --quiet; then
    echo "commit: nothing to commit (working tree and index are clean)" >&2
    exit 0
fi

mapfile -t file_lines < <(git diff --cached --name-status --no-renames | awk -F '\t' '{ printf "- %s %s\n", $1, $2 }')
mapfile -t changed_names < <(git diff --cached --name-only --no-renames)

if [ "${#bullets[@]}" -eq 0 ]; then
    n="${#changed_names[@]}"
    if [ "$n" -le 3 ]; then
        bullets=("Update ${changed_names[*]}")
    else
        bullets=("Update $n files: ${changed_names[0]}, ${changed_names[1]}, ${changed_names[2]} and more")
    fi
fi

subject="$type"
[ -n "$scope" ] && subject="$type($scope)"
subject="$subject: $summary"

msg_file="$(mktemp "${TMPDIR:-/tmp}/dela3-commit.XXXXXX")"
trap 'rm -f "$msg_file"' EXIT
{
    printf '%s\n\n' "$subject"
    printf 'What changed:\n'
    for b in "${bullets[@]}"; do
        printf -- '- %s\n' "$b"
    done
    printf '\nFiles:\n'
    for line in "${file_lines[@]}"; do
        printf '%s\n' "$line"
    done
    printf '\nChange-Type: %s\n' "$type"
} > "$msg_file"

git commit -F "$msg_file"
echo
git --no-pager log -1 --stat --format='%h %s'

if [ "$push" = "1" ]; then
    branch="$(git rev-parse --abbrev-ref HEAD)"
    if git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' >/dev/null 2>&1; then
        git push origin "$branch"
    else
        git push -u origin "$branch"
    fi
fi
