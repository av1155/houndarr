async page => {
  // What's new opened with the button in Settings, in the narrowest window the app supports.
  await page.setViewportSize({ width: 320, height: 568 });
  await Promise.all([
    page.waitForResponse(r => r.url().endsWith('/settings/changelog/popup'), { timeout: 10000 }),
    page.goto(`${P.base}/settings`, { timeout: 8000 }),
  ]);
  await page.waitForTimeout(600);
  await page.locator('#admin-toggle').click({ timeout: 4000 });
  await page.waitForTimeout(600);
  await Promise.all([
    page.waitForResponse(r => r.url().endsWith('/settings/changelog/popup?force=1'), { timeout: 8000 }),
    page.locator('#admin-updates button', { hasText: "What's new" }).click({ timeout: 5000 }),
  ]);
  await page.locator('#changelog-modal[open]').waitFor({ timeout: 5000 });
  await page.waitForTimeout(500);
  const seen = await page.evaluate(() => {
    const modal = document.getElementById('changelog-modal');
    const text = modal.querySelector('[data-modal-scroll]');
    const outside = e => {
      const r = e.getBoundingClientRect();
      return r.left < 0 || r.right > innerWidth || r.top < 0 || r.bottom > innerHeight;
    };
    text.scrollTop = text.scrollHeight;
    const last = [...modal.querySelectorAll('li')].pop().getBoundingClientRect();
    return {
      releases: [...modal.querySelectorAll('[data-changelog-release]')].map(e => e.dataset.changelogRelease),
      buttons: [...modal.querySelectorAll('button')].map(e => (e.getAttribute('aria-label') || e.textContent).trim()),
      buttonsOutside: [...modal.querySelectorAll('button')].filter(outside).length,
      sideways: Math.max(0, text.scrollWidth - text.clientWidth),
      lastVisible: last.bottom <= text.getBoundingClientRect().bottom + 1,
    };
  });
  await page.screenshot({ path: `${P.shots}/whatsnew-by-hand-320.png` });
  const [closed] = await Promise.all([
    page.waitForResponse(r => r.url().includes('/settings/changelog/dismiss'), { timeout: 8000 }),
    page.locator('#changelog-modal [data-close-changelog-modal="true"]').click({ timeout: 5000 }),
  ]);
  await page.waitForTimeout(700);
  const open = await page.evaluate(() => document.querySelectorAll('dialog[open]').length);
  await page.setViewportSize({ width: 1280, height: 720 });
  return JSON.stringify({ ...seen, closeStatus: closed.status(), openAfterwards: open });
}
