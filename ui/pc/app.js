// PC shell: left navigation rail (Dashboard, Profiles, each settings group, Logs, Updates, About) and a
// hash router. Pages are modules under ./pages that return {el, title, sub, actions, destroy?}.
import { h, icon, clear, append } from '../shared/dom.js';
import { t } from '../shared/strings.js';
import { connectBridge } from '../shared/bridge.js';
import { initTheme, toggleTheme } from '../shared/theme.js';
import { snackbarHost } from '../shared/widgets.js';
import { createSettingsCore } from '../shared/settings-core.js';
import { dashboardPage } from './pages/dashboard.js';
import { profilesPage } from './pages/profiles.js';
import { settingsPage } from './pages/settings.js';
import { logsPage } from './pages/logs.js';
import { updatesPage, aboutPage } from './pages/info.js';

initTheme();

async function main() {
  const root = document.getElementById('app');
  const bridge = await connectBridge('pc');
  const core = await createSettingsCore(bridge);
  const snackbar = snackbarHost();
  const app = { bridge, core, snackbar, status: await bridge.call('runtime.status'), go };
  bridge.on('status', (s) => { app.status = s; renderStatus(); });

  const rail = h('nav', { class: 'rail', attrs: { 'aria-label': t('app.name') } });
  const topTitle = h('h1', { class: 'page-title' });
  const topSub = h('p', { class: 'page-sub' });
  const topActions = h('div', { class: 'topbar-actions' });
  const content = h('div', { class: 'content' });
  const main = h('main', { class: 'main' }, h('header', { class: 'topbar' }, h('div', { class: 'topbar-texts' }, topTitle, topSub), topActions), content);
  clear(root).append(rail, main, snackbar.el);
  root.removeAttribute('aria-busy');

  const statusText = h('span', { class: 'rail-status-text' });
  const statusChip = h('span', { class: 'state' });
  const navItems = new Map();
  function navItem(route, label, iconName, extra = {}) {
    const a = h('a', { class: `nav-item${extra.sub ? ' nav-sub' : ''}`, href: `#/${route}`, attrs: { title: label } },
      iconName ? icon(iconName, 22) : null, h('span', { class: 'nav-text', text: label }), extra.badge ? h('span', { class: 'nav-badge', text: extra.badge }) : null);
    navItems.set(route, a);
    return a;
  }
  append(rail, [
    h('div', { class: 'brand' }, h('div', { class: 'brand-mark', text: 'M' }), h('div', { class: 'brand-texts' }, h('span', { class: 'brand-name', text: t('app.name') }), h('span', { class: 'brand-sub', text: bridge.info.app_version }))),
    navItem('dashboard', t('nav.dashboard'), 'dashboard'),
    navItem('profiles', t('nav.profiles'), 'profiles'),
    h('div', { class: 'rail-group', text: t('nav.settingsGroups') }),
    core.schema.sections.map((s, i) => navItem(`settings/${s.id}`, s.title, i === 0 ? 'settings' : null, { sub: i > 0, badge: String(s.keys.length) })),
    h('div', { class: 'rail-group', text: t('nav.more') }),
    navItem('logs', t('nav.logs'), 'logs'),
    navItem('updates', t('nav.updates'), 'updates'),
    navItem('about', t('nav.about'), 'about'),
    h('div', { class: 'rail-foot' },
      h('div', { class: 'rail-status' }, statusChip, statusText),
      h('button', { class: 'nav-item', type: 'button', on: { click: toggleTheme }, attrs: { title: t('theme.toggle') } }, icon('theme', 22), h('span', { class: 'nav-text', text: t('theme.toggle') })),
      h('button', { class: 'nav-item', type: 'button', on: { click: () => root.classList.toggle('rail-collapsed') }, attrs: { title: t('nav.collapse') } }, icon('back', 22), h('span', { class: 'nav-text', text: t('nav.collapse') }))),
  ]);
  // the first settings entry keeps the gear; the others are indented sub-items
  const firstSettings = navItems.get(`settings/${core.schema.sections[0].id}`);
  if (firstSettings) firstSettings.classList.remove('nav-sub');

  function renderStatus() {
    const ps = Object.values(app.status.profiles || {});
    const running = ps.filter((p) => p.state === 'running').length;
    statusChip.className = `state state-${running ? 'running' : 'stopped'}`;
    statusChip.textContent = running ? t('state.running') : t('state.stopped');
    statusText.textContent = t('dash.runningOf', { running, total: ps.length });
  }
  renderStatus();

  let page = null;
  async function render() {
    const route = (location.hash.replace(/^#\/?/, '') || 'dashboard');
    const [name, arg] = route.split('/');
    if (page && page.destroy) page.destroy();
    for (const [r, a] of navItems) a.toggleAttribute('aria-current', false);
    const navKey = name === 'settings' ? `settings/${arg || core.schema.sections[0].id}` : name;
    const nav = navItems.get(navKey);
    if (nav) nav.setAttribute('aria-current', 'page');
    const make = { dashboard: dashboardPage, profiles: profilesPage, settings: settingsPage, logs: logsPage, updates: updatesPage, about: aboutPage }[name] || dashboardPage;
    page = await make(app, arg);
    topTitle.textContent = page.title;
    topSub.textContent = page.sub || '';
    clear(topActions).append(...(page.actions || []));
    clear(content).append(page.el);
    if (page.mounted) page.mounted();
    document.title = `${page.title} · ${t('app.name')}`;
  }
  function go(route) { if (location.hash === `#/${route}`) render(); else location.hash = `#/${route}`; }
  app.setHeader = (title, sub) => { topTitle.textContent = title; topSub.textContent = sub || ''; };
  window.addEventListener('hashchange', render);
  await render();
  window.__ready = true;
}

main().catch((e) => {
  console.error(e);
  document.body.append(h('pre', { class: 'fatal', text: t('common.error', { msg: e.message }) }));
});
