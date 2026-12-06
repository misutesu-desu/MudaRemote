// Android Settings: profile chip (sheet picker) + search + section list; a section opens full screen and
// only its rows are built (lazy). Choices are collapsible rows; visible_when hides what the choice does not need.
import { h, icon, clear } from '../../shared/dom.js';
import { t } from '../../shared/strings.js';
import { searchFields, conditionsOf } from '../../shared/model/schema.js';
import { openSheet } from '../sheet.js';
import { tokenBox } from '../../shared/token-box.js';

export async function settingsPage(app, sectionArg) {
  const { core, bridge } = app;
  const { schema } = core;
  if (!app.settingsProfile || !core.profiles.some((p) => p.id === app.settingsProfile)) app.settingsProfile = (core.profiles[0] || {}).id;
  let draft = await core.draftFor(app.settingsProfile);
  const section = sectionArg ? schema.sections.find((s) => s.id === sectionArg) : null;
  let query = section ? '' : (app.settingsQuery || '');

  const el = h('div');
  const body = h('div');
  const rows = new Map();
  const saveText = h('span', { class: 'savebar-text' });
  const saveBtn = h('button', { class: 'btn btn-filled', type: 'button', text: t('settings.save'), on: { click: () => save() } });
  const savebar = h('div', { class: 'savebar', hidden: true }, saveText,
    h('button', { class: 'btn btn-outlined', type: 'button', text: t('settings.discard'), on: { click: () => { draft.discard(); renderBody(); } } }), saveBtn);
  let offDraft = draft.on(onDraftChange);

  const chipText = h('span');
  const profileChip = h('button', { class: 'profile-chip', type: 'button', attrs: { 'aria-haspopup': 'dialog', 'aria-label': t('settings.profile') }, on: { click: pickProfile } }, chipText, icon('expand', 18));
  function syncChip() { const p = core.profiles.find((x) => x.id === app.settingsProfile); chipText.textContent = p ? p.name : ''; }
  syncChip();

  async function pickProfile() {
    const id = await openSheet({ title: t('settings.profile'), content: (close) => core.profiles.map((p) => h('button', {
      class: 'choice-option', type: 'button', attrs: { role: 'radio', 'aria-checked': String(p.id === app.settingsProfile) }, on: { click: () => close(p.id) },
    }, h('span', { class: 'choice-dot' }), h('span', { text: p.name }))) });
    if (!id || id === app.settingsProfile) return;
    app.settingsProfile = id;
    offDraft();
    draft = await core.draftFor(id);
    offDraft = draft.on(onDraftChange);
    syncChip();
    renderTokens();
    renderBody();
  }

  // «Account token» (the main's bar) and «Account Tokens (multi-account)» (its alts) first, as on the
  // classic screen. One shared component (ui/shared/token-box.js); it saves on each action.
  const tokenHost = h('div', { class: 'token-host' });
  let box = null;
  const importSecrets = bridge.has('secrets.import') ? async () => {
    try {
      const r = await bridge.call('secrets.import');
      if (r.cancelled) return;
      app.snackbar.show(t('io.secretsImported', { n: r.imported }) + (r.encrypted_skipped ? ` · ${t('io.secretsSkipped', { n: r.encrypted_skipped })}` : ''));
      await core.refreshProfiles(); renderTokens();
    } catch (e) { app.snackbar.show(t('common.error', { msg: e.message })); }
  } : null;
  function renderTokens() {
    if (box) { box.destroy(); box = null; }
    clear(tokenHost);
    const p = core.profiles.find((x) => x.id === app.settingsProfile);
    if (!p || section) return;
    box = tokenBox(p, { bridge, id: 'account-token', importSecrets, notify: (m) => app.snackbar.show(m), refresh: async () => { await core.refreshProfiles(); renderTokens(); } });
    tokenHost.append(box.el,
      h('div', { class: 'list' }, h('button', { class: 'list-item', type: 'button', on: { click: () => app.go('more/profiles') } },
        h('span', { class: 'list-icon' }, icon('profiles')),
        h('span', {}, h('div', { class: 'list-title', text: t('settings.manageProfiles') }), h('div', { class: 'list-sub', text: t('settings.manageProfilesSub') })),
        icon('chevron', 20))));
  }
  const offProfiles = bridge.on('profiles', () => { syncChip(); if (!(box && box.editing())) renderTokens(); });

  function rowFor(field, inSearch) {
    const ctl = core.control(field, draft, { snackbar: app.snackbar });
    const pill = h('span', { class: 'changed-pill', text: t('settings.changed'), hidden: !draft.isDirty(field.key) });
    const visible = core.visible(field.key, draft);
    const cond = conditionsOf(field).length ? core.conditionText(field) : '';
    const desc = field.description ? h('div', { class: 'row-desc', text: field.description }) : null;
    const note = (ctl.note || (inSearch && !visible && cond)) ? h('div', { class: 'row-note', text: ctl.note || cond }) : null;
    let row;
    if (ctl.kind === 'choice') {
      ctl.el.querySelector('.choice-label').append(pill);
      row = h('div', { class: 'row is-choice' }, ctl.el, desc, note);
    } else {
      // phones: everything but a switch or a short number stacks under its label, full width
      const stack = !(ctl.kind === 'switch' || ctl.kind === 'number');
      const texts = h('div', { class: 'row-texts' }, h('div', { class: 'row-label' }, h('span', { text: field.label }), pill), desc, note);
      row = h('div', { class: `row${stack ? ' stack' : ''}${ctl.kind === 'switch' ? ' is-switch' : ''}` }, texts, h('div', { class: 'row-control' }, ctl.el));
      if (ctl.kind === 'switch') row.addEventListener('click', (ev) => { if (!ev.target.closest('button, input')) ctl.toggle(); });
    }
    if (conditionsOf(field).length) row.classList.add('dependent');
    if (inSearch && !visible) row.classList.add('is-hidden-match');
    if (!inSearch) row.hidden = !visible;
    rows.set(field.key, { row, ctl, pill });
    return row;
  }

  function renderBody() {
    clear(body);
    rows.clear();
    if (section) {
      body.append(h('p', { class: 'sec-intro', text: section.description }));
      const list = h('div', { class: 'rows' });
      for (const key of section.keys) list.append(rowFor(schema.fields[key], false));
      body.append(list);
    } else if (query.trim()) {
      const keys = searchFields(schema.fields, query);
      const list = h('div', { class: 'rows' });
      let last = null;
      for (const key of schema.sections.flatMap((s) => s.keys.filter((k) => keys.includes(k))).slice(0, 150)) {
        const f = schema.fields[key];
        if (f.section !== last) { list.append(h('h3', { class: 'result-group', text: f.section })); last = f.section; }
        list.append(rowFor(f, true));
      }
      body.append(h('p', { class: 'sec-intro', text: keys.length ? t('settings.searchResults', { n: keys.length }) : t('settings.noResults', { q: query }) }), list);
    } else {
      body.append(h('div', { class: 'sec-list' }, schema.sections.map((s) => h('button', { class: 'sec-item', type: 'button', on: { click: () => app.go(`settings/${s.id}`) } },
        h('span', { class: 'sec-icon', text: s.title.slice(0, 1) }),
        h('span', {}, h('div', { class: 'sec-title', text: s.title }), s.description ? h('div', { class: 'sec-desc', text: s.description }) : null),
        h('span', { class: 'sec-count' }, String(s.keys.length), icon('chevron', 20))))));
    }
    syncSavebar();
  }

  function onDraftChange(key) {
    if (key === null) { for (const [k, r] of rows) r.pill.hidden = !draft.isDirty(k); syncSavebar(); return; }
    const r = rows.get(key);
    if (r) r.pill.hidden = !draft.isDirty(key);
    if (section) for (const k of core.affected(key)) { const d = rows.get(k); if (d) d.row.hidden = !core.visible(k, draft); }
    syncSavebar();
  }
  function syncSavebar() {
    const n = draft.dirtyKeys.length;
    const bad = core.invalidCount(draft);
    savebar.hidden = n === 0 && bad === 0;
    saveText.textContent = (n === 1 ? t('settings.unsavedOne') : t('settings.unsaved', { n })) + (bad ? ` · ${t('settings.toFix', { n: bad })}` : '');
    saveBtn.disabled = bad > 0;
  }
  async function save() {
    if (draft.invalid && Object.keys(draft.invalid).length) { app.snackbar.show(t('settings.fixErrors')); return; }
    saveBtn.disabled = true;
    try { const res = await core.save(draft); app.snackbar.show(t(res.applied === 'live' ? 'settings.savedLive' : 'settings.saved', { name: draft.name })); }
    catch (e) { app.snackbar.show(e.reloaded ? t('settings.conflict') : t('settings.saveFailed', { msg: e.message })); renderBody(); }
    finally { saveBtn.disabled = false; }
  }

  let timer = 0;
  if (!section) {
    const input = h('input', { type: 'search', attrs: { placeholder: t('settings.search'), 'aria-label': t('settings.search'), autocomplete: 'off', enterkeyhint: 'search', dir: 'auto' } });
    input.value = query;
    const clearBtn = h('button', { class: 'icon-btn', type: 'button', hidden: !query, attrs: { 'aria-label': t('common.close') }, on: { click: () => { input.value = ''; setQ(''); } } }, icon('close', 20));
    function setQ(q) { query = q; app.settingsQuery = q; clearBtn.hidden = !q; tokenHost.hidden = !!q.trim(); renderBody(); const host = el.closest('.page'); if (host) host.scrollTop = 0; }
    input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => setQ(input.value), 150); });
    el.append(tokenHost, h('label', { class: 'searchbar' }, icon('search', 22), input, clearBtn));
    tokenHost.hidden = !!query.trim();
  }
  el.append(body, savebar);
  renderTokens();
  renderBody();
  return {
    el,
    title: section ? section.title : t('settings.title'),
    back: section ? 'settings' : null,
    actions: [profileChip],
    destroy() { clearTimeout(timer); offDraft(); offProfiles(); if (box) { box.destroy(); box = null; } },
    mounted() {
      if (!app.focusTokens) return;
      app.focusTokens = false;
      if (box) box.focusBar();
    },
  };
}
