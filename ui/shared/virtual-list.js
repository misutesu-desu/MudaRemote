// Windowed list with a fixed row height: only the rows in view (+ overscan) exist in the DOM, reused
// from a pool and moved with transforms, so 100k log lines scroll at compositor speed.
import { h } from './dom.js';

export function virtualList({ rowHeight, renderRow, updateRow, overscan = 8, className = '', label }) {
  const spacer = h('div', { class: 'vl-spacer' });
  const viewport = h('div', { class: `vl ${className}`, attrs: { role: 'list', tabindex: '0', 'aria-label': label } }, spacer);
  let items = [];
  const pool = [];
  let raf = 0;
  let follow = false;

  function paint() {
    raf = 0;
    const top = viewport.scrollTop;
    const height = viewport.clientHeight || 600;
    const first = Math.max(0, Math.floor(top / rowHeight) - overscan);
    const last = Math.min(items.length, Math.ceil((top + height) / rowHeight) + overscan);
    const need = last - first;
    while (pool.length < need) { const el = renderRow(); el.classList.add('vl-row'); el.style.height = `${rowHeight}px`; viewport.append(el); pool.push(el); }
    for (let i = 0; i < pool.length; i += 1) {
      const el = pool[i];
      const idx = first + i;
      if (i < need) {
        if (el.hidden) el.hidden = false;
        if (el._idx !== idx || el._item !== items[idx]) { updateRow(el, items[idx], idx); el._idx = idx; el._item = items[idx]; }
        el.style.transform = `translateY(${idx * rowHeight}px)`;
      } else if (!el.hidden) el.hidden = true;
    }
  }
  function schedule() { if (!raf) raf = requestAnimationFrame(paint); }
  viewport.addEventListener('scroll', schedule, { passive: true });
  if (typeof ResizeObserver === 'function') new ResizeObserver(schedule).observe(viewport);

  return {
    el: viewport,
    setItems(list, { keepBottom } = {}) {
      const atBottom = viewport.scrollTop + viewport.clientHeight >= viewport.scrollHeight - rowHeight * 2;
      items = list;
      spacer.style.height = `${items.length * rowHeight}px`;
      for (const el of pool) el._item = undefined;
      if ((keepBottom || follow) && (atBottom || follow)) viewport.scrollTop = viewport.scrollHeight;
      schedule();
    },
    setFollow(v) { follow = v; if (v) { viewport.scrollTop = viewport.scrollHeight; schedule(); } },
    scrollToEnd() { viewport.scrollTop = viewport.scrollHeight; schedule(); },
    get items() { return items; },
    refresh: schedule,
  };
}
