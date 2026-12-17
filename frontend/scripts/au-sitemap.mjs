// Read only official sitemap documents. Never return a verification page as content.
import { chromium } from 'playwright-core';

const interactive = process.env.AU_REFRESH_INTERACTIVE === '1';
const allowed = value => new URL(value).origin === 'https://www.au.bank.in';
const input = process.argv[2];
if (!allowed(input)) throw new Error('Unexpected sitemap origin');
let browser;
try {
  for (const channel of ['chrome', 'msedge', undefined]) {
    try {
      browser = await chromium.launch({channel, chromiumSandbox: process.env.AU_ENV === 'production', headless: !interactive, timeout: 10000});
      break;
    } catch { /* Try the next installed browser. */ }
  }
  if (!browser) throw new Error('Browser unavailable');
  const page = await browser.newPage();
  await page.route('**/*', route => {
    const request = route.request();
    if (request.isNavigationRequest() && request.frame() === page.mainFrame() && !allowed(request.url()))
      return route.abort();
    return route.continue();
  });
  await page.goto(input, {waitUntil:'domcontentloaded', timeout:30000});
  const until = Date.now() + (interactive ? 120000 : 15000);
  let notified = false;
  while (Date.now() < until) {
    const result = await page.evaluate(() => {
      const root = document.querySelector('urlset, sitemapindex');
      if (root && document.readyState !== 'loading') {
        if (location.origin !== 'https://www.au.bank.in') return '';
        const tree = root.cloneNode(true);
        for (const loc of tree.querySelectorAll('loc')) {
          try {
            const url = new URL(loc.textContent.trim());
            // AU's CMS sometimes exposes its publishing origin in the public XML.
            // Retain the path only. No request is ever sent to that host.
            if (/^publish-p[0-9]+-e[0-9]+\.adobeaemcloud\.com$/i.test(url.hostname)
                && url.protocol === 'https:' && !url.username && !url.password && !url.port) {
              url.hostname = location.hostname;
              loc.textContent = url.href;
            }
          } catch { loc.textContent = ''; }
        }
        return new XMLSerializer().serializeToString(tree);
      }
      const text = document.title + ' ' + (document.body?.innerText || '').slice(0,500);
      return /Just a moment|Attention Required|security verification|verify you are human/i.test(text) ? 'challenge' : '';
    }).catch(() => '');
    if (result && result !== 'challenge') {
      console.log(JSON.stringify({xml:result}));
      break;
    }
    if (result && !notified) {
      console.log(JSON.stringify({challenge:true}));
      notified = true;
    }
    await page.waitForTimeout(500);
  }
} finally {
  await browser?.close();
}
