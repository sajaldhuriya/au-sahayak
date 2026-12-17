// One isolated browser for the refresh. Each input line is an official PDF URL.
import { chromium } from 'playwright-core';
import { createInterface } from 'node:readline';
const origin = 'https://www.au.bank.in';
const interactive = process.argv.includes('--interactive');
const reply = value => process.stdout.write(JSON.stringify(value)+'\n');
let browser;
try {
  for (const channel of ['chrome','msedge',undefined]) {
    try {
      browser = await chromium.launch({channel, chromiumSandbox: process.env.AU_ENV === 'production',headless:!interactive,timeout:8000});
      break;
    } catch { /* Try the next installed browser. */ }
  }
  if (!browser) throw new Error('Browser unavailable');
  const page = await browser.newPage({acceptDownloads:false});
  await page.goto(origin + '/sitemap.xml',{timeout:25000,waitUntil:'domcontentloaded'});
  await page.waitForSelector('urlset, sitemapindex',{state:'attached',timeout:interactive?120000:15000});
  const lines = createInterface({input:process.stdin,crlfDelay:Infinity});
  for await (const line of lines) {
    try {
      const url = new URL(line);
      if (url.origin !== origin || url.username || url.password || url.search || url.hash ||
          !url.pathname.toLowerCase().endsWith('.pdf')) {
        reply({error:'Invalid AU document URL'});
        continue;
      }
      const result = await page.evaluate(async href => {
        if(location.origin !== 'https://www.au.bank.in') return {error:'Unexpected browser origin'};
        const r = await fetch(href,{mode:'same-origin',redirect:'error',cache:'no-store',
          signal:AbortSignal.timeout(30000)});
        if (!r.ok) return {error:'HTTP '+r.status};
        const reader = r.body.getReader();
        let size=0, chunks=[];
        while(true){
          const {done,value}=await reader.read();
          if(done)break;
          size+=value.length;
          if(size>15000000){await reader.cancel();return {error:'PDF exceeds 15 MB'};}
          for(let i=0;i<value.length;i+=8192) chunks.push(String.fromCharCode(...value.subarray(i,i+8192)));
        }
        const data=chunks.join('');
        if(!data.startsWith('%PDF-') || !data.slice(-4096).includes('%%EOF'))
          return {error:'Response was not a complete PDF'};
        return {pdf:btoa(data)};
      },url.href);
      reply(result);
      if (['HTTP 403','HTTP 429'].includes(result.error)) break;
      await page.waitForTimeout(350);
    } catch(e) {
      reply({error:/timeout/i.test(e.message)?'Browser timeout':'Browser request failed or redirected'});
      if(page.isClosed()) break;
    }
  }
} catch {
  reply({error:'Browser or AU verification unavailable'});
} finally {
  await browser?.close();
}
