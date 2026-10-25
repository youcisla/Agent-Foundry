/**
 * Agent Foundry — tiny framework-free reactive store.
 *
 * First paint uses the data embedded at build time (SKILLS / AGENTS / GRAPH_STATS),
 * so there is no loading flash and no background traffic on static hosting.
 * Local development may opt in to SSE by loading a page with ?live=1; the
 * browser then fetches once on demand via refetch(). There is no polling.
 * Consumers call subscribe(fn) and re-render from get().
 */
(function (global) {
  const listeners = new Set();

  const state = {
    skills: (typeof SKILLS !== "undefined" ? SKILLS : []),
    agents: (typeof AGENTS !== "undefined" ? AGENTS : []),
    skillCount: (typeof SKILL_COUNT !== "undefined" ? SKILL_COUNT : 0),
    agentCount: (typeof AGENT_COUNT !== "undefined" ? AGENT_COUNT : 0),
    graphStats: (typeof GRAPH_STATS !== "undefined" ? GRAPH_STATS : null),
    generatedAt: null,
    live: false,
  };

  // Full-content signature: editing a description while keeping the same IDs
  // and counts must still notify subscribers.
  function signature(s) {
    return JSON.stringify({
      sk: s.skills || [],
      ag: s.agents || [],
      n: s.skillCount,
      a: s.agentCount,
      g: s.graphStats,
    });
  }
  let lastSig = signature(state);

  function get() { return state; }
  function subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); }
  function notify() { listeners.forEach((fn) => { try { fn(state); } catch (e) { console.error(e); } }); }

  // Merge a data.json payload; returns true and notifies only if something changed.
  function apply(data) {
    if (!data) return false;
    if (Array.isArray(data.skills)) state.skills = data.skills;
    if (Array.isArray(data.agents)) state.agents = data.agents;
    if (typeof data.skill_count === "number") state.skillCount = data.skill_count;
    if (typeof data.agent_count === "number") state.agentCount = data.agent_count;
    if (data.graph_stats) state.graphStats = data.graph_stats;
    if (data.generated_at) state.generatedAt = data.generated_at;
    const sig = signature(state);
    if (sig !== lastSig) { lastSig = sig; notify(); return true; }
    return false;
  }

  async function refetch(url) {
    try {
      const r = await fetch(url, { cache: "no-store" });
      if (!r.ok) return false;
      return apply(await r.json());
    } catch (e) { return false; }
  }

  function startLive(opts) {
    opts = opts || {};
    const dataUrl = opts.dataUrl || "data.json";
    const sseUrl = opts.sseUrl || "http://127.0.0.1:8765/events";

    // Local-dev instant updates via SSE, opt-in with ?live=1. The daemon
    // requires a token for /events, so this fails closed in a browser; it is
    // only useful with an explicitly enabled dev endpoint.
    const isLocal = ["localhost", "127.0.0.1", ""].includes(global.location.hostname);
    const wantSse = !!(opts.sseUrl || new URLSearchParams(global.location.search).has("live"));
    if ("EventSource" in global && wantSse && isLocal) {
      const healthUrl = sseUrl.replace(/\/events$/, "/health");
      fetch(healthUrl, { cache: "no-store" })
        .then((r) => {
          if (!r.ok) return;
          try {
            const es = new EventSource(sseUrl);
            const onChange = () => refetch(dataUrl);
            es.onopen = () => { state.live = true; notify(); };
            es.onmessage = onChange;
            es.addEventListener("changed", onChange);
            es.onerror = () => { es.close(); state.live = false; };
          } catch (e) { /* no-op */ }
        })
        .catch(() => { /* daemon not running */ });
    }
  }

  global.AFStore = { get, subscribe, apply, refetch, startLive, signature };
})(window);
