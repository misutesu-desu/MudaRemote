// PC Settings: one rail entry per section; fields | details pane; search across all sections;
// collapsible choices; visible_when shows only what the current choice needs; save sends the patch only.
import { h, icon, clear, append } from '../../shared/dom.js';
import { t } from '../../shared/strings.js';
import { searchFields, conditionsOf } from '../../shared/model/schema.js';
import { menuButton } from '../menu.js';
import { tokenBox } from '../../shared/token-box.js';

export async function settingsPage(app, sectionArg) {
  const { core, bridge } = app;
  const { schema } = core;
  const section = schema.sections.find((s) => s.id === sectionArg) || schema.sections[0];
  if (!app.settingsProfile || !core.profiles.some((p) => p.id === app.settingsProfile)) app.settingsProfile = (core.profiles[0] || {}).id;
  let draft = await core.draftFor(app.settingsProfile);
  let query = app.settingsQuery || '';

  const fieldsEl = h('div', { class: 'fields' });
  const detailsEl = h('aside', { class: 'pane pane-side', attrs: { 'aria-label': t('settings.details') } });
  const mainPane = h('div', { class: 'pane pane-main' });
  const saveText = h('span', { class: 'savebar-text' });
  const saveBtn = h('button', { class: 'btn btn-filled', type: 'button', text: t('settings.save'), on: { click: () => save() } });
  const discardBtn = h('button', { class: 'btn btn-outlined', type: 'button', text: t('settings.discard'), on: { click: () => { draft.discard(); renderRows(); } } });
  const savebar = h('div', { class: 'savebar', hidden: true }, saveText, discardBtn, saveBtn);
  // «Account token» (the main's bar) and «Account Tokens (multi-account)» (its alts) at the top of the
  // profile's settings (first section), as on the classic screen. Shared: ui/shared/token-box.js.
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
    tokenHost.hidden = !p || !!query.trim() || section !== schema.sections[0];
    if (tokenHost.hidden) return;
    box = tokenBox(p, { bridge, id: 'account-token', importSecrets, notify: (m) => app.snackbar.show(m), refresh: async () => { await core.refreshProfiles(); renderTokens(); } });
    tokenHost.append(box.el);
  }
  const offProfiles = bridge.on('profiles', () => { if (!(box && box.editing())) renderTokens(); });
  mainPane.append(tokenHost, fieldsEl, savebar);
  const el = h('div', { class: 'panes' }, mainPane, detailsEl);

  const rows = new Map(); // key -> {row, ctl, pill}
  let focusedKey = null;
  let offDraft = null;
  let alive = true;

  function rowFor(field, inSearch) {
    const ctl = core.control(field, draft, { snackbar: app.snackbar });
    const pill = h('span', { class: 'changed-pill', text: t('settings.changed'), hidden: !draft.isDirty(field.key) });
    const visible = core.visible(field.key, draft);
    const cond = conditionsOf(field).length ? core.conditionText(field) : '';
    const desc = field.description ? h('div', { class: 'row-desc', text: field.description }) : null;
    const note = (ctl.note || (inSearch && !visible && cond)) ? h('div', { class: 'row-note', text: ctl.note || cond }) : null;
    let row;
    if (ctl.kind === 'choice') {
      // the choice row is the collapsible itself; the Changed pill sits beside the label
      ctl.el.querySelector('.choice-label').append(' ', pill);
      row = h('div', { class: 'row is-choice' }, ctl.el, desc, note);
    } else {
      const label = h('div', { class: 'row-label' }, h('span', { text: field.label }), pill);
      const texts = h('div', { class: 'row-texts' }, label, desc, note);
      const full = ctl.kind === 'list' || ctl.kind === 'json';
      row = h('div', { class: `row${full ? ' full' : ''}${ctl.kind === 'switch' ? ' is-switch' : ''}` }, texts, h('div', { class: 'row-control' }, ctl.el));
      if (ctl.kind === 'switch') row.addEventListener('click', (ev) => { if (!ev.target.closest('button, input, a')) ctl.toggle(); });
    }
    if (conditionsOf(field).length) row.classList.add('dependent');
    row.dataset.key = field.key;
    if (inSearch && !visible) row.classList.add('is-hidden-match');
    if (!inSearch) row.hidden = !visible;
    row.addEventListener('focusin', () => focus(field.key));
    row.addEventListener('pointerenter', () => { if (!focusedKey) showDetails(field.key); });
    rows.set(field.key, { row, ctl, pill });
    return row;
  }

  function renderRows() {
    if (!alive) return;
    clear(fieldsEl);
    rows.clear();
    if (query.trim()) {
      const keys = searchFields(schema.fields, query);
      app.setHeader(t('settings.title'), keys.length ? t('settings.searchResults', { n: keys.length }) : t('settings.noResults', { q: query }));
      let last = null;
      const ordered = schema.sections.flatMap((s) => s.keys.filter((k) => keys.includes(k)));
      for (const key of ordered.slice(0, 250)) {
        const f = schema.fields[key];
        if (f.section !== last) { fieldsEl.append(h('h3', { class: 'result-group', text: f.section })); last = f.section; }
        fieldsEl.append(rowFor(f, true));
      }
      if (!keys.length) fieldsEl.append(h('p', { class: 'pane-empty', text: t('settings.noResults', { q: query }) }));
    } else {
      app.setHeader(section.title, section.description || t('settings.count', { n: section.keys.length }));
      for (const key of section.keys) fieldsEl.append(rowFor(schema.fields[key], false));
    }
    syncSavebar();
    showDetails(focusedKey);
    renderTokens();
  }

  function onDraftChange(key) {
    if (key === null) { for (const [k, r] of rows) r.pill.hidden = !draft.isDirty(k); syncSavebar(); return; }
    const r = rows.get(key);
    if (r) r.pill.hidden = !draft.isDirty(key);
    if (!query.trim()) for (const k of core.affected(key)) { const d = rows.get(k); if (d) d.row.hidden = !core.visible(k, draft); }
    syncSavebar();
    if (focusedKey) showDetails(focusedKey);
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
    try {
      const res = await core.save(draft);
      app.snackbar.show(t(res.applied === 'live' ? 'settings.savedLive' : 'settings.saved', { name: draft.name }));
    } catch (e) {
      app.snackbar.show(e.reloaded ? t('settings.conflict') : t('settings.saveFailed', { msg: e.message }));
      renderRows();
    } finally { saveBtn.disabled = false; }
  }

  function focus(key) {
    if (focusedKey === key) return;
    const prev = rows.get(focusedKey);
    if (prev) prev.row.classList.remove('focused');
    focusedKey = key;
    const r = rows.get(key);
    if (r) r.row.classList.add('focused');
    showDetails(key);
  }

  function showDetails(key) {
    clear(detailsEl);
    detailsEl.append(h('h2', { class: 'pane-title', text: t('settings.details') }));
    const f = key && schema.fields[key];
    if (!f) { detailsEl.append(h('p', { class: 'pane-empty', text: t('settings.detailsEmpty') })); return; }
    const dependents = Object.values(schema.fields).filter((x) => conditionsOf(x).some((c) => c.field === key));
    append(detailsEl, [
      h('h3', { class: 'section-label', text: f.label, style: { 'margin-block-start': '0' } }),
      f.description ? h('p', { class: 'details-desc', text: f.description }) : null,
      h('dl', { class: 'kv' },
        h('dt', { text: t('settings.current') }), h('dd', { text: core.valueText(f, draft.get(key)) }),
        h('dt', { text: t('settings.default') }), h('dd', { text: core.valueText(f, f.default) }),
        h('dt', { text: t('settings.key') }), h('dd', {}, h('code', { text: key })),
        conditionsOf(f).length ? [h('dt', { text: t('settings.visibility') }), h('dd', { text: core.conditionText(f) })] : null),
      dependents.length ? [h('div', { class: 'hint', text: t('settings.controls') }), h('ul', { class: 'dep-list' }, dependents.map((d) => h('li', { text: d.label })))] : null,
      f.kind === 'action' ? null : h('div', { class: 'btn-row', style: { '--n': '2', 'margin-block-start': '24px' } },
        h('button', { class: 'btn btn-tonal', type: 'button', text: t('settings.undo'), disabled: !draft.isDirty(key), on: { click: () => { draft.reset(key); const r = rows.get(key); if (r) r.ctl.set(draft.get(key)); } } }),
        h('button', { class: 'btn btn-outlined', type: 'button', text: t('settings.resetDefault'), on: { click: () => { draft.set(key, f.default); const r = rows.get(key); if (r) r.ctl.set(draft.get(key)); } } })),
    ]);
  }

  async function switchProfile(id) {
    app.settingsProfile = id;
    if (offDraft) offDraft();
    draft = await core.draftFor(id);
    offDraft = draft.on(onDraftChange);
    renderRows();
  }

  const profileMenu = menuButton({ label: t('settings.profile'), value: app.settingsProfile, options: () => core.profiles.map((p) => ({ value: p.id, label: p.name })), onChange: switchProfile });
  const searchInput = h('input', { type: 'search', attrs: { placeholder: t('settings.search'), 'aria-label': t('settings.search'), autocomplete: 'off', dir: 'auto' } });
  searchInput.value = query;
  const clearBtn = h('button', { class: 'icon-btn', type: 'button', hidden: !query, attrs: { 'aria-label': t('common.close') }, on: { click: () => { searchInput.value = ''; setQuery(''); searchInput.focus(); } } }, icon('close', 18));
  let qTimer = 0;
  function setQuery(q) { query = q; app.settingsQuery = q; clearBtn.hidden = !q; renderRows(); mainPane.scrollTop = 0; }
  searchInput.addEventListener('input', () => { clearTimeout(qTimer); qTimer = setTimeout(() => setQuery(searchInput.value), 120); });
  const search = h('label', { class: 'search' }, icon('search', 20), searchInput, clearBtn);
  const onKey = (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') { ev.preventDefault(); save(); }
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'f') { ev.preventDefault(); searchInput.focus(); searchInput.select(); }
  };
  document.addEventListener('keydown', onKey);

  offDraft = draft.on(onDraftChange);
  renderRows();
  return {
    el, title: section.title, sub: section.description, actions: [profileMenu.el, search],
    destroy() { alive = false; clearTimeout(qTimer); if (offDraft) offDraft(); offProfiles(); document.removeEventListener('keydown', onKey); if (box) { box.destroy(); box = null; } },
    mounted() {
      app.setHeader(query.trim() ? t('settings.title') : section.title, query.trim() ? '' : section.description); if (query) renderRows();
      if (app.focusTokens) { app.focusTokens = false; if (box) box.focusBar(); }
    },
  };
}
