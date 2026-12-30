async page => {
  // playwright-cli run-code file: does the dialog's neutral prompt write over a refusal that came at
  // once? A change to the URL sets the prompt 80 ms later, and a blocked address is refused sooner.
  // Usage, with a fresh Add dialog open, its type and key set, and dialog.sh sourced:
  //   rv_dlg_js "$(cat "$RV_BIN/prompt-race.js")"
  // Changes the URL and clicks Test Connection in one step, then watches the status line for 1.5 s.
  // Returns swap_ms (from the change to the answer), texts (every text the line showed) and end.
  // Pass rule: end is the refusal. Only a swap_ms below 80 tested the race: run it again otherwise.
  return page.evaluate(async () => {
    const form = document.querySelector('dialog[open] form');
    const url = form.querySelector('[name=url]');
    const line = document.querySelector('#instance-connection-status');
    const text = () => line.textContent.trim().slice(0, 60);
    const texts = [];
    const watch = new MutationObserver(() => texts.push(text()));
    let swapped = null;
    document.body.addEventListener('htmx:beforeSwap', () => { swapped = performance.now(); }, { once: true });
    watch.observe(line, { childList: true, subtree: true, characterData: true });
    url.value = 'http://127.0.0.1:9100/sonarr';
    const changed = performance.now();
    url.dispatchEvent(new Event('input', { bubbles: true }));
    form.querySelector('[data-test-connection-btn]').click();
    await new Promise(done => setTimeout(done, 1500));
    watch.disconnect();
    return { swap_ms: swapped === null ? null : Math.round(swapped - changed), texts, end: text() };
  });
}
