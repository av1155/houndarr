#!/usr/bin/env bash
# Quick tier: render the [Unreleased] block as the next release's What's-new modal, inside the
# image under test with no network, and check each bullet renders (no backslash escape left,
# one <li> per bullet). Usage: bash whatsnew-render.sh [VERSION]
#   (default: RV_TARGET_VERSION when set, else VERSION's next patch)
# Writes the modal to $RV_ART/logs/whatsnew-modal.html. Last line: whatsnew-render: PASS|FAIL|N/A.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-whatsnew}" || exit 1

current="$(tr -d '[:space:]' < "$RV_WT/VERSION")"
next="${1:-${RV_TARGET_VERSION:-$(printf '%s' "$current" | awk -F. '{print $1 "." $2 "." $3 + 1}')}}"
block="$(awk '/^## \[Unreleased\]/ {f = 1; next} f && (/^---/ || /^## \[/) {exit} f' "$RV_WT/CHANGELOG.md")"
lines="$(printf '%s\n' "$block" | grep -c '^- ')"
if [ "$lines" -eq 0 ]; then
  echo "whatsnew-render: N/A ([Unreleased] has no bullets)"
  exit 0
fi
out="$RV_ART/logs/whatsnew-modal.html"
summary="$RV_ART/logs/whatsnew-render.txt"
docker run --rm --network none --entrypoint python -v "$RV_BIN:/rv:ro" \
  -v "$RV_WT/CHANGELOG.md:/rvin/CHANGELOG.md:ro" "$RV_IMAGE" \
  /rv/whatsnew-render.py /rvin/CHANGELOG.md "$current" "$next" --promote "$next" \
  > "$out" 2> "$summary"
rc=$?
grep -v -E '^  (RAW|RENDERED|LI TEXT):' "$summary"
result="$(grep '^RESULT ' "$summary" | tail -1)"
num() { printf '%s\n' "$result" | tr ' ' '\n' | awk -F= -v k="$1" '$1 == k {print $2}'; }
releases="$(num releases)"
bullets="$(num bullets)"
li="$(num li)"
bs="$(num rendered_with_backslash)"
echo "[Unreleased] '- ' lines: $lines; parsed bullets: ${bullets:-none}; modal <li>: ${li:-none}"
if [ "$rc" -eq 0 ] && [ "$releases" = 1 ] && [ "$bs" = 0 ] && [ "$li" = "$bullets" ] && [ "$bullets" = "$lines" ]; then
  echo "whatsnew-render: PASS"
else
  cap=40
  grep -E '^  (RAW|RENDERED|LI TEXT):' "$summary" | head -"$cap"
  echo "$(grep -cE '^  RENDERED:' "$summary") RENDERED line(s) in all; the first $cap detail lines are above"
  echo "whatsnew-render: FAIL (exit $rc, releases ${releases:-none}, rendered_with_backslash ${bs:-none}; details in $summary)"
  exit 1
fi
