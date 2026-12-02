// Android bottom sheet (pickers, filters, details). Closes on scrim tap, Escape or the host's Back.
import { h } from '../shared/dom.js';

let current = null;
export function closeSheet() { if (current) { current(); return true; } return false; }

/** content: (close) => Node[] ; resolves when closed */
export function openSheet({ title, content, label }) {
  closeSheet();
  return new Promise((resolve) => {
    const sheet = h('div', { class: 'sheet', attrs: { role: 'dialog', 'aria-modal': 'true', 'aria-label': label || title } });
    const scrim = h('div', { class: 'scrim sheet-scrim' }, sheet);
    const prev = document.activeElement;
    let result;
    function close(v) {
      if (!scrim.isConnected) return;
      result = v; scrim.remove(); current = null;
      document.removeEventListener('keydown', onKey, true);
      if (prev && prev.focus) prev.focus();
      resolve(result);
    }
    function onKey(ev) { if (ev.key === 'Escape') { ev.preventDefault(); close(undefined); } }
    sheet.append(h('div', { class: 'sheet-handle', attrs: { 'aria-hidden': 'true' } }), title ? h('h2', { class: 'sheet-title', text: title }) : '');
    for (const n of content(close).flat()) if (n) sheet.append(n);
    scrim.addEventListener('click', (ev) => { if (ev.target === scrim) close(undefined); });
    document.addEventListener('keydown', onKey, true);
    document.body.append(scrim);
    current = () => close(undefined);
    const f = sheet.querySelector('[aria-checked="true"], button, input');
    if (f) f.focus({ preventScroll: true });
  });
}
