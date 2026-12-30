async page => {
  const links = await page.evaluate(() => [...document.querySelectorAll('#changelog-modal a')].map(a => ({
    text: a.textContent.trim(),
    href: a.getAttribute('href'),
    newTab: a.target === '_blank' && a.rel === 'noopener noreferrer',
  })));
  return JSON.stringify(links);
}
