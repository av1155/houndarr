async page => {
  // page-read.sh prepends "P = {...}," because run-code wraps the file in parentheses.
  const pathOf = u => u.replace(/^[a-z]+:\/\/[^/]+/i, '').split('#')[0];
  const onLogin = () => /\/login$/.test(pathOf(page.url()).split('?')[0]);
  const target = P.base + P.page;
  const out = { label: P.label, mode: P.mode, requested: pathOf(target), loggedIn: false };
  await page.goto(target, { waitUntil: 'domcontentloaded', timeout: 5000 });
  if (onLogin()) {
    await page.fill('input[name=username]', P.user, { timeout: 2000 });
    await page.fill('input[name=password]', P.password, { timeout: 2000 });
    await Promise.all([
      page.waitForNavigation({ timeout: 5000 }).catch(() => null),
      page.click('button[type=submit]', { timeout: 4000 }),
    ]);
    if (onLogin()) {
      out.error = 'login refused';
      out.loginText = await page.locator('main').first().innerText({ timeout: 2000 })
        .then(t => t.replace(/\s+/g, ' ').trim().slice(0, 200)).catch(() => null);
      return out;
    }
    out.loggedIn = true;
    await page.goto(target, { waitUntil: 'domcontentloaded', timeout: 5000 });
  }
  await page.locator(P.mode === 'cards' ? (P.selector || 'article') : (P.selector || '#app-content'))
    .first().waitFor({ timeout: 3000 }).catch(() => { out.waitTimedOut = true; });
  await page.waitForTimeout(800);
  const read = await page.evaluate(([mode, sel, max]) => {
    const collapse = s => (s || '').replace(/\s+/g, ' ').trim();
    const key = document.querySelector('#app-content [data-page-key]');
    const res = {
      path: location.pathname + location.search,
      title: document.title,
      pageKey: key ? key.dataset.pageKey : null,
      shell: {
        headerNav: !!document.querySelector('header nav'),
        logout: !!document.querySelector('button.nav-logout'),
        appContent: !!document.getElementById('app-content'),
      },
      openDialogs: document.querySelectorAll('dialog[open]').length,
    };
    const root = document.querySelector(sel || '#app-content') || document.body;
    if (mode === 'cards') {
      // textContent keeps the source case; innerText would return CSS-uppercased labels.
      res.cards = [...document.querySelectorAll(sel || 'article')].map(a => {
        const h = a.querySelector('h1, h2, h3, h4');
        return {
          heading: h ? collapse(h.textContent) : null,
          text: collapse(a.textContent).slice(0, max),
          links: [...a.querySelectorAll('a[href]')].map(l => ({ text: collapse(l.textContent), href: l.getAttribute('href') })),
          buttons: [...a.querySelectorAll('button')].map(b => ({ text: collapse(b.textContent), disabled: b.disabled })),
        };
      });
    } else if (mode === 'headings') {
      res.headings = [...root.querySelectorAll('h1, h2, h3, h4')].map(h => ({
        level: Number(h.tagName.slice(1)),
        text: collapse(h.textContent),
        visible: h.getClientRects().length > 0,
      }));
    } else {
      res.text = collapse(root.innerText).slice(0, max);
    }
    return res;
  }, [P.mode, P.selector, P.max]);
  if (P.shot) {
    await page.screenshot({ path: P.shot, fullPage: true, timeout: 4000 });
  }
  return Object.assign(out, read, { shot: P.shot || null });
}
