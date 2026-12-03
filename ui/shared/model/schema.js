// Settings schema model: sections, order, visible_when, validation. Pure logic (no DOM), used by both UIs and the tests.

export const SECRET_KEYS = new Set(['token', 'tokens', 'additional_tokens']);

const SECTION_ORDER = [
  'Connection', 'Rolling', 'Claiming', 'Character Sniping', 'Kakera Reactions',
  'Kakera Loot', 'Wishlist and Farming', 'Spheres and Emoji', 'Timing and Humanization', 'Advanced',
];

export function sectionId(title) {
  return String(title).toLowerCase().replace(/&/g, 'and').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
}

/** «Rolling Enabled (Turn off to only snipe)» with no description -> label «Rolling Enabled», hint in the description. */
export function splitLabel(label, description) {
  const text = String(label || '');
  const m = text.match(/^(.{3,}?)\s*\(([^()]{6,})\)\s*$/);
  if (m && !String(description || '').trim()) return { label: m[1].trim(), description: m[2].trim() };
  return { label: text, description: String(description || '') };
}

/**
 * Accepts the generator's `{fields}` or the bridge's `{sections, fields}`.
 * Returns {sections:[{id,title,description,order,keys[]}], fields:{key:{...,key,sectionId}}, byKey}
 */
export function normalizeSchema(raw, sectionDescriptions = {}) {
  const rawFields = (raw && raw.fields) || {};
  const fields = {};
  for (const [key, entry] of Object.entries(rawFields)) {
    if (SECRET_KEYS.has(key)) continue;
    const { label, description } = splitLabel(entry.label || key, entry.description);
    const choiceOrder = entry.choices ? (entry.choice_order || Object.keys(entry.choices)) : null;
    fields[key] = {
      ...entry,
      key,
      label,
      description,
      section: entry.section || 'Advanced',
      sectionId: sectionId(entry.section || 'Advanced'),
      order: typeof entry.order === 'number' ? entry.order : 100,
      kind: fieldKind(entry),
      choiceOrder,
    };
  }
  const given = Array.isArray(raw && raw.sections) ? raw.sections : null;
  const titles = given ? given.map((s) => s.title) : [...new Set(Object.values(fields).map((f) => f.section))];
  const rank = (t) => { const i = SECTION_ORDER.indexOf(t); return i < 0 ? SECTION_ORDER.length : i; };
  const sections = titles
    .map((title, i) => {
      const g = given ? given[i] : null;
      return {
        id: sectionId(title),
        title,
        description: (g && g.description) || sectionDescriptions[title] || '',
        order: g && typeof g.order === 'number' ? g.order : rank(title),
        keys: [],
      };
    })
    .sort((a, b) => a.order - b.order || a.title.localeCompare(b.title));
  const byId = new Map(sections.map((s) => [s.id, s]));
  const sorted = Object.values(fields).sort((a, b) => a.order - b.order || a.label.localeCompare(b.label));
  for (const f of sorted) {
    let s = byId.get(f.sectionId);
    if (!s) { s = { id: f.sectionId, title: f.section, description: '', order: 99, keys: [] }; byId.set(s.id, s); sections.push(s); }
    s.keys.push(f.key);
  }
  for (const s of sections) s.keys = dependentsAfterControllers(s.keys, fields);
  return { sections: sections.filter((s) => s.keys.length), fields };
}

/** Keeps the order, but moves a field whose controller is in the same list directly under it. */
export function dependentsAfterControllers(keys, fields) {
  const inList = new Set(keys);
  const children = new Map();
  const roots = [];
  for (const k of keys) {
    const parent = conditionsOf(fields[k]).map((c) => c.field).find((p) => p !== k && inList.has(p));
    if (parent) { if (!children.has(parent)) children.set(parent, []); children.get(parent).push(k); } else roots.push(k);
  }
  const out = [];
  const seen = new Set();
  const visit = (k) => { if (seen.has(k)) return; seen.add(k); out.push(k); for (const c of children.get(k) || []) visit(c); };
  roots.forEach(visit);
  keys.forEach(visit); // anything left in a cycle keeps its place
  return out;
}

export function fieldKind(entry) {
  if (entry.widget === 'send_again' || entry.widget === 'request_now') return 'action';
  if (entry.choices) return 'choice';
  const t = entry.type || typeof entry.default;
  if (t === 'boolean') return 'switch';
  if (t === 'number') return 'number';
  if (t === 'json') return Array.isArray(entry.default) ? 'list' : 'json';
  return 'text';
}

/** One condition or a list (all must hold); «equals» is one value or a list (any of). */
export function conditionsOf(field) {
  const vw = field && field.visible_when;
  if (!vw) return [];
  return Array.isArray(vw) ? vw : [vw];
}

export function conditionHolds(cond, values) {
  const actual = values[cond.field];
  const wanted = Array.isArray(cond.equals) ? cond.equals : [cond.equals];
  return wanted.some((w) => w === actual);
}

/** Visible only when every condition holds AND every controlling field is itself visible (transitive). */
export function isVisible(key, values, fields, seen = new Set()) {
  const field = fields[key];
  if (!field) return false;
  if (seen.has(key)) return true; // a cycle: do not hide on our own account
  seen.add(key);
  for (const cond of conditionsOf(field)) {
    if (!conditionHolds(cond, values)) return false;
    if (fields[cond.field] && !isVisible(cond.field, values, fields, seen)) return false;
  }
  return true;
}

/** key -> [keys whose visible_when names it] */
export function dependentsMap(fields) {
  const map = {};
  for (const f of Object.values(fields)) {
    for (const c of conditionsOf(f)) (map[c.field] ||= []).push(f.key);
  }
  return map;
}

/** Turns the raw text of an input into a value, or an error key for the strings table. */
export function parseInput(field, text) {
  const kind = field.kind || fieldKind(field);
  const raw = String(text ?? '');
  if (kind === 'number') {
    const s = raw.trim();
    if (s === '') return { ok: false, error: 'validation.required' };
    if (!/^-?\d+(\.\d+)?$/.test(s)) return { ok: false, error: 'validation.number' };
    const n = Number(s);
    if (field.integer && !Number.isInteger(n)) return { ok: false, error: 'validation.integer' };
    if (typeof field.min === 'number' && n < field.min) return { ok: false, error: 'validation.min', params: { min: field.min } };
    if (typeof field.max === 'number' && n > field.max) return { ok: false, error: 'validation.max', params: { max: field.max } };
    return { ok: true, value: n };
  }
  if (kind === 'json') {
    if (raw.trim() === '') return { ok: true, value: Array.isArray(field.default) ? [] : {} };
    try { return { ok: true, value: JSON.parse(raw) }; } catch { return { ok: false, error: 'validation.json' }; }
  }
  return { ok: true, value: raw };
}

/** Simple ranked search over label, description, key and choice labels. */
export function searchFields(fields, query) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return [];
  const words = q.split(/\s+/);
  const out = [];
  for (const f of Object.values(fields)) {
    const hay = [f.label, f.description, f.key.replace(/_/g, ' '), ...(f.choices ? Object.values(f.choices) : [])].join(' \u0001 ').toLowerCase();
    if (!words.every((w) => hay.includes(w))) continue;
    const score = f.label.toLowerCase().includes(q) ? 0 : 1;
    out.push({ key: f.key, score });
  }
  return out.sort((a, b) => a.score - b.score).map((r) => r.key);
}
