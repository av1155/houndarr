# release-verify Add and Edit dialog, one step per call, for zsh and bash. Source it after rv.sh:
#   . "$RV_BIN/dialog.sh" WEB SESSION
# Full tier only: a session isolated in a worktree refuses most calls that source a file.
# WEB is the server's browser URL (rv_bhost LABEL OFFSET), SESSION the playwright-cli session's
# suffix (lowercase letters, digits and dashes). Give both every time you source it. Use edit.sh
# instead to change fields and save in one call; this one stops after every step.
# Defines (each prints one line of JSON unless it says otherwise):
#   rv_dlg_pw ARGS...          playwright-cli in this session; prints what it prints
#   rv_dlg_js 'async page =>'  run page code that returns an object or a JSON string
#   rv_dlg_login               open the session, sign in as admin with RV_PASS, go to Settings (silent)
#   rv_dlg_add | rv_dlg_edit ID   open the dialog; its title, type, URL, scroll position (top) and status
#   rv_dlg_set FIELD VALUE     type into a field, or pick a choice (silent, so a key is never echoed)
#   rv_dlg_test                Test Connection; status, text, class and color of the result, Save on or off
#   rv_dlg_save                click Add Instance or Save Changes; HTTP status, refusal, Save, open dialogs
#   rv_dlg_blocks              the type-only blocks and the search-mode choices, shown or not
#   rv_dlg_color CLASS...      the result's color beside each class's own (color.js)
#   rv_dlg_cancel              Cancel, and wait until the dialog has gone (silent)
#   rv_dlg_shot NAME           save the window to $RV_ART/shots/NAME.png (silent)
#   rv_dlg_close               end the session (silent)
# A step that fails prints playwright-cli's message, which is no JSON, and returns 1.

if [ "$#" -ge 2 ]; then
  RV_DLG_WEB="$1"
  RV_DLG_SESSION="$RV_SESSION-$2"
fi

rv_dlg_pw() { (builtin cd "$RV_PW" && playwright-cli -s="${RV_DLG_SESSION:?source dialog.sh WEB SESSION first}" "$@"); }

rv_dlg_js() {  # rv_dlg_js RUN_CODE_ARG: run it and print the result as one line of JSON
  local _rv_out
  _rv_out="$(rv_dlg_pw --raw run-code "$1" 2>&1)"
  printf '%s\n' "$_rv_out" | jq -ce 'if type == "string" then fromjson else . end' 2> /dev/null \
    || { printf '%s\n' "$_rv_out" | tail -5 >&2; return 1; }
}

rv_dlg_login() {
  rv_dlg_pw open "$RV_DLG_WEB/login" > /dev/null || return 1
  rv_dlg_pw fill 'input[name="username"]' admin > /dev/null
  # playwright-cli echoes the code it ran, password included.
  rv_dlg_pw fill 'input[name="password"]' "$RV_PASS" > /dev/null 2>&1
  rv_dlg_pw click 'button[type="submit"]' > /dev/null
  rv_dlg_pw goto "$RV_DLG_WEB/settings" > /dev/null
}

_rv_dlg_opened() {
  rv_dlg_js "async page => { await page.waitForSelector('dialog[open] [name=\"url\"]', { timeout: 8000 }); await page.waitForTimeout(500); return page.evaluate(() => ({ title: document.querySelector('#add-instance-modal-title').textContent.trim(), type: document.querySelector('dialog[open] [name=type]').value, url: document.querySelector('dialog[open] [name=url]').value.replace(/:[^:@\/]*@/, ':[hidden]@'), top: Math.round(document.querySelector('#add-instance-modal-content').scrollTop), status: document.querySelector('#instance-connection-status').textContent.trim(), alert: (document.querySelector('dialog[open] .alert-error') || { textContent: '' }).textContent.trim(), keyEmpty: document.querySelector('dialog[open] [name=api_key]').value === '', save: !document.querySelector('#instance-submit-btn').disabled })); }"
}

rv_dlg_add() { rv_dlg_pw click '#add-instance-btn' > /dev/null && _rv_dlg_opened; }

rv_dlg_edit() { rv_dlg_pw click "#instance-row-$1 button[hx-get\$=\"/edit\"]" > /dev/null && _rv_dlg_opened; }

rv_dlg_set() {
  case "$1" in
    type | search_order | *_search_mode) rv_dlg_pw select "dialog[open] [name=\"$1\"]" "$2" > /dev/null 2>&1 ;;
    *) rv_dlg_pw fill "dialog[open] [name=\"$1\"]" "$2" > /dev/null 2>&1 ;;
  esac || { echo "rv_dlg_set: could not set $1" >&2; return 1; }
}

# The click and the wait for its answer go together: a separate wait can miss it.
rv_dlg_test() {
  rv_dlg_js 'async page => { const [r] = await Promise.all([page.waitForResponse(x => x.url().includes("/test-connection"), { timeout: 15000 }), page.click("dialog[open] [data-test-connection-btn]", { timeout: 10000 })]); await page.waitForTimeout(400); const s = page.locator("#instance-connection-status"); const span = s.locator("span").first(); return { http: r.status(), text: (await s.textContent()).trim(), cls: await span.getAttribute("class"), color: await span.evaluate(e => getComputedStyle(e).color), save: await page.locator("#instance-submit-btn").isEnabled() }; }'
}

rv_dlg_save() {
  rv_dlg_js 'async page => { const [r] = await Promise.all([page.waitForResponse(x => x.request().method() === "POST" && /\/settings\/instances(\/\d+)?$/.test(x.url()), { timeout: 15000 }), page.click("#instance-submit-btn", { timeout: 8000 })]); await page.waitForTimeout(1200); return page.evaluate(http => { const open = document.querySelectorAll("dialog[open]").length; const span = open ? document.querySelector("#instance-connection-status span") : null; const button = document.querySelector("#instance-submit-btn"); return { http, open, text: span ? span.textContent.trim() : null, cls: span ? span.className : null, save: button ? !button.disabled : null }; }, r.status()); }'
}

rv_dlg_blocks() {
  rv_dlg_js "async page => page.evaluate(() => { const shown = {}; document.querySelectorAll('dialog[open] *').forEach(e => { for (const a of e.getAttributeNames()) { if (/^data-.*-only\$/.test(a)) (shown[a] = shown[a] || []).push(getComputedStyle(e).display !== 'none'); } }); const modes = [...document.querySelectorAll('dialog[open] select[name\$=_search_mode]')].filter(s => s.offsetParent !== null).map(s => s.name + '=' + s.value); return { type: document.querySelector('dialog[open] [name=type]').value, shown, modes }; })"
}

rv_dlg_color() {  # one line: P = {...}, and then color.js, since run-code puts the file in parentheses
  local _rv_code="$RV_TMP/dlg-color-$RV_AGENT.js"
  { printf '%s\n' "$@" | jq -R . | jq -sr '"P = " + ({classes: .} | tojson) + ","'; cat "$RV_BIN/color.js"; } > "$_rv_code"
  rv_dlg_js "--filename=$_rv_code"
}

rv_dlg_cancel() {
  rv_dlg_pw click 'dialog[open] form [data-close-add-instance-modal="true"]' > /dev/null
  rv_dlg_pw run-code "async page => { await page.waitForFunction(() => !document.querySelector('dialog[open]'), null, { timeout: 5000 }); }" > /dev/null
}

rv_dlg_shot() { rv_dlg_pw run-code "async page => { await page.screenshot({ path: '$RV_ART/shots/$1.png' }); }" > /dev/null; }

rv_dlg_close() { rv_dlg_pw close > /dev/null 2>&1; }
