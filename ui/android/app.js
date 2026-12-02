// Android shell: top app bar per page, full-screen pages, bottom navigation (Home, Settings, Logs, More).
// Runs in the app's WebView; the service, keep-alive, updater and vault stay native (W1).
import { h, icon, clear, append } from '../shared/dom.js';
import { t } from '../shared/strings.js';
import { connectBridge } from '../shared/bridge.js';
import { initTheme } from '../shared/theme.js';
import { snackbarHost } from '../shared/widgets.js';
import { createSettingsCore } from '../shared/settings-core.js';
import { closeSheet } from './sheet.js';
import { createInsets } from './insets.js';
import { countOverflow, measureTextScale } from './layout-check.js';
import { homePage } from './pages/home.js';
import { settingsPage } from './pages/settings.js';
import { logsPage } from './pages/logs.js';
import { morePage, profilesPage, keepRunningPage, updatesPage, aboutPage, ioPage } from './pages/more.js';

initTheme();
// Safe bars from the first paint on a phone; the host's real sizes replace them when they arrive.
const insets = createInsets(document.documentElement.style, { host: !!window.MudaBridge && !new URLSearchParams(location.search).has('fake') });

const TABS = [
  { route: 'home', label: 'nav.home', icon: 'dashboard' },
  { route: 'settings', label: 'nav.settings', icon: 'settings' },
  { route: 'logs', label: 'nav.logs', icon: 'logs' },
  { route: 'more', label: 'nav.more', icon: 'more' },
];

async function main() {
  const root = document.getElementById('app');
  const bridge = await connectBridge('android');
  const core = await createSettingsCore(bridge);
  const snackbar = snackbarHost();
  const app = { bridge, core, snackbar, status: await bridge.call('runtime.status'), go, textScale: 1 };
  bridge.on('status', (s) => { app.status = s; });
  // Host (Android) extras: the theme of the system bars, clipboard (the bar sizes: after the shell is built).
  app.copy = async (text) => {
    if (bridge.has('clipboard.write')) await bridge.call('clipboard.write', { text });
    else await navigator.clipboard.writeText(text);
  };
  app.syncSystemBars = () => { if (bridge.has('app.theme')) bridge.call('app.theme', { dark: document.documentElement.dataset.theme !== 'light' }).catch(() => {}); };
  app.syncSystemBars();
  bridge.on('updates', (u) => {
    if (u && u.phase === 'offer' && u.offer && !app.offerShown) { app.offerShown = true; snackbar.show(t('updates.offer', { v: u.offer.version })); }
  });

  const backBtn = h('button', { class: 'icon-btn', type: 'button', attrs: { 'aria-label': t('settings.back') }, on: { click: () => goBack() } }, icon('back'));
  const title = h('h1', { class: 'appbar-title' });
  const actions = h('div', { class: 'appbar-actions', style: { display: 'flex' } });
  const appbar = h('header', { class: 'appbar' }, backBtn, title, actions);
  const pageHost = h('main', { class: 'page' });
  const nav = h('nav', { class: 'navbar', attrs: { 'aria-label': t('app.name') } });
  const navBtns = TABS.map((tab) => {
    const b = h('button', { class: 'nav-btn', type: 'button', on: { click: () => go(tab.route) } }, h('span', { class: 'nav-pill' }, icon(tab.icon)), h('span', { text: t(tab.label) }));
    nav.append(b);
    return b;
  });
  clear(root).append(appbar, pageHost, nav, snackbar.el);
  root.removeAttribute('aria-busy');
  app.textScale = measureTextScale();   // the phone's font size (log rows are sized from it)
  // System bar sizes as CSS lengths: every «insets» event (the last one is replayed to a late
  // subscriber), and asked once more, so neither an early nor a missing event leaves the page under the bars.
  let layoutQueued = false;
  function reportLayout() {
    if (!bridge.has('app.layout') || layoutQueued) return;
    layoutQueued = true;
    requestAnimationFrame(() => requestAnimationFrame(() => {
      layoutQueued = false;
      bridge.call('app.layout', {
        route: location.hash.replace(/^#\/?/, '') || 'home',
        titleTop: title.getBoundingClientRect().top,
        tabBottom: navBtns[0].getBoundingClientRect().bottom,
        insets: insets.source,
        overflow: countOverflow(root).count,
      }).catch(() => {});
    }));
  }
  bridge.on('insets', (i) => { if (insets.apply(i)) reportLayout(); });
  if (bridge.has('app.insets')) bridge.call('app.insets').then((i) => { if (insets.apply(i)) reportLayout(); }).catch(() => {});
  pageHost.addEventListener('scroll', () => appbar.classList.toggle('scrolled', pageHost.scrollTop > 4), { passive: true });

  let page = null;
  let parent = null;
  async function render() {
    closeSheet();
    const route = location.hash.replace(/^#\/?/, '') || 'home';
    const [name, arg] = route.split('/');
    if (page && page.destroy) page.destroy();
    TABS.forEach((tab, i) => {
      if (tab.route === name || (tab.route === 'home' && !TABS.some((x) => x.route === name))) navBtns[i].setAttribute('aria-current', 'page');
      else navBtns[i].removeAttribute('aria-current');
    });
    let make;
    if (name === 'settings') make = settingsPage;
    else if (name === 'logs') make = logsPage;
    else if (name === 'more') make = { profiles: profilesPage, keep: keepRunningPage, updates: updatesPage, about: aboutPage, io: ioPage }[arg] || morePage;
    else make = homePage;
    page = await make(app, arg);
    parent = page.back || null;
    backBtn.hidden = !parent;
    title.textContent = page.title || '';
    append(clear(actions), page.actions || []);
    pageHost.className = `page${page.flush ? ' flush' : ''}`;
    clear(pageHost).append(page.el);
    pageHost.scrollTop = 0;
    appbar.classList.remove('scrolled');
    if (page.mounted) page.mounted();
    reportLayout();
  }
  function go(route) { if (location.hash === `#/${route}`) render(); else location.hash = `#/${route}`; }
  function goBack() { if (closeSheet()) return true; if (parent) { go(parent); return true; } return false; }
  // The host calls this for the system Back button; false means «let Android handle it».
  window.mudaBack = goBack;
  // Android's Back button arrives as an event; with nothing to close the app is left.
  bridge.on('back', () => {
    const dlg = document.querySelector('.scrim:not(.sheet-scrim)');
    if (dlg) { document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })); return; }  // a dialog closes on Escape
    if (goBack()) return;
    if ((location.hash.replace(/^#\/?/, '').split('/')[0] || 'home') !== 'home') { go('home'); return; }
    if (bridge.has('app.exit')) bridge.call('app.exit').catch(() => {});
  });
  app.setTitle = (s) => { title.textContent = s; };
  app.setBack = (r) => { parent = r; backBtn.hidden = !r; };
  window.addEventListener('hashchange', render);
  await render();
  window.__ready = true;
}

main().catch((e) => {
  console.error(e);
  document.body.append(h('pre', { text: t('common.error', { msg: e.message }) }));
});
