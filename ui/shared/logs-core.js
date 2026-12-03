// Log data shared by both interfaces: loads, follows `log` events, filters, copy and TXT export.
import { matches, toTxt, accountName, FEATURES, LEVELS } from './model/logs.js';

const MAX_LINES = 100000;

export async function createLogsCore(bridge) {
  const first = await bridge.call('logs.query', { limit: MAX_LINES });
  let all = first.lines;
  let filtered = all;
  let filters = {};
  const listeners = new Set();

  function apply() {
    const active = Object.values(filters).some(Boolean);
    filtered = active ? all.filter((e) => matches(e, filters)) : all;
    for (const fn of listeners) fn({ reset: true });
  }
  bridge.on('log', ({ lines }) => {
    if (!lines || !lines.length) return;
    all = all.concat(lines);
    if (all.length > MAX_LINES) all = all.slice(-MAX_LINES);
    const active = Object.values(filters).some(Boolean);
    filtered = active ? filtered.concat(lines.filter((e) => matches(e, filters))) : all;
    for (const fn of listeners) fn({ appended: true });
  });

  return {
    get all() { return all; },
    get filtered() { return filtered; },
    get filters() { return { ...filters }; },
    setFilters(next) { filters = { ...next }; for (const k of Object.keys(filters)) if (!filters[k]) delete filters[k]; apply(); },
    on(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    accounts() {
      const seen = new Map();
      for (const e of all) { const k = `${e.profile}\u0001${e.account}`; if (!seen.has(k)) seen.set(k, { profile: e.profile, account: e.account, label: accountName(e) }); }
      return [...seen.values()].sort((a, b) => a.label.localeCompare(b.label));
    },
    features: () => FEATURES.filter((f) => all.some((e) => e.feature === f)),
    levels: () => LEVELS.filter((l) => all.some((e) => e.level === l)),
    text: () => toTxt(filtered),
    async clear() { await bridge.call('logs.clear'); all = []; apply(); },
    async copy() { const text = toTxt(filtered); await navigator.clipboard.writeText(text); return filtered.length; },
    /** Host save dialog when the bridge has one, else a browser download of a .txt Blob. */
    async exportTxt() {
      if (bridge.has('logs.export')) { const r = await bridge.call('logs.export', filters); return r.saved === false ? null : r.count; }
      const blob = new Blob([toTxt(filtered)], { type: 'text/plain;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = `mudaremote-logs-${new Date().toISOString().slice(0, 10)}.txt`;
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
      return filtered.length;
    },
  };
}
