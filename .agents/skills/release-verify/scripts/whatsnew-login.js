async page => {
  const t0 = Date.now();
  await page.goto(`${P.base}/login`, { timeout: 10000 });
  await page.fill('input[name="username"]', 'admin', { timeout: 5000 });
  await page.fill('input[name="password"]', P.pass, { timeout: 5000 });
  // Statuses come from the browser: Houndarr writes no access log.
  const [popup] = await Promise.all([
    page.waitForResponse(r => r.url().includes('/settings/changelog/popup'), { timeout: 12000 }),
    page.click('button[type="submit"]', { timeout: 5000 }),
  ]);
  const popupBody = await popup.text();
  const opened = await page.locator('#changelog-modal[open]').waitFor({ timeout: 5000 }).then(() => true, () => false);
  const openedMs = Date.now() - t0;
  await page.waitForTimeout(600);
  const info = await page.evaluate(version => {
    const text = e => (e ? e.textContent.replace(/\s+/g, ' ').trim() : null);
    const openDialogs = [...document.querySelectorAll('dialog[open]')].map(x => x.id);
    const d = document.getElementById('changelog-modal');
    if (!d) return { modal: false, openDialogs };
    const newest = d.querySelector(`section[data-changelog-release="${version}"]`);
    const scroller = d.querySelector('[data-modal-scroll]');
    return {
      modal: true,
      open: d.open,
      openDialogs,
      title: text(d.querySelector('#changelog-modal-title')),
      subtitle: text(d.querySelector('#changelog-modal-subtitle')),
      releases: [...d.querySelectorAll('[data-changelog-release]')].map(s => s.dataset.changelogRelease),
      heading: text(newest && newest.querySelector('h3')),
      date: text(newest && newest.querySelector('time')),
      sections: newest ? [...newest.querySelectorAll(':scope > div')].map(div => ({ h: text(div.querySelector('h4')), n: div.querySelectorAll('li').length })) : [],
      li: d.querySelectorAll('li').length,
      older: !!d.querySelector('details.changelog-accordion'),
      buttons: [...d.querySelectorAll('button')].map(b => text(b) || b.getAttribute('aria-label') || ''),
      dismissFocused: !!(document.activeElement && document.activeElement.matches('[data-changelog-dismiss="true"]')),
      bodyOverflow: document.body.style.overflow,
      scroll: scroller ? { scrollHeight: scroller.scrollHeight, clientHeight: scroller.clientHeight } : null,
      viewport: [window.innerWidth, window.innerHeight],
    };
  }, P.version);
  await page.screenshot({ path: `${P.shots}/whatsnew-modal-top.png` });
  return JSON.stringify({
    path: page.url().replace(P.base, ''),
    popupStatus: popup.status(),
    popupTrigger: popup.headers()['hx-trigger-after-swap'] || null,
    popupBytes: popupBody.length,
    opened,
    openedMs,
    ...info,
  });
}
