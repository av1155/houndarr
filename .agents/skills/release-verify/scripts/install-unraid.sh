#!/usr/bin/env bash
# Full tier, install-docker: is Unraid's published template right, and does our command match the
# one Unraid builds from it? Run it after "install-host.sh prepare"; it adds the template to the
# payload, which the unraid cases of install-cases.sh then run on a host.
# Usage: bash install-unraid.sh   (about 30 seconds; read-only GitHub calls; no port)
# 1. Reads av1155/houndarr-unraid-template and, from unraid/webgui, the Docker manager's Helpers.php
#    and CreateDocker.php of the newest release, of the current main branch and of 6.9.0, the oldest
#    version the docs name.
# 2. unraid-template.py check: fields, defaults, order and texts against the docs page, the variables
#    table, the code and Unraid's editor. A template with one wrong default is the control.
# 3. Runs Unraid's own PHP (xmlToCommand) on the template in a container without network and compares
#    its command with unraid-template.py's, word by word. PHP comes from RV_PHP_IMAGE, or a local
#    linuxserver/swag image, which the proxies scenario uses anyway; without one the step is NOT RUN.
# Files: $RV_ART/logs/inst-unraid/. Last line install-unraid: PASS|FAIL|NOT RUN.
# Exit: 0 PASS or NOT RUN, 1 FAIL.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-install}" || exit 1
export PYTHONDONTWRITEBYTECODE=1
trap 'rv_end_children' EXIT

box="$RV_ART/logs/inst-unraid"
mkdir -p "$box" "$RV_TMP/inst"
fails=0
judge() { # judge NAME OK|NO OBSERVED
  if [ "$2" = OK ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3"; fails=$((fails + 1)); fi
}
skip() { # skip WHAT WHY: nothing ran, which is no pass
  echo "NOT RUN  $1: $2"
  echo "install-unraid: NOT RUN"
  exit 0
}
finish() {
  echo "install-unraid: $([ "$fails" -eq 0 ] && echo PASS || echo "FAIL ($fails)")"
  [ "$fails" -eq 0 ] || exit 1
  exit 0
}
get() { gh api "repos/$1/contents/$2${3:+?ref=$3}" -H 'Accept: application/vnd.github.raw' > "$box/$4" 2> "$box/gh-error.txt"; } # get REPO PATH REF FILE

if ! get av1155/houndarr-unraid-template av1155/houndarr.xml "" houndarr.xml; then
  skip template "GitHub gave no answer: $(tail -1 "$box/gh-error.txt")"
fi
cp "$box/houndarr.xml" "$RV_TMP/inst/houndarr.xml"
judge "published template" OK "$(gh api 'repos/av1155/houndarr-unraid-template/commits?path=av1155/houndarr.xml&per_page=1' --jq '.[0] | .sha[0:8] + " of " + .commit.committer.date')"

manager=plugins/dynamix.docker.manager/include
# Tags up to 2017 are dates, so the major number has at most two digits.
newest="$(gh api --paginate repos/unraid/webgui/git/matching-refs/tags/ --jq '.[].ref' | sed -n 's|^refs/tags/\([0-9]\{1,2\}\.[0-9]*\.[0-9]*\)$|\1|p' | sort -t. -k1,1n -k2,2n -k3,3n | tail -1)"
[ -n "$newest" ] || judge "Unraid's newest release" NO "no release tag could be read"
get unraid/webgui "emhttp/$manager/Helpers.php" "$newest" helpers-newest.php || judge "Unraid $newest source" NO "$(tail -1 "$box/gh-error.txt")"
get unraid/webgui "emhttp/$manager/CreateDocker.php" "$newest" create-newest.php || judge "Unraid $newest source" NO "$(tail -1 "$box/gh-error.txt")"
get unraid/webgui "emhttp/$manager/Helpers.php" "" helpers-main.php || judge "Unraid main source" NO "$(tail -1 "$box/gh-error.txt")"
# Before 6.12 the same folder sat at the top of the repository.
get unraid/webgui "$manager/Helpers.php" 6.9.0 helpers-oldest.php || judge "Unraid 6.9.0 source" NO "$(tail -1 "$box/gh-error.txt")"

python3 "$RV_BIN/unraid-template.py" check "$box/houndarr.xml" "$RV_WT" "$box/create-newest.php" > "$box/check.txt" 2>&1
grep -E '^FAIL' "$box/check.txt"
judge "template against docs and code" "$([ "$(tail -1 "$box/check.txt")" = "unraid-template: PASS" ] && echo OK || echo NO)" "$(grep -c '^PASS' "$box/check.txt") of $(grep -cE '^(PASS|FAIL)' "$box/check.txt") checks pass"
sed 's/Default="99"/Default="1000"/' "$box/houndarr.xml" > "$box/wrong.xml"
if python3 "$RV_BIN/unraid-template.py" check "$box/wrong.xml" "$RV_WT" "$box/create-newest.php" > "$box/check-wrong.txt" 2>&1; then
  judge "control: a wrong default" NO "not noticed"
else
  judge "control: a wrong default" OK "$(grep -m1 '^FAIL' "$box/check-wrong.txt")"
fi

python3 "$RV_BIN/unraid-template.py" command "$box/houndarr.xml" > "$box/command-ours.txt" || judge "our command" NO "none"
cat > "$box/build.php" << 'PHP'
<?php
// Unraid's own Helpers.php with the few globals its pages set. php build.php HELPERS TEMPLATE ZONE NAME
[, $helpers, $template, $zone, $server] = $argv;
$docroot = '/usr/local/emhttp';
$var = ['timeZone' => $zone, 'NAME' => $server];
$subnet = ['bridge' => '172.17.0.0/16', 'host' => '', 'none' => ''];
$driver = ['bridge' => 'bridge', 'host' => 'host', 'none' => 'null'];
function _var(&$name, $key = null, $default = '') { return is_null($key) ? ($name ?? $default) : ($name[$key] ?? $default); }
error_reporting(E_ERROR | E_PARSE);
ob_start();
require $helpers;
ob_end_clean();
echo xmlToCommand($template)[0], "\n";
PHP
php_image="${RV_PHP_IMAGE:-$(docker images --format '{{.Repository}}:{{.Tag}}' lscr.io/linuxserver/swag | head -1)}"
if [ -z "$php_image" ] || ! docker image inspect "$php_image" > /dev/null 2>&1; then
  echo "NOT RUN  Unraid's own code: no image with PHP is local (RV_PHP_IMAGE or lscr.io/linuxserver/swag); ask the user before pulling one"
  finish
fi
for v in newest main oldest; do
  tar --no-xattrs -cf - -C "$box" build.php "helpers-$v.php" houndarr.xml \
    | docker run --rm -i --network none --entrypoint sh "$php_image" -c \
      "mkdir /t && cd /t && tar -xf - && php -d short_open_tag=On build.php helpers-$v.php houndarr.xml America/Los_Angeles Tower" \
      > "$box/command-$v.txt" 2>&1
  # 6.9.0 sets no process limit, name variables or labels, so only variables, port and path count there.
  verb=same
  [ "$v" != oldest ] || verb=wiring
  line="$(python3 "$RV_BIN/unraid-template.py" "$verb" "$box/command-ours.txt" "$box/command-$v.txt" 2>&1 | head -1)"
  case "$v" in newest) label="Unraid $newest" ;; main) label="Unraid's main branch" ;; *) label="Unraid 6.9.0" ;; esac
  judge "$label builds the command we test" "$(case "$line" in PASS*) echo OK ;; *) echo NO ;; esac)" "${line#*: }"
done
finish
