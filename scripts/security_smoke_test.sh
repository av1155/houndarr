#!/usr/bin/env bash
# Security smoke test for a running Houndarr instance.
#
# Usage:
#   bash scripts/security_smoke_test.sh [HOST] [PASSWORD]
#
# Defaults:
#   HOST                 http://localhost:8877
#   PASSWORD             prompted interactively if not supplied
#   USERNAME             admin (fixed; change below if different)
#   HOUNDARR_CONTAINER   container name for docker exec checks; defaults to
#                        houndarr-dev; set to "" to skip container checks.
#                        A name given here has to be running.
#
# With a container, the script adds a disabled instance named
# security-smoke-test, so the API key checks have a key to look for, and
# removes it at the end.  It also uses up the failed sign-ins the calling
# address has for the next minute.
#
# Run it from an address outside HOUNDARR_TRUSTED_PROXIES.  The sign-in limit
# check forges X-Forwarded-For, and Houndarr believes a trusted address.
#
# Exit code: 0 if no FAILs, 1 if any FAIL.

set -euo pipefail

HOST="${1:-http://localhost:8877}"
[[ "$HOST" == *://* ]] || HOST="http://$HOST"
HOST="${HOST%/}"
PASSWORD="${2:-}"
USERNAME="admin"
CONTAINER="${HOUNDARR_CONTAINER-houndarr-dev}"

PASS=0
FAIL=0
WARN=0

# Colour codes (disabled when not a tty)
if [ -t 1 ]; then
    GREEN="\033[0;32m"
    RED="\033[0;31m"
    YELLOW="\033[0;33m"
    RESET="\033[0m"
else
    GREEN="" RED="" YELLOW="" RESET=""
fi

_pass() { echo -e "${GREEN}[PASS]${RESET} $1"; PASS=$((PASS + 1)); }
_fail() { echo -e "${RED}[FAIL]${RESET} $1"; FAIL=$((FAIL + 1)); }
_warn() { echo -e "${YELLOW}[WARN]${RESET} $1"; WARN=$((WARN + 1)); }
_section() { echo; echo "== $1 =="; }

TMP=$(mktemp -d)
BODY="$TMP/body"
JAR="$TMP/cookies"
: > "$BODY" # curl creates it only when the server answers
INSTANCE_ID=""

# Usage: _test_instance add API_KEY (prints the new id) | _test_instance remove ID
#
# Runs as the owner of the data: root can't read the key file in a container
# without DAC_OVERRIDE.  set -m keeps Ctrl-C away from the docker client, which
# would stop without printing the id while the container still adds the row; the
# trap keeps this shell waiting for it.
_test_instance() (
    trap "" HUP INT TERM
    owner=$(docker exec "$CONTAINER" stat -c '%u:%g' /data/houndarr.db)
    set -m
    docker exec -i -u "$owner" "$CONTAINER" python3 - "$@" <<'PY' &
import asyncio, os, sys
from houndarr.crypto import ensure_master_key
from houndarr.database import close_all_pools, set_db_path
from houndarr.services.instances import InstanceType, create_instance, delete_instance


async def main(action, value):
    set_db_path("/data/houndarr.db")
    try:
        if action == "remove":
            await delete_instance(int(value))
            return
        # ensure_master_key would create a missing key file, and section 7
        # would then find it.
        os.stat("/data/houndarr.masterkey")
        # 192.0.2.1 is a documentation address, so nothing answers there.
        instance = await create_instance(
            master_key=ensure_master_key("/data"),
            name="security-smoke-test",
            type=InstanceType.sonarr,
            url="http://192.0.2.1:8989",
            api_key=value,
            enabled=False,
        )
        print(instance.core.id)
    finally:
        await close_all_pools()


asyncio.run(main(*sys.argv[1:]))
PY
    set +m # or bash reports the finished job
    wait $!
)

_remove_instance() {
    if [ -n "$INSTANCE_ID" ] && ! _test_instance remove "$INSTANCE_ID"; then
        _fail "Could not remove instance $INSTANCE_ID (security-smoke-test)"
    fi
    INSTANCE_ID=""
}

# An interrupted run still removes the instance and the session cookie.  Bash
# 5.3 skips the EXIT trap after a closed pipe or a hangup, hence the second one.
trap '_remove_instance; rm -rf "$TMP"' EXIT
trap 'exit 1' HUP INT PIPE TERM

# Both print the status and leave the body in $BODY; redirects are not
# followed.  When curl gets no answer, or only part of one, its exit code joins
# the status, so no check passes on it.
_signed_out() { curl -s -o "$BODY" -w "%{http_code}" "$@" || echo " (curl exit $?)"; }
_signed_in() { _signed_out -c "$JAR" -b "$JAR" "$@"; }

# Usage: _login PASSWORD [CURL_OPTION...]
_login() {
    _signed_out --data-urlencode "username=${USERNAME}" --data-urlencode "password=$1" \
        "${@:2}" "$HOST/login"
}

# -----------------------------------------------------------------------
# Prompt for password if not provided
# -----------------------------------------------------------------------

if [ -z "$PASSWORD" ]; then
    read -rsp "Password for $USERNAME@$HOST: " PASSWORD
    echo
fi

# -----------------------------------------------------------------------
# Sign in, and add an instance for the API key checks
# -----------------------------------------------------------------------

_section "Setup"

# Without an account the redirects end at /setup, also with a 200.
SC=$(_login "$PASSWORD" -c "$JAR" -b "$JAR" -L --max-redirs 5 \
    -w "%{http_code} %{url_effective}")

if [[ "$SC" == "200 $HOST/" ]]; then
    _pass "Login -> $SC"
    AUTHENTICATED=1
else
    _fail "Login -> $SC (expected 200 $HOST/); authenticated checks will be skipped"
    AUTHENTICATED=0
fi

HAVE_CONTAINER=0
if [ -z "$CONTAINER" ]; then
    _warn "HOUNDARR_CONTAINER is empty; skipping container checks"
elif grep -qx "$CONTAINER" < <(docker ps --format '{{.Names}}' 2>/dev/null); then
    HAVE_CONTAINER=1
elif [ -n "${HOUNDARR_CONTAINER:-}" ]; then
    _fail "Container '$CONTAINER' is not running"
else
    _warn "Container '$CONTAINER' not running; skipping container checks"
fi

SMOKE_KEY="smoke$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
if [[ "$HAVE_CONTAINER" == "1" ]]; then
    INSTANCE_ID=$(_test_instance add "$SMOKE_KEY" || true)
    if [ -n "$INSTANCE_ID" ]; then
        _pass "Added instance $INSTANCE_ID (security-smoke-test) for the API key checks"
    else
        _fail "Could not add an instance for the API key checks"
    fi
fi

# -----------------------------------------------------------------------
# 1. Unauthenticated endpoint sweep (fresh cookie jar)
# -----------------------------------------------------------------------

_section "1. Unauthenticated endpoint sweep"

PROTECTED_ROUTES=(
    "GET /"
    "GET /logs"
    "GET /settings"
    "GET /settings/help"
    "GET /settings/instances/add-form"
    "GET /settings/instances/1/edit"
    "POST /settings/account/password"
    "POST /settings/instances"
    "POST /settings/instances/1"
    "POST /settings/instances/1/toggle-enabled"
    "POST /api/instances/1/run-now"
    "DELETE /settings/instances/1"
    "GET /api/status"
    "GET /api/logs"
    "GET /api/logs/partial"
    "GET /settings/changelog/full"
    "POST /settings/admin/reset-instances"
    "POST /settings/admin/clear-logs"
    "POST /settings/admin/factory-reset"
)

for route in "${PROTECTED_ROUTES[@]}"; do
    METHOD=$(echo "$route" | cut -d' ' -f1)
    PATH_PART=$(echo "$route" | cut -d' ' -f2)
    SC=$(_signed_out -X "$METHOD" "$HOST$PATH_PART")
    if [[ "$SC" == "302" || "$SC" == "307" ]]; then
        _pass "$METHOD $PATH_PART -> $SC (redirect to auth)"
    else
        _fail "$METHOD $PATH_PART -> $SC (expected 302/307)"
    fi
done

# -----------------------------------------------------------------------
# 2. Public endpoint content checks
# -----------------------------------------------------------------------

_section "2. Public endpoint content"

# /api/health must return exactly {"status":"ok"}
SC=$(_signed_out "$HOST/api/health")
HEALTH_BODY=$(cat "$BODY")
if [[ "$SC" == "200" && "$HEALTH_BODY" == '{"status":"ok"}' ]]; then
    _pass "/api/health returns exactly {\"status\":\"ok\"}"
else
    _fail "/api/health returned HTTP $SC body: $HEALTH_BODY"
fi

# The login page must not contain sensitive patterns
SC=$(_signed_out "$HOST/login")
FOUND=$(grep -oiE "api_key|gaaaaa|masterkey|fernet" "$BODY" | sort -u | tr '\n' ' ' || true)
if [[ "$SC" == "200" && -z "$FOUND" ]]; then
    _pass "GET /login: no sensitive patterns in response"
else
    _fail "GET /login -> $SC (expected 200), sensitive patterns: ${FOUND:-none}"
fi

# An account exists, so the setup page must be closed
SC=$(_signed_out -w "%{http_code} %{redirect_url}" "$HOST/setup")
if [[ "$SC" == "302 $HOST/login" ]]; then
    _pass "GET /setup -> 302 to the login page"
else
    _fail "GET /setup -> $SC (expected 302 $HOST/login)"
fi

# -----------------------------------------------------------------------
# 3. Path traversal
# -----------------------------------------------------------------------

_section "3. Path traversal"

# --path-as-is: curl resolves /../ before sending without it.  Twelve levels
# reach the root from any folder in the image.  The session gets the request
# past the login redirect and to the route that has to refuse it.
UP=$(printf '../%.0s' $(seq 12))
TRAVERSAL_PATHS=(
    "/${UP}etc/passwd"
    "/static/${UP}etc/passwd"
    "/static/${UP//..\//%2e%2e/}etc/passwd"
    "/static/${UP//\//%2f}etc/passwd"
    "/api/logs/${UP}etc/passwd"
)

for tpath in "${TRAVERSAL_PATHS[@]}"; do
    SC=$(_signed_in --path-as-is "$HOST$tpath")
    if [[ "$SC" == "400" || "$SC" == "404" ]] && ! grep -q "root:" "$BODY"; then
        _pass "GET $tpath -> $SC"
    else
        _fail "GET $tpath -> $SC (expected 400 or 404, without the file)"
    fi
done

# -----------------------------------------------------------------------
# 4. X-Forwarded-For spoofing
# -----------------------------------------------------------------------

_section "4. X-Forwarded-For spoofing"

SC=$(_signed_out -H "X-Forwarded-For: 127.0.0.1" "$HOST/")
if [[ "$SC" == "302" || "$SC" == "307" ]]; then
    _pass "GET / with X-Forwarded-For: 127.0.0.1 -> $SC (auth still required)"
else
    _fail "GET / with X-Forwarded-For: 127.0.0.1 -> $SC (expected redirect)"
fi

# -----------------------------------------------------------------------
# 5. Authenticated checks (requires successful login above)
# -----------------------------------------------------------------------

_section "5. Authenticated API key exposure checks"

if [[ "$AUTHENTICATED" == "1" ]]; then
    KEY_PAGES=(/ /api/status /settings)
    if [ -n "$INSTANCE_ID" ]; then
        KEY_PAGES+=("/settings/instances/$INSTANCE_ID/edit")
    else
        _warn "No test instance; the pages are only checked for the instances they already have"
    fi

    for path in "${KEY_PAGES[@]}"; do
        SC=$(_signed_in "$HOST$path")
        if [[ "$SC" != "200" ]]; then
            _fail "GET $path -> $SC (expected 200)"
        elif [ -n "$INSTANCE_ID" ] && ! grep -q "security-smoke-test" "$BODY"; then
            _fail "GET $path does not show the test instance, so its key was not checked"
        elif grep -qF "$SMOKE_KEY" "$BODY"; then
            _fail "GET $path contains an API key in plain text"
        elif grep -q "gAAAAA" "$BODY"; then
            _fail "GET $path contains an encrypted API key (gAAAAA prefix)"
        elif [[ "$path" == "/api/status" ]] && grep -q '"api_key"' "$BODY"; then
            _fail "GET $path contains an api_key field"
        else
            _pass "GET $path: no API key in response"
        fi
    done
else
    _warn "Authenticated checks skipped (login failed)"
fi

# -----------------------------------------------------------------------
# 6. Admin endpoints: CSRF, retired route, failed sign-in limit
# -----------------------------------------------------------------------

_section "6. Admin endpoints and the failed sign-in limit"

# Usage: _factory_reset PHRASE [CURL_OPTION...]
# Always sends a wrong password: with the right one, a broken check would wipe
# the data.
_factory_reset() {
    _signed_in -H "X-CSRF-Token: $(awk '$6 == "houndarr_csrf" { print $7 }' "$JAR")" \
        -d "confirm_phrase=$1&current_password=definitely-not-the-password" \
        "${@:2}" "$HOST/settings/admin/factory-reset"
}

if [[ "$AUTHENTICATED" == "1" ]]; then
    for admin_path in /settings/admin/reset-instances /settings/admin/clear-logs /settings/admin/factory-reset; do
        # Authenticated POST without X-CSRF-Token must return 403.
        SC=$(_signed_in -X POST "$HOST$admin_path")
        if [[ "$SC" == "403" ]]; then
            _pass "POST $admin_path without CSRF -> 403"
        else
            _fail "POST $admin_path without CSRF -> $SC (expected 403)"
        fi
    done

    # Without a phrase this one can't reset anything, whatever the token check does.
    SC=$(_signed_in -X POST -H "X-CSRF-Token: wrong" "$HOST/settings/admin/factory-reset")
    if [[ "$SC" == "403" ]]; then
        _pass "POST /settings/admin/factory-reset with a wrong CSRF token -> 403"
    else
        _fail "POST /settings/admin/factory-reset with a wrong CSRF token -> $SC (expected 403)"
    fi

    # The message shows that the phrase was refused, not the password.
    SC=$(_factory_reset nope)
    if [[ "$SC" == "422" ]] && grep -q "Type RESET" "$BODY"; then
        _pass "Factory reset with the wrong phrase -> 422"
    else
        _fail "Factory reset with the wrong phrase -> $SC (expected 422 and the phrase message)"
    fi

    # /settings/changelog/full was retired in favour of the GitHub link
    # on the Admin > Updates card; confirm the route stays removed so a
    # future accidental re-add is caught.
    SC=$(_signed_in "$HOST/settings/changelog/full")
    if [[ "$SC" == "404" ]]; then
        _pass "GET /settings/changelog/full -> 404 (retired route stays retired)"
    else
        _fail "GET /settings/changelog/full -> $SC (expected 404)"
    fi

    # Factory reset and login share one limit of five failures a minute per
    # address, and the login above cleared it.  Three failures on one and two
    # on the other reach it only if both routes count.  Then both must refuse,
    # login even with the right password.  Every try claims another client, so
    # a forged address must not buy new tries.
    CODES=""
    for N in {1..7}; do
        FORGED="X-Forwarded-For: 192.0.2.$N"
        case "$N" in
            4 | 5) SC=$(_login wrong_password_smoke_test -H "$FORGED") ;;
            6) SC=$(_login "$PASSWORD" -H "$FORGED") ;;
            *) SC=$(_factory_reset RESET -H "$FORGED") ;;
        esac
        CODES="$CODES $SC"
    done
    if [[ "$CODES" == " 422 422 422 401 401 429 429" ]]; then
        _pass "Failed factory resets and logins share one limit:$CODES"
    else
        _fail "Failed factory resets and logins ->$CODES (expected 422 422 422 401 401 429 429)"
    fi
else
    _warn "Admin endpoint and sign-in limit checks skipped (login failed)"
fi

# -----------------------------------------------------------------------
# 7. Container-level security (requires docker)
# -----------------------------------------------------------------------

_section "7. Container security"

# A docker call that fails leaves its value empty, which every check below
# reports as a failure.
if [[ "$HAVE_CONTAINER" == "1" ]]; then
    # masterkey file permissions must be 600
    KEY_PERMS=$(docker exec "$CONTAINER" stat -c '%a' /data/houndarr.masterkey 2>/dev/null || true)
    if [[ "$KEY_PERMS" == "600" ]]; then
        _pass "masterkey file permissions: $KEY_PERMS"
    else
        _fail "masterkey permissions: $KEY_PERMS (expected 600)"
    fi

    # Prints how many instances there are, then the ones whose key is not a Fernet token
    KEYS=$(docker exec "$CONTAINER" python3 -c '
import sqlite3
conn = sqlite3.connect("/data/houndarr.db")
rows = conn.execute("SELECT name, encrypted_api_key FROM instances").fetchall()
conn.close()
print(len(rows), *[name for name, key in rows if not key.startswith("gAAAAA")])
' 2>/dev/null || true)
    if [[ "$KEYS" =~ ^[1-9][0-9]*$ ]]; then
        _pass "Stored API keys are encrypted (instances: $KEYS)"
    else
        _fail "Stored API keys: expected a count of instances and no names, got '$KEYS'"
    fi

    # Application process UID: check PID 1 inside the container, not the exec'd shell
    # (docker exec starts a new root process; /proc/1/status shows the real app UID)
    CONTAINER_UID=$(docker exec "$CONTAINER" \
        awk '/^Uid:/{print $2}' /proc/1/status 2>/dev/null || true)
    if [ -z "$CONTAINER_UID" ]; then
        _fail "Could not read the user of the application process (PID 1)"
    elif [[ "$CONTAINER_UID" == "0" ]]; then
        _warn "Application process (PID 1) is running as root (uid=0); consider setting PUID to a non-root value"
    else
        _pass "Application process is not running as root (uid=$CONTAINER_UID)"
    fi

    # No added capabilities
    CAPS=$(docker inspect "$CONTAINER" \
        --format '{{.HostConfig.CapAdd}}' 2>/dev/null || true)
    if [[ "$CAPS" == "[]" ]]; then
        _pass "No added capabilities"
    else
        _fail "Added capabilities: '$CAPS' (expected [])"
    fi

    # Not privileged
    PRIVILEGED=$(docker inspect "$CONTAINER" \
        --format '{{.HostConfig.Privileged}}' 2>/dev/null || true)
    if [[ "$PRIVILEGED" == "false" ]]; then
        _pass "Container is not privileged"
    else
        _fail "Privileged: '$PRIVILEGED' (expected false)"
    fi
else
    _warn "Container checks skipped"
fi

# -----------------------------------------------------------------------
# Summary
# -----------------------------------------------------------------------

_remove_instance

echo
echo "================================================="
echo "Security smoke test: ${PASS} passed, ${FAIL} failed, ${WARN} warnings"
echo "================================================="

if [[ "$FAIL" -gt 0 ]]; then
    exit 1
fi
exit 0
