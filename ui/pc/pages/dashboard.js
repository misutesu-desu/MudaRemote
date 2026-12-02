// PC Dashboard: profiles on the left, the picked profile's accounts, state and next actions on the right.
import { h, icon, clear } from '../../shared/dom.js';
import { t, duration } from '../../shared/strings.js';
import { accountRunButton } from '../../shared/widgets.js';

const NEXT_LABEL = { roll: 'dash.nextRoll', claim_reset: 'dash.nextClaim', daily: 'dash.nextDaily' };
const NEXT_ICON = { roll: 'updates', claim_reset: 'check', daily: 'about' };

export function stateChip(state, text) { return h('span', { class: `state state-${state}`, text: text || t(`state.${state}`) }); }
/** «1 of 2 running» when a profile runs only some of its accounts (per-account Run/Stop), else the state. */
export function profileChip(st) {
  const partial = st.state === 'running' && st.total > 1 && st.running >= 1 && st.running < st.total;
  return stateChip(st.state, partial ? t('dash.runningOf', { running: st.running, total: st.total }) : '');
}
export function accountLabel(a) { return a.index === 1 ? t('dash.main') : t('dash.alt', { n: a.index - 1 }); }

export async function dashboardPage(app) {
  const { bridge, core } = app;
  let selected = (core.profiles[0] || {}).id;
  const list = h('div', { class: 'profile-list', attrs: { role: 'list' } });
  const side = h('div', { class: 'pane pane-main' });
  const el = h('div', { class: 'panes', style: { 'grid-template-columns': '380px minmax(0, 1fr)' } },
    h('div', { class: 'pane pane-side', style: { 'border-inline-start': '0', 'border-inline-end': '1px solid var(--outline-variant)' } }, list), side);

  async function startStop(p, running) {
    try {
      if (running) { await bridge.call('runtime.stop', { ids: [p.id] }); app.snackbar.show(t('dash.stopped', { name: p.name })); }
      else {
        const r = await bridge.call('runtime.start', { ids: [p.id] });
        app.snackbar.show(r.skipped.length ? t('dash.skippedNoToken', { name: p.name }) : t('dash.started', { name: p.name }));
      }
    } catch (e) { app.snackbar.show(t('common.error', { msg: e.message })); }
  }

  function renderList() {
    clear(list);
    for (const p of core.profiles) {
      const pst = app.status.profiles[p.id] || { state: 'stopped' };
      const st = pst.state || 'stopped';
      const running = st === 'running' || st === 'starting';
      const hasToken = p.accounts.some((a) => a.token.set);
      const btn = h('button', { class: `btn ${running ? 'btn-tonal' : 'btn-run'}`, type: 'button', disabled: !hasToken && !running,
        on: { click: (ev) => { ev.stopPropagation(); startStop(p, running); } } }, icon(running ? 'stop' : 'play', 18), running ? t('dash.stop') : t('dash.start'));
      const card = h('div', { class: 'profile-card', attrs: { role: 'listitem', tabindex: '0', 'aria-current': String(p.id === selected) },
        on: { click: () => { selected = p.id; renderList(); renderDetail(); }, keydown: (ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); selected = p.id; renderList(); renderDetail(); } } } },
        h('div', {}, h('div', { class: 'profile-card-name', text: p.name }),
          h('div', { class: 'profile-card-meta' }, profileChip({ ...pst, state: st }), h('span', { text: p.accounts.length === 1 ? t('dash.main') : `${t('dash.main')} + ${p.accounts.length - 1}` }))),
        btn);
      list.append(card);
    }
  }

  function renderDetail() {
    clear(side);
    const p = core.profiles.find((x) => x.id === selected);
    if (!p) { side.append(h('p', { class: 'pane-empty', text: t('dash.pickProfile') })); return; }
    const ps = app.status.profiles[p.id] || { state: 'stopped', accounts: [] };
    const running = ps.state === 'running' || ps.state === 'starting';
    const hasToken = p.accounts.some((a) => a.token.set);
    side.append(
      h('div', { class: 'detail-head' }, h('div', { class: 'grow' }, h('h2', { text: p.name }), h('p', { class: 'hint', text: hasToken ? t('dash.accountsCount', { n: p.accounts.length }) : t('dash.noTokenHint') })), profileChip(ps)),
      h('div', { class: 'detail-actions' },
        h('button', { class: `btn ${running ? 'btn-tonal' : 'btn-run'}`, type: 'button', disabled: !hasToken && !running, on: { click: () => startStop(p, running) } }, icon(running ? 'stop' : 'play', 18), running ? t('dash.stop') : t('dash.start')),
        h('button', { class: 'btn btn-outlined', type: 'button', on: { click: () => { app.settingsProfile = p.id; app.go(`settings/${core.schema.sections[0].id}`); } } }, icon('settings', 18), t('dash.editSettings')),
        h('button', { class: 'btn btn-outlined', type: 'button', on: { click: () => { app.logsProfile = p.name; app.go('logs'); } } }, icon('logs', 18), t('dash.openLogs'))),
      h('h3', { class: 'section-label', text: t('dash.accounts') }),
    );
    const tbody = h('tbody');
    const perAccount = bridge.has('runtime.start_account');
    const now = Date.now();
    for (const a of p.accounts) {
      const ra = (ps.accounts || []).find((x) => x.index === a.index) || {};
      const nextRoll = (ra.next || []).find((n) => n.what === 'roll');
      const nextClaim = (ra.next || []).find((n) => n.what === 'claim_reset');
      const who = `${accountLabel(a)} · ${p.name}`;
      const run = perAccount ? accountRunButton({ bridge, profileId: p.id, index: a.index, state: ra.state || (a.token.set ? 'stopped' : 'no_token'), who, size: 20,
        onResult: (what, r) => {
          if (what === 'error') app.snackbar.show(t('common.error', { msg: r.message }));
          else if (r && r.accepted) app.snackbar.show(t(what === 'stop' ? 'dash.stopped' : 'dash.started', { name: who }));
        } }) : null;
      tbody.append(h('tr', {},
        h('td', { class: 'acc-name', text: accountLabel(a) }),
        h('td', { class: 'muted', text: a.label, attrs: { dir: 'auto' } }),
        h('td', {}, (ra.state || (a.token.set ? 'stopped' : 'no_token')) === 'no_token'
          ? h('button', { class: 'state state-no_token state-link', type: 'button', attrs: { 'aria-label': t('dash.addToken', { name: `${p.name} · ${accountLabel(a)}` }) }, on: { click: () => { app.settingsProfile = p.id; app.focusTokens = true; app.go('settings'); } } }, t('state.no_token'))
          : stateChip(ra.state || (a.token.set ? 'stopped' : 'no_token'))),
        perAccount ? h('td', { class: 'run-cell' }, run) : null,
        h('td', { text: ra.claim === 'ready' ? t('dash.claimReady') : ra.claim === 'cooldown' ? t('dash.claimCooldown') : t('state.unknown') }),
        h('td', { class: 'num', text: ra.rolls ? t('dash.rollsLeft', ra.rolls) : t('state.unknown') }),
        h('td', { class: 'num', text: nextRoll ? duration(nextRoll.at - now) : t('state.unknown') }),
        h('td', { class: 'num', text: nextClaim ? duration(nextClaim.at - now) : t('state.unknown') })));
    }
    side.append(h('div', { class: 'table-wrap' }, h('table', { class: 'table' },
      h('thead', {}, h('tr', {}, ['dash.accounts', '', 'profiles.colState', perAccount ? 'dash.runCol' : null, 'dash.claim', 'dash.rolls', 'dash.nextRoll', 'dash.nextClaim'].filter((k) => k !== null).map((k) => h('th', { text: k ? t(k) : '' })))), tbody)));

    side.append(h('h3', { class: 'section-label', text: t('dash.next') }));
    const items = [];
    for (const ra of ps.accounts || []) for (const n of ra.next || []) items.push({ ...n, account: p.accounts.find((a) => a.index === ra.index) });
    items.sort((a, b) => a.at - b.at);
    if (!items.length) side.append(h('p', { class: 'hint', text: t('dash.nothingNext') }));
    else side.append(h('ul', { class: 'next-list' }, items.slice(0, 6).map((n) => h('li', { class: 'next-item' },
      h('span', { class: 'next-icon' }, icon(NEXT_ICON[n.what] || 'about', 20)),
      h('span', {}, h('div', { class: 'next-what', text: t(NEXT_LABEL[n.what] || 'dash.next') }), h('div', { class: 'next-who', text: n.account ? accountLabel(n.account) : '' })),
      h('span', { class: 'next-when', text: t('dash.in', { t: duration(n.at - now) }) })))));
  }

  const startAll = h('button', { class: 'btn btn-run', type: 'button', on: { click: async () => { const r = await bridge.call('runtime.start', { ids: core.profiles.map((p) => p.id) }); app.snackbar.show(t('dash.started', { name: `${r.accepted.length}` })); } } }, icon('play', 18), t('dash.startAll'));
  const stopAll = h('button', { class: 'btn btn-tonal', type: 'button', on: { click: async () => { await bridge.call('runtime.stop', { all: true }); app.snackbar.show(t('dash.stopped', { name: t('logs.all') })); } } }, icon('stop', 18), t('dash.stopAll'));
  startAll.style.minWidth = '128px'; stopAll.style.minWidth = '128px';

  function sub() {
    const ps = Object.values(app.status.profiles);
    return t('dash.summary', { running: ps.filter((x) => x.state === 'running').length, total: ps.length, accounts: ps.reduce((n, x) => n + x.accounts.length, 0) });
  }
  const offStatus = bridge.on('status', () => { renderList(); renderDetail(); app.setHeader(t('dash.title'), sub()); });
  const offProfiles = bridge.on('profiles', () => { renderList(); renderDetail(); });
  renderList();
  renderDetail();
  return { el, title: t('dash.title'), sub: sub(), actions: [startAll, stopAll], destroy() { offStatus(); offProfiles(); } };
}
