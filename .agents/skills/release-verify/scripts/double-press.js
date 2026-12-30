async page => {
  // playwright-cli run-code file: press the instance dialog's Save button three times while the first
  // save is still running, which a plain double click can miss on a fast server.
  // Usage, with a tested Add dialog open and dialog.sh sourced:
  //   rv_dlg_js "$(cat "$RV_BIN/double-press.js")"
  // It holds the save for 700 ms. Returns posts (saves sent), off (the button's state at each press)
  // and open (dialogs left). Pass rule: posts 1, off [false, true, true], open 0, one new row.
  // The presses go to the button's place: a disabled button lets them through to what lies behind it,
  // so an event's target would count one press only.
  let posts = 0;
  const hold = async route => {
    if (route.request().method() === 'POST') {
      posts += 1;
      await new Promise(done => setTimeout(done, 700));
    }
    await route.continue();
  };
  await page.route('**/settings/instances', hold);
  const box = await page.locator('#instance-submit-btn').boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  const off = [];
  for (const clickCount of [1, 2, 3]) {
    off.push(await page.evaluate(() => document.querySelector('#instance-submit-btn').disabled));
    await page.mouse.down({ clickCount });
    await page.mouse.up({ clickCount });
  }
  await page.waitForTimeout(1800);
  await page.unroute('**/settings/instances', hold);
  const open = await page.locator('dialog[open]').count();
  return { posts, off, open };
}
