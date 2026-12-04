async page => {
  // playwright-cli run-code file: the computed color of the instance dialog's connection result.
  // Usage, from $RV_PW: playwright-cli -s=<session> --raw run-code --filename=<file> | jq -r . | jq .
  // Optional parameters, one line the caller prepends, built with jq. run-code evaluates the file
  // inside parentheses, so the line is an assignment and a comma, never a const statement:
  //   P = {"selector": "#instance-connection-status span", "classes": ["text-green-400"]},
  // Returns the result's text, class and color, its parent's class and color (inherited), and
  // probes: each class on a bare span appended to <body>, and a bare span with no class (none).
  // A class the served bundle does not define probes the same color as none.
  const p = typeof P === 'undefined' ? {} : P;
  const selector = p.selector || '#instance-connection-status span';
  const classes = p.classes || ['text-green-400', 'text-red-400'];
  const el = page.locator(selector).first();
  await el.waitFor({ timeout: 10000 });
  return el.evaluate((e, names) => {
    const probe = cls => {
      const s = document.createElement('span');
      if (cls) s.className = cls;
      document.body.appendChild(s);
      const color = getComputedStyle(s).color;
      s.remove();
      return color;
    };
    const parent = e.parentElement;
    const probes = { none: probe('') };
    for (const name of names) probes[name] = probe(name);
    return {
      text: e.textContent.trim(),
      cls: e.className,
      color: getComputedStyle(e).color,
      parentCls: parent ? parent.className : null,
      inherited: parent ? getComputedStyle(parent).color : null,
      probes,
    };
  }, classes);
}
