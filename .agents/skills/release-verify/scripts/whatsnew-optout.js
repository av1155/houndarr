async page => {
  // One step of whatsnew-optout.sh, which prepends "P = {...}," (step, base, shots).
  const look = () => page.evaluate(() => {
    const text = e => (e ? e.textContent.replace(/\s+/g, ' ').trim() : null);
    const modal = document.getElementById('changelog-modal');
    return {
      open: [...document.querySelectorAll('dialog[open]')].map(d => d.id),
      releases: [...document.querySelectorAll('#changelog-modal [data-changelog-release]')].map(s => s.dataset.changelogRelease),
      subtitle: text(document.getElementById('changelog-modal-subtitle')),
      bullets: modal ? modal.querySelectorAll('li').length : 0,
      slot: document.querySelectorAll('#changelog-slot').length,
    };
  });
  const answer = async (path, act) => {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().split('?')[0] === P.base + path, { timeout: 10000 }),
      act(),
    ]);
    return response;
  };
  const steps = {
    // The page asks for the window 800 ms after it loads.
    load: async () => {
      const r = await answer('/settings/changelog/popup', () => page.goto(`${P.base}/`, { timeout: 8000 }));
      await page.waitForTimeout(1200);
      return { status: r.status(), ...await look() };
    },
    older: async () => {
      const summary = page.locator('#changelog-modal .changelog-accordion > summary');
      const label = (await summary.textContent({ timeout: 3000 })).replace(/\s+/g, ' ').trim();
      await summary.click({ timeout: 4000 });
      await page.waitForTimeout(900);
      const height = await page.locator('#changelog-modal .changelog-accordion-body')
        .evaluate(e => Math.round(e.getBoundingClientRect().height));
      await page.screenshot({ path: `${P.shots}/whatsnew-older.png` });
      return { label, opened: height > 100 };
    },
    disable: async () => {
      const r = await answer('/settings/changelog/disable',
        () => page.locator('#changelog-modal [data-changelog-disable="true"]').click({ timeout: 5000 }));
      await page.waitForTimeout(900);
      return { method: r.request().method(), status: r.status(), ...await look() };
    },
    switch: async () => {
      await answer('/settings/changelog/popup', () => page.goto(`${P.base}/settings`, { timeout: 8000 }));
      await page.waitForTimeout(600);
      await page.locator('#admin-toggle').click({ timeout: 4000 });
      await page.waitForTimeout(600);
      const box = page.locator('#admin-updates input[aria-label="Show changelog after each update"]');
      const before = await box.isChecked();
      const r = await answer('/settings/changelog/preferences', () => page
        .locator('#admin-updates label.toggle-row', { hasText: 'Show changelog after each update' })
        .click({ timeout: 5000 }));
      await page.waitForTimeout(400);
      return { before, status: r.status(), after: await box.isChecked() };
    },
  };
  return JSON.stringify(await steps[P.step]());
}
