// Bridge client for the `muda-bridge/1` contract (mudae_core/ui_bridge.py). One API for both UIs:
//   const bridge = await connectBridge('pc'); await bridge.call('profiles.list'); bridge.on('log', fn)
// Transports: Android WebMessage listener (window.MudaBridge, origin-restricted by the host),
// PC loopback HTTP with a per-launch key from the URL fragment, or the fake bridge for development.

export const API_VERSION = 1;

// Events that describe a state, not a moment: the last one is kept and handed to a handler that
// subscribes later (the host may send them before the page has finished its start).
export const STICKY_EVENTS = new Set(['insets']);

export class Client {
  constructor(transport) {
    this.transport = transport;
    this.handlers = new Map();
    this.last = new Map();
    transport.onEvent = (event, data) => {
      if (STICKY_EVENTS.has(event)) this.last.set(event, data);
      for (const fn of this.handlers.get(event) || []) {
        try { fn(data); } catch (e) { console.error(e); }
      }
    };
  }

  /** Resolves with `result`, rejects with an Error carrying `.code` and `.fields`. */
  async call(method, params = {}) {
    const reply = await this.transport.request(method, params);
    if (reply.ok) return reply.result;
    const err = new Error((reply.error && reply.error.message) || 'bridge error');
    err.code = reply.error && reply.error.code;
    err.fields = reply.error && reply.error.fields;
    throw err;
  }

  on(event, fn) {
    if (!this.handlers.has(event)) this.handlers.set(event, new Set());
    this.handlers.get(event).add(fn);
    if (this.last.has(event)) { try { fn(this.last.get(event)); } catch (e) { console.error(e); } }
    return () => this.handlers.get(event).delete(fn);
  }

  has(capability) { return !!(this.info && this.info.capabilities.includes(capability)); }
}

/** Android: the host registers a WebMessage listener named MudaBridge for its asset origin only. */
function androidTransport(port) {
  let seq = 0;
  const pending = new Map();
  const t = {
    onEvent: null,
    request(method, params) {
      seq += 1;
      const id = seq;
      return new Promise((resolve) => {
        pending.set(id, resolve);
        port.postMessage(JSON.stringify({ v: API_VERSION, id, method, params }));
      });
    },
  };
  port.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(typeof ev === 'string' ? ev : ev.data); } catch { return; }
    if (msg.event) { if (t.onEvent) t.onEvent(msg.event, msg.data); return; }
    const done = pending.get(msg.id);
    if (done) { pending.delete(msg.id); done(msg); }
  };
  return t;
}

/** PC: same-origin loopback API; the key is read once from the fragment and the fragment is cleared. */
function pcTransport(key) {
  let seq = 0;
  const t = {
    onEvent: null,
    async request(method, params) {
      seq += 1;
      try {
        const res = await fetch('/api/call', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Muda-Key': key },
          body: JSON.stringify({ v: API_VERSION, id: seq, method, params }),
          cache: 'no-store',
          credentials: 'omit',
        });
        return await res.json();
      } catch (e) {
        return { ok: false, error: { code: 'offline', message: String(e && e.message || e) } };
      }
    },
  };
  // Events: NDJSON over a streaming fetch (EventSource cannot send the key header).
  (async function listen() {
    for (;;) {
      try {
        const res = await fetch('/api/events', { headers: { 'X-Muda-Key': key }, cache: 'no-store', credentials: 'omit' });
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buf = '';
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          let nl;
          while ((nl = buf.indexOf('\n')) >= 0) {
            const line = buf.slice(0, nl); buf = buf.slice(nl + 1);
            if (!line.trim()) continue;
            try { const m = JSON.parse(line); if (m.event && t.onEvent) t.onEvent(m.event, m.data); } catch { /* skip */ }
          }
        }
      } catch { /* retry below */ }
      await new Promise((r) => setTimeout(r, 1500));
    }
  })();
  return t;
}

export async function connectBridge(client) {
  const params = new URLSearchParams(location.search);
  let transport;
  if (!params.has('fake') && window.MudaBridge && typeof window.MudaBridge.postMessage === 'function') {
    transport = androidTransport(window.MudaBridge);
  } else if (!params.has('fake') && /(^|[#&])k=/.test(location.hash)) {
    const key = new URLSearchParams(location.hash.slice(1)).get('k');
    history.replaceState(null, '', location.pathname + location.search);
    transport = pcTransport(key);
  } else {
    const { createFakeTransport } = await import('./bridge.fake.js');
    transport = createFakeTransport(params);
  }
  const bridge = new Client(transport);
  bridge.info = await bridge.call('hello', { client, api: API_VERSION });
  return bridge;
}
