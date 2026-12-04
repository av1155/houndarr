async page => {
  const btn = page.locator('#changelog-modal [data-changelog-dismiss="true"]');
  const label = (await btn.textContent({ timeout: 3000 })).replace(/\s+/g, ' ').trim();
  // The click's own timeout stays below the response wait, so a timeout cannot leave it running.
  const [resp] = await Promise.all([
    page.waitForResponse(r => r.url().includes('/settings/changelog/dismiss'), { timeout: 8000 }),
    btn.click({ timeout: 5000 }),
  ]);
  await page.waitForTimeout(900);
  const state = await page.evaluate(() => ({
    modal: document.querySelectorAll('#changelog-modal').length,
    openDialogs: [...document.querySelectorAll('dialog[open]')].map(x => x.id),
    slot: document.getElementById('changelog-slot') ? document.getElementById('changelog-slot').outerHTML : null,
    bodyOverflow: document.body.style.overflow,
  }));
  await page.screenshot({ path: `${P.shots}/whatsnew-after-dismiss.png` });
  return JSON.stringify({
    clicked: label,
    method: resp.request().method(),
    path: resp.url().replace(P.base, ''),
    status: resp.status(),
    ...state,
  });
}
