// run-code template for rv_edit (edit.sh), which prepends the line "P = {...}," that binds P.
async page => {
  const t0 = Date.now();
  const out = { id: P.id, name: '' };
  const fail = (step, error) => ({ ...out, ok: false, step, error: String(error).slice(0, 300), ms: Date.now() - t0 });
  const hidden = name => name === 'url' || name === 'api_key';
  const settings = P.base + '/settings';

  await page.goto(settings, { waitUntil: 'domcontentloaded', timeout: 8000 });
  if (page.url().includes('/login')) {
    await page.locator('input[name="username"]').fill(P.user, { timeout: 3000 });
    await page.locator('input[name="password"]').fill(P.pass, { timeout: 3000 });
    await page.locator('form:has(input[name="password"]) button[type="submit"]').first().click({ timeout: 3000 });
    await page.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => null);
    await page.goto(settings, { waitUntil: 'domcontentloaded', timeout: 8000 });
    if (page.url().includes('/login')) return fail('login', 'still on /login: is RV_PASS this database\'s password?');
    out.loggedIn = true;
  }
  await page.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => null);

  const row = page.locator('#instance-row-' + P.id);
  if (!(await row.count())) return fail('row', 'no #instance-row-' + P.id);
  try {
    await row.getByRole('button', { name: 'Edit', exact: true }).click({ timeout: 3000 });
  } catch (e) {
    return fail('open', e);
  }
  const form = page.locator('dialog[open] form[data-form-mode]').first();
  try {
    await form.locator('[data-instance-field="name"]').waitFor({ timeout: 8000 });
  } catch (e) {
    return fail('dialog', e);
  }
  await page.waitForTimeout(500);
  out.name = await form.locator('[data-instance-field="name"]').inputValue();

  out.set = {};
  for (const [name, want] of Object.entries(P.checks || {})) {
    const el = form.locator('input[type="checkbox"][name="' + name + '"]').first();
    if (!(await el.count())) { out.set[name] = 'missing'; continue; }
    try {
      await el.setChecked(Boolean(want), { timeout: 3000 });
      out.set[name] = 'clicked';
    } catch (e) {
      // A switch hidden behind a styled label cannot take a click; set it as the page script would see it.
      await el.evaluate((x, v) => {
        x.checked = v;
        x.dispatchEvent(new Event('input', { bubbles: true }));
        x.dispatchEvent(new Event('change', { bubbles: true }));
      }, Boolean(want));
      out.set[name] = 'scripted';
    }
    out.set[name] += ':' + (await el.isChecked());
  }
  for (const [name, want] of Object.entries(P.inputs || {})) {
    const el = form.locator('[name="' + name + '"]').first();
    if (!(await el.count())) { out.set[name] = 'missing'; continue; }
    const tag = await el.evaluate(x => x.tagName);
    try {
      if (tag === 'SELECT') await el.selectOption(String(want), { timeout: 3000 });
      else await el.fill(String(want), { timeout: 3000 });
      out.set[name] = 'typed';
    } catch (e) {
      await el.evaluate((x, v) => {
        x.value = v;
        x.dispatchEvent(new Event('input', { bubbles: true }));
        x.dispatchEvent(new Event('change', { bubbles: true }));
      }, String(want));
      out.set[name] = 'scripted';
    }
    out.set[name] += ':' + (hidden(name) ? '(not shown)' : await el.inputValue());
  }
  out.read = {};
  for (const name of P.read || []) {
    const el = form.locator('[name="' + name + '"]').first();
    if (!(await el.count())) { out.read[name] = 'missing'; continue; }
    const kind = await el.evaluate(x => x.type || x.tagName);
    if (kind === 'checkbox') out.read[name] = await el.isChecked();
    else out.read[name] = hidden(name) ? '(not shown)' : await el.inputValue();
  }

  if (P.test !== false) {
    const waitTest = page
      .waitForResponse(r => r.url().includes('/settings/instances/test-connection'), { timeout: 10000 })
      .catch(e => e);
    try {
      await form.locator('button[data-test-connection-btn]').click({ timeout: 4000 });
      const resp = await waitTest;
      if (!resp || typeof resp.status !== 'function') return fail('test', resp);
      await page.waitForTimeout(700);
      out.test = {
        http: resp.status(),
        text: (await page.locator('#instance-connection-status').innerText()).replace(/\s+/g, ' ').trim(),
      };
    } catch (e) {
      return fail('test', e);
    }
  }
  const missing = Object.keys(out.set).filter(k => out.set[k] === 'missing');
  if (missing.length) return fail('fields', 'missing field(s): ' + missing.join(', '));
  out.saveDisabled = await page.locator('#instance-submit-btn').isDisabled();
  if (P.shot) await page.screenshot({ path: P.shots + '/' + P.shot });
  if (P.save === false) return { ...out, ok: true, result: 'not saved (save: false)', ms: Date.now() - t0 };
  if (out.saveDisabled) return { ...out, ok: true, result: 'Save disabled, not saved', ms: Date.now() - t0 };

  const savePath = '/settings/instances/' + P.id;
  const waitSave = page
    .waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith(savePath), { timeout: 10000 })
    .catch(e => e);
  out.saveClickedAt = new Date().toISOString();
  try {
    await page.locator('#instance-submit-btn').click({ timeout: 4000 });
    const resp = await waitSave;
    if (!resp || typeof resp.status !== 'function') return fail('save', resp);
    await page.waitForTimeout(1200);
    out.save = { http: resp.status(), openDialogs: await page.locator('dialog[open]').count() };
  } catch (e) {
    return fail('save', e);
  }
  if (out.save.openDialogs) {
    out.save.dialogText = (await page.locator('dialog[open]').first().innerText()).replace(/\s+/g, ' ').slice(0, 400);
  }
  return { ...out, ok: true, result: 'saved', ms: Date.now() - t0 };
}
