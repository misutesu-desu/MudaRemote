// Android Logs: search, filter chips (account / feature / level in a sheet), a virtualised two-line list,
// line details in a sheet, copy and export TXT in the app bar.
import { h, icon, clear } from '../../shared/dom.js';
import { t, featureLabel } from '../../shared/strings.js';
import { createLogsCore } from '../../shared/logs-core.js';
import { virtualList } from '../../shared/virtual-list.js';
import { accountName, toTxtLine } from '../../shared/model/logs.js';
import { openSheet } from '../sheet.js';
import { dialog } from '../../shared/widgets.js';

export async function logsPage(app) {
  const logs = app.logsCore || (app.logsCore = await createLogsCore(app.bridge));
  const filters = {};

  const count = h('span', { class: 'grow', attrs: { 'aria-live': 'polite' } });
  const empty = h('div', { class: 'logs-empty', text: t('logs.empty'), hidden: true });
  const list = virtualList({
    rowHeight: Math.round(68 * (app.textScale || 1)), label: t('logs.title'),
    renderRow: () => {
      const row = h('button', { class: 'log-row', type: 'button', attrs: { role: 'listitem' } },
        h('span', { class: 'log-l1' }, h('span', { class: 'log-ts' }), h('span', { class: 'log-acc' }), h('span', { class: 'lvl' }), h('span', { class: 'log-feat' })),
        h('span', { class: 'log-msg' }));
      row.addEventListener('click', () => showDetail(row._item));
      return row;
    },
    updateRow: (row, e) => {
      const [l1, msg] = row.children;
      const [ts, acc, lvl, feat] = l1.children;
      ts.textContent = e.ts.slice(11);
      acc.textContent = accountName(e);
      lvl.textContent = e.level; lvl.className = `lvl lvl-${e.level}`;
      feat.textContent = featureLabel(e.feature);
      msg.textContent = e.msg;
    },
  });

  function showDetail(e) {
    if (!e) return;
    openSheet({ title: t('logs.detail'), content: (close) => [
      h('p', { class: 'detail-msg', text: e.msg }),
      h('dl', { class: 'kv' },
        h('dt', { text: t('logs.time') }), h('dd', { class: 'mono', text: e.ts }),
        h('dt', { text: t('logs.account') }), h('dd', { text: accountName(e) }),
        h('dt', { text: t('logs.level') }), h('dd', {}, h('span', { class: `lvl lvl-${e.level}`, text: e.level })),
        h('dt', { text: t('logs.feature') }), h('dd', {}, `${featureLabel(e.feature)} `, h('code', { class: 'mono', text: e.feature })),
        e.detail ? [h('dt', { text: t('logs.extra') }), h('dd', { text: e.detail })] : null),
      h('div', { class: 'btn-row', style: { '--n': '2' } },
        h('button', { class: 'btn btn-outlined', type: 'button', text: t('common.close'), on: { click: () => close() } }),
        h('button', { class: 'btn btn-tonal', type: 'button', on: { click: async () => { await app.copy(toTxtLine(e)); app.snackbar.show(t('logs.copied', { n: 1 })); close(); } } }, icon('copy', 18), t('logs.copyLine'))),
    ] });
  }

  // filter chips: the chip shows the active value; tapping opens one sheet with all three groups
  const chipRow = h('div', { class: 'filter-chips', attrs: { role: 'toolbar', 'aria-label': t('logs.filters') } });
  function chip(labelKey, value, allKey) {
    return h('button', { class: `fchip${value ? ' on' : ''}`, type: 'button', on: { click: openFilters } }, value || t(allKey), icon('expand', 18));
  }
  function renderChips() {
    const acc = filters.profile ? (filters.account ? `${filters.profile}${Number(filters.account) > 1 ? ` #${filters.account}` : ''}` : filters.profile) : '';
    clear(chipRow).append(
      h('button', { class: `fchip${Object.values(filters).some(Boolean) ? ' on' : ''}`, type: 'button', attrs: { 'aria-label': t('logs.filters') }, on: { click: openFilters } }, icon('filter', 18)),
      chip('logs.account', acc, 'logs.allAccounts'), chip('logs.feature', filters.feature && featureLabel(filters.feature), 'logs.allFeatures'), chip('logs.level', filters.level, 'logs.allLevels'));
  }

  async function openFilters() {
    const draft = { ...filters };
    const groups = [];
    function group(title, options, get, set) {
      const wrap = h('div', { class: 'sheet-chips', attrs: { role: 'radiogroup', 'aria-label': title } });
      function paint() {
        clear(wrap);
        for (const o of options) {
          wrap.append(h('button', { class: `fchip${get() === o.value ? ' on' : ''}`, type: 'button', attrs: { role: 'radio', 'aria-checked': String(get() === o.value) }, on: { click: () => { set(o.value); paint(); } } }, get() === o.value ? icon('check', 18) : null, o.label));
        }
      }
      paint();
      groups.push(h('h3', { class: 'sheet-group', text: title }), wrap);
    }
    const accounts = logs.accounts();
    group(t('logs.account'), [{ value: '', label: t('logs.allAccounts') }, ...accounts.map((a) => ({ value: `${a.profile}\u0001${a.account}`, label: a.label }))],
      () => (draft.profile ? `${draft.profile}\u0001${draft.account || ''}` : ''), (v) => { const [p, a] = v.split('\u0001'); draft.profile = p || ''; draft.account = a || ''; });
    group(t('logs.feature'), [{ value: '', label: t('logs.allFeatures') }, ...logs.features().map((f) => ({ value: f, label: featureLabel(f) }))], () => draft.feature || '', (v) => { draft.feature = v; });
    group(t('logs.level'), [{ value: '', label: t('logs.allLevels') }, ...logs.levels().map((l) => ({ value: l, label: l }))], () => draft.level || '', (v) => { draft.level = v; });
    const ok = await openSheet({ title: t('logs.filters'), content: (close) => [groups,
      h('div', { class: 'btn-row sheet-actions', style: { '--n': '2' } },
        h('button', { class: 'btn btn-outlined', type: 'button', text: t('logs.clearFilters'), on: { click: () => { for (const k of ['profile', 'account', 'feature', 'level']) draft[k] = ''; close(true); } } }),
        h('button', { class: 'btn btn-filled', type: 'button', text: t('logs.apply'), on: { click: () => close(true) } }))] });
    if (!ok) return;
    Object.assign(filters, draft);
    logs.setFilters(filters);
    renderChips();
  }

  const input = h('input', { type: 'search', attrs: { placeholder: t('logs.search'), 'aria-label': t('logs.search'), autocomplete: 'off', enterkeyhint: 'search', dir: 'auto' } });
  let timer = 0;
  input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => { filters.search = input.value.trim(); logs.setFilters(filters); }, 180); });

  function sync() {
    list.setItems(logs.filtered);
    count.textContent = t('logs.count', { shown: logs.filtered.length.toLocaleString('en'), total: logs.all.length.toLocaleString('en') });
    empty.hidden = logs.filtered.length > 0;
  }
  const off = logs.on(sync);
  renderChips();

  const actions = [
    h('button', { class: 'icon-btn', type: 'button', attrs: { 'aria-label': t('logs.copy'), title: t('logs.copy') }, on: { click: async () => { try { await app.copy(logs.text()); app.snackbar.show(t('logs.copied', { n: logs.filtered.length })); } catch (err) { app.snackbar.show(t('common.error', { msg: err.message })); } } } }, icon('copy')),
    h('button', { class: 'icon-btn', type: 'button', attrs: { 'aria-label': t('logs.export'), title: t('logs.export') }, on: { click: async () => { try { const n = await logs.exportTxt(); if (n !== null) app.snackbar.show(t('logs.exported', { n })); } catch (err) { app.snackbar.show(t('common.error', { msg: err.message })); } } } }, icon('download')),
  ];
  if (app.bridge.has('logs.clear')) {
    actions.push(h('button', { class: 'icon-btn', type: 'button', attrs: { 'aria-label': t('logs.clear'), title: t('logs.clear') }, on: { click: async () => {
      const ok = await dialog({ title: t('logs.clear'), body: [h('p', { class: 'dialog-text', text: t('logs.clearConfirm') })], buttons: [{ label: t('common.cancel'), value: false }, { label: t('logs.clear'), danger: true, value: true }] });
      if (!ok) return;
      try { await logs.clear(); } catch (err) { app.snackbar.show(t('common.error', { msg: err.message })); }
    } } }, icon('delete')));
  }
  const followBtn = h('button', { class: 'btn btn-text', type: 'button', text: t('logs.follow'), on: { click: () => list.setFollow(true) } });
  const el = h('div', { style: { display: 'flex', 'flex-direction': 'column', flex: '1', 'min-height': '0' } },
    h('div', { class: 'logs-head' }, h('label', { class: 'searchbar' }, icon('search', 22), input)),
    chipRow,
    h('div', { class: 'logs-meta' }, count, followBtn),
    empty, list.el,
    h('div', { style: { 'block-size': 'calc(8px)' } }));
  logs.setFilters(filters);
  return { el, title: t('logs.title'), flush: true, actions, mounted() { sync(); list.setFollow(true); }, destroy: off };
}
