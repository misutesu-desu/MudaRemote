// PC menu button + popover list (replaces the native select element). Keyboard: arrows, Enter, Escape.
import { h, icon, clear } from '../shared/dom.js';

let openMenu = null;
document.addEventListener('mousedown', (ev) => { if (openMenu && !openMenu.contains(ev.target)) closeMenu(); }, true);
window.addEventListener('resize', () => closeMenu());
function closeMenu() { if (openMenu) { const btn = openMenu._btn; openMenu.remove(); openMenu = null; if (btn) btn.setAttribute('aria-expanded', 'false'); } }

/** options: () => [{value, label}] */
export function menuButton({ label, options, value, onChange, className = 'btn btn-tonal menu-btn' }) {
  const valueEl = h('span', { class: 'menu-value' });
  const btn = h('button', { class: className, type: 'button', attrs: { 'aria-haspopup': 'listbox', 'aria-expanded': 'false' } },
    h('span', { class: 'menu-label', text: label ? `${label}: ` : '' }), valueEl, icon('expand', 18));
  let current = value;
  function sync() { const o = options().find((x) => x.value === current); valueEl.textContent = o ? o.label : ''; }
  btn.addEventListener('click', () => {
    if (openMenu && openMenu._btn === btn) { closeMenu(); return; }
    closeMenu();
    const pop = h('div', { class: 'menu-pop', attrs: { role: 'listbox', 'aria-label': label || '' } });
    pop._btn = btn;
    for (const o of options()) {
      const sel = o.value === current;
      pop.append(h('button', {
        class: 'menu-item', type: 'button', attrs: { role: 'option', 'aria-selected': String(sel) },
        on: { click: () => { current = o.value; sync(); closeMenu(); btn.focus(); onChange(o.value); } },
      }, h('span', { class: 'check' }, sel ? icon('check', 18) : null), h('span', { text: o.label })));
    }
    pop.addEventListener('keydown', (ev) => {
      const items = [...pop.children];
      const i = items.indexOf(document.activeElement);
      if (ev.key === 'ArrowDown') { ev.preventDefault(); items[(i + 1) % items.length].focus(); }
      else if (ev.key === 'ArrowUp') { ev.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
      else if (ev.key === 'Escape') { ev.preventDefault(); closeMenu(); btn.focus(); }
    });
    document.body.append(pop);
    const r = btn.getBoundingClientRect();
    const rtl = document.documentElement.dir === 'rtl';
    pop.style.top = `${Math.min(r.bottom + 4, innerHeight - pop.offsetHeight - 8)}px`;
    pop.style.minWidth = `${r.width}px`;
    if (rtl) pop.style.insetInlineStart = `${innerWidth - r.right}px`; else pop.style.insetInlineStart = `${Math.min(r.left, innerWidth - pop.offsetWidth - 8)}px`;
    openMenu = pop;
    btn.setAttribute('aria-expanded', 'true');
    (pop.querySelector('[aria-selected="true"]') || pop.firstChild).focus();
  });
  sync();
  return { el: btn, set(v) { current = v; sync(); }, refresh: sync };
}

export { clear };
