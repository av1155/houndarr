#!/usr/bin/env bash
# Check that every code string the skill expects still exists at the commit under test.
# Usage: bash expect-check.sh [SKILL_DIR] [SRC_DIR]
#   SKILL_DIR defaults to $RV_SKILL when set, else the folder above this script (the run
#   folder for a copy in ~/houndarr-verify/<run>/bin, so name the skill there); SRC_DIR to
#   ./src/houndarr.
# Anywhere in the skill's Markdown, a string written as `"text"` (backtick, double quote) is a
# literal fragment Houndarr's own code must contain; plain backticks are not checked (commands,
# third-party lines such as uvicorn's). Prints each missing fragment with its file and line.
# Exit: 0 every fragment found; 1 a fragment missing, or no fragment in the skill folder (or in
# the default folder when none is named); 2 no Markdown under SKILL_DIR, or no SRC_DIR.

skill="${1:-${RV_SKILL:-$(cd -P -- "$(dirname -- "$0")/.." && pwd)}}"
src="${2:-${RV_WT:+$RV_WT/}src/houndarr}"
if [ ! -d "$skill" ] || [ -z "$(find "$skill" -name '*.md' -print -quit)" ]; then
  echo "expect-check.sh: no Markdown files under $skill" >&2
  exit 2
fi
if [ ! -d "$src" ]; then
  echo "expect-check.sh: no source folder at $src (run it inside the worktree)" >&2
  exit 2
fi

checked=0
missing=0
while IFS= read -r hit; do
  file="${hit%%:*}"
  rest="${hit#*:}"
  line="${rest%%:*}"
  frag="${rest#*:}"
  frag="${frag#\`\"}"
  frag="${frag%\"\`}"
  checked=$((checked + 1))
  if ! grep -rqF -- "$frag" "$src"; then
    missing=$((missing + 1))
    echo "MISSING  ${file#"$skill"/}:$line  $frag"
  fi
done < <(grep -rno --include='*.md' '`"[^`]*"`' "$skill")

echo "expect-check: $checked fragment(s) checked against $src at $(git -C "$src" rev-parse --short HEAD 2> /dev/null), $missing missing"
# The skill always holds fragments; a matrix named explicitly may legitimately hold none.
if [ "$checked" -eq 0 ] && { [ -f "$skill/SKILL.md" ] || [ -z "${1:-}" ]; }; then
  echo "expect-check: no fragments found under $skill" >&2
  exit 1
fi
[ "$missing" -eq 0 ]
