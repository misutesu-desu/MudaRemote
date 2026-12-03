#!/usr/bin/env node
// Screenshots + scroll frame times for the web interfaces, using the pre-installed Playwright/Chromium.
//   node ui/tools/shots.cjs [outDir]
// Starts its own static server on 127.0.0.1, uses the FAKE bridge (?fake=1&frozen=1), never the network.
'use strict';
require('./make_fixture.cjs').ensureFixture();
const path = require('path');
const fs = require('fs');
const { chromium } = require('playwright');
const { start } = require('./serve.cjs');

// The phone pages are optional here so the PC pages can be shot on their own.
const HAS_ANDROID = fs.existsSync(path.join(__dirname, '..', 'android', 'index.html'));
const OUT = process.argv[2] || path.join(process.env.SHOTS_DIR || path.join(__dirname, '..', '..', 'shots'));
fs.mkdirSync(OUT, { recursive: true });

const SIZES = {
  pc: { width: 1440, height: 900, dpr: 1 },
  a412: { width: 412, height: 915, dpr: 2 },
  a360: { width: 360, height: 740, dpr: 2 },
};

async function open(browser, base, plat, size, theme, extra = '') {
  const ctx = await browser.newContext({ viewport: { width: size.width, height: size.height }, deviceScaleFactor: size.dpr, isMobile: plat === 'android', hasTouch: plat === 'android' });
  await ctx.grantPermissions(['clipboard-read', 'clipboard-write']);
  const page = await ctx.newPage();
  const problems = [];
  page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' || m.type() === 'warning') problems.push(`console ${m.type()}: ${m.text()}`); });
  await page.goto(`${base}/${plat}/index.html?fake=1&frozen=1&theme=${theme}${extra}`);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 10000 });
  return { ctx, page, problems };
}

async function go(page, route) {
  await page.evaluate((r) => { location.hash = `#/${r}`; }, route);
  await page.waitForTimeout(350);
}

async function shot(page, name) {
  const file = path.join(OUT, `${name}.png`);
  await page.screenshot({ path: file });
  return file;
}

/** Scroll the given element programmatically and record requestAnimationFrame deltas. */
async function measureScroll(page, selector, pxPerFrame) {
  return page.evaluate(async ({ selector, pxPerFrame }) => {
    const el = document.querySelector(selector);
    el.scrollTop = 0;
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    const deltas = [];
    let last = performance.now();
    await new Promise((resolve) => {
      function step(now) {
        deltas.push(now - last); last = now;
        if (el.scrollTop >= el.scrollHeight - el.clientHeight - 1 || deltas.length > 3000) { resolve(); return; }
        el.scrollTop += pxPerFrame;
        requestAnimationFrame(step);
      }
      requestAnimationFrame(step);
    });
    deltas.shift();
    const sorted = deltas.slice().sort((a, b) => a - b);
    const q = (p) => sorted[Math.min(sorted.length - 1, Math.floor(p * sorted.length))];
    const rows = document.querySelectorAll('.row').length;
    return { frames: deltas.length, p50: +q(0.5).toFixed(2), p95: +q(0.95).toFixed(2), max: +sorted[sorted.length - 1].toFixed(2), scrolled: el.scrollTop, rows };
  }, { selector, pxPerFrame });
}

async function main() {
  const server = await start(0);
  const base = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch();
  const made = [];
  const problems = [];
  const perf = [];

  for (const theme of ['dark', 'light']) {
    // ---------------- PC ----------------
    {
      const { ctx, page, problems: pr } = await open(browser, base, 'pc', SIZES.pc, theme);
      await go(page, 'dashboard'); made.push(await shot(page, `pc-${theme}-dashboard`));
      await go(page, 'profiles'); made.push(await shot(page, `pc-${theme}-profiles`));
      await go(page, 'settings/kakera-loot');
      await page.click('.row.is-choice .choice-head');
      await page.waitForTimeout(250);
      made.push(await shot(page, `pc-${theme}-settings-choice-open`));
      await go(page, 'settings/spheres-and-emoji');
      await page.click('[data-key="harem_give_trigger"] .choice-head').catch(() => {});
      await page.evaluate(() => { const r = document.querySelector('[data-key="auto_give_harem"]'); if (r) r.scrollIntoView({ block: 'start' }); });
      await page.click('[data-key="harem_give_pages"] input').catch(() => {});
      await page.waitForTimeout(250);
      made.push(await shot(page, `pc-${theme}-settings-visible-when`));
      await page.fill('.search input', 'harem');
      await page.waitForTimeout(400);
      made.push(await shot(page, `pc-${theme}-settings-search`));
      await page.fill('.search input', '');
      await go(page, 'logs');
      await page.click('.log-row >> nth=10');
      await page.waitForTimeout(150);
      made.push(await shot(page, `pc-${theme}-logs`));
      if (theme === 'dark') {
        await go(page, 'updates'); made.push(await shot(page, 'pc-dark-updates'));
        // a dirty draft shows the save bar
        await go(page, 'settings/rolling');
        await page.click('.row.is-switch >> nth=0');
        await page.fill('.field-number input >> nth=0', '-3');
        await page.waitForTimeout(200);
        made.push(await shot(page, 'pc-dark-settings-savebar-validation'));
      }
      problems.push(...pr.map((p) => `pc/${theme}: ${p}`));
      await ctx.close();
    }
    // ---------------- Android 412 ----------------
    if (HAS_ANDROID) {
      const { ctx, page, problems: pr } = await open(browser, base, 'android', SIZES.a412, theme);
      await go(page, 'home'); made.push(await shot(page, `an412-${theme}-home`));
      await go(page, 'settings'); made.push(await shot(page, `an412-${theme}-settings`));
      await go(page, 'settings/kakera-loot');
      await page.click('.row.is-choice .choice-head');
      await page.waitForTimeout(250);
      made.push(await shot(page, `an412-${theme}-settings-choice-open`));
      await go(page, 'settings');
      await page.fill('.searchbar input', 'harem');
      await page.waitForTimeout(400);
      made.push(await shot(page, `an412-${theme}-settings-search`));
      await page.fill('.searchbar input', '');
      await page.waitForTimeout(250);
      await go(page, 'logs'); made.push(await shot(page, `an412-${theme}-logs`));
      if (theme === 'dark') {
        await page.click('.fchip >> nth=0'); await page.waitForTimeout(350);
        made.push(await shot(page, 'an412-dark-logs-filters'));
        await page.keyboard.press('Escape');
        await page.click('.log-row >> nth=6'); await page.waitForTimeout(350);
        made.push(await shot(page, 'an412-dark-logs-detail'));
        await page.keyboard.press('Escape');
        await go(page, 'more'); made.push(await shot(page, 'an412-dark-more'));
        await go(page, 'more/profiles'); made.push(await shot(page, 'an412-dark-profiles'));
        await go(page, 'settings/rolling');
        await page.click('.row.is-switch >> nth=0');
        await page.waitForTimeout(250);
        made.push(await shot(page, 'an412-dark-settings-savebar'));
      }
      problems.push(...pr.map((p) => `an412/${theme}: ${p}`));
      await ctx.close();
    }
  }
  // ---------------- Android 360 (dark) ----------------
  if (HAS_ANDROID) {
    const { ctx, page, problems: pr } = await open(browser, base, 'android', SIZES.a360, 'dark');
    await go(page, 'home'); made.push(await shot(page, 'an360-dark-home'));
    await go(page, 'settings/spheres-and-emoji'); made.push(await shot(page, 'an360-dark-settings-section'));
    await go(page, 'logs'); made.push(await shot(page, 'an360-dark-logs'));
    await go(page, 'settings'); await page.click('.profile-chip'); await page.waitForTimeout(350);
    made.push(await shot(page, 'an360-dark-profile-sheet'));
    problems.push(...pr.map((p) => `an360/dark: ${p}`));
    await ctx.close();
  }

  // ---------------- 300-row settings scroll ----------------
  for (const [label, plat, size, throttle, selector] of [
    ['pc 1440x900', 'pc', SIZES.pc, 1, '.pane-main'],
    ['android 412x915', 'android', SIZES.a412, 1, '.page'],
    ['android 412x915 cpu/4', 'android', SIZES.a412, 4, '.page'],
  ].filter((row) => HAS_ANDROID || row[1] !== 'android')) {
    const { ctx, page } = await open(browser, base, plat, size, 'dark', '&rows=300');
    await go(page, 'settings/stress-test');
    const cdp = await ctx.newCDPSession(page);
    if (throttle > 1) await cdp.send('Emulation.setCPUThrottlingRate', { rate: throttle });
    const r = await measureScroll(page, selector, 24);
    perf.push({ label: `settings 300 rows · ${label}`, ...r });
    await ctx.close();
  }
  // logs: 50k lines in the virtual list
  for (const [label, plat, size, throttle] of [['pc 1440x900', 'pc', SIZES.pc, 1], ['android 412x915 cpu/4', 'android', SIZES.a412, 4]].filter((row) => HAS_ANDROID || row[1] !== 'android')) {
    const { ctx, page } = await open(browser, base, plat, size, 'dark', '&logs=50000');
    await go(page, 'logs');
    const cdp = await ctx.newCDPSession(page);
    if (throttle > 1) await cdp.send('Emulation.setCPUThrottlingRate', { rate: throttle });
    const r = await page.evaluate(() => 0);
    const m = await measureScroll(page, '.vl', 400);
    perf.push({ label: `logs 50k lines · ${label}`, ...m, rows: undefined });
    void r;
    await ctx.close();
  }

  await browser.close();
  server.close();
  console.log(`shots (${made.length}) in ${OUT}`);
  for (const f of made) console.log('  ' + path.basename(f));
  console.log('\nscroll frame times (requestAnimationFrame deltas, ms):');
  for (const p of perf) console.log(`  ${p.label}: frames=${p.frames} p50=${p.p50} p95=${p.p95} max=${p.max}${p.rows ? ` rows=${p.rows}` : ''} scrolled=${p.scrolled}px`);
  console.log(problems.length ? `\npage problems:\n  ${problems.join('\n  ')}` : '\npage problems: none');
}

main().catch((e) => { console.error(e); process.exit(1); });
