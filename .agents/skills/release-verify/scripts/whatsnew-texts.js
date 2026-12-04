async page => {
  const data = await page.evaluate(version => {
    const norm = s => s.replace(/\s+/g, ' ').trim();
    const d = document.getElementById('changelog-modal');
    if (!d) return { modal: false };
    const newest = d.querySelector(`section[data-changelog-release="${version}"]`);
    const bullet = li => ({
      text: li.textContent,
      links: [...li.querySelectorAll('a')].map(a => [norm(a.textContent), a.getAttribute('href')]),
      codes: [...li.querySelectorAll('code')].map(c => c.textContent),
      strongs: [...li.querySelectorAll('strong')].map(s => norm(s.textContent)),
      tags: [...li.querySelectorAll('*')].map(e => e.tagName.toLowerCase()).filter(t => !['a', 'code', 'strong'].includes(t)),
    });
    // textContent, since innerText returns the uppercase the h4's CSS applies.
    return {
      modal: true,
      releases: [...d.querySelectorAll('[data-changelog-release]')].map(s => s.dataset.changelogRelease),
      heading: newest ? norm(newest.querySelector('h3').textContent) : null,
      sections: newest ? [...newest.querySelectorAll(':scope > div')].map(div => ({
        h: norm(div.querySelector('h4').textContent),
        items: [...div.querySelectorAll('li')].map(bullet),
      })) : [],
      liTotal: d.querySelectorAll('li').length,
    };
  }, P.version);
  return JSON.stringify(data);
}
