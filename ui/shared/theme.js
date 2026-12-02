// Theme choice: dark by default; light only when picked. Remembered per viewer (best effort).
const KEY = 'mudaremote.theme';

export function initTheme() {
  let saved = null;
  try { saved = localStorage.getItem(KEY); } catch { /* storage blocked */ }
  const q = new URLSearchParams(location.search).get('theme');
  applyTheme(q || saved || 'dark', false);
}

export function applyTheme(name, remember = true) {
  const v = name === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = v;
  if (remember) { try { localStorage.setItem(KEY, v); } catch { /* ignore */ } }
  return v;
}

export function toggleTheme() { return applyTheme(document.documentElement.dataset.theme === 'light' ? 'dark' : 'light'); }
