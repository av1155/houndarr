async page => {
  const scroller = page.locator('#changelog-modal [data-modal-scroll]');
  const metrics = () => scroller.evaluate(e => ({ top: e.scrollTop, max: e.scrollHeight - e.clientHeight }), null, { timeout: 3000 });
  const start = await metrics();
  const box = await scroller.boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.wheel(0, Math.round(start.max / 2));
  await page.waitForTimeout(500);
  const mid = await metrics();
  await page.screenshot({ path: `${P.shots}/whatsnew-modal-mid.png` });
  let wheels = 1;
  for (let s = mid; s.top < s.max - 1 && wheels < 30; s = await metrics()) {
    await page.mouse.wheel(0, 2000);
    wheels += 1;
    await page.waitForTimeout(200);
  }
  // At the end already: a page behind that still scrolls would take this turn.
  await page.mouse.wheel(0, 600);
  await page.waitForTimeout(400);
  const end = await metrics();
  const last = await page.evaluate(() => {
    const norm = s => s.replace(/\s+/g, ' ').trim();
    const d = document.getElementById('changelog-modal');
    const items = d.querySelectorAll('li');
    const li = items[items.length - 1];
    const heads = d.querySelectorAll('h4');
    const sc = d.querySelector('[data-modal-scroll]').getBoundingClientRect();
    const r = li.getBoundingClientRect();
    return {
      lastText: norm(li.textContent).slice(0, 200),
      lastVisible: r.top >= sc.top - 1 && r.bottom <= sc.bottom + 1,
      lastHeading: heads.length ? norm(heads[heads.length - 1].textContent) : null,
      pageScrollY: window.scrollY,
      open: d.open,
    };
  });
  await page.screenshot({ path: `${P.shots}/whatsnew-modal-bottom.png` });
  return JSON.stringify({ scrollable: start.max > 0, start, mid, end, wheels, ...last });
}
