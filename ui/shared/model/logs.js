// Log entries: the bridge record {seq, ts, profile, account, level, feature, msg, detail?},
// the old one-line shape «YYYY-MM-DD HH:MM:SS | profile | KIND | message», filters and TXT export.

export const LEVELS = ['INFO', 'WARN', 'ERROR', 'DEBUG'];
export const OLD_KINDS = ['ROLL', 'CLAIM', 'KAKERA', 'GIVE', 'PERK', 'SIDE', 'SETUP', 'SPHERE', 'STATUS', 'SYSTEM', 'WARN', 'ERROR'];
// Same ids and order as mudae_core/logs.py FEATURES (the engine tags every line with one).
export const FEATURES = [
  'roll', 'claim', 'snipe.character', 'snipe.series', 'kakera.react', 'kakera.power', 'kakera.loot', 'kakera.farm',
  'spheres', 'spheres.oh', 'spheres.oc', 'spheres.oq', 'spheres.ot', 'perk10', 'fast_setup', 'key_limit', 'manual',
  'divorce', 'daily', 'main_alt', 'give', 'schedule', 'status', 'connection', 'updater', 'runtime',
];

const KIND_TO_FEATURE = {
  ROLL: 'roll', CLAIM: 'claim', KAKERA: 'kakera.react', GIVE: 'give', PERK: 'perk10', SIDE: 'main_alt',
  SETUP: 'fast_setup', SPHERE: 'spheres', STATUS: 'status', SYSTEM: 'runtime', WARN: 'runtime', ERROR: 'runtime',
};

const LINE_RE = /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| (.*?) \| ([A-Z]+) \| (.*)$/;
const LINE6_RE = /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| (.*?) \| (INFO|WARN|ERROR|DEBUG) \| ([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*) \| (.*)$/;

/** «Garden #2» -> account 2; «Garden (main)» -> 1; «Garden (alt 1)» -> 2 (mudae_core/logs.py split_account). */
function who(text) {
  const am = /^(.*?) #(\d+)$/.exec(text);
  if (am) return { profile: am[1], account: Number(am[2]) };
  const rm = /^(.*?) \((main|alt (\d+))\)$/.exec(text);
  if (rm) return { profile: rm[1], account: rm[3] ? Number(rm[3]) + 1 : 1 };
  return { profile: text, account: 1 };
}

/** A TXT line of either shape -> record (profile «Name #2» -> account 2). Returns null if it is neither. */
export function parseOldLine(line, seq = 0) {
  const n = LINE6_RE.exec(line);
  if (n) { const [, ts, w, level, feature, msg] = n; return { seq, ts, ...who(w), level, feature, msg }; }
  const m = LINE_RE.exec(line);
  if (!m) return null;
  const [, ts, w, kind, msg] = m;
  return {
    seq, ts, ...who(w),
    level: kind === 'ERROR' ? 'ERROR' : kind === 'WARN' ? 'WARN' : 'INFO',
    feature: KIND_TO_FEATURE[kind] || 'runtime', msg,
  };
}

export function matches(entry, f = {}) {
  if (f.profile && entry.profile !== f.profile) return false;
  if (f.account && entry.account !== Number(f.account)) return false;
  if (f.feature && !(entry.feature === f.feature || entry.feature.startsWith(f.feature + '.'))) return false;
  if (f.level && entry.level !== f.level) return false;
  if (f.search) {
    const q = f.search.toLowerCase();
    if (!entry.msg.toLowerCase().includes(q) && !(entry.detail || '').toLowerCase().includes(q)) return false;
  }
  return true;
}

export function accountName(entry) { return entry.account > 1 ? `${entry.profile} #${entry.account}` : entry.profile; }

/** One TXT line: the old 4 columns with the feature inserted, so « | » splitting still works. */
export function toTxtLine(e) {
  const detail = e.detail ? ` — ${String(e.detail).replace(/\s*\n\s*/g, ' / ')}` : '';
  return `${e.ts} | ${accountName(e)} | ${e.level} | ${e.feature} | ${e.msg}${detail}`;
}

export function toTxt(entries) { return entries.map(toTxtLine).join('\n') + (entries.length ? '\n' : ''); }
