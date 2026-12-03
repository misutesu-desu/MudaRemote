#!/usr/bin/env node
// Dependency-free tests for the web interface:  node ui/tools/test.cjs  (builds the fake bridge's fixture first; needs Python 3)
'use strict';
const fs = require('fs');
const path = require('path');
const assert = require('assert');
const { pathToFileURL } = require('url');

const UI = path.resolve(__dirname, '..');
require('./make_fixture.cjs').ensureFixture();
const imp = (p) => import(pathToFileURL(path.join(UI, p)).href);
const results = [];
async function test(name, fn) {
  try { await fn(); results.push(['ok', name]); } catch (e) { results.push(['FAIL', name, e && e.stack ? e.stack.split('\n').slice(0, process.env.DBG ? 30 : 3).join('\n    ') : String(e)]); }
}
function walk(dir, exts, out = []) {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name);
    if (e.isDirectory()) { if (e.name !== 'node_modules') walk(p, exts, out); } else if (exts.includes(path.extname(e.name))) out.push(p);
  }
  return out;
}
const rel = (p) => path.relative(UI, p);

(async () => {
  const schemaMod = await imp('shared/model/schema.js');
  const { Draft, mergeSave } = await imp('shared/model/draft.js');
  const fixture = (await imp('shared/fixture.schema.js')).default;
  const { createFakeTransport } = await imp('shared/bridge.fake.js');
  const { STRINGS } = await imp('shared/strings.js');
  const logsMod = await imp('shared/model/logs.js');
  const schema = schemaMod.normalizeSchema(fixture);
  const F = schema.fields;
  const vis = (key, values) => schemaMod.isVisible(key, { ...Object.fromEntries(Object.values(F).map((f) => [f.key, f.default])), ...values }, F);

  await test('visible_when: one condition on a switch', () => {
    assert.strictEqual(vis('give_kakera_threshold', { auto_give_kakera: false }), false);
    assert.strictEqual(vis('give_kakera_threshold', { auto_give_kakera: true }), true);
  });
  await test('visible_when: list of conditions (all must hold) + choice value', () => {
    const on = { auto_give_harem: true };
    assert.strictEqual(vis('harem_give_pages', { ...on, harem_give_trigger: 'pages' }), true);
    assert.strictEqual(vis('harem_give_characters', { ...on, harem_give_trigger: 'pages' }), false);
    assert.strictEqual(vis('harem_give_characters', { ...on, harem_give_trigger: 'characters' }), true);
    assert.strictEqual(vis('harem_give_pages', { auto_give_harem: false, harem_give_trigger: 'pages' }), false);
  });
  await test('visible_when: «equals» list means any of', () => {
    assert.strictEqual(vis('loot_min_cooldown', { loot_mode: 'off' }), false);
    assert.strictEqual(vis('loot_min_cooldown', { loot_mode: 'kl' }), true);
    assert.strictEqual(vis('loot_min_cooldown', { loot_mode: 'scrap' }), true);
    assert.strictEqual(vis('kl_amount', { loot_mode: 'scrap' }), false);
  });
  await test('visible_when: transitive (a field under a hidden controller is hidden)', () => {
    const fields = {
      a: { key: 'a', default: false },
      b: { key: 'b', default: 'x', visible_when: { field: 'a', equals: true } },
      c: { key: 'c', default: 1, visible_when: { field: 'b', equals: 'x' } },
    };
    assert.strictEqual(schemaMod.isVisible('c', { a: false, b: 'x' }, fields), false);
    assert.strictEqual(schemaMod.isVisible('c', { a: true, b: 'x' }, fields), true);
  });
  await test('visible_when: every condition names a real field', () => {
    for (const f of Object.values(F)) for (const c of schemaMod.conditionsOf(f)) assert.ok(F[c.field], `${f.key} -> ${c.field}`);
  });
  await test('schema: token keys never reach the page schema; choices keep schema order', () => {
    for (const k of ['token', 'tokens', 'additional_tokens', 'profile_id']) assert.ok(!(k in F), k);
    assert.deepStrictEqual(F.loot_mode.choiceOrder, ['off', 'kl', 'scrap']);
  });
  await test('validation: numbers, min, JSON', () => {
    const n = { kind: 'number', min: 0 };
    assert.deepStrictEqual(schemaMod.parseInput(n, '12'), { ok: true, value: 12 });
    assert.strictEqual(schemaMod.parseInput(n, '-1').error, 'validation.min');
    assert.strictEqual(schemaMod.parseInput(n, '1e3').error, 'validation.number');
    assert.strictEqual(schemaMod.parseInput(n, '').error, 'validation.required');
    assert.strictEqual(schemaMod.parseInput({ kind: 'json', default: {} }, '{x').error, 'validation.json');
  });

  await test('save-merge: the patch holds only edited keys; never-opened sections keep their values', async () => {
    const t = createFakeTransport(new URLSearchParams('frozen=1'));
    const call = async (m, p) => { const r = await t.request(m, p); if (!r.ok) throw new Error(JSON.stringify(r.error)); return r.result; };
    const before = await call('profile.get', { id: 'Main garden' });
    const d = new Draft(before, F);
    d.set('min_kakera', 250);
    d.set('snipe_mode', true); // equal to stored -> not in the patch
    const req = d.saveRequest();
    assert.deepStrictEqual(Object.keys(req.patch), ['min_kakera']);
    const res = await call('profile.save', req);
    const after = await call('profile.get', { id: 'Main garden' });
    for (const [k, v] of Object.entries(before.values)) if (k !== 'min_kakera') assert.deepStrictEqual(after.values[k], v, k);
    assert.strictEqual(after.values.min_kakera, 250);
    assert.strictEqual(res.revision, before.revision + 1);
    // a stale revision is refused, not merged blindly
    const stale = await t.request('profile.save', { id: 'Main garden', revision: before.revision, patch: { min_kakera: 1 } });
    assert.strictEqual(stale.ok, false); assert.strictEqual(stale.error.code, 'conflict');
    assert.deepStrictEqual(mergeSave({ a: 1, b: 2 }, { b: 3 }, ['a']), { b: 3 });
  });
  await test('tokens are write-only: secrets.set answers set/last4 only; no method returns a token', async () => {
    const t = createFakeTransport(new URLSearchParams('frozen=1'));
    const secret = 'AAAAAAAAAAAAAAAAAAAAAAAA.BBBBBB.CCCCCCCCCCCCCCCCCCCCCCCCCCC_wxyz';
    const r = await t.request('secrets.set', { profile_id: 'Night shift', slot: 'main', token: secret });
    assert.deepStrictEqual(r.result.token, { set: true, last4: 'wxyz' });
    for (const m of ['profiles.list', 'profile.get', 'runtime.status', 'profile.export']) {
      const out = await t.request(m, { id: 'Night shift' });
      assert.ok(!JSON.stringify(out).includes(secret.slice(0, 20)), m);
    }
    assert.ok(!(await t.request('secrets.get', {})).ok, 'secrets.get must not exist');
  });
  await test('logs: old line shape parses; TXT keeps « | » columns plus the feature', () => {
    const e = logsMod.parseOldLine('2026-11-28 10:00:00 | Main garden #2 | CLAIM | Claimed Rem', 1);
    assert.strictEqual(e.profile, 'Main garden'); assert.strictEqual(e.account, 2); assert.strictEqual(e.feature, 'claim');
    assert.strictEqual(logsMod.toTxtLine(e), '2026-11-28 10:00:00 | Main garden #2 | INFO | claim | Claimed Rem');
    assert.ok(logsMod.matches(e, { feature: 'claim', account: 2 }));
    assert.ok(!logsMod.matches(e, { level: 'ERROR' }));
  });

  await test('logs: the engine line (LEVEL | feature) parses; feature ids match mudae_core/logs.py', () => {
    const e = logsMod.parseOldLine('2026-11-28 10:00:00 | Main garden #3 | WARN | give | Kakera give: not given', 4);
    assert.deepStrictEqual([e.profile, e.account, e.level, e.feature, e.msg], ['Main garden', 3, 'WARN', 'give', 'Kakera give: not given']);
    assert.strictEqual(logsMod.toTxtLine(e), '2026-11-28 10:00:00 | Main garden #3 | WARN | give | Kakera give: not given');
    const alt = logsMod.parseOldLine('2026-11-28 10:00:00 | Main garden (alt 1) | INFO | claim | Claimed Rem', 5);
    assert.deepStrictEqual([alt.profile, alt.account], ['Main garden', 2]);
    const main = logsMod.parseOldLine('2026-11-28 10:00:00 | Main garden (main) | INFO | claim | Claimed Rem', 6);
    assert.deepStrictEqual([main.profile, main.account], ['Main garden', 1]);
    const py = fs.readFileSync(path.join(UI, '..', 'mudae_core', 'logs.py'), 'utf8');
    const block = /FEATURES = \(([\s\S]*?)\)\n/.exec(py)[1];
    const ids = [...block.matchAll(/"([a-z0-9_.]+)"/g)].map((m) => m[1]);
    assert.deepStrictEqual(logsMod.FEATURES, ids);
  });
  await test('android host: real bridge first, Back/insets events handled, fake bridge never packed', () => {
    const appJs = fs.readFileSync(path.join(UI, 'android', 'app.js'), 'utf8');
    for (const needle of ["bridge.on('back'", "bridge.on('insets'", "'app.exit'"]) assert.ok(appJs.includes(needle), needle);
    const gradle = fs.readFileSync(path.join(UI, '..', 'android', 'app', 'build.gradle.kts'), 'utf8');
    assert.ok(gradle.includes('include("shared/**", "android/**")'), 'only shared + android are packed');
    assert.ok(gradle.includes('exclude("shared/bridge.fake.js", "shared/fixture.schema.js")'), 'no fake data on a phone');
  });

  await test('android insets: safe fallback before the host answers; host sizes replace it; bad values ignored', async () => {
    const { createInsets, FALLBACK } = await imp('android/insets.js');
    const props = {};
    const style = { setProperty: (k, v) => { props[k] = v; } };
    const none = createInsets(style, { host: false });
    assert.strictEqual(none.source, 'none'); assert.deepStrictEqual(props, {});
    const ins = createInsets(style, { host: true });
    assert.strictEqual(ins.source, 'fallback');
    assert.ok(props['--inset-top'].includes(`${FALLBACK.top}px`) && props['--inset-top'].includes('env(safe-area-inset-top'));
    assert.ok(props['--inset-bottom'].includes(`${FALLBACK.bottom}px`));
    assert.strictEqual(ins.apply(null), false); assert.strictEqual(ins.apply({ top: NaN, bottom: -1 }), false);
    assert.strictEqual(ins.source, 'fallback');
    assert.strictEqual(ins.apply({ top: 24.5, bottom: 0, left: 0, right: 0 }), true);
    assert.deepStrictEqual([props['--inset-top'], props['--inset-bottom'], ins.source], ['24.5px', '0px', 'host']);
  });
  await test('bridge: an insets event sent before the page subscribes is replayed; moments (back) are not', async () => {
    const { Client } = await imp('shared/bridge.js');
    const transport = { onEvent: null, request: async () => ({ ok: true, result: {} }) };
    const bridge = new Client(transport);
    transport.onEvent('insets', { top: 10, bottom: 20 });   // early: the host answered hello first
    transport.onEvent('insets', { top: 24, bottom: 48 });   // a change before anyone listens
    transport.onEvent('back', {});
    const got = []; const backs = [];
    bridge.on('insets', (i) => got.push(i));
    bridge.on('back', () => backs.push(1));
    assert.deepStrictEqual(got, [{ top: 24, bottom: 48 }], 'only the latest early value, once');
    assert.deepStrictEqual(backs, [], 'a Back press is never replayed');
    transport.onEvent('insets', { top: 30, bottom: 0 });     // late: after subscribing
    assert.deepStrictEqual(got.at(-1), { top: 30, bottom: 0 }); assert.strictEqual(got.length, 2);
    const later = []; bridge.on('insets', (i) => later.push(i));
    assert.deepStrictEqual(later, [{ top: 30, bottom: 0 }]);
  });
  await test('android host: page asks for the bars itself and reports its layout; host answers hello before insets', () => {
    const appJs = fs.readFileSync(path.join(UI, 'android', 'app.js'), 'utf8');
    for (const needle of ["'app.insets'", "'app.layout'", 'createInsets(']) assert.ok(appJs.includes(needle), needle);
    const kt = fs.readFileSync(path.join(UI, '..', 'android', 'app', 'src', 'main', 'java', 'com', 'mudaremote', 'android', 'WebUiActivity.kt'), 'utf8');
    assert.ok(/forwardToPython\(id, method, params\) \{ postEvent\("insets", insets\) \}/.test(kt), 'insets follow the hello answer');
    for (const m of ['"app.insets"', '"app.layout"']) assert.ok(kt.includes(m), m);
    const css = fs.readFileSync(path.join(UI, 'android', 'app.css'), 'utf8');
    assert.ok(/\.filter-chips \{[^}]*flex-wrap: wrap/.test(css), 'the log filter chips wrap instead of clipping');
  });

  const jsFiles = walk(UI, ['.js']).filter((p) => !p.includes(`${path.sep}tools${path.sep}`));
  const allSource = walk(UI, ['.js', '.html', '.css']).filter((p) => !p.includes(`${path.sep}tools${path.sep}`));
  await test('strings table complete: every t(\'key\') used exists in every language', () => {
    const used = new Set();
    for (const f of jsFiles) for (const m of fs.readFileSync(f, 'utf8').matchAll(/\bt\(\s*'([a-zA-Z0-9_.]+)'/g)) used.add(m[1]);
    const missing = [];
    for (const [lang, table] of Object.entries(STRINGS)) for (const k of used) if (!(k in table)) missing.push(`${lang}:${k}`);
    assert.deepStrictEqual(missing, []);
    const base = Object.keys(STRINGS.en).sort();
    for (const [lang, table] of Object.entries(STRINGS)) assert.deepStrictEqual(Object.keys(table).sort(), base, `${lang} has the same keys as en`);
    assert.ok(used.size > 100, `only ${used.size} keys found`);
    for (const f of logsMod.FEATURES) assert.ok(`feature.${f}` in STRINGS.en, `feature.${f}`);
  });
  await test('no innerHTML / outerHTML / insertAdjacentHTML / document.write anywhere in ui/', () => {
    const bad = [];
    for (const f of allSource) if (/\binnerHTML\b|\bouterHTML\b|insertAdjacentHTML|document\.write/.test(fs.readFileSync(f, 'utf8'))) bad.push(rel(f));
    assert.deepStrictEqual(bad, []);
  });
  await test('RTL-safe CSS: logical properties only', () => {
    const bad = [];
    const re = /(^|[\s;{])(margin|padding|border)-(left|right)\b|(^|[\s;{])(left|right)\s*:|text-align\s*:\s*(left|right)|float\s*:\s*(left|right)/m;
    for (const f of walk(UI, ['.css'])) fs.readFileSync(f, 'utf8').split('\n').forEach((l, i) => { if (re.test(l)) bad.push(`${rel(f)}:${i + 1}`); });
    assert.deepStrictEqual(bad, []);
  });
  await test('no native selects or checkboxes; no remote URLs; CSP on every page', () => {
    const bad = [];
    for (const f of allSource) {
      const s = fs.readFileSync(f, 'utf8');
      if (/<select|'select'|type:\s*'checkbox'|type="checkbox"/.test(s)) bad.push(`${rel(f)}: native control`);
      if (/(src|href)=["']https?:|import\s.*https?:|url\(\s*["']?https?:/.test(s)) bad.push(`${rel(f)}: remote URL`);
    }
    for (const f of walk(UI, ['.html'])) if (!/Content-Security-Policy" content="default-src 'self'/.test(fs.readFileSync(f, 'utf8'))) bad.push(`${rel(f)}: no CSP`);
    assert.deepStrictEqual(bad, []);
  });
  await test('no yellow / amber / orange in the colour tokens', () => {
    const css = fs.readFileSync(path.join(UI, 'shared', 'tokens.css'), 'utf8');
    const bad = [];
    for (const m of css.matchAll(/#([0-9a-f]{6})\b/gi)) {
      const [r, g, b] = [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16) / 255);
      const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
      if (d < 0.12) continue; // greys
      let hue = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
      hue = (hue * 60 + 360) % 360;
      if (hue >= 20 && hue <= 70) bad.push(`#${m[1]} hue ${hue.toFixed(0)}`);
    }
    assert.deepStrictEqual(bad, []);
  });
  await test('fixture has no long digit runs (ids) and no token-like strings', () => {
    const s = fs.readFileSync(path.join(UI, 'shared', 'fixture.schema.js'), 'utf8');
    assert.ok(!/\d{15,}/.test(s));
    assert.ok(!/[A-Za-z0-9_-]{18,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{20,}/.test(s));
  });

  // ---------------------------------------------------------------- token rows, parity, presets TXT
  // A tiny DOM, enough for dom.js (h/icon) and the token group; no innerHTML path exists to fake.
  function installFakeDom() {
    class FakeNode { remove() { if (this.parent) { this.parent.children = this.parent.children.filter((c) => c !== this); this.parent = null; } } }
    class FakeText extends FakeNode { constructor(s) { super(); this.data = String(s); } get textContent() { return this.data; } }
    class FakeEl extends FakeNode {
      constructor(tag) {
        super(); this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {}; this.listeners = {}; this.dataset = {}; this.className = '';
        const props = {}; this.style = { props, setProperty: (k, v) => { props[k] = v; } };
      }
      get firstChild() { return this.children[0] || null; }
      get textContent() { return this.children.map((c) => c.textContent).join(''); }
      set textContent(v) { this.children = []; if (v !== '') this.append(new FakeText(v)); }
      append(...nodes) { for (const n of nodes) { const c = n instanceof FakeNode ? n : new FakeText(n); c.remove(); c.parent = this; this.children.push(c); } }
      setAttribute(k, v) { this.attrs[k] = String(v); }
      getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
      addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
      async click() { for (const fn of this.listeners.click || []) await fn({ target: this }); }
      all() { return this.children.flatMap((c) => (c instanceof FakeEl ? [c, ...c.all()] : [])); }
      byClass(cls) { return this.all().filter((e) => String(e.className).split(' ').includes(cls)); }
      dump() { return JSON.stringify({ t: this.tagName, a: this.attrs, d: this.dataset, s: this.style.props, x: this.children.map((c) => (c instanceof FakeEl ? c.dump() : c.data)), v: this.value }); }
    }
    globalThis.Node = FakeNode;
    globalThis.HTMLElement = FakeEl;
    globalThis.document = { createElement: (tag) => new FakeEl(tag), createElementNS: (_ns, tag) => new FakeEl(tag), createTextNode: (s) => new FakeText(s) };
    return { FakeEl };
  }
  installFakeDom();
  const tokenMod = await imp('shared/token-box.js');
  const SECRET = 'AAAAAAAAAAAAAAAAAAAAAAAA.BBBBBB.CCCCCCCCCCCCCCCCCCCCCCCCCCC_t0k9';
  const ALT_A = 'DDDDDDDDDDDDDDDDDDDDDDDD.EEEEEE.FFFFFFFFFFFFFFFFFFFFFFFFFFF_aaa1';
  const ALT_B = 'GGGGGGGGGGGGGGGGGGGGGGGG.HHHHHH.IIIIIIIIIIIIIIIIIIIIIIIIIII_bbb2';

  /** A fake bridge client that records every call (method + params as sent) and every event. */
  function recordingBridge(params = 'frozen=1') {
    const tr = createFakeTransport(new URLSearchParams(params));
    const calls = []; const events = [];
    tr.onEvent = (ev, data) => events.push(JSON.stringify({ ev, data }));
    return {
      calls, events, tr,
      has: (m) => m !== 'clipboard.read',
      async call(m, p = {}) { calls.push({ m, p: JSON.parse(JSON.stringify(p)) }); const r = await tr.request(m, p); if (!r.ok) throw new Error(r.error.message); return r.result; },
    };
  }
  const lastSecret = (b) => b.calls.filter((c) => c.m.startsWith('secrets.')).at(-1);
  const fire = async (el, ev, extra = {}) => { for (const fn of el.listeners[ev] || []) await fn({ target: el, preventDefault() {}, ...extra }); };
  const profileOf = async (b, id) => (await b.call('profiles.list')).find((x) => x.id === id);
  /** One box with recording deps; refresh re-reads the profile (as the pages do). */
  async function boxFor(b, id, extra = {}) {
    const notes = [];
    const st = { box: null, notes };
    const make = async () => { st.box = tokenMod.tokenBox(await profileOf(b, id), { bridge: b, notify: (m) => notes.push(m), refresh: make, confirm: async () => true, ...extra }); };
    await make();
    return st;
  }
  const silenced = async (fn) => {
    const logged = [];
    const orig = { log: console.log, warn: console.warn, error: console.error, info: console.info, debug: console.debug };
    for (const k of Object.keys(orig)) console[k] = (...a) => { logged.push(a.map(String).join(' ')); };
    try { await fn(); } finally { Object.assign(console, orig); }
    return logged;
  };

  await test('token group: masked before reveal — the bar shows dots + last 4, one masked chip per alt in order, counts', async () => {
    const b = recordingBridge();
    const { box } = await boxFor(b, 'Main garden');
    const { bar, chips } = box._parts;
    assert.strictEqual(bar.value || '', '', 'no token text in the bar until the eye');
    assert.strictEqual(bar.type, 'password');
    assert.strictEqual(bar.getAttribute('placeholder'), `${tokenMod.MASK}x7Qa`);
    assert.deepStrictEqual(chips.byClass('alt-chip-text').map((c) => c.textContent), ['Account token ••••M2pe', 'Account token ••••9fRt']);
    assert.deepStrictEqual(chips.byClass('alt-chip').map((c) => c.dataset.index), ['2', '3'], 'alts in order (accounts 2..n)');
    assert.ok(box.el.textContent.includes('2 alts') && box.el.textContent.includes('3 accounts: 1 main, 2 alts'));
    assert.ok(box.el.textContent.includes('Account token') && box.el.textContent.includes('Account Tokens (multi-account)'));
    assert.strictEqual(box.el.byClass('token-row').length + box.el.byClass('token-set').length, 0, 'no per-account cards');
    assert.ok(!b.calls.some((c) => c.m === 'secrets.reveal'), 'nothing revealed by building the group');
    const empty = (await boxFor(b, 'Spare (no token)')).box;
    assert.strictEqual(empty._parts.bar.getAttribute('placeholder'), 'Paste token');
    assert.ok(empty.el.textContent.includes('No token yet'));
  });

  await test('token group: the bar is the main (account 1), the list holds only its alts (2..n); they agree after every save', async () => {
    const b = recordingBridge();
    let st = await boxFor(b, 'Spare (no token)');
    st.box._parts.bar.value = `  ${SECRET} `;
    await fire(st.box._parts.bar, 'keydown', { key: 'Enter' });
    assert.deepStrictEqual(lastSecret(b), { m: 'secrets.set', p: { profile_id: 'Spare (no token)', slot: 'main', index: 1, token: SECRET } });
    assert.strictEqual(st.box._parts.bar.getAttribute('placeholder'), `${tokenMod.MASK}t0k9`, 'refreshed: dots + last 4');
    st.box._parts.adder.value = `${ALT_A}\n${ALT_B}`;
    await st.box._parts.addBtn.click();
    assert.deepStrictEqual(lastSecret(b), { m: 'secrets.add_alts', p: { profile_id: 'Spare (no token)', tokens: [ALT_A, ALT_B] } });
    const p = await profileOf(b, 'Spare (no token)');
    assert.deepStrictEqual(p.accounts.map((a) => a.token.last4), ['t0k9', 'aaa1', 'bbb2'], 'main first, alts in the order added');
    assert.deepStrictEqual(st.box._parts.chips.byClass('alt-chip-text').map((c) => c.textContent.slice(-4)), ['aaa1', 'bbb2']);
    // the main's own token is never an alt
    st.box._parts.adder.value = SECRET;
    await st.box._parts.addBtn.click();
    assert.ok(/main token/.test(st.notes.at(-1)), st.notes.at(-1));
    assert.strictEqual((await profileOf(b, 'Spare (no token)')).accounts.length, 3);
    // clearing the main (asks first) makes the first alt the main: bar and list still agree
    let asked = 0;
    st = await boxFor(b, 'Spare (no token)', { confirm: async () => { asked += 1; return true; } });
    await st.box._parts.clearBtn.click();
    assert.strictEqual(asked, 1);
    assert.deepStrictEqual(lastSecret(b), { m: 'secrets.remove', p: { profile_id: 'Spare (no token)', index: 1 } });
    assert.strictEqual(st.box._parts.bar.getAttribute('placeholder'), `${tokenMod.MASK}aaa1`);
    assert.deepStrictEqual(st.box._parts.chips.byClass('alt-chip-text').map((c) => c.textContent.slice(-4)), ['bbb2']);
    // clear cancelled: nothing sent
    const no = await boxFor(b, 'Spare (no token)', { confirm: async () => false });
    const n = b.calls.length;
    await no.box._parts.clearBtn.click();
    assert.strictEqual(b.calls.length, n);
  });

  await test('token group: add one or more (spaces, commas, new lines), remove a chip, order kept; duplicates refused', async () => {
    const b = recordingBridge();
    assert.deepStrictEqual(tokenMod.splitTokens(` a1,b2\n\n c3 ,, d4\t`), ['a1', 'b2', 'c3', 'd4']);
    const st = await boxFor(b, 'Night shift');
    st.box._parts.adder.value = `${ALT_A}, ${ALT_B}`;
    await fire(st.box._parts.adder, 'keydown', { key: 'Enter' });
    assert.deepStrictEqual((await profileOf(b, 'Night shift')).accounts.map((a) => a.token.last4), ['Lw0c', 'aaa1', 'bbb2']);
    // pasted twice: refused here, nothing sent
    const n = b.calls.length;
    st.box._parts.adder.value = `${SECRET} ${SECRET}`;
    await st.box._parts.addBtn.click();
    assert.strictEqual(b.calls.length, n);
    assert.strictEqual(st.notes.at(-1), 'The same token is pasted twice.');
    // already an alt: refused by the engine with a clear message, all or none
    st.box._parts.adder.value = `${SECRET} ${ALT_B}`;
    await st.box._parts.addBtn.click();
    assert.ok(/Entry 2 is already an alt/.test(st.notes.at(-1)), st.notes.at(-1));
    assert.strictEqual((await profileOf(b, 'Night shift')).accounts.length, 3, 'nothing added');
    assert.strictEqual(st.box._parts.adder.value, `${SECRET} ${ALT_B}`, 'kept for fixing');
    // remove the first alt (asks first): the second moves up
    await st.box._parts.chips.byClass('alt-remove')[0].click();
    assert.deepStrictEqual(lastSecret(b), { m: 'secrets.remove', p: { profile_id: 'Night shift', index: 2 } });
    assert.deepStrictEqual((await profileOf(b, 'Night shift')).accounts.map((a) => a.token.last4), ['Lw0c', 'bbb2']);
    // a paste with new lines into the one-line box keeps them as separators
    const box2 = st.box;
    box2._parts.adder.value = '';
    let prevented = false;
    await fire(box2._parts.adder, 'paste', { clipboardData: { getData: () => `${ALT_A}\r\n${SECRET}\n` }, preventDefault() { prevented = true; } });
    assert.ok(prevented); assert.strictEqual(box2._parts.adder.value, `${ALT_A} ${SECRET}`);
    // no main yet: adding alts waits for it
    const none = await boxFor(b, 'Spare (no token)');
    none.box._parts.adder.value = ALT_A;
    const m = b.calls.length;
    await none.box._parts.addBtn.click();
    assert.strictEqual(b.calls.length, m); assert.ok(/main\) first/.test(none.notes.at(-1)));
  });

  await test('token group: secrets.reveal only on the eye (main only); paste button fills and saves; values dropped on leaving', async () => {
    const b = recordingBridge();
    const st = await boxFor(b, 'Main garden', { clipboard: async () => `\n ${SECRET} \n` });
    const { bar, eyeBtn, adder } = st.box._parts;
    await fire(bar, 'focus'); await fire(bar, 'change'); await fire(adder, 'keydown', { key: 'a' });
    assert.ok(!b.calls.some((c) => c.m === 'secrets.reveal'), 'focus / change / typing reveal nothing');
    await eyeBtn.click();
    assert.deepStrictEqual(b.calls.filter((c) => c.m === 'secrets.reveal').map((c) => c.p), [{ profile_id: 'Main garden' }]);
    assert.ok(bar.value.endsWith('x7Qa') && bar.type === 'text');
    assert.strictEqual(eyeBtn.getAttribute('aria-pressed'), 'true');
    await eyeBtn.click();                                         // hide again: no second call
    assert.strictEqual(bar.type, 'password');
    await eyeBtn.click();
    assert.strictEqual(b.calls.filter((c) => c.m === 'secrets.reveal').length, 1, 'kept in memory while open');
    const sets = b.calls.filter((c) => c.m === 'secrets.set').length;
    await fire(bar, 'change');                                    // the revealed value unchanged is not re-saved
    assert.strictEqual(b.calls.filter((c) => c.m === 'secrets.set').length, sets);
    adder.value = ALT_A;
    st.box.destroy();                                             // page left / profile switched
    assert.deepStrictEqual([bar.value, adder.value, st.box._state().revealed, bar.type], ['', '', null, 'password']);
    // paste: first token of the clipboard into the bar, saved as the main
    const st2 = await boxFor(b, 'Night shift', { clipboard: async () => `\n ${SECRET} \n` });
    await st2.box._parts.pasteBtn.click();
    assert.deepStrictEqual(lastSecret(b), { m: 'secrets.set', p: { profile_id: 'Night shift', slot: 'main', index: 1, token: SECRET } });
    assert.strictEqual(b.tr.__state.reveals, 1);
    // alts have no reveal at all
    assert.ok(!/reveal/.test(st2.box._parts.chips.dump()));
  });

  await test('token text never reaches the DOM text, notices, log lines, events, exports or error messages', async () => {
    const b = recordingBridge();
    const notes = [];
    const logged = await silenced(async () => {
      const st = await boxFor(b, 'Spare (no token)');
      st.box._parts.bar.value = SECRET; await fire(st.box._parts.bar, 'change');
      st.box._parts.adder.value = `${ALT_A} ${ALT_B}`; await st.box._parts.addBtn.click();
      st.box._parts.adder.value = `${ALT_A}`; await st.box._parts.addBtn.click();       // refused: duplicate
      st.box._parts.adder.value = `${SECRET}x`; await st.box._parts.addBtn.click();     // refused or added, never echoed
      const bad = await boxFor(b, 'Spare (no token)'); bad.box._parts.bar.value = 'short bad'; await fire(bad.box._parts.bar, 'change');
      notes.push(...st.notes, ...bad.notes);
      const fresh = (await boxFor(b, 'Spare (no token)')).box;
      assert.ok(!fresh.el.textContent.includes(SECRET.slice(0, 12)) && !fresh.el.dump().includes(ALT_A.slice(0, 12)), 'DOM');
      for (const id of ['Spare (no token)', undefined]) {
        const ex = await b.call('presets.export_text', id ? { id } : {});
        for (const s of [SECRET, ALT_A, ALT_B]) assert.ok(!ex.text.includes(s.slice(0, 12)), 'export');
      }
      const one = await b.call('profile.export', { id: 'Spare (no token)' });
      for (const s of [SECRET, ALT_A, ALT_B]) assert.ok(!one.json.includes(s.slice(0, 12)), 'profile export');
      await new Promise((r) => setTimeout(r, 5));
    });
    const everything = [notes.join('\n'), logged.join('\n'), b.events.join('\n'), JSON.stringify(await b.call('profiles.list'))].join('\n');
    for (const s of [SECRET, ALT_A, ALT_B]) assert.ok(!everything.includes(s.slice(0, 12)), `leak of ${s.slice(-4)}`);
    assert.ok(b.events.length > 0, 'events were seen');
    // the bridge refuses a reveal for an unknown profile (and says nothing more)
    await assert.rejects(() => b.call('secrets.reveal', { profile_id: 'p-nope' }), /No such profile/);
  });

  await test('one token design: every page uses the shared token-box; the card UI and its second implementation are gone', () => {
    const src = (p) => fs.readFileSync(path.join(UI, p), 'utf8');
    assert.ok(!fs.existsSync(path.join(UI, 'shared', 'token-rows.js')), 'token-rows.js removed');
    for (const p of ['android/pages/settings.js', 'pc/pages/settings.js', 'android/pages/more.js']) assert.ok(/tokenBox\(/.test(src(p)), `${p} uses tokenBox`);
    for (const p of ['android/pages/settings.js', 'pc/pages/settings.js', 'android/pages/more.js', 'android/pages/home.js', 'pc/pages/profiles.js', 'pc/pages/dashboard.js']) {
      for (const m of ["'secrets.set'", "'secrets.add_alts'", "'secrets.reveal'", "'secrets.remove'"]) assert.ok(!src(p).includes(m), `${p}: no second ${m}`);
      assert.ok(!/token-rows|tokenActions|tokenGroup|tokens\.addAlt/.test(src(p)), `${p}: no card UI`);
    }
    assert.ok(/openTokenRow\(p\)/.test(src('android/pages/home.js')) && src('android/pages/home.js').includes('focusTokens = true'), 'No token chip -> settings token bar');
    assert.ok(/function addFirstToken\(\) \{[^}]*openTokenRow\(p\)/.test(src('android/pages/home.js')), '«Add token» opens the same bar');
    assert.ok(src('pc/pages/profiles.js').includes('focusTokens = true') && src('pc/pages/dashboard.js').includes('focusTokens = true'));
    for (const p of ['android/pages/settings.js', 'pc/pages/settings.js']) assert.ok(src(p).includes("id: 'account-token'") && /box\.destroy\(\)/.test(src(p)), p);
    assert.ok(/destroy: dropBoxes/.test(src('android/pages/more.js')));
    const box = src('shared/token-box.js');
    assert.ok(!/console\.|localStorage|sessionStorage/.test(box), 'no logging or storage in the token component');
  });

  await test('parity: every schema field is reachable in a settings section and has a real control', () => {
    const inSections = new Set(schema.sections.flatMap((s) => s.keys));
    const missing = Object.keys(F).filter((k) => !inSections.has(k));
    assert.deepStrictEqual(missing, [], 'fields in no section');
    for (const f of Object.values(F)) assert.ok(['switch', 'choice', 'number', 'text', 'list', 'json', 'action'].includes(f.kind), `${f.key}: ${f.kind}`);
    // every field of the generator except the token keys (fixture = generator output)
    const rawKeys = Object.keys(fixture.fields).filter((k) => !schemaMod.SECRET_KEYS.has(k));
    assert.deepStrictEqual(rawKeys.filter((k) => !F[k]), []);
    // the «now» actions of the classic screen are buttons
    for (const k of ['fast_setup_round', 'perk10_now_round']) assert.strictEqual(F[k].kind, 'action', k);
    assert.deepStrictEqual(Object.values(F).filter((f) => f.kind === 'action').map((f) => f.key).sort(), ['fast_setup_round', 'perk10_now_round']);
    assert.deepStrictEqual(schema.sections.map((s) => s.title), ['Connection', 'Rolling', 'Claiming', 'Character Sniping', 'Kakera Reactions', 'Kakera Loot', 'Wishlist and Farming', 'Spheres and Emoji', 'Timing and Humanization', 'Advanced']);
    // this branch's multi-account and give settings are reachable
    for (const k of ['main_account_id', 'auto_give_kakera', 'auto_give_harem', 'main_claims_alt_rolls', 'side_rolls_for_main', 'claim_best_when_nothing_qualifies']) assert.ok(F[k], k);
    for (const k of ['account_role', 'main_profile_id', 'give_kakera_now_round']) assert.ok(!F[k], `${k} is not a setting here`);
  });

  await test('parity: the classic screen\'s cards and buttons each have a place in the new interface', () => {
    const src = (p) => fs.readFileSync(path.join(UI, p), 'utf8');
    const android = ['android/app.js', 'android/pages/home.js', 'android/pages/settings.js', 'android/pages/more.js', 'android/pages/logs.js'].map(src).join('\n');
    const CHECKLIST = {
      'Account token bar (eye, paste, clear) and Account Tokens (multi-account) (chips, Remove, Add)': ['tokenBox(', "'secrets.set'", "'secrets.reveal'", "'secrets.add_alts'", "'secrets.remove'", 'token-eye', 'token-paste', 'token-clear', 'alt-remove', 'alt-add-btn'],
      'Import secrets file': ["'secrets.import'"],
      'Profiles: New, Duplicate, Rename, Export, Delete, Import': ["'profile.create'", "'profile.duplicate'", "'profile.rename'", "'profile.export'", "'profile.delete'", "'presets.import'"],
      'Save presets as a .txt file': ["'presets.export'"],
      'Run / Stop per profile, Start all / Stop all': ["'runtime.start'", "'runtime.stop'", 'dash.startAll', 'dash.stopAll'],
      'Search settings and the section list': ['searchFields(', 'sec-list'],
      'Keep running': ['keepRunningPage', "'keepalive.open'"],
      'Engine and app updates': ['updatesPage', "'updates.check'", "'updates.versions'", "'updates.restore'"],
      'Log viewer and TXT export': ['logsPage', "'logs.export'"],
      'Classic screen still reachable': ["'app.classic'"],
    };
    const absent = [];
    const tokenSrc = src('shared/token-box.js');
    for (const [card, needles] of Object.entries(CHECKLIST)) for (const n of needles) if (!android.includes(n) && !tokenSrc.includes(n)) absent.push(`${card}: ${n}`);
    assert.deepStrictEqual(absent, []);
    for (const route of ['settings', 'logs', 'more', "profiles: profilesPage", "keep: keepRunningPage", "updates: updatesPage", "io: ioPage"]) assert.ok(src('android/app.js').includes(route), route);
  });

  await test('presets TXT: one profile or all, .txt name, no token in the text, and it reads back as presets', async () => {
    const b = recordingBridge();
    await b.call('secrets.set', { profile_id: 'Night shift', slot: 'main', token: SECRET });
    const one = await b.call('presets.export_text', { id: 'Night shift' });
    assert.ok(one.name.endsWith('.txt') && one.count === 1, one.name);
    assert.ok(!one.text.includes(SECRET.slice(0, 20)) && !/"tokens?"\s*:/.test(one.text));
    assert.deepStrictEqual(Object.keys(JSON.parse(one.text)), ['Night shift']);
    const all = await b.call('presets.export_text', {});
    assert.strictEqual(all.name, 'MudaRemote-presets.txt'); assert.strictEqual(Object.keys(JSON.parse(all.text)).length, all.count);
    const saved = await b.call('presets.export', { id: 'Night shift' });
    assert.deepStrictEqual([saved.saved, saved.name], [true, one.name]);
  });

  await test('layout check: counts overflowing boxes, ignores ellipsis / scroll boxes / hidden', async () => {
    const { countOverflow, clipsOnPurpose } = await imp('android/layout-check.js');
    assert.ok(clipsOnPurpose({ textOverflow: 'ellipsis' }) && clipsOnPurpose({ overflowX: 'auto' }) && !clipsOnPurpose({ textOverflow: 'clip', overflowX: 'visible' }));
    const mk = (props) => Object.assign(new HTMLElement('div'), { closest: () => null, getBoundingClientRect: () => props.rect, scrollWidth: props.sw, clientWidth: props.cw, _cs: props.cs || {} });
    const els = [
      mk({ rect: { left: 0, right: 100, width: 100, height: 20 }, sw: 140, cw: 100 }),            // label wider than its button
      mk({ rect: { left: 0, right: 100, width: 100, height: 20 }, sw: 140, cw: 100, cs: { textOverflow: 'ellipsis' } }),
      mk({ rect: { left: -20, right: 80, width: 100, height: 20 }, sw: 100, cw: 100 }),           // icon past the left edge
      mk({ rect: { left: 0, right: 0, width: 0, height: 0 }, sw: 0, cw: 0 }),                      // display: none
      mk({ rect: { left: 10, right: 350, width: 340, height: 20 }, sw: 340, cw: 340 }),
    ];
    const root = { querySelectorAll: () => els };
    const win = { innerWidth: 360, HTMLElement, getComputedStyle: (el) => ({ visibility: 'visible', ...el._cs }) };
    assert.strictEqual(countOverflow(root, win).count, 2);
  });

  await test('android CSS: buttons wrap or stack instead of overflowing; title clear of the bar; scroll ends past the tab bar', () => {
    const css = fs.readFileSync(path.join(UI, 'android', 'app.css'), 'utf8');
    const block = (sel) => (css.match(new RegExp(`(^|\\n)${sel.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{([^}]*)\\}`)) || [])[2] || '';
    assert.ok(/white-space: normal/.test(block('.btn')) && !/white-space: nowrap/.test(block('.btn')), '.btn label wraps');
    assert.ok(/flex-wrap: wrap/.test(block('.btn-row')), '.btn-row wraps');
    assert.ok(/min-inline-size: fit-content/.test(block('.btn-row > .btn')), 'a button is never narrower than its one-line label (up to the row)');
    assert.ok(/inset-top[^;]*\+ var\(--sp-2\)/.test(block('.appbar')), 'title spacing under the status bar');
    assert.ok(/80px \+ var\(--inset-bottom[^)]*\)\) \+ var\(--sp-6\)/.test(block('.page:not(.flush)::after')), 'bottom room = tab bar + inset + gap');
    assert.ok(!/style: \{ 'inline-size': '1\d\dpx'/.test(fs.readFileSync(path.join(UI, 'android', 'pages', 'more.js'), 'utf8')), 'no fixed button widths');
    const tokens = fs.readFileSync(path.join(UI, 'shared', 'tokens.css'), 'utf8');
    assert.ok(!/--type-[a-z-]+: [^;]*\d+px\/\d+px/.test(tokens), 'line heights scale with the text');
  });

  await test('per-account Run/Stop: one account starts or stops alone, the profile shows «n of m running»', async () => {
    const t = createFakeTransport(new URLSearchParams('frozen=1'));
    const call = async (m, p) => { const r = await t.request(m, p); if (!r.ok) throw new Error(JSON.stringify(r.error)); return r.result; };
    const states = async (id) => (await call('runtime.status')).profiles[id].accounts.map((a) => a.state);
    const hello = await call('hello');
    assert.ok(hello.capabilities.includes('runtime.start_account') && hello.capabilities.includes('runtime.stop_account'));
    let st = (await call('runtime.status')).profiles['Main garden'];
    assert.deepStrictEqual([st.state, st.running, st.total], ['running', 2, 3]);
    assert.deepStrictEqual(await states('Main garden'), ['rolling', 'waiting', 'stopped']);
    // start alt 2 alone; a second tap changes nothing
    assert.strictEqual((await call('runtime.start_account', { id: 'Main garden', index: 3 })).accepted, true);
    await new Promise((r) => setTimeout(r, 5));
    assert.strictEqual((await call('runtime.start_account', { id: 'Main garden', index: 3 })).reason, 'already_running');
    // stop the main only: the alts keep running
    await call('runtime.stop_account', { id: 'Main garden', index: 1 });
    await new Promise((r) => setTimeout(r, 5));
    assert.deepStrictEqual(await states('Main garden'), ['stopped', 'waiting', 'waiting']);
    // a stopped profile: one alt starts without its main
    await call('runtime.start_account', { id: 'Night shift', index: 1 });
    await new Promise((r) => setTimeout(r, 5));
    st = (await call('runtime.status')).profiles['Night shift'];
    assert.deepStrictEqual([st.state, st.running, st.total], ['running', 1, 1]);
    // the last running account's stop stops the profile; Start then starts every account
    await call('runtime.stop_account', { id: 'Night shift', index: 1 });
    await new Promise((r) => setTimeout(r, 5));
    assert.strictEqual((await call('runtime.status')).profiles['Night shift'].state, 'stopped');
    assert.deepStrictEqual((await call('runtime.start', { ids: ['Main garden'] })).accepted, ['Main garden']);
    assert.deepStrictEqual(await states('Main garden'), ['rolling', 'waiting', 'waiting']);
    assert.strictEqual((await call('runtime.start_account', { id: 'Kakera farm', index: 2 })).reason, 'no_token');
  });

  await test('per-account Run/Stop: both Home pages use the one shared button; words, sizes and colours', () => {
    const src = (p) => fs.readFileSync(path.join(UI, p), 'utf8');
    for (const p of ['android/pages/home.js', 'pc/pages/dashboard.js']) {
      assert.ok(/accountRunButton\(/.test(src(p)), `${p} uses accountRunButton`);
      assert.ok(/profileChip\(/.test(src(p)) && src(p).includes("'dash.runningOf'"), `${p} shows «n of m running»`);
    }
    const w = src('shared/widgets.js');
    assert.ok(/'aria-label': label, title: label/.test(w), 'icon button with its words');
    assert.ok(w.includes("'runtime.start_account'") && w.includes("'runtime.stop_account'"));
    assert.ok(/disabled: busy/.test(w), 'busy rows cannot be tapped twice');
    for (const k of ['dash.startAccount', 'dash.stopAccount', 'dash.runCol', 'dash.runningOf']) for (const [code, table] of Object.entries(STRINGS)) assert.ok(table[k], `${code}: ${k}`);
    const android = src('android/app.css'); const pc = src('pc/app.css');
    assert.ok(/\.icon-btn \{[^}]*inline-size: 48px; block-size: 48px/.test(android), 'phone target 48 px');
    assert.ok(/\.icon-btn \{[^}]*inline-size: 40px; block-size: 40px/.test(pc), 'PC target 40 px');
    assert.ok(/\.acc-run \{[^}]*margin-inline-start/.test(android), 'phone: the button keeps clear of the chip');
    for (const css of [android, pc]) {
      const rules = css.split('\n').filter((l) => l.includes('acc-run')).join('\n');
      assert.ok(rules && !/#[0-9a-f]{3,8}|yellow|amber|orange|warning/i.test(rules), 'only the existing colour tokens');
    }
  });

  let failed = 0;
  for (const [status, name, err] of results) { console.log(`${status.padEnd(4)} ${name}`); if (err) { failed += 1; console.log(`    ${err}`); } }
  console.log(`\n${results.length - failed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
