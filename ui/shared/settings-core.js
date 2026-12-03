// Settings logic shared by both interfaces: drafts per profile, save with merge, the control for each
// field kind, visible_when wiring and «Shown when …» text. Rows, sections and pages are per interface.
import { h } from './dom.js';
import { t } from './strings.js';
import { normalizeSchema, isVisible, dependentsMap, conditionsOf } from './model/schema.js';
import { Draft } from './model/draft.js';
import { switchControl, textField, jsonField, choiceControl, chipList } from './widgets.js';

const ACTIONS = {
  fast_setup_round: 'fast_setup_again',
  perk10_now_round: 'perk10_now',
};

export async function createSettingsCore(bridge) {
  const raw = await bridge.call('schema.get');
  const schema = normalizeSchema(raw);
  const deps = dependentsMap(schema.fields);
  const drafts = new Map();
  let profiles = await bridge.call('profiles.list');
  bridge.on('profiles', (list) => { profiles = list; });

  async function draftFor(id) {
    if (drafts.has(id)) return drafts.get(id);
    const p = await bridge.call('profile.get', { id });
    const d = new Draft(p, schema.fields);
    d.name = p.name;
    d.notes = p.notes || {};   // read-only facts from the engine (e.g. «Sent once (date)» for Fast setup)
    drafts.set(id, d);
    return d;
  }

  /** Sends only the patch; on a conflict reloads and re-applies the user's edits. */
  async function save(draft) {
    if (!draft.isDirty()) return { applied: 'none' };
    try {
      const res = await bridge.call('profile.save', draft.saveRequest());
      draft.committed(res.revision);
      return res;
    } catch (e) {
      if (e.code === 'conflict') {
        const pending = { ...draft.patch };
        const fresh = await bridge.call('profile.get', { id: draft.id });
        draft.stored = fresh.values; draft.revision = fresh.revision; draft.patch = {};
        for (const [k, v] of Object.entries(pending)) draft.set(k, v);
        e.reloaded = true;
      }
      throw e;
    }
  }

  /** Keys whose visibility may change when `key` changes (transitive). */
  function affected(key) {
    const out = new Set();
    const stack = [...(deps[key] || [])];
    while (stack.length) { const k = stack.pop(); if (out.has(k)) continue; out.add(k); stack.push(...(deps[k] || [])); }
    return out;
  }

  function visible(key, draft) { return isVisible(key, draft.values(), schema.fields); }

  function valueText(field, v) {
    if (field.kind === 'switch') return v ? t('settings.on') : t('settings.off');
    if (field.choices) return field.choices[v] ?? String(v);
    if (Array.isArray(v)) return v.length ? v.join(', ') : t('settings.empty');
    if (v === '' || v === undefined || v === null) return t('settings.empty');
    return typeof v === 'object' ? JSON.stringify(v) : String(v);
  }

  /** «Shown when «Auto give harem» is on and «Give when» is Pages». */
  function conditionText(field) {
    const parts = conditionsOf(field).map((c) => {
      const ctl = schema.fields[c.field];
      const name = ctl ? ctl.label : c.field;
      const wanted = Array.isArray(c.equals) ? c.equals : [c.equals];
      if (wanted.length === 1 && wanted[0] === true) return t('settings.condOn', { field: name });
      if (wanted.length === 1 && wanted[0] === false) return t('settings.condOff', { field: name });
      return t('settings.condIs', { field: name, value: wanted.map((w) => (ctl ? valueText(ctl, w) : String(w))).join(t('settings.condOr')) });
    });
    return parts.length ? t('settings.shownWhen', { cond: parts.join(t('settings.condJoin')) }) : '';
  }

  /**
   * The control for one field. Returns {el, set, toggle?, kind}. Every change goes to draft.set.
   * ctx: {snackbar, compact}
   */
  function control(field, draft, ctx = {}) {
    const v = draft.get(field.key);
    const label = field.label;
    switch (field.kind) {
      case 'switch': {
        const c = switchControl({ checked: !!v, label, onChange: (x) => draft.set(field.key, x) });
        return { ...c, kind: 'switch' };
      }
      case 'choice':
        return { ...choiceControl({ label, value: v, options: () => field.choiceOrder.map((k) => ({ value: k, label: field.choices[k] })), onChange: (x) => draft.set(field.key, x), startOpen: ctx.startOpen }), kind: 'choice' };
      case 'number':
      case 'text':
        return { ...textField({ field, value: v, label, onValue: (x, ok) => { draft.invalid = draft.invalid || {}; if (ok) { delete draft.invalid[field.key]; draft.set(field.key, x); } else { draft.invalid[field.key] = true; draft.emit(field.key); } } }), kind: field.kind };
      case 'list':
        return { ...chipList({ value: v, label, onValue: (x) => draft.set(field.key, x) }), kind: 'list' };
      case 'json':
        return { ...jsonField({ field, value: v, label, onValue: (x, ok) => { if (ok) draft.set(field.key, x); } }), kind: 'json' };
      case 'action': {
        const btn = h('button', {
          class: 'btn btn-tonal', type: 'button', text: field.label,
          on: { click: async () => {
            try { await bridge.call('profile.action', { id: draft.id, action: ACTIONS[field.key] || field.key }); ctx.snackbar && ctx.snackbar.show(t('settings.actionQueued')); }
            catch (e) { ctx.snackbar && ctx.snackbar.show(t('common.error', { msg: e.message })); }
          } },
        });
        const fact = field.key === 'fast_setup_round' && draft.notes ? draft.notes.fast_setup : '';
        return { el: btn, set: () => {}, kind: 'action', note: fact || '' };
      }
      default:
        return { el: h('span', { text: valueText(field, v) }), set: () => {}, kind: 'unknown' };
    }
  }

  return {
    schema, drafts, draftFor, save, affected, visible, valueText, conditionText, control,
    invalidCount: (draft) => Object.keys(draft.invalid || {}).length,
    get profiles() { return profiles; },
    refreshProfiles: async () => { profiles = await bridge.call('profiles.list'); return profiles; },
  };
}
