// «Account token» + «Account Tokens (multi-account)»: the ONE implementation used by each profile's
// settings (Android and PC), More → Profiles and Home (its «Add token» / «No token» lead here).
//
// The rule of the classic screens (the desktop editor shows stored[0] as the token and stored[1:] as
// «Additional Tokens»):
//   the bar holds the profile's MAIN token (account 1); the multi-account list holds its ALTS only,
//   in order (accounts 2..n). The main's own token is never also an alt.
// Both read the same ordered list from the engine (profiles.list → accounts, main first), so they
// cannot disagree after a save. Clearing the main makes the first alt the main (the engine's rule).
//
// Token text: a saved token is never in profiles.list. The bar shows dots + the last 4; the eye asks
// secrets.reveal (main only) on the user's tap. The value lives in this closure and in the bar while
// the group is open, and destroy() (page left / profile switched / re-render) drops it. Nothing here
// logs, notifies or throws with a token in the text; alts are shown masked only.
import { h, icon } from './dom.js';
import { t } from './strings.js';
import { dialog } from './widgets.js';

export const MASK = '••••••';
export function masked(last4) { return last4 ? `${MASK}${last4}` : MASK; }

/** Tokens pasted together: separated by spaces, commas or new lines; trimmed; empties dropped. */
export function splitTokens(text) { return String(text || '').split(/[\s,]+/).map((s) => s.trim()).filter(Boolean); }

/** Pure: what the group shows for a profile (no token text exists here, only {set, last4}). */
export function tokenView(profile) {
  const accounts = (profile && profile.accounts) || [];
  const main = accounts.find((a) => a.index === 1) || { index: 1, token: { set: false, last4: '' } };
  const alts = accounts.filter((a) => a.index > 1).map((a) => ({ index: a.index, set: !!(a.token && a.token.set), last4: (a.token && a.token.last4) || '', name: a.name || '' }));
  const mainSet = !!(main.token && main.token.set);
  const n = alts.length;
  return {
    mainSet,
    mainLast4: (main.token && main.token.last4) || '',
    // A Discord username detected at login (account.name) replaces the masked label; never shown with token text.
    barHint: mainSet ? (main.name || masked(main.token.last4)) : t('tokens.barHint'),
    alts: alts.map((a, i) => ({ ...a, n: i + 1, text: a.set ? (a.name || `${t('tokens.chip')} ${masked(a.last4).slice(-8)}`) : `${t('tokens.chip')} · ${t('tokens.notSet')}` })),
    summary: !mainSet ? t('tokens.summaryNone') : n === 1 ? t('tokens.summaryOne') : n ? t('tokens.summary', { total: n + 1, n }) : t('tokens.summaryMain'),
  };
}

/** Paste: the host's clipboard (Android), else the browser's (PC). */
async function readClipboard(bridge) {
  if (bridge.has && bridge.has('clipboard.read')) return String((await bridge.call('clipboard.read')).text || '');
  if (globalThis.navigator && navigator.clipboard && navigator.clipboard.readText) return navigator.clipboard.readText();
  throw new Error(t('tokens.noClipboard'));
}

const askConfirm = async ({ title, text, ok }) => !!(await dialog({
  title, body: [h('p', { class: 'dialog-text', text })],
  buttons: [{ label: t('common.cancel'), value: false }, { label: ok, danger: true, value: true }],
}));

/**
 * The group for one profile. deps: {bridge, notify(text), refresh(), confirm?(opts), clipboard?(),
 * importSecrets?()}. Returns {el, destroy(), focusBar()}.
 */
export function tokenBox(profile, deps) {
  const { bridge } = deps;
  const notify = deps.notify || (() => {});
  const refresh = deps.refresh || (async () => {});
  const confirm = deps.confirm || askConfirm;
  const clipboard = deps.clipboard || (() => readClipboard(bridge));
  const v = tokenView(profile);
  const pid = profile.id;
  let revealed = null;   // the main token, only after the eye was tapped
  let shown = false;
  let busy = false;
  // An error text from the engine never holds a token (ui_bridge.py); still, only its message is shown.
  const fail = (e) => notify(t('common.error', { msg: (e && e.message) || '' }));

  // ---- the bar (main token)
  const bar = h('input', {
    class: `token-input${v.mainSet ? ' is-masked' : ''}`, type: 'password',
    attrs: { placeholder: v.barHint, 'aria-label': t('tokens.title'), autocomplete: 'off', autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false', enterkeyhint: 'done', dir: 'ltr', 'data-lpignore': 'true' },
  });
  const eyeBtn = h('button', { class: 'icon-btn token-eye', type: 'button', attrs: { 'aria-label': t('tokens.show'), 'aria-pressed': 'false' }, on: { click: () => eye() } }, icon('eye', 22));
  const pasteBtn = h('button', { class: 'icon-btn token-paste', type: 'button', attrs: { 'aria-label': t('tokens.paste') }, on: { click: () => paste() } }, icon('paste', 22));
  const clearBtn = h('button', { class: 'icon-btn token-clear', type: 'button', attrs: { 'aria-label': t('tokens.clear') }, on: { click: () => clearMain() } }, icon('close', 22));
  bar.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); return commitMain(); } return undefined; });
  bar.addEventListener('change', () => commitMain());

  function setShown(on) {
    shown = on;
    bar.type = on ? 'text' : 'password';
    eyeBtn.setAttribute('aria-pressed', String(on));
    eyeBtn.setAttribute('aria-label', on ? t('tokens.hide') : t('tokens.show'));
    eyeBtn.replaceChildren && eyeBtn.replaceChildren(icon(on ? 'eyeOff' : 'eye', 22));
  }

  async function eye() {
    if (shown) { setShown(false); return; }
    if (!bar.value && v.mainSet && revealed === null) {
      try { revealed = String((await bridge.call('secrets.reveal', { profile_id: pid })).token || ''); } catch (e) { fail(e); return; }
      bar.value = revealed;
    }
    setShown(true);
  }

  async function commitMain() {
    let token = String(bar.value || '').trim();
    // The shown main was erased in the bar: that is a clear (it asks first).
    if (!token && revealed !== null && v.mainSet && !busy) return clearMain();
    if (!token || busy || (revealed !== null && token === revealed)) return false;
    busy = true;
    try {
      await bridge.call('secrets.set', { profile_id: pid, slot: 'main', index: 1, token });
      token = ''; bar.value = ''; revealed = null; setShown(false);
      notify(t('tokens.saved', { name: profile.name }));
      await refresh();
      return true;
    } catch (e) { fail(e); return false; } finally { token = ''; busy = false; }
  }

  async function paste() {
    let text = '';
    try { text = await clipboard(); } catch (e) { notify(t('tokens.noClipboard')); return; }
    const [first] = splitTokens(text);
    text = '';
    if (!first) { notify(t('tokens.clipboardEmpty')); return; }
    bar.value = first;
    await commitMain();
  }

  async function clearMain() {
    if (!v.mainSet) { bar.value = ''; revealed = null; setShown(false); return; }
    const ok = await confirm({ title: t('tokens.clearTitle'), text: v.alts.length ? t('tokens.clearWithAlts', { name: profile.name }) : t('tokens.clearBody', { name: profile.name }), ok: t('tokens.clearOk') });
    if (!ok) return;
    try {
      await bridge.call('secrets.remove', { profile_id: pid, index: 1 });
      bar.value = ''; revealed = null; setShown(false);
      notify(t('tokens.cleared', { name: profile.name }));
      await refresh();
    } catch (e) { fail(e); }
  }

  // ---- the multi-account list (alts)
  const adder = h('input', {
    class: 'field-input alt-input', type: 'text',
    attrs: { placeholder: t('tokens.addHint'), 'aria-label': t('tokens.addHint'), autocomplete: 'off', autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false', enterkeyhint: 'done', dir: 'ltr' },
  });
  // A single-line box drops new lines on paste; keep them as separators.
  adder.addEventListener('paste', (ev) => {
    const text = ev.clipboardData && ev.clipboardData.getData('text');
    if (!text || !/[\r\n]/.test(text)) return;
    ev.preventDefault();
    const start = adder.selectionStart ?? adder.value.length;
    const end = adder.selectionEnd ?? adder.value.length;
    adder.value = `${adder.value.slice(0, start)} ${splitTokens(text).join(' ')} ${adder.value.slice(end)}`.trim();
  });
  adder.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); return addAlts(); } return undefined; });
  const addBtn = h('button', { class: 'btn btn-run alt-add-btn', type: 'button', on: { click: () => addAlts() } }, icon('add', 18), h('span', { text: t('tokens.add') }));

  async function addAlts() {
    const tokens = splitTokens(adder.value);
    if (!tokens.length) { notify(t('tokens.addEmpty')); return false; }
    if (new Set(tokens).size !== tokens.length) { notify(t('tokens.pastedTwice')); return false; }
    if (!v.mainSet) { notify(t('tokens.mainFirst')); return false; }
    if (busy) return false;
    busy = true;
    try {
      const r = await bridge.call('secrets.add_alts', { profile_id: pid, tokens });
      adder.value = '';
      notify(r.added === 1 ? t('tokens.addedOne') : t('tokens.added', { n: r.added }));
      await refresh();
      return true;
    } catch (e) { fail(e); return false; } finally { tokens.length = 0; busy = false; }
  }

  async function removeAlt(a) {
    const ok = await confirm({ title: t('tokens.removeTitle'), text: t('tokens.removeBody', { n: a.n, name: profile.name }), ok: t('tokens.remove') });
    if (!ok) return;
    try {
      await bridge.call('secrets.remove', { profile_id: pid, index: a.index });
      notify(t('tokens.removed', { n: a.n }));
      await refresh();
    } catch (e) { fail(e); }
  }

  const chips = h('div', { class: 'alt-chips', attrs: { role: 'list', 'aria-label': t('tokens.multiTitle') } }, v.alts.map((a) => h('span', { class: 'alt-chip', attrs: { role: 'listitem' }, dataset: { index: a.index } },
    h('span', { class: 'alt-chip-text', text: a.text, attrs: { 'aria-label': `${t('dash.alt', { n: a.n })}: ${a.text}` } }),
    h('button', { class: 'alt-remove', type: 'button', text: t('tokens.remove'), attrs: { 'aria-label': `${t('tokens.remove')} ${t('dash.alt', { n: a.n })}` }, on: { click: () => removeAlt(a) } }))));

  // One card, two parts (as the classic screen: the token card, then the multi-account list under it).
  const el = h('section', { class: 'card token-group', id: deps.id || null, dataset: { profile: pid }, attrs: { 'aria-label': t('tokens.title') } },
    h('div', { class: 'token-card' },
      h('div', { class: 'token-head' }, h('h2', { text: t('tokens.title') }), h('span', { class: 'state token-badge', text: t('tokens.badge') })),
      h('p', { class: 'token-note', text: t('tokens.note') }),
      h('div', { class: 'token-bar' }, bar, eyeBtn, pasteBtn, clearBtn),
      deps.importSecrets ? h('button', { class: 'btn btn-text token-import', type: 'button', on: { click: deps.importSecrets } }, icon('download', 16), h('span', { text: t('io.importSecretsFile') })) : null),
    h('div', { class: 'alt-card', attrs: { role: 'group', 'aria-label': t('tokens.multiTitle') } },
      h('h3', { class: 'alt-title', text: t('tokens.multiTitle') }),
      h('p', { class: 'alt-help', text: t('tokens.multiHelp') }),
      h('div', { class: 'alt-box' },
        h('div', { class: 'alt-count', text: v.summary }),
        v.alts.length ? chips : null,
        h('div', { class: 'alt-add' }, adder, addBtn))));

  return {
    el,
    focusBar() { el.scrollIntoView && el.scrollIntoView({ block: 'start' }); bar.focus && bar.focus({ preventScroll: true }); },
    /** Leaving the page, switching profile or re-rendering: drop every token value held here. */
    /** True while the bar or the adder holds text the user typed (a re-render would drop it). */
    editing() { return (!!bar.value && bar.value !== revealed) || !!adder.value; },
    destroy() { revealed = null; bar.value = ''; adder.value = ''; setShown(false); },
    // for tests
    _parts: { bar, eyeBtn, pasteBtn, clearBtn, adder, addBtn, chips },
    _state: () => ({ revealed, shown }),
  };
}
