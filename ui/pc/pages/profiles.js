// PC Profiles: a dense table of profiles × accounts (token shown as set / not set · last 4). Tokens are
// edited in one place: «Tokens» opens the profile's «Account token» group (ui/shared/token-box.js).
import { h, icon, clear } from '../../shared/dom.js';
import { t } from '../../shared/strings.js';
import { dialog, promptText } from '../../shared/widgets.js';
import { stateChip, accountLabel } from './dashboard.js';

export async function profilesPage(app) {
  const { bridge, core } = app;
  const tbody = h('tbody');
  const el = h('div', { class: 'pane pane-main', style: { flex: '1' } }, h('div', { class: 'table-wrap' }, h('table', { class: 'table' },
    h('thead', {}, h('tr', {}, ['profiles.colName', 'profiles.colAccount', 'profiles.colToken', 'profiles.colState', 'profiles.colActions'].map((k, i) => h('th', { text: t(k), style: i === 4 ? { 'text-align': 'end' } : {} })))),
    tbody)));

  const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { app.snackbar.show(e.message); } };

  const editTokens = (p) => { app.settingsProfile = p.id; app.settingsQuery = ''; app.focusTokens = true; app.go('settings'); };
  const askName = (title, value) => promptText({ title, placeholder: t('profiles.namePlaceholder'), value, okLabel: t('common.save') });
  const create = guard(async () => { const n = await askName(t('profiles.new'), ''); if (n) { await bridge.call('profile.create', { name: n }); app.snackbar.show(t('profiles.created', { name: n })); await refresh(); } });
  const duplicate = guard(async (p) => { const n = await askName(t('profiles.duplicate'), `${p.name} copy`); if (n) { await bridge.call('profile.duplicate', { id: p.id, name: n }); app.snackbar.show(t('profiles.created', { name: n })); await refresh(); } });
  const rename = guard(async (p) => { const n = await askName(t('profiles.rename'), p.name); if (n && n !== p.name) { const r = await bridge.call('profile.rename', { id: p.id, name: n }); core.drafts.delete(p.id); if (app.settingsProfile === p.id) app.settingsProfile = r.id; app.snackbar.show(t('profiles.renamed', { name: n })); await refresh(); } });
  const remove = guard(async (p) => {
    const ok = await dialog({ title: t('profiles.delete'), body: [h('p', { class: 'dialog-text', text: t('profiles.deleteConfirm', { name: p.name }) })], buttons: [{ label: t('common.cancel'), value: false }, { label: t('profiles.delete'), danger: true, value: true }] });
    if (ok) { await bridge.call('profile.delete', { id: p.id }); core.drafts.delete(p.id); app.snackbar.show(t('profiles.deleted', { name: p.name })); await refresh(); }
  });
  const saveTxt = guard(async (p) => { const r = await bridge.call('presets.export', p ? { id: p.id } : {}); app.snackbar.show(r.saved ? t('profiles.savedTxt', { file: r.name || 'presets.txt' }) : t('io.cancelled')); });
  const importPresets = guard(async () => { const r = await bridge.call('presets.import'); if (r.cancelled) return; app.snackbar.show(t('io.imported', { n: (r.imported || []).length })); await refresh(); });
  const exportOne = guard(async (p) => { const r = await bridge.call('profile.export', { id: p.id }); await navigator.clipboard.writeText(r.json); app.snackbar.show(t('profiles.exported', { name: p.name })); });

  function iconBtn(name, label, fn) { return h('button', { class: 'icon-btn', type: 'button', attrs: { title: label, 'aria-label': label }, on: { click: fn } }, icon(name, 20)); }

  function render() {
    clear(tbody);
    for (const p of core.profiles) {
      const st = (app.status.profiles[p.id] || {}).state || 'stopped';
      tbody.append(h('tr', { class: 'group-row' },
        h('td', { attrs: { colspan: '3' } }, p.name),
        h('td', {}, stateChip(st)),
        h('td', {}, h('div', { class: 'cell-actions' },
          h('button', { class: 'btn btn-tonal token-edit', type: 'button', on: { click: () => editTokens(p) } }, icon('key', 18), t('tokens.edit')),
          iconBtn('copy', t('profiles.duplicate'), () => duplicate(p)),
          iconBtn('edit', t('profiles.rename'), () => rename(p)),
          iconBtn('copy', t('profiles.export'), () => exportOne(p)),
          bridge.has('presets.export') ? iconBtn('download', t('profiles.saveTxt'), () => saveTxt(p)) : null,
          iconBtn('delete', t('profiles.delete'), () => remove(p))))));
      for (const a of p.accounts) {
        tbody.append(h('tr', {},
          h('td', { class: 'muted', text: '' }),
          h('td', {}, h('span', { class: 'acc-name', text: accountLabel(a) }), h('span', { class: 'muted', text: `  ${a.label}`, attrs: { dir: 'auto' } })),
          h('td', { class: a.token.set ? 'mono' : 'muted', text: a.token.set ? t('profiles.tokenSet', { last4: `…${a.token.last4}` }) : t('profiles.tokenNotSet') }),
          h('td', {}, stateChip(((app.status.profiles[p.id] || {}).accounts || []).find((x) => x.index === a.index)?.state || (a.token.set ? 'stopped' : 'no_token'))),
          h('td', {})));
      }
    }
  }
  async function refresh() { await core.refreshProfiles(); render(); }
  const off = bridge.on('status', render);
  const offP = bridge.on('profiles', () => render());
  render();
  const actions = [
    h('button', { class: 'btn btn-outlined', type: 'button', style: { 'min-width': '128px' }, on: { click: importPresets } }, t('profiles.import')),
    bridge.has('presets.export') ? h('button', { class: 'btn btn-outlined', type: 'button', style: { 'min-width': '128px' }, on: { click: () => saveTxt(null) } }, icon('download', 18), t('io.savePresets')) : null,
    h('button', { class: 'btn btn-filled', type: 'button', style: { 'min-width': '128px' }, on: { click: create } }, icon('add', 18), t('profiles.new')),
  ].filter(Boolean);
  return { el, title: t('profiles.title'), sub: t('profiles.subtitle'), actions, destroy() { off(); offP(); } };
}
