async page => {
  const check = async (label, go) => {
    const [popup] = await Promise.all([
      page.waitForResponse(r => r.url().includes('/settings/changelog/popup'), { timeout: 8000 }),
      go(),
    ]);
    const body = (await popup.text()).trim();
    await page.waitForTimeout(1200);
    const state = await page.evaluate(() => ({
      modal: document.querySelectorAll('#changelog-modal').length,
      openDialogs: [...document.querySelectorAll('dialog[open]')].map(x => x.id),
      slot: document.getElementById('changelog-slot') ? document.getElementById('changelog-slot').outerHTML : null,
    }));
    await page.screenshot({ path: `${P.shots}/whatsnew-after-${label}.png` });
    return {
      label,
      path: page.url().replace(P.base, ''),
      popupStatus: popup.status(),
      popupBody: body.slice(0, 300),
      popupTrigger: popup.headers()['hx-trigger-after-swap'] || null,
      ...state,
    };
  };
  const reload = await check('reload', () => page.reload({ timeout: 8000 }));
  const settings = await check('settings', () => page.goto(`${P.base}/settings`, { timeout: 8000 }));
  return JSON.stringify([reload, settings]);
}
