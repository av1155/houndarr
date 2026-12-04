// run-code template for maxless.sh, which prepends the line "P = {...}," that binds P.
async page => {
  const t0 = Date.now();
  const out = { id: P.id, field: P.field, value: P.value };
  const fail = (step, error) => ({ ...out, ok: false, step, error, ms: Date.now() - t0 });
  const settings = P.base + '/settings';

  await page.goto(settings, { waitUntil: 'domcontentloaded', timeout: 8000 });
  if (page.url().includes('/login')) {
    await page.locator('input[name="username"]').fill(P.user, { timeout: 3000 });
    await page.locator('input[name="password"]').fill(P.pass, { timeout: 3000 });
    await Promise.all([
      page.waitForURL(u => !u.pathname.endsWith('/login'), { timeout: 5000 }).catch(() => null),
      page.locator('form:has(input[name="password"]) button[type="submit"]').first().click({ timeout: 3000 }),
    ]);
    await page.goto(settings, { waitUntil: 'domcontentloaded', timeout: 8000 });
    if (page.url().includes('/login')) {
      return fail('login', 'still on /login: is RV_PASS the password this database was set up with?');
    }
    out.logged_in = true;
  }

  // Older releases inject the What's-new modal after load, and it leaves the page inert.
  await page.waitForTimeout(800);
  const gotIt = page.locator('dialog[open] [data-changelog-dismiss], dialog[open] button:has-text("Got it")').first();
  if (await gotIt.count()) {
    await gotIt.click({ timeout: 2000 }).catch(() => null);
    await page.waitForTimeout(400);
    out.dismissed_whats_new = true;
  }

  const row = page.locator('#instance-row-' + P.id);
  if (!(await row.count())) return fail('row', 'no #instance-row-' + P.id + ' on ' + page.url());
  await row.getByRole('button', { name: 'Edit', exact: true }).click({ timeout: 3000 });
  const dlg = page.locator('dialog[open]').filter({ has: page.locator('#instance-submit-btn') });
  const post = '/settings/instances/' + P.id;
  const form = dlg.locator('form[hx-post$="' + post + '"], form[action$="' + post + '"]').first();
  try {
    await form.waitFor({ state: 'attached', timeout: 5000 });
  } catch (e) {
    return fail('dialog', 'no Edit form posting to ' + post);
  }
  out.name = await form.locator('[name="name"]').first().inputValue().catch(() => null);

  const input = form.locator('input[name="' + P.field + '"]');
  const found = await input.count();
  if (found !== 1) return fail('field', found + ' inputs named ' + P.field);
  out.before = await input.inputValue();
  out.limits = await input.evaluate(el => ({ min: el.getAttribute('min'), max: el.getAttribute('max') }));
  // An earlier plant on this instance sits outside another input's limits and would block the submit.
  await form.evaluate(f => f.querySelectorAll('input').forEach(el => {
    el.removeAttribute('min');
    el.removeAttribute('max');
  }));
  try {
    if (await input.isVisible()) {
      await input.fill(String(P.value), { timeout: 3000 });
      out.method = 'fill';
    } else {
      await input.evaluate((el, v) => {
        el.value = v;
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      }, String(P.value));
      out.method = 'set';
    }
  } catch (e) {
    return fail('fill', String(e && e.message).slice(0, 200));
  }
  out.after = await input.inputValue();
  if (out.after !== String(P.value)) return fail('fill', 'the input holds ' + out.after);

  const submit = dlg.locator('#instance-submit-btn');
  const test = dlg.locator('#instance-test-connection-btn');
  await test.click({ timeout: 3000 });
  let state = 'pending';
  for (let i = 0; i < 32 && state === 'pending'; i++) {
    await page.waitForTimeout(250);
    if (await submit.isEnabled()) state = 'passed';
    else if (((await test.getAttribute('class')) || '').includes('is-error')) state = 'failed';
  }
  out.test = state;
  out.test_status = ((await dlg.locator('#instance-connection-status').textContent().catch(() => '')) || '')
    .trim().slice(0, 200);
  if (state !== 'passed') return fail('test', 'Test Connection ' + state);

  // The click keeps its own timeout below the response wait, so a lost response cannot leave it running.
  const response = page.waitForResponse(
    r => r.request().method() === 'POST' && r.url().endsWith(post),
    { timeout: 8000 },
  ).catch(() => null);
  await submit.click({ timeout: 3000 });
  const r = await response;
  out.save_status = r ? r.status() : null;
  let open = true;
  for (let i = 0; i < 12 && open; i++) {
    await page.waitForTimeout(250);
    open = (await dlg.count()) > 0;
  }
  out.dialog = open ? 'open' : 'closed';
  if (open) {
    const text = (await dlg.first().innerText().catch(() => '')) || '';
    out.messages = text.split('\n').map(s => s.trim())
      .filter(s => /must be|or less|or greater|at least|error|failed|invalid/i.test(s)).slice(0, 4);
  }
  out.ms = Date.now() - t0;
  if (out.save_status === null) return { ...out, ok: false, step: 'save-timeout' };
  if (out.save_status !== 200 || open) return { ...out, ok: false, step: 'save' };
  return { ...out, ok: true };
}
