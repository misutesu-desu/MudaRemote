// A profile draft: stored values + the user's pending patch. Save sends ONLY the patch;
// the engine merges it into what it stored, so sections that were never opened keep their values.

export class Draft {
  constructor(profile, fields) {
    this.id = profile.id;
    this.revision = profile.revision;
    this.stored = { ...(profile.values || {}) };
    this.fields = fields;
    this.patch = {};
    this.listeners = new Set();
  }

  /** Effective value: patch, else stored, else the schema default. */
  get(key) {
    if (Object.prototype.hasOwnProperty.call(this.patch, key)) return this.patch[key];
    if (Object.prototype.hasOwnProperty.call(this.stored, key)) return this.stored[key];
    const f = this.fields[key];
    return f ? clone(f.default) : undefined;
  }

  /** Every effective value (used for visible_when). */
  values() {
    const out = {};
    for (const key of Object.keys(this.fields)) out[key] = this.get(key);
    return Object.assign(out, this.stored, this.patch);
  }

  set(key, value) {
    const base = Object.prototype.hasOwnProperty.call(this.stored, key) ? this.stored[key] : (this.fields[key] || {}).default;
    if (same(base, value)) delete this.patch[key];
    else this.patch[key] = clone(value);
    this.emit(key);
  }

  reset(key) { delete this.patch[key]; this.emit(key); }

  discard() { const keys = Object.keys(this.patch); this.patch = {}; this.invalid = {}; keys.forEach((k) => this.emit(k)); this.emit(null); }

  get dirtyKeys() { return Object.keys(this.patch); }

  isDirty(key) { return key === undefined ? this.dirtyKeys.length > 0 : Object.prototype.hasOwnProperty.call(this.patch, key); }

  /** The save request body (bridge `profile.save`). */
  saveRequest() { return { id: this.id, revision: this.revision, patch: clone(this.patch), unset: [] }; }

  /** After a successful save. */
  committed(revision) {
    Object.assign(this.stored, this.patch);
    this.patch = {};
    this.revision = revision;
    this.emit(null);
  }

  on(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }

  emit(key) { for (const fn of this.listeners) fn(key, this); }
}

/** The engine-side merge (the fake bridge uses it; mudae_core/ui_bridge.py does the same): stored ∪ patch − unset. */
export function mergeSave(stored, patch, unset = []) {
  const out = { ...stored };
  for (const [k, v] of Object.entries(patch || {})) out[k] = clone(v);
  for (const k of unset || []) delete out[k];
  return out;
}

export function same(a, b) {
  if (a === b) return true;
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false;
  return JSON.stringify(a) === JSON.stringify(b);
}

export function clone(v) { return v === undefined ? undefined : (typeof v === 'object' && v !== null ? JSON.parse(JSON.stringify(v)) : v); }
