// CORE Dual-Monitor Showcase Sync (BroadcastChannel + Server SSE)
// Monitor 2 (stage.html) publishes events; Monitor 1 (terminal.html) subscribes in real time.
(function (global) {
  const CHANNEL_NAME = "core-showcase-sync";
  const seen = new Set();
  const listeners = new Set();
  const ctrlListeners = new Set();
  let bc = null;
  let es = null;
  let seq = 0;
  let linkStatus = { bc: false, sse: false };

  function makeId() {
    seq += 1;
    return `${Date.now()}-${Math.random().toString(36).slice(2, 7)}-${seq}`;
  }

  function dispatch(msg, source) {
    if (!msg || typeof msg !== "object") return;
    if (msg.eid) {
      if (seen.has(msg.eid)) return;
      seen.add(msg.eid);
      if (seen.size > 400) {
        const first = seen.values().next().value;
        seen.delete(first);
      }
    }
    if (msg.type === "CONTROL") {
      ctrlListeners.forEach(fn => { try { fn(msg, source); } catch (e) { console.error(e); } });
      return;
    }
    listeners.forEach(fn => { try { fn(msg, source); } catch (e) { console.error(e); } });
  }

  function init() {
    if ("BroadcastChannel" in global) {
      try {
        bc = new BroadcastChannel(CHANNEL_NAME);
        bc.onmessage = e => dispatch(e.data, "bc");
        linkStatus.bc = true;
      } catch (_) {
        linkStatus.bc = false;
      }
    }
    if ("EventSource" in global && location.protocol.startsWith("http")) {
      try {
        es = new EventSource("/api/demo/showcase/events");
        es.onopen = () => { linkStatus.sse = true; };
        es.onerror = () => { linkStatus.sse = false; };
        es.onmessage = e => {
          if (!e.data) return;
          try { dispatch(JSON.parse(e.data), "sse"); } catch (_) {}
        };
      } catch (_) {
        linkStatus.sse = false;
      }
    }
  }

  function emit(evt) {
    const msg = Object.assign({ eid: makeId(), ts: Date.now() }, evt);
    if (bc) {
      try { bc.postMessage(msg); } catch (_) {}
    }
    if (location.protocol.startsWith("http")) {
      fetch("/api/demo/showcase/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(msg),
        keepalive: true,
      }).catch(() => {});
    }
    return msg;
  }

  function sendControl(command, data) {
    return emit({ type: "CONTROL", command, payload: data || {} });
  }

  function on(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  }

  function onControl(fn) {
    ctrlListeners.add(fn);
    return () => ctrlListeners.delete(fn);
  }

  async function getBundle() {
    if (location.protocol.startsWith("http")) {
      try {
        const r = await fetch("/api/demo/showcase/bundle", { cache: "no-store" });
        if (r.ok) return await r.json();
      } catch (_) {}
    }
    const r2 = await fetch("showcase_bundle.json", { cache: "no-store" });
    return await r2.json();
  }

  async function getLastState() {
    if (!location.protocol.startsWith("http")) return null;
    try {
      const r = await fetch("/api/demo/showcase/state", { cache: "no-store" });
      if (r.ok) return await r.json();
    } catch (_) {}
    return null;
  }

  init();
  global.ShowcaseSync = {
    emit,
    sendControl,
    on,
    onControl,
    getBundle,
    getLastState,
    status: () => Object.assign({}, linkStatus),
  };
})(window);
