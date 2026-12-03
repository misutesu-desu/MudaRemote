// Layout self-check for the emulator walk (reported with app.layout as «overflow=N»): how many
// elements are wider than their own box or reach past the screen's sides. An element that cuts its
// text on purpose (ellipsis, line clamp), a scroll box, a form field or anything hidden is not counted.

/** True when the computed style says the element clips or scrolls its content on purpose. */
export function clipsOnPurpose(cs) {
  if (!cs) return false;
  if (cs.textOverflow === 'ellipsis') return true;
  if (cs.webkitLineClamp && cs.webkitLineClamp !== 'none') return true;
  return cs.overflowX === 'auto' || cs.overflowX === 'scroll';
}

/**
 * root: the element to check (the app); win: {innerWidth, getComputedStyle}. Returns
 * {count, samples: ['tag.class', …]} (a few class names, never text).
 */
export function countOverflow(root, win = window) {
  const vw = win.innerWidth;
  let count = 0;
  const samples = [];
  for (const el of root.querySelectorAll('*')) {
    if (!(el instanceof win.HTMLElement)) continue;          // svg icons: measured through their button
    if (el.closest('[hidden], .vl, .sheet, .dialog')) continue;
    if (/^(INPUT|TEXTAREA|OPTION)$/.test(el.tagName)) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) continue;       // display: none or empty
    const cs = win.getComputedStyle(el);
    if (cs.visibility === 'hidden') continue;
    const wide = el.scrollWidth > el.clientWidth + 1 && el.clientWidth > 0 && !clipsOnPurpose(cs);
    const out = rect.left < -1 || rect.right > vw + 1;
    if (wide || out) {
      count += 1;
      if (samples.length < 5) samples.push(`${el.tagName.toLowerCase()}.${String(el.className || '').split(' ')[0]}`);
    }
  }
  return { count, samples };
}

/** The text zoom the host applies (system font size): 1 at the default size. */
export function measureTextScale(doc = document) {
  const probe = doc.createElement('span');
  for (const [k, v] of [['position', 'absolute'], ['visibility', 'hidden'], ['font-size', '100px'], ['line-height', '1'], ['inset-block-start', '-1000px']]) probe.style.setProperty(k, v);
  probe.textContent = 'M';
  doc.body.append(probe);
  const hgt = probe.getBoundingClientRect().height;
  probe.remove();
  const s = hgt / 100;
  return Number.isFinite(s) && s > 0.5 && s < 3 ? s : 1;
}
