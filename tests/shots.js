// Renders the UI with headless Chrome and saves screenshots of each state.
const puppeteer = require('puppeteer-core');
const BASE = process.env.BASE || 'http://127.0.0.1:8000';
const OUT = process.env.OUT || '/downloads/video-downloader/docs';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const PROGRESS_URLS = ['https://www.dailymotion.com/video/x5q9zr'];
const PROGRESS_QUALITY = '480';

async function freshPage(browser, width, height, scale) {
  const page = await browser.newPage();
  await page.setViewport({ width, height, deviceScaleFactor: scale });
  page.on('pageerror', (err) => console.log('[pageerror]', err.message));
  await page.setCookie({ name: 'vd_auth', value: process.env.VD_AUTH, domain: '127.0.0.1', path: '/' });
  await page.goto(BASE, { waitUntil: 'networkidle2' });
  await page.evaluate(() => document.fonts.ready);
  await sleep(400);
  return page;
}

const stateText = (page) => page.evaluate(() => ({
  status: document.getElementById('status').innerText.replace(/\n+/g, ' | '),
  bar: document.getElementById('bar-fill').style.width,
  result: !document.getElementById('result').hidden,
  error: !document.getElementById('error-box').hidden,
  file: document.getElementById('file-line').textContent,
  href: document.getElementById('download').getAttribute('href'),
}));

async function waitOutcome(page, timeout) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const s = await stateText(page);
    if (s.result || s.error) return s;
    await sleep(250);
  }
  return { timeout: true };
}

(async () => {
  const browser = await puppeteer.launch({
    executablePath: '/usr/bin/google-chrome',
    headless: 'new',
    args: ['--no-sandbox', '--disable-dev-shm-usage', '--font-render-hinting=none'],
  });

  let page = await freshPage(browser, 430, 1200, 2);
  await page.screenshot({ path: `${OUT}/phone-idle.png`, fullPage: true });

  await page.type('#url', 'https://www.youtube.com/watch?v=aqz-KE-bpKQ');
  await page.click('#submit');
  await page.waitForFunction(() => !document.getElementById('error-box').hidden, { timeout: 90000 });
  await sleep(300);
  await page.screenshot({ path: `${OUT}/phone-error-youtube.png`, fullPage: true });
  console.log('ERROR-STATE ' + JSON.stringify(await stateText(page)));
  await page.close();

  let gotProgress = false;
  for (const url of PROGRESS_URLS) {
    page = await freshPage(browser, 430, 1200, 2);
    await page.type('#url', url);
    await page.select('#quality', PROGRESS_QUALITY);
    await page.click('#submit');
    let shot = false;
    const deadline = Date.now() + 90000;
    while (Date.now() < deadline && !shot) {
      const s = await stateText(page);
      if (parseFloat(s.bar || '0') > 3) {
        await sleep(250);
        await page.screenshot({ path: `${OUT}/phone-progress.png`, fullPage: true });
        console.log('PROGRESS-STATE ' + JSON.stringify(await stateText(page)) + ' url=' + url);
        shot = true;
      } else if (s.result || s.error) {
        console.log('EARLY-OUTCOME ' + JSON.stringify(s) + ' url=' + url);
        break;
      } else {
        await sleep(250);
      }
    }
    if (!shot) { await page.close(); continue; }
    const outcome = await waitOutcome(page, 240000);
    if (outcome.result) {
      await sleep(400);
      await page.screenshot({ path: `${OUT}/phone-done.png`, fullPage: true });
      console.log('DONE-STATE ' + JSON.stringify(outcome) + ' url=' + url);
      gotProgress = true;
      await page.close();
      break;
    }
    console.log('OUTCOME-FAIL ' + JSON.stringify(outcome) + ' url=' + url);
    await page.close();
  }
  console.log('gotProgress=' + gotProgress);

  page = await freshPage(browser, 1280, 940, 1);
  await page.screenshot({ path: `${OUT}/desktop-idle.png` });
  await browser.close();
  console.log('shots written');
})().catch((err) => { console.error('FAILED', err.message); process.exit(1); });
