// PC Logs: filters (account / feature / level / search), virtualised list, details pane, copy, export TXT.
import { h, icon, clear } from '../../shared/dom.js';
import { t, featureLabel } from '../../shared/strings.js';
import { createLogsCore } from '../../shared/logs-core.js';
import { virtualList } from '../../shared/virtual-list.js';
import { accountName, toTxtLine } from '../../shared/model/logs.js';
import { switchControl } from '../../shared/widgets.js';
import { menuButton } from '../menu.js';

export async function logsPage(app) {
  const logs = app.logsCore || (app.logsCore = await createLogsCore(app.bridge));
  let selected = null;
  const filters = {};
  if (app.logsProfile) { filters.profile = app.logsProfile; app.logsProfile = null; }

  const detail = h('aside', { class: 'pane pane-side', attrs: { 'aria-label': t('logs.detail') } });
  const count = h('div', { class: 'logs-count', attrs: { 'aria-live': 'polite' } });
  const empty = h('div', { class: 'logs-empty', text: t('logs.empty'), hidden: true });

  const list = virtualList({
    rowHeight: 36, label: t('logs.title'), className: 'logs-vl',
    renderRow: () => {
      const row = h('button', { class: 'log-row', type: 'button', attrs: { role: 'listitem' } },
        h('span', { class: 'log-ts' }), h('span', { class: 'log-acc' }), h('span', { class: 'lvl' }), h('span', { class: 'log-feat' }), h('span', { class: 'log-msg' }));
      row.addEventListener('click', () => { selected = row._item; list.refresh(); for (const r of document.querySelectorAll('.log-row')) r.setAttribute('aria-selected', String(r._item === selected)); showDetail(); });
      return row;
    },
    updateRow: (row, e) => {
      const [ts, acc, lvl, feat, msg] = row.children;
      ts.textContent = e.ts.slice(5);
      acc.textContent = accountName(e);
      lvl.textContent = e.level;
      lvl.className = `lvl lvl-${e.level}`;
      feat.textContent = featureLabel(e.feature);
      msg.textContent = e.msg;
      row.setAttribute('aria-selected', String(e === selected));
    },
  });

  function showDetail() {
    clear(detail).append(h('h2', { class: 'pane-title', text: t('logs.detail') }));
    const e = selected;
    if (!e) { detail.append(h('p', { class: 'pane-empty', text: t('logs.detailEmpty') })); return; }
    detail.append(
      h('p', { class: 'log-detail-msg', text: e.msg }),
      h('dl', { class: 'kv' },
        h('dt', { text: t('logs.time') }), h('dd', { class: 'mono', text: e.ts }),
        h('dt', { text: t('logs.account') }), h('dd', { text: accountName(e) }),
        h('dt', { text: t('logs.level') }), h('dd', {}, h('span', { class: `lvl lvl-${e.level}`, text: e.level })),
        h('dt', { text: t('logs.feature') }), h('dd', {}, `${featureLabel(e.feature)} `, h('code', { class: 'mono', text: e.feature })),
        e.detail ? [h('dt', { text: t('logs.extra') }), h('dd', { text: e.detail })] : null),
      h('div', { class: 'btn-row', style: { '--n': '1' } }, h('button', { class: 'btn btn-tonal', type: 'button', on: { click: async () => { await navigator.clipboard.writeText(toTxtLine(e)); app.snackbar.show(t('logs.copied', { n: 1 })); } } }, icon('copy', 18), t('logs.copyLine'))));
  }

  function sync() {
    const n = logs.filtered.length;
    list.setItems(logs.filtered);
    count.textContent = t('logs.count', { shown: n.toLocaleString('en'), total: logs.all.length.toLocaleString('en') });
    empty.hidden = n > 0;
  }
  const off = logs.on(sync);

  const accountOpts = () => [{ value: '', label: t('logs.allAccounts') }, ...logs.accounts().map((a) => ({ value: `${a.profile}\u0001${a.account}`, label: a.label })), ...[...new Set(logs.accounts().map((a) => a.profile))].map((p) => ({ value: `${p}\u0001`, label: `${p} (${t('logs.all').toLowerCase()})` }))];
  const accountMenu = menuButton({ label: t('logs.account'), value: filters.profile ? `${filters.profile}\u0001` : '', options: accountOpts, onChange: (v) => { const [p, a] = v.split('\u0001'); filters.profile = p || ''; filters.account = a || ''; logs.setFilters(filters); } });
  const featureMenu = menuButton({ label: t('logs.feature'), value: '', options: () => [{ value: '', label: t('logs.allFeatures') }, ...logs.features().map((f) => ({ value: f, label: featureLabel(f) }))], onChange: (v) => { filters.feature = v; logs.setFilters(filters); } });
  const levelMenu = menuButton({ label: t('logs.level'), value: '', options: () => [{ value: '', label: t('logs.allLevels') }, ...logs.levels().map((l) => ({ value: l, label: l }))], onChange: (v) => { filters.level = v; logs.setFilters(filters); } });
  const searchInput = h('input', { type: 'search', attrs: { placeholder: t('logs.search'), 'aria-label': t('logs.search'), autocomplete: 'off', dir: 'auto' } });
  let timer = 0;
  searchInput.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => { filters.search = searchInput.value.trim(); logs.setFilters(filters); }, 150); });
  const follow = switchControl({ checked: true, label: t('logs.follow'), onChange: (v) => list.setFollow(v) });

  const toolbar = h('div', { class: 'logs-toolbar' },
    h('label', { class: 'search' }, icon('search', 20), searchInput),
    accountMenu.el, featureMenu.el, levelMenu.el,
    h('span', { class: 'spacer' }),
    h('span', { class: 'follow' }, follow.el, h('span', { text: t('logs.follow') })));
  const actions = [
    h('button', { class: 'btn btn-tonal', type: 'button', style: { 'min-width': '136px' }, on: { click: async () => { const n = await logs.copy(); app.snackbar.show(t('logs.copied', { n })); } } }, icon('copy', 18), t('logs.copy')),
    h('button', { class: 'btn btn-tonal', type: 'button', style: { 'min-width': '136px' }, on: { click: async () => { const n = await logs.exportTxt(); app.snackbar.show(t('logs.exported', { n })); } } }, icon('download', 18), t('logs.export')),
  ];

  const el = h('div', { style: { flex: '1', display: 'flex', 'flex-direction': 'column', 'min-height': '0' } }, toolbar,
    h('div', { class: 'logs-body' }, h('div', { class: 'logs-list-wrap' }, count, empty, list.el), detail));

  logs.setFilters(filters);
  showDetail();
  return {
    el, title: t('logs.title'), sub: t('logs.subtitle'), actions,
    mounted() { sync(); list.setFollow(true); },
    destroy: off,
  };
}
