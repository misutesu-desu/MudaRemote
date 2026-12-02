// PC Updates and About. The exe (or the source folder) updates as one program (mudae_core.pc_host PcUpdates).
import { h, icon, clear, append } from '../../shared/dom.js';
import { t, duration } from '../../shared/strings.js';
import { switchControl, dialog, choiceControl } from '../../shared/widgets.js';

function switchRow(label, desc, checked, onChange) {
  const s = switchControl({ checked, label, onChange });
  const row = h('div', { class: 'row is-switch' }, h('div', { class: 'row-texts' }, h('div', { class: 'row-label', text: label }), desc ? h('div', { class: 'row-desc', text: desc }) : null), h('div', { class: 'row-control' }, s.el));
  row.addEventListener('click', (ev) => { if (!ev.target.closest('button')) s.toggle(); });
  return row;
}

const col = (...kids) => h('div', { style: { display: 'flex', 'flex-direction': 'column', gap: '8px' } }, kids);
const btnRow = (btns) => h('div', { class: 'btn-row', style: { '--n': String(btns.length) } }, btns);

export async function updatesPage(app) {
  const { bridge } = app;
  const call = async (m, p) => { try { return await bridge.call(m, p); } catch (e) { app.snackbar.show(t('updates.failed', { msg: e.message })); return null; } };
  const appBox = h('section', { class: 'card' });
  const engineBox = h('section', { class: 'card' });
  const el = h('div', { class: 'pane pane-main', style: { flex: '1' } }, h('div', { class: 'cards' }, appBox, engineBox));

  function renderApp(a) {
    const last = a.last_check ? t('updates.lastCheck', { t: duration(Date.now() - a.last_check) }) : t('updates.never');
    const note = a.phase === 'failed' ? t('updates.failed', { msg: a.message || '' }) : a.offer ? t('updates.offer', { v: a.offer.version }) : '';
    const btns = [];
    if (a.offer) btns.push(h('button', { class: 'btn btn-filled', type: 'button', text: t('updates.install'), disabled: a.phase === 'installing', on: { click: () => install('') } }));
    btns.push(h('button', { class: 'btn btn-tonal', type: 'button', on: { click: check } }, icon('updates', 18), t('updates.check')));
    btns.push(h('button', { class: 'btn btn-outlined', type: 'button', text: t('updates.pickVersion'), on: { click: pickVersion } }));
    append(clear(appBox), [
      h('h2', { text: t('updates.app') }),
      h('p', { class: 'hint', text: `${t('updates.installed', { v: a.installed })} · ${last}` }),
      note ? h('p', { class: 'row-note', text: note }) : null,
      a.offer && a.offer.notes ? h('pre', { class: 'notes', text: a.offer.notes }) : null,
      col(switchRow(t('updates.autoCheck'), '', a.auto_check, (v) => call('updates.set', { app_auto_check: v })),
        switchRow(t('updates.betaSwitch'), '', a.beta, (v) => call('updates.set', { app_beta: v }))),
      btnRow(btns)]);
  }

  // Only the fake bridge (development) reports a separate engine; the PC host has none.
  function renderEngine(e) {
    engineBox.hidden = !e;
    if (!e) return;
    append(clear(engineBox), [h('h2', { text: t('updates.engine') }), h('p', { class: 'hint', text: t('updates.installed', { v: e.version }) })]);
  }

  async function load() {
    const st = await call('updates.state');
    if (!st) return;
    renderApp(st.app);
    renderEngine(st.engine);
  }
  async function check() {
    app.snackbar.show(t('updates.checking'));
    const r = await call('updates.check', { target: 'app' });
    if (!r) return;
    if (r.result === 'up_to_date') app.snackbar.show(t('updates.upToDate'));
    else if (r.result === 'available') app.snackbar.show(t('updates.offer', { v: r.version }));
    else if (r.result === 'failed') app.snackbar.show(t('updates.failed', { msg: r.kind || '' }));
    if (r.app) renderApp(r.app); else load();
  }
  async function install(tag) {
    const r = await call('updates.install', { target: 'app', tag });
    if (!r) return;
    if (r.status === 'error') app.snackbar.show(t('updates.failed', { msg: r.error }));
    else if (r.status === 'current') app.snackbar.show(t('updates.upToDate'));
    else if (r.status === 'git') app.snackbar.show(t('updates.failed', { msg: 'git pull' }));
    else app.snackbar.show(t(r.status === 'frozen' ? 'updates.appRestarting' : 'updates.appUpdated', { v: r.version }));
    if (r.app) renderApp(r.app);
  }
  async function pickVersion() {
    const r = await call('updates.versions', {});
    if (!r) return;
    if (r.status !== 'ok' || !(r.releases || []).length) { app.snackbar.show(r.error ? t('updates.failed', { msg: r.error }) : t('updates.noVersions')); return; }
    const options = r.releases.slice(0, 30).map((rel) => ({ value: rel.tag || rel.version, label: `${rel.tag || rel.version}${rel.prerelease ? ` · ${t('updates.beta')}` : ''}` }));
    let picked = null;
    const choice = choiceControl({ label: t('updates.pickVersion'), options: () => options, value: null, onChange: (v) => { picked = v; }, startOpen: true });
    const ok = await dialog({ title: t('updates.pickVersion'), body: [choice.el], buttons: [{ label: t('common.cancel'), value: false }, { label: t('updates.install'), primary: true, value: true }] });
    if (ok && picked) await install(picked);
  }

  await load();
  const off = bridge.on('updates', (a) => renderApp(a));
  return { el, title: t('updates.title'), sub: '', actions: [], destroy: off };
}

export async function aboutPage(app) {
  const el = h('div', { class: 'pane pane-main', style: { flex: '1' } }, h('div', { class: 'cards' },
    h('section', { class: 'card' }, h('h2', { text: t('app.name') }), h('p', { class: 'hint', text: t('about.version', { v: app.bridge.info.app_version }) }), h('p', { text: t('about.body') }),
      app.bridge.info.platform === 'fake' ? h('p', { class: 'row-note', text: t('about.fake') }) : null)));
  return { el, title: t('about.title'), sub: t('app.tagline'), actions: [] };
}
