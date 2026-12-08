const puppeteer = require('puppeteer-core');
const BASE = 'http://127.0.0.1:8000';
const OUT = '/downloads/video-downloader/docs';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const browser = await puppeteer.launch({
    executablePath: '/usr/bin/google-chrome', headless: 'new',
    args: ['--no-sandbox', '--disable-dev-shm-usage', '--font-render-hinting=none'],
  });
  const page = await browser.newPage();
  await page.setViewport({ width: 430, height: 1200, deviceScaleFactor: 2 });
  await page.setCookie({ name: 'vd_auth', value: process.env.VD_AUTH, domain: '127.0.0.1', path: '/' });
  await page.goto(BASE, { waitUntil: 'networkidle2' });
  await page.evaluate(() => document.fonts.ready);
  await sleep(400);
  await page.type('#url', 'https://twitter.com/SouthamptonFC/status/1347577658079641604');
  await page.click('#submit');
  await page.waitForFunction(() => !document.getElementById('result').hidden, { timeout: 120000 });
  await sleep(500);
  await page.screenshot({ path: `${OUT}/phone-x-done.png`, fullPage: true });
  console.log('X-STATE ' + JSON.stringify(await page.evaluate(() => ({
    status: document.getElementById('status').innerText.replace(/\n+/g, ' | '),
    href: document.getElementById('download').getAttribute('href'),
  }))));
  await browser.close();
})().catch((e) => { console.error('FAILED', e.message); process.exit(1); });
