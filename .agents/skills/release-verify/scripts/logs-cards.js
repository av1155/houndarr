// run-code template for rv_logs_cards (logs-cards.sh), which prepends the line "P = {...}," that binds P.
async page => {
  const t0 = Date.now();
  const out = { path: P.path };
  const fail = (step, error) => ({ ...out, ok: false, step, error: String(error).slice(0, 300), ms: Date.now() - t0 });
  const open = async target => {
    await page.goto(target, { waitUntil: 'domcontentloaded', timeout: 8000 });
    if (!page.url().includes('/login')) return true;
    await page.locator('input[name="username"]').fill(P.user, { timeout: 3000 });
    await page.locator('input[name="password"]').fill(P.pass, { timeout: 3000 });
    await page.locator('form:has(input[name="password"]) button[type="submit"]').first().click({ timeout: 3000 });
    await page.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => null);
    await page.goto(target, { waitUntil: 'domcontentloaded', timeout: 8000 });
    out.loggedIn = true;
    return !page.url().includes('/login');
  };

  if (P.dashboard) {
    if (!(await open(P.base + '/'))) return fail('login', 'still on /login: is RV_PASS this database\'s password?');
    await page.waitForLoadState('networkidle', { timeout: 6000 }).catch(() => null);
    // The banner and the cards are drawn from the first status poll after load.
    await page.waitForTimeout(1500);
    out.bannerRows = await page.locator('.dash-alert__row').evaluateAll(rows =>
      rows.map(r => (r.innerText || '').replace(/\s+/g, ' ').trim()));
    out.dashboardLinks = await page.locator('a').evaluateAll(links => links
      .map(a => ({
        text: (a.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 80),
        href: a.getAttribute('href') || a.getAttribute('hx-get') || '',
      }))
      .filter(l => l.href.includes('/logs?')));
    if (P.shot) await page.screenshot({ path: P.shots + '/dashboard-' + P.shot, fullPage: true });
  }

  if (!(await open(P.base + P.path))) return fail('login', 'still on /login: is RV_PASS this database\'s password?');
  await page.waitForLoadState('networkidle', { timeout: 6000 }).catch(() => null);
  await page.waitForTimeout(800);
  out.url = page.url();
  out.hideSystem = await page.locator('input[name="hide_system"]').first().isChecked({ timeout: 2000 }).catch(() => null);
  out.cards = await page.locator('article.cycle').evaluateAll(arts => arts.slice(0, 60).map(a => {
    const text = sel => ((a.querySelector(sel) || {}).innerText || '').replace(/\s+/g, ' ').trim();
    return {
      cls: a.className,
      outcome: a.dataset.outcome,
      expanded: a.dataset.expanded,
      trigger: a.dataset.cycleTrigger,
      label: text('.cycle__instance'),
      meta: text('.cycle__meta'),
      pill: text('.cycle__outcome'),
      entries: [...a.querySelectorAll('.entry')].slice(0, 30)
        .map(e => (e.innerText || '').replace(/\s+/g, ' ').trim()),
    };
  }));
  out.cardCount = await page.locator('article.cycle').count();
  if (P.shot) await page.screenshot({ path: P.shots + '/' + P.shot, fullPage: true });
  return { ...out, ok: true, ms: Date.now() - t0 };
}
