#!/usr/bin/env bash
# Quick tier: render the [Unreleased] block as the next release's What's-new modal, inside the
# image under test with no network, and check each bullet renders (no backslash escape left,
# one <li> per bullet). The block often holds no escape, so a made-up bullet with one is rendered
# too. Usage: bash whatsnew-render.sh [VERSION]
#   (default: RV_TARGET_VERSION when set, else VERSION's next patch)
# Writes the modal to $RV_ART/logs/whatsnew-modal-<agent id>.html and the renderer's own lines to
# whatsnew-render-<agent id>.txt beside it. Last line: whatsnew-render: PASS|FAIL|N/A.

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
out="$RV_ART/logs/whatsnew-modal-$RV_AGENT.html"
summary="$RV_ART/logs/whatsnew-render-$RV_AGENT.txt"
render() {  # render CHANGELOG
  docker run --rm --network none --entrypoint python -v "$RV_BIN:/rv:ro" \
    -v "$1:/rvin/CHANGELOG.md:ro" "$RV_IMAGE" \
    /rv/whatsnew-render.py /rvin/CHANGELOG.md "$current" "$next" --promote "$next"
}
rv_image
escape="$RV_TMP/whatsnew-escape-$RV_AGENT.md"
printf '%s\n' '## [Unreleased]' '' '### Fixed' '' '- A \*star\* in a bullet' > "$escape"
escaped="$(render "$escape" 2> /dev/null | grep -cF '<li>A *star* in a bullet</li>')"
echo "a made-up bullet with an escape renders without it: $([ "$escaped" = 1 ] && echo yes || echo no)"
render "$RV_WT/CHANGELOG.md" > "$out" 2> "$summary"
rc=$?
grep -v -E '^  (RAW|RENDERED|LI TEXT):' "$summary"
result="$(grep '^RESULT ' "$summary" | tail -1)"
num() { printf '%s\n' "$result" | tr ' ' '\n' | awk -F= -v k="$1" '$1 == k {print $2}'; }
releases="$(num releases)"
bullets="$(num bullets)"
li="$(num li)"
bs="$(num rendered_with_backslash)"
echo "[Unreleased] '- ' lines: $lines; parsed bullets: ${bullets:-none}; modal <li>: ${li:-none}"
if [ "$rc" -eq 0 ] && [ "$releases" = 1 ] && [ "$bs" = 0 ] && [ "$li" = "$bullets" ] && [ "$bullets" = "$lines" ] \
  && [ "$escaped" = 1 ]; then
  echo "whatsnew-render: PASS"
else
  cap=40
  grep -E '^  (RAW|RENDERED|LI TEXT):' "$summary" | head -"$cap"
  echo "$(grep -cE '^  RENDERED:' "$summary") RENDERED line(s) in all; the first $cap detail lines are above"
  echo "whatsnew-render: FAIL (exit $rc, releases ${releases:-none}, rendered_with_backslash ${bs:-none}, made-up bullet x$escaped; details in $summary)"
  exit 1
fi
