async page => {
  // One step of proxy-walk.sh, which prepends "P = {...}," (step, base, password, next, shots).
  const pathOf = u => u.replace(/^[a-z]+:\/\/[^/]+/i, '').split(/[?#]/)[0];
  const root = pathOf(P.base);
  const checks = [];
  const check = (name, ok, seen) => checks.push({ name, ok: Boolean(ok), seen });

  const look = () => page.evaluate(() => {
    const content = document.querySelector('#app-content [data-page-key]');
    return {
      path: location.pathname,
      query: location.search,
      key: content ? content.dataset.pageKey : null,
      shell: Boolean(document.querySelector('header nav') && document.querySelector('button.nav-logout')),
      sameDocument: window.rvMark === 1,
      dialogs: [...document.querySelectorAll('dialog[open]')].map(d => d.id),
    };
  });
  const isPage = (seen, path, key) => seen.path === root + path && seen.key === key && seen.shell;
  const menu = async (path, key) => {
    await page.locator(`.pill-nav a[data-shell-route="${path}"]`).click({ timeout: 5000 });
    await page.waitForFunction(k => {
      const e = document.querySelector('#app-content [data-page-key]');
      return e && e.dataset.pageKey === k;
    }, key, { timeout: 8000 });
    await page.waitForTimeout(400);
    return look();
  };
  const answer = async (method, path, act, query = '') => {
    const wanted = r => r.request().method() === method && path.test(pathOf(r.url())) && r.url().endsWith(query);
    const [response] = await Promise.all([page.waitForResponse(wanted, { timeout: 10000 }), act()]);
    return response;
  };
  const asked = r => [r.request().method(), pathOf(r.url()), r.status()];
  const under = r => pathOf(r.url()).startsWith(`${root}/`);
  const shot = name => page.screenshot({ path: `${P.shots}/${name}.png` });
  const row = () => page.locator('#instance-tbody tr').first();
  const rowText = async () => (await row().textContent()).replace(/\s+/g, ' ').trim();

  const signIn = async password => {
    const from = pathOf(page.url());
    await page.fill('input[name=username]', 'admin', { timeout: 3000 });
    await page.fill('input[name=password]', password, { timeout: 3000 });
    const r = await answer('POST', /\/login$/, () => page.click('button[type=submit]', { timeout: 5000 }));
    const to = (await r.allHeaders()).location || null;
    await page.waitForFunction(() => !/\/login$/.test(location.pathname), null, { timeout: 8000 }).catch(() => null);
    await page.waitForTimeout(500);
    const seen = await look();
    check('the sign-in page is under the base', from === `${root}/login`, from);
    check('sign-in leads to the dashboard', r.status() === 303 && to === `${root}/` && isPage(seen, '/', 'dashboard'),
      [r.status(), to, seen.path]);
  };
  const testConnection = async form => {
    await form.locator('button[data-test-connection-btn]').click({ timeout: 5000 });
    await page.waitForFunction(() => {
      const e = document.querySelector('#instance-connection-status span');
      return e && /^Connected to|could not|failed|refused|mismatch|error/i.test(e.textContent.trim());
    }, null, { timeout: 10000 }).catch(() => null);
    await page.waitForTimeout(300);
    return page.evaluate(() => {
      const probe = name => {
        const s = document.createElement('span');
        s.className = name;
        document.body.append(s);
        const color = getComputedStyle(s).color;
        s.remove();
        return color;
      };
      const e = document.querySelector('#instance-connection-status span');
      const [green, red, plain] = ['text-green-400', 'text-red-400', ''].map(probe);
      return {
        text: e ? e.textContent.trim() : null,
        // The stylesheet served under the base has to define the colour the message uses.
        green: Boolean(e) && getComputedStyle(e).color === green && green !== red && green !== plain,
      };
    });
  };
  const save = async form => {
    const r = await answer('POST', /\/settings\/instances(\/\d+)?$/,
      () => form.locator('#instance-submit-btn').click({ timeout: 5000 }));
    await page.waitForFunction(() => !document.querySelector('dialog[open]'), null, { timeout: 8000 }).catch(() => null);
    await page.waitForTimeout(500);
    return r;
  };
  const openAdmin = async () => {
    await menu('/settings', 'settings');
    if (await page.getAttribute('#admin-toggle', 'aria-expanded') !== 'true') {
      await page.click('#admin-toggle', { timeout: 5000 });
    }
    await page.waitForTimeout(500);
  };
  const confirm = async (open, method, path, fill) => {
    await open();
    await page.waitForSelector('dialog#confirm-dialog[open]', { timeout: 5000 });
    // The panel moves for 220 ms, and the page takes the focus to its field 40 ms after it opened.
    await page.waitForTimeout(400);
    if (fill) await fill();
    return answer(method, path, () => page.click('#confirm-go', { timeout: 3000 }));
  };
  const said = async () => {
    await page.waitForTimeout(300);
    return (await page.textContent('#admin-flash')).replace(/\s+/g, ' ').trim();
  };
  const reset = kind => () => page.click(`[data-confirm-reset="${kind}"]`, { timeout: 5000 });

  const steps = {
    login: async () => {
      await page.goto(`${P.base}/`, { waitUntil: 'domcontentloaded', timeout: 8000 });
      await signIn(P.password);
    },
    add: async () => {
      await menu('/settings', 'settings');
      await page.click('#add-instance-btn', { timeout: 5000 });
      const form = page.locator('form[data-form-mode="add"]');
      await form.locator('[data-instance-field="name"]').fill('Sonarr', { timeout: 8000 });
      await form.locator('[data-instance-field="type"]').selectOption('sonarr');
      await form.locator('[data-instance-field="url"]').fill('http://px-mock:9100/sonarr');
      await form.locator('input[name=api_key]').fill('rv-sonarr-key');
      const status = await testConnection(form);
      check('the connection test passes, in green', /^Connected to /.test(status.text || '') && status.green, status);
      const r = await save(form);
      check('the instance is added', r.status() === 200 && under(r) && /Sonarr/.test(await rowText()), asked(r));
    },
    run: async () => {
      await menu('/', 'dashboard');
      const r = await answer('POST', /\/run-now$/,
        () => page.locator('[data-run-now-btn]').first().click({ timeout: 5000 }));
      check('Run now is taken', r.status() === 202 && under(r), asked(r));
      await shot('dashboard');
    },
    menu: async () => {
      await page.evaluate(() => { window.rvMark = 1; });
      for (const [path, key] of [['/logs', 'logs'], ['/settings', 'settings'], ['/', 'dashboard']]) {
        const seen = await menu(path, key);
        check(`the menu opens ${key} in place`, isPage(seen, path, key) && seen.sameDocument, seen.path);
      }
    },
    failing: async () => {
      // A healthy card has no link at all, so this one needs an app that doesn't answer.
      await page.goto(`${P.base}/`, { timeout: 8000 });
      const pill = page.locator('a.dash-pill--error').first();
      await pill.waitFor({ timeout: 8000 });
      const links = await page.evaluate(() => [...document.querySelectorAll('.dash-alert__link, a.dash-pill--error')]
        .flatMap(a => [a.getAttribute('href'), a.getAttribute('hx-get')]));
      check('the links of a failing card are under the base',
        links.length === 4 && links.every(u => u.startsWith(`${root}/logs?instance_id=`)), links[0]);
      await pill.click({ timeout: 5000 });
      await page.waitForFunction(() => /\/logs$/.test(location.pathname), null, { timeout: 8000 });
      await page.waitForTimeout(500);
      const seen = await look();
      const feed = await page.textContent('#log-feed');
      check('the link opens the log rows of the failure',
        isPage(seen, '/logs', 'logs') && /action=error/.test(seen.query) && feed.includes('Could not reach'),
        [seen.path, seen.query]);
      await shot('failing-logs');
    },
    edit: async () => {
      await menu('/settings', 'settings');
      await row().locator('button[hx-get*="/settings/instances/"]').click({ timeout: 5000 });
      const form = page.locator('form[data-form-mode="edit"]');
      await form.locator('[data-instance-field="name"]').fill('Sonarr renamed', { timeout: 8000 });
      const status = await testConnection(form);
      check('the connection test passes with the stored key', /^Connected to /.test(status.text || ''), status.text);
      const r = await save(form);
      check('the new name is saved', r.status() === 200 && under(r) && /Sonarr renamed/.test(await rowText()), asked(r));
    },
    toggle: async () => {
      for (const [name, state] of [['Disable', 'Disabled'], ['Enable', 'Active']]) {
        const r = await answer('POST', /\/toggle-enabled$/,
          () => row().getByRole('button', { name, exact: true }).click({ timeout: 5000 }));
        await page.waitForTimeout(500);
        check(`${name} works`, r.status() === 200 && under(r) && (await rowText()).includes(state), asked(r));
      }
    },
    snapshot: async () => {
      // app.js compares a request's path with the base to know that Settings changed elsewhere.
      const kept = () => page.evaluate(() => JSON.parse(localStorage.getItem('htmx-history-cache') || '[]')
        .some(i => i.content.includes('data-page-key="settings"')));
      const send = (method, path, values) => page.evaluate(([m, u, v]) => window.htmx.ajax(m, u, { values: v, swap: 'none' }),
        [method, root + path, values]).then(() => page.waitForTimeout(500));
      await menu('/settings', 'settings');
      await menu('/', 'dashboard');
      const before = await kept();
      await send('GET', '/api/status', {});
      const afterRead = await kept();
      await send('POST', '/settings/changelog/preferences', { enabled: 'on' });
      const afterChange = await kept();
      check('a change drops the saved copy of Settings, a read keeps it',
        before && afterRead && !afterChange, { before, afterRead, afterChange });
    },
    filter: async () => {
      await menu('/logs', 'logs');
      const r = await answer('GET', /\/api\/logs\/partial$/, () => page.selectOption('#filter-action', 'searched'));
      await page.waitForTimeout(500);
      const rows = (await page.textContent('#log-feed')).replace(/\s+/g, ' ').trim().length;
      check('the filter asks under the base and shows rows',
        r.status() === 200 && under(r) && r.url().includes('action=searched') && rows > 100, [...asked(r), rows]);
      await shot('logs');
      await page.reload({ waitUntil: 'load', timeout: 8000 });
      await page.waitForTimeout(500);
      const seen = await look();
      check('a reload gives the whole page', isPage(seen, '/logs', 'logs'), seen.path);
    },
    admin: async () => {
      await openAdmin();
      const news = await answer('GET', /\/settings\/changelog\/popup$/,
        () => page.locator('#admin-updates button', { hasText: "What's new" }).click({ timeout: 5000 }), '?force=1');
      await page.waitForSelector('dialog#changelog-modal[open]', { timeout: 5000 });
      await page.waitForTimeout(500);
      const gone = await answer('POST', /\/settings\/changelog\/dismiss$/,
        () => page.click('#changelog-modal [data-changelog-dismiss="true"]', { timeout: 5000 }));
      await page.waitForTimeout(900);
      check("What's new opens and closes",
        news.status() === 200 && gone.status() === 204 && under(news) && under(gone) && !(await look()).dialogs.length,
        [asked(news), asked(gone)]);
      const settings = await confirm(reset('instances'), 'POST', /\/settings\/admin\/reset-instances$/);
      let message = await said();
      check('Reset settings', settings.status() === 200 && under(settings) && /defaults for 1 instance\.$/.test(message), message);
      // The message stays for 3.5 s, and the next one goes into the same place.
      await page.waitForTimeout(3800);
      const logs = await confirm(reset('logs'), 'POST', /\/settings\/admin\/clear-logs$/);
      message = await said();
      check('Clear logs', logs.status() === 200 && under(logs) && /^Cleared \d+ log rows?\.$/.test(message), message);
    },
    remove: async () => {
      await menu('/settings', 'settings');
      const r = await confirm(
        () => row().getByRole('button', { name: 'Delete', exact: true }).click({ timeout: 5000 }),
        'DELETE', /\/settings\/instances\/\d+$/);
      await page.waitForTimeout(700);
      const left = await page.locator('#instance-tbody tr[id^="instance-row-"]').count();
      check('Delete removes the instance', r.status() === 200 && under(r) && left === 0, [...asked(r), left]);
    },
    password: async () => {
      await openAdmin();
      await page.fill('#current-password', P.password);
      await page.fill('#new-password', P.next);
      await page.fill('#confirm-password', P.next);
      const r = await answer('POST', /\/settings\/account\/password$/,
        () => page.locator('#admin-security button[type=submit]').click({ timeout: 5000 }));
      const toast = await page.waitForFunction(() => document.body.textContent.includes('Password updated successfully.'),
        null, { timeout: 8000 }).then(() => true, () => false);
      check('the new password is saved', r.status() === 200 && under(r) && toast, [...asked(r), toast]);
      await page.waitForTimeout(700);
      const out = await answer('POST', /\/logout$/, () => page.click('button.nav-logout', { timeout: 5000 }));
      const to = (await out.allHeaders()).location || null;
      await page.waitForFunction(() => /\/login$/.test(location.pathname), null, { timeout: 8000 }).catch(() => null);
      check('Log out leads to the sign-in page', out.status() === 303 && to === `${root}/login`, [out.status(), to]);
    },
    again: async () => signIn(P.next),
    elsewhere: async () => {
      // Signed out in another tab: the next click has to open the whole sign-in page.
      const before = await look();
      await page.context().clearCookies();
      await page.locator('.pill-nav a[data-shell-route="/logs"]').click({ timeout: 5000 });
      await page.waitForFunction(() => /\/login$/.test(location.pathname), null, { timeout: 8000 }).catch(() => null);
      await page.waitForTimeout(500);
      const seen = await look();
      const alone = await page.evaluate(() => document.body.classList.contains('is-auth')
        && document.querySelectorAll('form[data-auth-form]').length === 1 && !document.querySelector('header nav'));
      check('a click after signing out elsewhere opens the sign-in page alone',
        before.shell && seen.path === `${root}/login` && alone, seen.path);
      await shot('signed-out');
    },
    factory: async () => {
      await openAdmin();
      let off = false;
      const r = await confirm(reset('factory'), 'POST', /\/settings\/admin\/factory-reset$/, async () => {
        off = await page.locator('#confirm-go').isDisabled();
        await page.fill('#confirm-phrase-input', 'RESET');
        await page.fill('#confirm-password-input', P.next);
      });
      const to = (await r.allHeaders())['hx-redirect'] || null;
      await page.waitForFunction(() => /\/setup$/.test(location.pathname), null, { timeout: 10000 }).catch(() => null);
      await page.waitForTimeout(500);
      const seen = await look();
      check('Factory reset leads to the setup page',
        off && r.status() === 200 && to === `${root}/setup` && seen.path === `${root}/setup`, [r.status(), to, seen.path]);
      await shot('setup-after-reset');
    },
  };
  await steps[P.step]();
  return JSON.stringify({ step: P.step, checks });
}
