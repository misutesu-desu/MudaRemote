// Android More: Profiles (tokens write-only), Keep running, Updates, About, theme.
import { h, icon, clear, append } from '../../shared/dom.js';
import { t, duration } from '../../shared/strings.js';
import { switchControl, promptText, dialog } from '../../shared/widgets.js';
import { openSheet } from '../sheet.js';
import { toggleTheme } from '../../shared/theme.js';
import { stateChip } from './home.js';
import { tokenBox } from '../../shared/token-box.js';

/** Presets as a .txt file through the system save dialog (one profile, or all with no id); never a token. */
export async function savePresetsTxt(app, id) {
  try {
    const r = await app.bridge.call('presets.export', id ? { id } : {});
    app.snackbar.show(r.saved ? t('profiles.savedTxt', { file: r.name || 'presets.txt' }) : t('io.cancelled'));
  } catch (e) { app.snackbar.show(t('common.error', { msg: e.message })); }
}

function listItem(iconName, title, sub, onClick, trailing) {
  return h('button', { class: 'list-item', type: 'button', on: { click: onClick } },
    h('span', { class: 'list-icon' }, icon(iconName)), h('span', {}, h('div', { class: 'list-title', text: title }), sub ? h('div', { class: 'list-sub', text: sub }) : null),
    trailing || icon('chevron', 20));
}

export async function morePage(app) {
  const { bridge } = app;
  const theme = () => (document.documentElement.dataset.theme === 'light' ? t('theme.light') : t('theme.dark'));
  const themeSub = h('span', { text: theme() });
  const has = (m) => bridge.has(m);
  const el = h('div', {},
    h('div', { class: 'list' },
      listItem('profiles', t('nav.profiles'), t('more.profilesSub', { n: app.core.profiles.length }), () => app.go('more/profiles')),
      has('keepalive.state') ? listItem('battery', t('nav.keepRunning'), t('keep.battery'), () => app.go('more/keep')) : null,
      has('updates.state') ? listItem('updates', t('nav.updates'), t('updates.installed', { v: bridge.info.app_version }), () => app.go('more/updates')) : null,
      listItem('download', t('more.importExport'), t('more.importExportSub'), () => app.go('more/io')),
      listItem('about', t('nav.about'), t('app.tagline'), () => app.go('more/about'))),
    h('div', { class: 'list' },
      h('button', { class: 'list-item', type: 'button', on: { click: () => { toggleTheme(); themeSub.textContent = theme(); if (app.syncSystemBars) app.syncSystemBars(); } } },
        h('span', { class: 'list-icon' }, icon('theme')), h('span', {}, h('div', { class: 'list-title', text: t('theme.toggle') }), h('div', { class: 'list-sub' }, themeSub)), h('span')),
      has('app.classic') ? listItem('logs', t('more.classic'), t('more.classicSub'), () => bridge.call('app.classic')) : null));
  return { el, title: t('nav.more') };
}

export async function profilesPage(app) {
  const { bridge, core } = app;
  const el = h('div');
  const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { app.snackbar.show(e.message); } };
  const askName = (title, value) => promptText({ title, placeholder: t('profiles.namePlaceholder'), value, okLabel: t('common.save') });
  const refresh = async () => { await core.refreshProfiles(); render(); };

  // Each profile's «Account token» bar and «Account Tokens (multi-account)» list: the same shared
  // component as its settings (ui/shared/token-box.js). Token values held by a box go with it.
  let boxes = [];
  const dropBoxes = () => { for (const b of boxes) b.destroy(); boxes = []; };
  const actions = {
    duplicate: guard(async (p) => { const n = await askName(t('profiles.duplicate'), `${p.name} copy`); if (n) { await bridge.call('profile.duplicate', { id: p.id, name: n }); await refresh(); } }),
    rename: guard(async (p) => { const n = await askName(t('profiles.rename'), p.name); if (n && n !== p.name) { const r = await bridge.call('profile.rename', { id: p.id, name: n }); core.drafts.delete(p.id); if (app.settingsProfile === p.id) app.settingsProfile = r.id; await refresh(); } }),
    export: guard(async (p) => { const r = await bridge.call('profile.export', { id: p.id }); await app.copy(r.json); app.snackbar.show(t('profiles.exported', { name: p.name })); }),
    delete: guard(async (p) => {
      const ok = await dialog({ title: t('profiles.delete'), body: [h('p', { class: 'dialog-text', text: t('profiles.deleteConfirm', { name: p.name }) })], buttons: [{ label: t('common.cancel'), value: false }, { label: t('profiles.delete'), danger: true, value: true }] });
      if (ok) { await bridge.call('profile.delete', { id: p.id }); core.drafts.delete(p.id); await refresh(); }
    }),
  };

  function tokenBoxFor(p) {
    const box = tokenBox(p, { bridge, notify: (m) => app.snackbar.show(m), refresh });
    boxes.push(box);
    return box.el;
  }

  function render() {
    dropBoxes();
    clear(el);
    for (const p of core.profiles) {
      const st = (app.status.profiles[p.id] || {}).state || 'stopped';
      el.append(h('section', { class: 'pcard', attrs: { 'aria-label': p.name } },
        h('div', { class: 'pcard-head' }, h('span', { class: 'pcard-name', text: p.name }), stateChip(st)),
        tokenBoxFor(p),
        h('div', { class: 'btn-row', style: { '--n': '2' } },
          h('button', { class: 'btn btn-outlined', type: 'button', text: t('profiles.duplicate'), on: { click: () => actions.duplicate(p) } }),
          h('button', { class: 'btn btn-outlined', type: 'button', text: t('profiles.rename'), on: { click: () => actions.rename(p) } }),
          h('button', { class: 'btn btn-outlined', type: 'button', text: t('profiles.export'), on: { click: () => actions.export(p) } }),
          bridge.has('presets.export') ? h('button', { class: 'btn btn-outlined', type: 'button', on: { click: () => savePresetsTxt(app, p.id) } }, icon('download', 18), h('span', { text: t('profiles.saveTxt') })) : null,
          h('button', { class: 'btn btn-outlined', type: 'button', on: { click: () => { app.settingsProfile = p.id; app.go('settings'); } } }, icon('settings', 18), h('span', { text: t('nav.settings') }))),
        h('div', { class: 'btn-row', style: { '--n': '1', 'margin-block-start': '8px' } },
          h('button', { class: 'btn btn-danger-text', type: 'button', on: { click: () => actions.delete(p) } }, icon('delete', 18), t('profiles.delete')))));
    }
    el.append(h('div', { class: 'btn-row', style: { '--n': '1' } }, h('button', { class: 'btn btn-filled btn-lg', type: 'button', on: { click: guard(async () => { const n = await askName(t('profiles.new'), ''); if (n) { await bridge.call('profile.create', { name: n }); await refresh(); } }) } }, icon('add', 20), t('profiles.new'))));
  }
  render();
  return { el, title: t('profiles.title'), back: 'more', destroy: dropBoxes };
}

function switchRow(label, desc, checked, onChange = () => {}) {
  const s = switchControl({ checked, label, onChange });
  const row = h('div', { class: 'row is-switch' }, h('div', {}, h('div', { class: 'row-label', text: label }), desc ? h('div', { class: 'row-desc', text: desc }) : null), h('div', { class: 'row-control' }, s.el));
  row.addEventListener('click', (ev) => { if (!ev.target.closest('button')) s.toggle(); });
  return row;
}

const guarded = (app, fn) => async (...a) => { try { return await fn(...a); } catch (e) { app.snackbar.show(t('common.error', { msg: e.message })); return null; } };

export async function keepRunningPage(app) {
  const { bridge } = app;
  const el = h('div');
  const open = guarded(app, (target) => bridge.call('keepalive.open', { target }));
  function line(iconName, title, ok, okText, badText, target) {
    return h('div', { class: 'list-item', attrs: { role: 'group' } },
      h('span', { class: 'list-icon' }, icon(ok ? 'check' : iconName)),
      h('span', {}, h('div', { class: 'list-title', text: title }), h('div', { class: 'list-sub', text: ok ? okText : badText })),
      h('button', { class: `btn ${ok ? 'btn-outlined' : 'btn-tonal'}`, type: 'button', style: { 'min-width': '96px' }, text: t('keep.open'), on: { click: () => open(target) } }));
  }
  function render(st) {
    append(clear(el), [
      h('p', { class: 'lead', text: t('keep.intro') }),
      h('div', { class: 'list' },
        line('battery', t('keep.battery'), st.battery_ok, t('keep.batteryOk'), t('keep.batteryBad'), 'battery'),
        line('about', t('keep.notifications'), st.notifications_ok, t('keep.notificationsOk'), t('keep.notificationsBad'), 'notifications'),
        line('about', t('keep.background'), st.background_ok, t('keep.notificationsOk'), t('keep.backgroundBad'), 'background')),
      h('div', { class: 'rows' }, switchRow(t('keep.resumeAfterBoot'), t('keep.resumeAfterBootSub'), st.resume_after_boot,
        guarded(app, (v) => bridge.call('keepalive.set', { resume_after_boot: v })))),
      h('section', { class: 'card' }, h('h2', { text: t('keep.steps', { maker: st.maker || '' }) }),
        h('ol', { class: 'steps' }, (st.maker_steps || []).map((x) => h('li', { text: x }))),
        h('div', { class: 'btn-row', style: { '--n': '2' } },
          h('button', { class: 'btn btn-tonal', type: 'button', text: t('keep.autostart'), on: { click: () => open('autostart') } }),
          h('button', { class: 'btn btn-outlined', type: 'button', text: t('keep.appInfo'), on: { click: () => open('app_info') } })))]);
  }
  render(await bridge.call('keepalive.state'));
  // Coming back from a system settings page refreshes the rows (the host sends keepalive on resume).
  const off = bridge.on('keepalive', render);
  return { el, title: t('keep.title'), back: 'more', destroy: off };
}

export async function updatesPage(app) {
  const { bridge } = app;
  const el = h('div');
  const appBox = h('section', { class: 'card' });
  const engineBox = h('section', { class: 'card' });
  el.append(appBox, engineBox);
  const call = (m, p) => guarded(app, () => bridge.call(m, p))();

  function appButtons(a) {
    const btns = [];
    const offer = a.offer;
    if (offer && (a.phase === 'offer' || a.phase === 'failed')) {
      btns.push(h('button', { class: 'btn btn-filled', type: 'button', text: t('updates.download'), on: { click: () => call('updates.install', { target: 'app' }) } }));
      if (a.phase === 'offer') btns.push(h('button', { class: 'btn btn-outlined', type: 'button', text: t('updates.skip'), on: { click: () => call('updates.skip').then(load) } }));
    } else if (a.phase === 'downloading') {
      btns.push(h('button', { class: 'btn btn-outlined', type: 'button', text: t('updates.cancel'), on: { click: () => call('updates.cancel') } }));
    } else if (a.phase === 'ready' || a.phase === 'installer_opened') {
      btns.push(h('button', { class: 'btn btn-filled', type: 'button', text: t('updates.install'), on: { click: () => call('updates.install', { target: 'app' }) } }));
    } else if (a.phase === 'needs_permission') {
      btns.push(h('button', { class: 'btn btn-filled', type: 'button', text: t('updates.allowInstalls'), on: { click: () => call('updates.install', { target: 'app' }) } }));
    }
    btns.push(h('button', { class: 'btn btn-tonal', type: 'button', on: { click: checkApp } }, icon('updates', 18), t('updates.check')));
    return h('div', { class: 'btn-row', style: { '--n': String(btns.length) } }, btns);
  }

  function renderApp(a) {
    const last = a.last_check ? t('updates.lastCheck', { t: duration(Date.now() - a.last_check) }) : t('updates.never');
    const pct = a.total > 0 ? Math.floor((a.done * 100) / a.total) : 0;
    const phaseLine = a.phase === 'downloading' ? t('updates.downloading', { p: pct })
      : a.phase === 'verifying' ? t('updates.verifying')
        : a.phase === 'failed' ? t('updates.failed', { msg: a.message || '' })
          : a.offer ? t('updates.offer', { v: a.offer.version }) : '';
    append(clear(appBox), [
      h('h2', { text: t('updates.app') }),
      h('p', { text: `${t('updates.installed', { v: a.installed })} · ${last}` }),
      phaseLine ? h('p', { class: 'row-note', text: phaseLine }) : null,
      a.offer && a.offer.notes ? h('pre', { class: 'notes', text: a.offer.notes }) : null,
      h('div', { class: 'rows' },
        // Only hosts that keep these app settings report them.
        'auto_check' in a ? switchRow(t('updates.autoCheck'), '', a.auto_check, (v) => call('updates.set', { app_auto_check: v })) : null,
        'beta' in a ? switchRow(t('updates.betaSwitch'), '', a.beta, (v) => call('updates.set', { app_beta: v })) : null),
      appButtons(a)]);
  }

  function renderEngine(e) {
    append(clear(engineBox), [
      h('h2', { text: t('updates.engine') }),
      h('p', { text: `${t('updates.installed', { v: e.version })}${e.staged ? ` · ${t('updates.engineStaged', { v: e.version })}` : ''}` }),
      h('p', { class: 'row-note', text: t('updates.engineSub') }),
      h('div', { class: 'rows' }, switchRow(t('updates.betaSwitch'), '', e.channel === 'beta', (v) => call('updates.set', { engine_channel: v ? 'beta' : 'main' }))),
      h('div', { class: 'btn-row', style: { '--n': '1' } },
        h('button', { class: 'btn btn-filled', type: 'button', on: { click: checkEngine } }, icon('updates', 18), t('updates.checkEngine'))),
      h('div', { class: 'btn-row', style: { '--n': '2', 'margin-block-start': '8px' } },
        h('button', { class: 'btn btn-outlined', type: 'button', text: t('updates.pickVersion'), on: { click: pickVersion } }),
        h('button', { class: 'btn btn-outlined', type: 'button', text: t('updates.restore'), disabled: e.version === e.bundled && !e.updated, on: { click: restore } }))]);
  }

  async function load() {
    const st = await call('updates.state');
    if (!st) return;
    renderApp(st.app);
    renderEngine(st.engine);
  }
  async function checkApp() {
    app.snackbar.show(t('updates.checking'));
    const r = await call('updates.check', { target: 'app' });
    if (!r) return;
    if (r.result === 'up_to_date') app.snackbar.show(t('updates.upToDate'));
    else if (r.result === 'failed') app.snackbar.show(t('updates.failed', { msg: r.kind || '' }));
    if (r.app) renderApp(r.app);
  }
  async function checkEngine() {
    app.snackbar.show(t('updates.checking'));
    const r = await call('updates.check', { target: 'engine' });
    if (!r) return;
    if (r.status === 'updated') app.snackbar.show(t('updates.engineUpdated', { v: r.version }));
    else if (r.status === 'staged') app.snackbar.show(t('updates.engineStaged', { v: r.version }));
    else if (r.status === 'current') app.snackbar.show(t('updates.engineCurrent', { v: r.version }));
    else app.snackbar.show(t('updates.failed', { msg: r.error || r.status }));
    load();
  }
  async function pickVersion() {
    const r = await call('updates.versions', {});
    if (!r) return;
    if (r.status !== 'ok' || !(r.releases || []).length) { app.snackbar.show(r.error ? t('updates.failed', { msg: r.error }) : t('updates.noVersions')); return; }
    const tag = await openSheet({ title: t('updates.pickVersion'), content: (close) => r.releases.slice(0, 30).map((rel) => {
      const name = rel.tag || rel.version || String(rel);
      return h('button', { class: 'choice-option', type: 'button', attrs: { role: 'radio', 'aria-checked': 'false' }, on: { click: () => close(name) } }, h('span', { class: 'choice-dot' }), h('span', { text: `${name}${rel.prerelease ? ` · ${t('updates.beta')}` : ''}` }));
    }) });
    if (!tag) return;
    const res = await call('updates.install', { target: 'engine', tag });
    if (res) app.snackbar.show(res.status === 'error' ? t('updates.failed', { msg: res.error }) : t('updates.engineUpdated', { v: res.version }));
    load();
  }
  async function restore() {
    const ok = await dialog({ title: t('updates.restore'), body: [h('p', { class: 'dialog-text', text: t('updates.restoreConfirm') })], buttons: [{ label: t('common.cancel'), value: false }, { label: t('updates.restore'), danger: true, value: true }] });
    if (!ok) return;
    const r = await call('updates.restore');
    if (r) app.snackbar.show(r.status === 'error' ? t('updates.failed', { msg: r.error }) : t('updates.engineCurrent', { v: r.version }));
    load();
  }

  await load();
  const off = bridge.on('updates', (a) => renderApp(a));
  return { el, title: t('updates.title'), back: 'more', destroy: off };
}

export async function ioPage(app) {
  const { bridge, core } = app;
  const run = (fn) => guarded(app, fn);
  const importPresets = run(async () => {
    const r = await bridge.call('presets.import');
    if (r.cancelled) { app.snackbar.show(t('io.cancelled')); return; }
    app.snackbar.show(t('io.imported', { n: (r.imported || []).length }));
    await core.refreshProfiles();
  });
  const importSecrets = run(async () => {
    const r = await bridge.call('secrets.import');
    if (r.cancelled) { app.snackbar.show(t('io.cancelled')); return; }
    app.snackbar.show(t('io.secretsImported', { n: r.imported }) + (r.encrypted_skipped ? ` · ${t('io.secretsSkipped', { n: r.encrypted_skipped })}` : ''));
    await core.refreshProfiles();
  });
  const exportProfile = run(async () => {
    const id = core.profiles.length === 1 ? core.profiles[0].id : await openSheet({ title: t('io.pickProfile'), content: (close) => core.profiles.map((p) => h('button', {
      class: 'choice-option', type: 'button', attrs: { role: 'radio', 'aria-checked': 'false' }, on: { click: () => close(p.id) },
    }, h('span', { class: 'choice-dot' }), h('span', { text: p.name }))) });
    if (!id) return;
    const r = await bridge.call('profile.export', { id });
    await app.copy(r.json);
    app.snackbar.show(t('profiles.exported', { name: r.name }));
  });
  const savePresets = run(async () => {
    const id = core.profiles.length === 1 ? core.profiles[0].id : await openSheet({ title: t('io.pickProfile'), content: (close) => [
      h('button', { class: 'choice-option', type: 'button', attrs: { role: 'radio', 'aria-checked': 'false' }, on: { click: () => close('*') } }, h('span', { class: 'choice-dot' }), h('span', { text: t('io.allProfiles') })),
      ...core.profiles.map((p) => h('button', { class: 'choice-option', type: 'button', attrs: { role: 'radio', 'aria-checked': 'false' }, on: { click: () => close(p.id) } }, h('span', { class: 'choice-dot' }), h('span', { text: p.name })))] });
    if (!id) return;
    await savePresetsTxt(app, id === '*' ? null : id);
  });
  const exportLogs = run(async () => {
    const r = await bridge.call('logs.export', {});
    app.snackbar.show(r.saved ? t('logs.exported', { n: r.count }) : t('io.cancelled'));
  });
  const has = (m) => bridge.has(m);
  const el = h('div', {}, h('div', { class: 'list' },
    has('presets.import') ? listItem('download', t('io.importPresets'), t('io.importPresetsSub'), importPresets) : null,
    has('secrets.import') ? listItem('key', t('io.importSecrets'), t('io.importSecretsSub'), importSecrets) : null,
    has('presets.export') ? listItem('download', t('io.savePresets'), t('io.savePresetsSub'), savePresets) : null,
    listItem('copy', t('io.exportProfile'), t('io.exportProfileSub'), exportProfile),
    has('logs.export') ? listItem('logs', t('io.exportLogs'), t('io.exportLogsSub'), exportLogs) : null));
  return { el, title: t('io.title'), back: 'more' };
}

export async function aboutPage(app) {
  const el = h('div', {}, h('section', { class: 'card' }, h('h2', { text: t('app.name') }), h('p', { text: t('about.version', { v: app.bridge.info.app_version }) }), h('p', { text: t('about.body') }),
    app.bridge.info.platform === 'fake' ? h('p', { class: 'row-note', text: t('about.fake') }) : null));
  return { el, title: t('about.title'), back: 'more' };
}
