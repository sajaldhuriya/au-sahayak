// Receives screened search phrases or public AU URLs, never a personal browser profile.
import {createInterface} from 'node:readline';
import {chromium, request} from 'playwright-core';
import {setTimeout as delay} from 'node:timers/promises';

const interactive = process.argv.includes('--interactive');
const bankHost = host => /^(?:[a-z0-9-]+\.)*(?:au\.bank\.in|aubank\.in)$/.test(host);
function official(value) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.port && !url.username && !url.password &&
      bankHost(url.hostname) && !url.hash && (!url.search || /^\?page=\d{1,4}$/.test(url.search));
  } catch { return false; }
}

async function readPage(context, url, end) {
  if (Date.now() >= end) return {reason: 'timeout'};
  const page = await context.newPage();
  let ttl = 0;
  let status = 0;
  let challenged = false;
  page.on('response', response => {
    if (response.request().isNavigationRequest() && response.frame() === page.mainFrame()) {
      const headers = response.headers();
      const policy = headers['cache-control'] || '';
      const age = Number(headers.age || 0);
      const maxAge = Number(policy.match(/(?:^|,)\s*max-age=(\d+)/i)?.[1] ?? 120);
      ttl = /no-store|no-cache|private/i.test(policy) || headers.vary === '*' ? 0 :
        Math.max(0, Math.min(120, maxAge - age));
      status = response.status();
      challenged = response.headers()['cf-mitigated'] === 'challenge';
    }
  });
  try {
    await page.goto(url, {waitUntil: 'domcontentloaded', timeout: Math.max(1, Math.min(7500, end - Date.now()))});
    const deadline = Math.min(end, Date.now() + (interactive ? 14000 : 3500));
    let reason = 'empty';
    do {
      const current = page.url();
      const body = await page.evaluate(() => document.body?.innerText.slice(0, 900) || '').catch(() => '');
      const title = await page.title().catch(() => '');
      if (challenged || /just a moment|verify you are human|performing security verification|enable javascript and cookies/i.test(title + body.slice(0, 800))) {
        reason = 'challenge';
      } else if (!official(current)) {
        return {reason: 'redirect', status};
      } else if (status >= 400) {
        return {reason: 'http_error', status};
      } else if (status === 200 && body.trim().length > 80) {
        // Let lazy sections load, keeping short headings next to address cards and table rows.
        await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
        await delay(250);
        // A page shell can appear before its article is hydrated.
        await page.waitForFunction(() => {
          const article = document.querySelector('main,article,[role="main"]');
          return !article || (article.innerText || '').trim().length >= 260;
        }, null, {timeout: 1300}).catch(() => {});
        await page.evaluate(() => window.scrollTo(0, 0));
        const text = await page.evaluate(() => {
          const copy = (document.querySelector('main') || document.body).cloneNode(true);
          copy.querySelectorAll('script,style,noscript,iframe,nav,footer,form,svg,template').forEach(n => n.remove());
          // Retain section boundaries and the complete text of short FAQ panels.
          for (const h of copy.querySelectorAll('h1,h2,h3,h4,h5,h6,summary,[role="heading"]')) {
            const level = Number(h.tagName[1]) || 3;
            const label = h.textContent.replace(/\s+/g, ' ').trim();
            if (label) h.replaceWith('\n' + '#'.repeat(level) + ' ' + label + '\n');
          }
          for (const table of copy.querySelectorAll('table')) {
            const rows = [...table.rows];
            // Do not flatten merged cells into guessed column associations.
            if (rows.some(row => [...row.cells].some(c => c.colSpan > 1 || c.rowSpan > 1))) {
              table.remove();
              continue;
            }
            const headers = rows[0];
            const clean = cell => cell.textContent.replace(/\s+/g, ' ').trim();
            const caption = table.caption ? clean(table.caption) : '';
            const labels = headers && headers.cells.length && [...headers.cells].every(c => c.tagName === 'TH' &&
              c.colSpan === 1 && c.rowSpan === 1) ? [...headers.cells].map(clean) : [];
            const lines = [];
            for (const row of rows) {
              if (labels.length && row === headers) continue;
              const cells = [...row.cells];
              const simple = labels.length === cells.length &&
                cells.every(c => c.colSpan === 1 && c.rowSpan === 1);
              const values = cells.map((cell, i) => simple && labels[i] ?
                labels[i] + ': ' + clean(cell) : clean(cell));
              lines.push([caption, ...values].filter(Boolean).join(' | '));
            }
            table.replaceWith('\n' + lines.join('\n') + '\n');
          }
          for (const el of copy.querySelectorAll('p,br,li,tr,div,section,h1,h2,h3,h4,h5,h6,address,dt,dd')) {
            el.prepend('\n');
            el.append('\n');
          }
          for (const cell of copy.querySelectorAll('td,th')) cell.append(' | ');
          return (copy.textContent || '').split(/\n+/).map(line => line.replace(/\s+/g, ' ').trim())
            .filter(Boolean).join('\n').slice(0, 500000);
        });
        if (current === page.url() && !challenged && status === 200 && text.length > 60) {
          return {url: current, title: title.slice(0, 180), text, status, ttl, reason: 'read'};
        }
      }
      await delay(400);
    } while (Date.now() < deadline);
    return {reason, status};
  } catch (err) {
    return {reason: challenged ? 'challenge' : err.name === 'TimeoutError' ? 'timeout' : 'navigation', status};
  } finally {
    await page.close().catch(() => {});
  }
}

let browser;
async function ensureBrowser() {
  if (!browser?.isConnected()) {
    browser = undefined;
    for (const channel of ['chrome', 'msedge', undefined]) {
      try {
        browser = await chromium.launch({channel, chromiumSandbox: process.env.AU_ENV === 'production', headless: !interactive, timeout: 6000});
        break;
      } catch { /* Try the next installed browser. */ }
    }
    if (!browser) throw new Error('No browser installed');
  }
}

function resultUrl(link) {
  try {
    let url = new URL(link);
    if (url.hostname === 'www.google.com' && url.pathname === '/url') {
      url = new URL(url.searchParams.get('q') || url.searchParams.get('url'));
    }
    url.hash = '';
    for (const name of [...url.searchParams.keys()]) {
      if (/^(utm_|gclid$|ved$|srsltid$)/i.test(name)) url.searchParams.delete(name);
    }
    if (official(url.href) && !/\.pdf$/i.test(url.pathname)) return url.href;
  } catch { /* Ignore non-page results. */ }
}

async function discover(query) {
  await ensureBrowser();
  const context = await browser.newContext({acceptDownloads: false, serviceWorkers: 'block'});
  try {
    // Google can return links only. Open bank pages separately without Google cookies.
    await context.route('**/*', route => {
      const req = route.request();
      const url = new URL(req.url());
      const allowed = req.method() === 'GET' && url.protocol === 'https:' &&
        (url.hostname === 'www.google.com' || url.hostname === 'www.gstatic.com') &&
        ['document', 'script', 'stylesheet', 'xhr', 'fetch'].includes(req.resourceType());
      return allowed ? route.continue() : route.abort();
    });
    const page = await context.newPage();
    const search = new URL('https://www.google.com/search');
    search.searchParams.set('q', query + ' (site:au.bank.in OR site:aubank.in)');
    search.searchParams.set('hl', 'en');
    search.searchParams.set('gl', 'in');
    const response = await page.goto(search.href, {waitUntil: 'domcontentloaded', timeout: 5500});
    const status = response?.status();
    if (status === 429 || status === 403 || new URL(page.url()).pathname.startsWith('/sorry')) {
      return {reason: 'challenge', status, urls: []};
    }
    if (status !== 200) return {reason: 'http_error', status, urls: []};
    const anchors = page.locator('#search a[href], #main a[href], a:has(h3)');
    await anchors.first().waitFor({state: 'attached', timeout: 1200}).catch(() => {});
    const links = await anchors.evaluateAll(nodes => nodes.map(node => node.href));
    const urls = [...new Set(links.map(resultUrl).filter(Boolean))].slice(0, 8);
    return {reason: urls.length ? 'hit' : 'miss', status, urls};
  } catch (err) {
    return {reason: err.name === 'TimeoutError' ? 'timeout' : 'unavailable', urls: []};
  } finally {
    await context.close().catch(() => {});
  }
}

// Use published link labels as well as paths. A city's current name and its URL
// can differ. Cache the public link index, never search terms or banking answers.
const directoryIndex = new Map();
const directoryRoot = 'https://locate.au.bank.in/';
const words = value => value.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
async function directory(query) {
  const client = await request.newContext({timeout: 3000});
  const end = Date.now() + 7500;
  async function links(url, depth) {
    const cached = directoryIndex.get(url);
    if (cached?.expires > Date.now()) return cached.links;
    if (Date.now() >= end) return [];
    try {
      const response = await client.get(url, {maxRedirects: 0, timeout: Math.max(1, Math.min(3000, end - Date.now()))});
      if (!response.ok() || !response.headers()['content-type']?.includes('text/html')) return [];
      const html = await response.text();
      const result = new Map();
      for (const match of html.matchAll(/<a\b[^>]*?\bhref=["']([^"']+)["'][^>]*>\s*([^<>]{1,100})\s*<\/a>/gi)) {
        const link = new URL(match[1], directoryRoot);
        if (!link.href.startsWith(directoryRoot + 'location/') || !official(link.href) || link.search) continue;
        const parts = link.pathname.split('/').filter(Boolean);
        if (parts.length !== depth + 1 || (depth === 2 && !link.href.startsWith(url + '/'))) continue;
        result.set(link.href, [words(match[2]), words(parts.at(-1))]);
      }
      const entries = [...result.entries()];
      if (entries.length && !/no-store|private/i.test(response.headers()['cache-control'] || '')) {
        directoryIndex.set(url, {links: entries, expires: Date.now() + 3600000});
      }
      return entries;
    } catch { return []; }
  }
  try {
    const phrase = ' ' + words(query) + ' ';
    const matches = ([, labels]) => labels.some(name => name.length >= 3 && phrase.includes(' ' + name + ' '));
    const regions = await links(directoryRoot, 1);
    const named = regions.filter(matches);
    const queue = (named.length ? named : regions).slice(0, 40);
    const found = [];
    async function scan() {
      while (queue.length && Date.now() < end && !found.length) {
        const [url] = queue.shift();
        found.push(...(await links(url, 2)).filter(matches));
      }
    }
    await Promise.all([scan(), scan(), scan()]);
    const targets = found.length ? found : named;
    return {reason: targets.length ? 'hit' : 'miss', urls: targets.map(([url]) => url).slice(0, 2)};
  } finally { await client.dispose(); }
}

async function render(urls) {
  let context;
  await ensureBrowser();
  try {
    context = await browser.newContext({acceptDownloads: false, serviceWorkers: 'block'});
    await context.route('**/*', route => {
      const req = route.request();
      const url = new URL(req.url());
      const asset = bankHost(url.hostname) || url.hostname === 'challenges.cloudflare.com';
      const allowed = url.protocol === 'https:' && !url.port && !url.username && !url.password &&
        ((official(req.url()) && req.method() === 'GET') || (asset && !req.isNavigationRequest()) ||
         (url.hostname === 'challenges.cloudflare.com' && req.resourceType() === 'document')) &&
        !['media', 'font'].includes(req.resourceType());
      return allowed ? route.continue() : route.abort();
    });
    const end = Date.now() + (interactive ? 16500 : 9000);
    const results = new Array(urls.length).fill(null);
    let finish;
    const complete = new Promise(resolve => { finish = resolve; });
    let grace;
    let finished = false;
    const tasks = urls.map(async (url, index) => {
      const start = Date.now();
      const result = await readPage(context, url, end).catch(() => ({reason: 'navigation'}));
      if (finished) return;
      results[index] = {...result, elapsed: Date.now() - start};
      // Wait for the strongest candidates. Don't let an unrelated third tab
      // hold up the entire response when both preferred pages have rendered.
      if (urls.length > 2 && results[0]?.reason === 'read' && results[1]?.reason === 'read') {
        grace ??= setTimeout(finish, 600);
      }
    });
    const timer = setTimeout(finish, Math.max(1, end - Date.now()));
    await Promise.race([Promise.all(tasks), complete]);
    finished = true;
    clearTimeout(timer);
    clearTimeout(grace);
    return results.map(row => row || {reason: Date.now() >= end ? 'timeout' : 'skipped'});
  } finally {
    await context?.close().catch(() => {});
  }
}

// One JSON line per request. Browser processes are shared, contexts are not.
const reader = createInterface({input: process.stdin, crlfDelay: Infinity});
let idle;
try {
  for await (const line of reader) {
    clearTimeout(idle);
    try {
      const input = JSON.parse(line);
      if (typeof input?.directory === 'string' && input.directory.length <= 350) {
        process.stdout.write(JSON.stringify(await directory(input.directory)) + '\n');
      } else if (typeof input?.query === 'string' && input.query.length <= 350) {
        process.stdout.write(JSON.stringify(await discover(input.query)) + '\n');
      } else {
        const urls = input.filter(official).slice(0, 3);
        if (!urls.length) throw new Error('No public URLs');
        process.stdout.write(JSON.stringify(await render(urls)) + '\n');
      }
    } catch {
      process.stdout.write(JSON.stringify([{reason: 'browser_unavailable'}]) + '\n');
    }
    idle = setTimeout(() => {
      const old = browser;
      browser = undefined;
      old?.close().catch(() => {});
    }, 90000);
  }
} finally {
  clearTimeout(idle);
  await browser?.close().catch(() => {});
}
