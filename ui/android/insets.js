// System bars for the Android shell (pure: the style object is passed in, so node tests can use it).
// Until the host's first «insets» event, a host page assumes typical bars instead of none, so the
// title is never drawn under the clock and the tabs never under the navigation buttons.
export const FALLBACK = { top: 24, bottom: 48 };
const SIDES = ['top', 'bottom', 'left', 'right'];

export function createInsets(style, { host }) {
  const state = { source: 'none' };
  if (host) {
    style.setProperty('--inset-top', `max(env(safe-area-inset-top, 0px), ${FALLBACK.top}px)`);
    style.setProperty('--inset-bottom', `max(env(safe-area-inset-bottom, 0px), ${FALLBACK.bottom}px)`);
    state.source = 'fallback';
  }
  /** Applies one «insets» event ({top, bottom, left, right} in CSS px); false when it held nothing usable. */
  state.apply = (i) => {
    if (!i || typeof i !== 'object') return false;
    let any = false;
    for (const side of SIDES) {
      const v = i[side];
      if (typeof v === 'number' && Number.isFinite(v) && v >= 0) { style.setProperty(`--inset-${side}`, `${v}px`); any = true; }
    }
    if (any) state.source = 'host';
    return any;
  };
  return state;
}
