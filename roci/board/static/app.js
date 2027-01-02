// Roci board. Plain JavaScript, no library. Every URL is relative (the page may sit behind a
// `tailscale serve` path prefix) and the page talks to no other host. Live refreshes morph the
// current view in place so scroll, open folds and drafts stay put; app updates offer a reload
// button instead of forcing a full page reload. PR views read check status from saved summaries
// and older plain-text states. Question cards show the asking agent when available.
// Waiting approval cards accept text replies through the same routing as Telegram replies.
// Start goal preselects Auto for the agent and previews the route. The Session pane shows the
// generated Herdr tab title, terminal ID fallback, and saved queued message count.
"use strict";
(() => {
  const SVGNS = "http://www.w3.org/2000/svg"; // an XML namespace name, never fetched
  const OWNER = (document.querySelector('meta[name="roci-owner"]') || {}).content || "owner";
  const OWNERS = new Set(["you", OWNER]);
  // The instance's display name and id ([board] name, [instance] name): two instances may share
  // one origin (…/roci/ and …/tachi/), so saved copies are keyed by the instance id.
  const NAME = (document.querySelector('meta[name="roci-name"]') || {}).content || "Roci";
  const KEY = ((document.querySelector('meta[name="roci-instance"]') || {}).content || "roci") + ".";
  const ACTIVE_JOB = ["ready", "leased", "running", "waiting"];
  const RETRYABLE_JOB = ["failed", "lost", "waiting"];
  const QUICK_KEYS = [
    ["y", "Send y", "y"],
    ["enter", "Enter", "Enter"],
    ["esc", "Esc", "Esc"],
    ["ctrl-c", "Ctrl+C", "Ctrl+C"],
  ];
  const DAY_MS = 86400000;
  const EVENT_TYPES = [
    "you.said", "you.tapped", "goal.created", "goal.step", "goal.state", "goal.said", "job.created", "job.leased",
    "job.started", "job.progress", "job.waiting", "job.resumed", "job.result", "job.lost", "job.retry",
    "job.cancelled", "job.cleaned", "job.handoff", "session.started", "session.status",
    "session.reattached", "session.resumed", "session.closed", "session.input.queued",
    "session.input.sent", "session.input.typed", "session.input.unsure", "session.input.unconfirmed",
    "session.keys.queued", "session.keys.sent", "session.keys.pressed", "session.keys.missed", "question.asked", "question.routed", "question.answered",
    "effect.requested", "effect.approved", "effect.declined", "effect.sent", "effect.failed", "effect.reconciled",
    "manager.decided", "agent.turn", "timer.set", "timer.fired", "schedule.fired", "tick",
    "linear.ticket.changed", "linear.mention", "jira.issue.changed", "jira.mention", "github.pr.changed", "github.pr.merged",
    "github.pr.closed", "slack.conversation.new", "slack.conversation.answered", "core.started",
    "runner.online", "core.paused", "core.resumed",
  ];
  // The Events view opens on the events a person cares about; the rest is one tap away.
  const EVENT_GROUPS = [
    ["main", "Main", ["you.said", "you.tapped", "goal.created", "goal.state", "goal.said", "job.started", "job.result",
      "job.lost", "job.retry", "job.cancelled", "job.handoff", "question.asked", "question.answered",
      "effect.requested", "effect.sent", "effect.declined", "effect.failed", "effect.reconciled", "manager.decided",
      "github.pr.merged", "github.pr.closed", "linear.mention", "jira.mention", "slack.conversation.new", "core.started",
      "core.paused", "core.resumed"]],
    ["you", "You", ["you.said", "you.tapped", "goal.said"]],
    ["goals", "Goals", ["goal.created", "goal.step", "goal.state", "goal.said"]],
    ["jobs", "Jobs", EVENT_TYPES.filter((t) => t.startsWith("job.") || t.startsWith("session."))],
    ["questions", "Questions", EVENT_TYPES.filter((t) => t.startsWith("question."))],
    ["effects", "Effects", EVENT_TYPES.filter((t) => t.startsWith("effect."))],
    ["outside", "Outside", EVENT_TYPES.filter((t) => /^(linear|jira|github|slack)\./.test(t))],
    ["agents", "Agents", ["manager.decided", "agent.turn"]],
    ["all", "Everything", []],
  ];
  const HEALTH_EVERY_MS = 4000;
  const HEALTH_TIMEOUT_MS = 3500;
  const STREAM_STALL_MS = 1500;
  const STREAM_CONNECT_TIMEOUT_MS = 6000;
  const TICK_EVERY_MS = 30000;
  const FRESH_EVERY_MS = 5000;
  const PTR_THRESHOLD = 68;
  const RETRY_MS = 2000;
  const RENDER_EVERY_MS = 500;
  const GOAL_RENDER_EVERY_MS = 1500; // a goal page reads its events and its child goals
  const DECISION_DAYS = 30;
  const EVENTS_PAGE = 300;
  const HISTORY_PAGE = 150;
  const SNAP_KEY = KEY + "snap.v1";
  const SNAP_MAX_ENTRIES = 40;
  const SNAP_MAX_CHARS = 400000;     // one answer
  const SNAP_MAX_TOTAL = 2000000;    // all of them, well under Safari's ~5 MB
  const SNAP_WRITE_MS = 1500;

  const $ = (sel) => document.querySelector(sel);
  const VIEW = $("#view");
  const CONN = $("#conn");
  const STALE = new WeakSet(); // API answers that came from the saved copy, not the core
  const st = {
    online: null, hasSeq: false, lastSeq: 0, streamSeq: 0, streamOpenedAt: 0, streamConnected: false,
    stallTimer: null, coreStarted: null, skew: 0, catalog: null, workers: null, agents: null,
    renderN: 0, refreshTimer: null, lastRender: 0, rendering: false, renderAgain: false, shown: 0,
    stream: null, retryTimer: null, caughtUp: true, health: null,
    evFilter: { goal: "", type: "", group: "main", limit: EVENTS_PAGE }, decFilter: { who: "all", q: "" },
    histFilter: { state: "all", days: "30", q: "", limit: HISTORY_PAGE },
    staleAt: null, freshAt: null, syncedAt: null, needs: null, hadWorker: false, updateReady: false,
    snap: null, snapTimer: null, sheetOpen: false, touching: false,
    findQ: "", findAll: null, findAt: 0,
    chatTimer: null, peeks: Object.create(null), keyFb: Object.create(null), cancelArmed: Object.create(null),
  };

  // --- small helpers ---------------------------------------------------------------------

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    setAttrs(el, attrs);
    append(el, kids);
    return el;
  }

  function s(tag, attrs, ...kids) {
    const el = document.createElementNS(SVGNS, tag);
    setAttrs(el, attrs);
    append(el, kids);
    return el;
  }

  function bindEv(el, ev, fn) {
    if (!el._ev) el._ev = Object.create(null);
    if (!(ev in el._ev)) {
      el.addEventListener(ev, (e) => {
        const cur = el._ev && el._ev[ev];
        if (cur) return cur.call(el, e);
      });
    }
    el._ev[ev] = fn;
  }

  function setAttrs(el, attrs) {
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k.startsWith("on") && typeof v === "function") bindEv(el, k.slice(2), v);
      else if (k === "dataset") Object.assign(el.dataset, v);
      else el.setAttribute(k, v === true ? "" : String(v));
    }
  }

  function append(el, kids) {
    for (const k of kids.flat(Infinity)) {
      if (k === null || k === undefined || k === false) continue;
      el.append(k instanceof Node ? k : String(k));
    }
  }

  const ICONS = {
    out: ["M13.5 5H19v5.5", "M19 5l-8.5 8.5", "M17.5 14v4a1.5 1.5 0 01-1.5 1.5H6A1.5 1.5 0 014.5 18V8A1.5 1.5 0 016 6.5h4"],
    job: ["M4.5 6.5h15v11h-15z", "M8 10.5l2.2 1.7L8 14", "M12.5 14h3.5"],
    wait: ["M12 7.5V12l3 2", "M12 3.5a8.5 8.5 0 100 17 8.5 8.5 0 000-17z"],
    check: ["M9 4.5h6l4.5 4.5v6L15 19.5H9L4.5 15V9z", "M9.2 12.2l2 2 3.8-4"],
    ask: ["M5 5.5h14v10H11l-4 3.5v-3.5H5z", "M10.3 9.2a1.8 1.8 0 113 1.4c-.7.5-1.3.9-1.3 1.7", "M12 14.2v.1"],
    effect: ["M4.5 11.5l15-6.5-6.5 15-2-6.5z"],
    fanout: ["M12 4.5v5", "M12 9.5c0 3-6 2.5-6 6V19", "M12 9.5c0 3 6 2.5 6 6V19", "M12 9.5V19"],
    manager: ["M12 4.5l2.2 4.6 5 .7-3.6 3.5.9 5-4.5-2.4-4.5 2.4.9-5-3.6-3.5 5-.7z"],
    done: ["M5 12.5l4.5 4.5L19 7.5"],
    stop: ["M6.5 6.5l11 11M17.5 6.5l-11 11"],
    park: ["M9 6v12M15 6v12"],
    bolt: ["M13 3.5L5.5 13.5H11L10 20.5l8-10.5h-5.5z"],
    chevron: ["M9.5 5.5L16 12l-6.5 6.5"],
    send: ["M4.5 12h13", "M12.5 6.5L18 12l-5.5 5.5"],
    plus: ["M12 5v14", "M5 12h14"],
    chat: ["M5 5.5h14v10H10.5L6.5 19v-3.5H5z"],
    up: ["M4.5 16.5l5-5 3.5 3.5 6.5-6.5", "M14.5 8.5h5v5"],
    down: ["M4.5 7.5l5 5 3.5-3.5 6.5 6.5", "M14.5 15.5h5v-5"],
    gauge: ["M4.5 17a7.5 7.5 0 1115 0", "M12 17l3.5-4.5"],
    reset: ["M19.5 12a7.5 7.5 0 10-2.2 5.3", "M19.5 5v5h-5"],
  };

  function icon(name, cls) {
    return s("svg", { viewBox: "0 0 24 24", class: "ic" + (cls ? " " + cls : ""), "aria-hidden": "true" },
      (ICONS[name] || []).map((d) => s("path", { d })));
  }

  const enc = encodeURIComponent;
  const nowMs = () => Date.now() + st.skew;
  const ms = (ts) => (ts ? Date.parse(ts) : NaN);
  const cap = (t) => (t ? String(t).charAt(0).toUpperCase() + String(t).slice(1) : "");
  const plural = (n, one, many) => n + " " + (n === 1 ? one : many || one + "s");

  function dur(t) {
    if (!isFinite(t) || t < 0) return "";
    const sec = Math.round(t / 1000);
    if (sec < 60) return sec + " s";
    const min = Math.floor(sec / 60);
    if (min < 60) return min + " min";
    const hr = Math.floor(min / 60);
    if (hr < 48) return hr + " h" + (min % 60 ? " " + (min % 60) + " min" : "");
    return Math.floor(hr / 24) + " d";
  }

  // A countdown as a reset pill shows it: `6d 21h`, `1h 40m`, `12m`, `now`.
  function short(t) {
    if (!isFinite(t) || t <= 0) return "now";
    const min = Math.floor(t / 60000);
    const d = Math.floor(min / 1440), hr = Math.floor((min % 1440) / 60), m = min % 60;
    if (d) return d + "d" + (hr ? " " + hr + "h" : "");
    if (hr) return hr + "h" + (m ? " " + m + "m" : "");
    return Math.max(1, m) + "m";
  }

  // Compact age pill for PR follow-up radar: `<1m`, `12m`, `3h`, `2d`, `5d`.
  function prAgeLabel(t) {
    if (!isFinite(t) || t < 0) return "";
    const min = Math.floor(t / 60000);
    if (min < 1) return "<1m";
    if (min < 60) return min + "m";
    const hr = Math.floor(min / 60);
    if (hr < 24) return hr + "h";
    return Math.floor(hr / 24) + "d";
  }

  const since = (ts) => dur(nowMs() - ms(ts));
  const ago = (ts) => (since(ts) ? since(ts) + " ago" : "");

  function formatLiveTime(ts, fmt) {
    if (!ts) return "";
    if (fmt === "ago") return ago(ts);
    if (fmt === "when-ago") return when(ts) + (ago(ts) ? " (" + ago(ts) + ")" : "");
    if (fmt === "seen-ago") return ago(ts) ? "seen " + ago(ts) : "";
    if (fmt === "up-since") return since(ts) ? " · up " + since(ts) : "";
    if (fmt === "in") { const left = ms(ts) - nowMs(); return left > 0 ? "in " + dur(left) : "now"; }
    if (fmt === "left") return short(ms(ts) - nowMs());
    if (fmt === "pr-age") return prAgeLabel(nowMs() - ms(ts));
    return since(ts);
  }

  function liveTime(ts, fmt, cls) {
    const text = formatLiveTime(ts, fmt);
    if (!ts) return h("span", { class: cls || null }, text);
    return h("span", { class: cls || null, dataset: { ts, fmt: fmt || "since" } }, text);
  }

  function updateFreshness() {
    const el = $("#fresh");
    if (!el) return;
    if (!st.syncedAt || document.body.dataset.stale === "1" || st.online === false) {
      el.hidden = true;
      return;
    }
    const age = Math.max(0, Date.now() - st.syncedAt);
    el.textContent = age < 10000 ? "synced just now" : "synced " + dur(age) + " ago";
    el.title = "Last synced at " + clock(new Date(st.syncedAt).toISOString());
    el.hidden = false;
  }

  function tickTimes() {
    for (const el of document.querySelectorAll("[data-ts]")) {
      const next = formatLiveTime(el.dataset.ts, el.dataset.fmt || "since");
      if (el.textContent !== next) el.textContent = next;
    }
    updateFreshness();
  }

  function clock(ts) {
    const t = ms(ts);
    return isFinite(t) ? new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
  }

  function when(ts) {
    const t = ms(ts);
    if (!isFinite(t)) return "";
    const d = new Date(t);
    const today = new Date(nowMs()).toDateString() === d.toDateString();
    return today ? clock(ts) : d.toLocaleDateString([], { month: "short", day: "numeric" }) + " " + clock(ts);
  }

  const isToday = (ts) => isFinite(ms(ts)) && new Date(ms(ts)).toDateString() === new Date(nowMs()).toDateString();

  function dayLabel(ts) {
    const t = ms(ts);
    if (!isFinite(t)) return "";
    const d = new Date(t);
    const n = new Date(nowMs());
    if (d.toDateString() === n.toDateString()) return "Today";
    n.setDate(n.getDate() - 1);
    if (d.toDateString() === n.toDateString()) return "Yesterday";
    return d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  }

  // Local midnight in the store's `YYYY-MM-DDTHH:MM:SSZ` form, so `since=` compares as text.
  function startOfToday(daysBack) {
    const d = new Date(nowMs());
    d.setHours(0, 0, 0, 0);
    if (daysBack) d.setDate(d.getDate() - daysBack);
    return d.toISOString().replace(/\.\d{3}Z$/, "Z");
  }

  function clip(text, n) {
    const t = String(text === null || text === undefined ? "" : text);
    return t.length > n ? t.slice(0, n - 1) + "…" : t;
  }

  const isUrl = (v) => typeof v === "string" && /^https?:/i.test(v);

  function link(url, label, cls) {
    if (isUrl(url)) {
      return h("a", { href: url, target: "_blank", rel: "noopener noreferrer", class: cls || null }, label || url);
    }
    return h("span", { class: "code" }, label && label !== url ? label + " " + String(url) : String(url));
  }

  const goalLink = (id, label) => h("a", { href: "#goal-" + id }, label || id);

  // Money and percent the way a person reads them.
  const usd = (n) => (typeof n === "number" && isFinite(n) ? "$" + (n >= 100 ? n.toFixed(0) : n.toFixed(2)) : "");
  const pct = (n) => (typeof n === "number" && isFinite(n) ? Math.round(n) + "%" : "");

  // A status is always a color and a word.
  function badge(key, word) {
    return h("span", { class: "st st-" + key }, h("i", {}), word);
  }

  const chip = (text, cls) => h("span", { class: "chip" + (cls ? " " + cls : "") }, text);

  const JOB_WORD = {
    ready: ["wait", "Queued"], leased: ["run", "Starting"], running: ["run", "Running"], waiting: ["wait", "Waiting"],
    done: ["ok", "Done"], failed: ["bad", "Failed"], lost: ["bad", "Lost"], cancelled: ["off", "Cancelled"],
    cleaned: ["off", "Cleaned up"],
  };
  const GOAL_WORD = {
    open: ["wait", "Open"], waiting_you: ["needs", "Needs you"], parked: ["bad", "Parked"], done: ["ok", "Done"],
    dropped: ["off", "Dropped"],
  };
  const Q_WORD = { open: ["wait", "Open"], answered: ["ok", "Answered"], withdrawn: ["off", "Withdrawn"] };
  const E_WORD = {
    pending: ["run", "Sending"], waiting_tap: ["needs", "Needs your tap"], sent: ["ok", "Sent"],
    declined: ["off", "Skipped"], failed: ["bad", "Failed"],
  };
  const word = (map, state) => badge(...(map[state] || ["off", state || "?"]));

  // Names of things people did not name: `linear.status` -> "Linear status", `cleanup_dropped`
  // -> "Cleanup dropped". Only spelling, never a list of this install's workers or workflows.
  const SPELL = { github: "GitHub", pr: "PR", linear: "Linear", jira: "Jira", telegram: "Telegram", slack: "Slack", herdr: "Herdr",
                  mc: "mc", ai: "AI", api: "API", ios: "iOS" };
  const words = (id) => String(id || "").split(/[._-]+/).filter(Boolean).map((w) => SPELL[w] || w);
  const human = (id) => { const w = words(id); return w.length ? [SPELL[w[0]] || cap(w[0])].concat(w.slice(1)).join(" ") : ""; };

  // An effect in plain words: the pack's own title for the kind when it gives one.
  const BUILTIN_EFFECT_TITLES = { "telegram.send": "a Telegram message to you", "herdr.space": "a Herdr space update" };
  let EFFECT_TITLES = BUILTIN_EFFECT_TITLES;

  // Words from a workflow file: `like this` is shown as code.
  function rich(text) {
    return String(text || "").split("`").map((part, i) => (i % 2 ? h("code", {}, part) : part));
  }

  function effectName(kind, arg) {
    return (EFFECT_TITLES[kind] || human(kind)) + (arg ? " (“" + arg + "”)" : "");
  }

  function who(actor) {
    const a = String(actor || "");
    if (OWNERS.has(a)) return "you";
    if (a === "agent:manager" || a === "manager") return "the manager agent";
    if (a === "agent:frontdoor") return "the front door agent";
    if (a.startsWith("agent:")) return "the " + a.slice(6) + " agent";
    if (a.startsWith("worker:")) return a.slice(7);
    if (a === "core" || a === "lookup") return a === "core" ? NAME : "an earlier answer";
    return a || "?";
  }

  function problem(msg) {
    const el = $("#problem");
    el.textContent = msg;
    el.hidden = !msg;
  }

  window.addEventListener("error", (e) => problem("Page error: " + e.message));
  window.addEventListener("unhandledrejection", (e) =>
    problem("Page error: " + ((e.reason && e.reason.message) || e.reason)));

  // --- talking to the core ----------------------------------------------------------------

  // --- the saved copy: last answers per URL, shown (marked) when the core is unreachable ----

  // Read once into memory; written back at most every SNAP_WRITE_MS.
  function snapRead() {
    if (st.snap) return st.snap;
    try { st.snap = JSON.parse(localStorage.getItem(SNAP_KEY) || "{}") || {}; } catch (_) { st.snap = {}; }
    return st.snap;
  }

  function snapFlush() {
    st.snapTimer = null;
    const all = snapRead();
    const keys = Object.keys(all).sort((a, b) => all[b].t - all[a].t);
    let total = 0;
    keys.forEach((k, i) => {
      total += all[k].n || 0;
      if (i >= SNAP_MAX_ENTRIES || total > SNAP_MAX_TOTAL) delete all[k];
    });
    try {
      localStorage.setItem(SNAP_KEY, JSON.stringify(all));
    } catch (_) {
      // storage full or blocked: the board still works, only without a saved copy
    }
  }

  // Paged URLs (`after=`, `before=`) change with every new event, so they are never saved.
  function snapSave(path, data) {
    if (/[?&](after|before)=/.test(path)) return;
    let n;
    try { n = JSON.stringify(data).length; } catch (_) { return; }
    if (n > SNAP_MAX_CHARS) return;
    snapRead()[path] = { t: Date.now(), n, d: data };
    if (!st.snapTimer) st.snapTimer = setTimeout(snapFlush, SNAP_WRITE_MS);
  }

  // Reaching the core failed (no network, a timeout, or the tailnet proxy answering for a core
  // that is down): a GET may use the saved copy, which the page then marks as not live.
  const unreachable = (status) => status === 502 || status === 503 || status === 504;

  function fromSnap(path, err) {
    const hit = snapRead()[path];
    if (!hit || !hit.d || typeof hit.d !== "object") throw err;
    STALE.add(hit.d);
    st.staleAt = st.staleAt === null ? hit.t : Math.min(st.staleAt, hit.t);
    return hit.d;
  }

  async function api(path, opts) {
    opts = opts || {};
    const saved = !opts.method && !opts.live;
    let r;
    try {
      r = await rawApi(path, opts);
    } catch (e) {
      if (saved && e.unreachable) return fromSnap(path, e);
      throw e;
    }
    if (saved) snapSave(path, r);
    return r;
  }

  async function rawApi(path, opts) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), opts.timeout || 8000);
    try {
      const init = { method: opts.method || "GET", cache: "no-store", signal: ctl.signal, headers: {} };
      if (opts.body !== undefined) {
        init.headers["Content-Type"] = "application/json";
        init.body = JSON.stringify(opts.body);
      }
      let r;
      try {
        r = await fetch(path, init);
      } catch (e) {
        throw Object.assign(new Error(NAME + " is unreachable"), { unreachable: true });
      }
      let data = null;
      try { data = await r.json(); } catch (_) { data = null; }
      if (!r.ok) {
        throw Object.assign(new Error((data && data.error && data.error.message) || "HTTP " + r.status),
                            { unreachable: unreachable(r.status) });
      }
      return data;
    } finally {
      clearTimeout(timer);
    }
  }

  // Everything the board writes is the owner acting through the board.
  const post = (path, body) => api(path, { method: "POST", body: Object.assign({}, body || {}, { via: "board" }) });

  function toast(msg) {
    const el = $("#toast");
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toast.t);
    toast.t = setTimeout(() => { el.hidden = true; }, 2500);
  }

  async function act(button, fn, done) {
    if (button) button.disabled = true;
    try {
      await fn();
      problem("");
      if (done) toast(done);
    } catch (e) {
      problem("Not done: " + e.message);
    } finally {
      if (button) button.disabled = false;
      refreshNow();
    }
  }

  // The newest `keep` events matching `query`, paged newest first (`order=desc&before=<seq>`),
  // returned oldest first.
  async function eventsFor(query, keep) {
    let out = [];
    let before = null;
    while (out.length < keep) {
      const n = Math.min(1000, keep - out.length);
      const r = await api("v1/events?" + (query ? query + "&" : "") + "order=desc&limit=" + n + (before ? "&before=" + before : ""));
      out = out.concat(r.events);
      if (r.events.length < n) break;
      before = r.events[r.events.length - 1].seq;
    }
    return out.reverse();
  }

  // What is loaded: workflows, and (from a core that serves them) packs and effect policies.
  async function catalog(force) {
    if (st.catalog && !force) return st.catalog;
    const r = await api("v1/workflows");
    const cat = { workflows: r.workflows || [], packs: r.packs || [], effects: {}, effectTitles: {} };
    for (const e of r.effects || []) {
      cat.effects[e.kind] = e.policy;
      if (e.title) cat.effectTitles[e.kind] = e.title;
    }
    EFFECT_TITLES = Object.assign({}, BUILTIN_EFFECT_TITLES, cat.effectTitles);
    if (!cat.packs.length) {
      for (const name of new Set(cat.workflows.map((w) => w.pack || ""))) cat.packs.push({ name });
    }
    if (!STALE.has(r)) st.catalog = cat;
    return cat;
  }

  async function loadWorkers(force) {
    if (st.workers && !force) return st.workers;
    const r = await api("v1/workers").catch(() => ({ workers: [] }));
    const list = r.workers || [];
    if (!STALE.has(r)) st.workers = list;
    return list;
  }

  async function loadAgents(force) {
    if (st.agents && !force) return st.agents;
    const r = await api("v1/agents").catch(() => ({ agents: [] }));
    const list = r.agents || [];
    if (!STALE.has(r)) st.agents = list;
    return list;
  }

  const wfByName = (cat, name) => cat.workflows.find((w) => w.name === name);
  const wfTitle = (wf) => (wf ? wf.title || human(wf.name) : "");
  const stepById = (wf, id) => (wf ? wf.steps.find((x) => x.id === id) : null);

  // --- reading a workflow ---------------------------------------------------------------------

  const INNER_EVENTS = new Set(["timer.set", "timer.fired", "tick", "goal.step", "goal.state", "goal.fact", "goal.link",
    "goal.inputs", "goal.words", "effect.sent", "effect.failed", "effect.reconciled", "session.status", "session.closed"]);
  const EVENT_WORDS = {
    "you.said": "you send a message", "you.tapped": "you tap a button",
    "github.pr.changed": "the PR changes", "github.pr.merged": "the PR is merged",
    "github.pr.closed": "the PR is closed without a merge", "linear.ticket.changed": "the Linear ticket changes",
    "linear.mention": "someone mentions you in Linear", "jira.issue.changed": "the Jira issue changes",
    "jira.mention": "someone mentions you in Jira", "slack.conversation.new": "a new Slack conversation shows up",
    "slack.conversation.answered": "you answer in Slack", "schedule.fired": "a schedule fires",
  };
  const eventWords = (t) => EVENT_WORDS[t] || human(t);
  const OUTCOME_WORDS = {
    job: { ok: "it reports ok", partial: "it reports only part done", failed: "it fails", lost: "its session is lost" },
    effect: { sent: "it is sent", declined: "you skip it", failed: "sending fails" },
    fanout: { all_done: "every child goal is done", any_dropped: "a child goal is dropped" },
  };
  const STEP_KIND = {
    job: ["job", "Job"], wait: ["wait", "Wait"], check: ["check", "Check"], ask: ["ask", "Your answer"],
    effect: ["effect", "Effect"], fanout: ["fanout", "Splits into goals"], manager: ["manager", "Manager agent"],
  };

  function spanWords(text) {
    const m = /^(\d+)\s*([mhd])$/.exec(String(text || "").trim());
    if (!m) return String(text || "");
    const n = +m[1];
    return plural(n, { m: "minute", h: "hour", d: "day" }[m[2]]);
  }

  // A wait step that only listens to its own timer decides at once: it is a check, not a wait.
  function stepKind(step) {
    if (!step) return "manager";
    if (step.type === "wait" && step.do && !(step.for || []).some((t) => !INNER_EVENTS.has(t))) return "check";
    return step.type;
  }

  const stepTitle = (id) => (id === "manager" ? "Manager agent" : human(id));

  function targetWords(to) {
    if (to === "end.done") return "Done";
    if (to === "end.dropped") return "Dropped";
    if (to === "end.parked") return "Parked, waits for you";
    if (to === "manager") return "Manager agent decides";
    return stepTitle(to);
  }

  const targetTone = (to) => ({ "end.done": "ok", "end.dropped": "off", "end.parked": "needs", manager: "mgr" }[to] || "step");

  // Every way out of a step: `on.<outcome>`, the wait step's `after` timeout, and the moves its
  // hook may make (`moves`, when the workflow file names them).
  function exitsOf(wf, step) {
    const out = [];
    const optionLabel = (id) => ((step.options || []).find((o) => o.id === id) || {}).label;
    for (const [label, to] of Object.entries(step.on || {})) {
      let text = (OUTCOME_WORDS[step.type] || {})[label];
      if (step.type === "ask" && step.questions) text = "you answer every question";
      else if (step.type === "ask") text = label === "text" ? "you type an answer" : "you choose “" + (optionLabel(label) || label) + "”";
      if (step.type === "wait") text = eventWords(label);
      out.push({ from: step.id, to, label, text: text || label, kind: "on" });
    }
    for (const [to, text] of Object.entries(step.moves || {})) {
      out.push({ from: step.id, to, label: text, text, kind: "move" });
    }
    if (step.after) {
      const [d, to] = step.after.split("->").map((x) => x.trim());
      out.push({ from: step.id, to, label: "after " + d, text: "nothing happens for " + spanWords(d), kind: "after" });
    }
    return out;
  }

  // Steps to `end.done` from a step without passing `not`, over every way out but the manager (Infinity: never).
  // Breadth first: a workflow with many ways back has far too many paths to try each one.
  function toDone(wf, id, not) {
    const seen = new Set([not, id]);
    for (let n = 0, at = [id]; at.length; n++) {
      if (at.includes("end.done")) return n;
      const next = [];
      for (const step of at.map((x) => stepById(wf, x)).filter(Boolean)) {
        for (const e of exitsOf(wf, step)) {
          if (e.to === "manager" || e.kind === "after" || seen.has(e.to)) continue;
          seen.add(e.to);
          next.push(e.to);
        }
      }
      at = next;
    }
    return Infinity;
  }

  // The step a goal goes to when all goes well. The API sorts `on` by name, so the order in
  // the workflow file is lost: a wait or an ask takes the way that reaches "done" soonest.
  function happyTarget(wf, step) {
    const on = step.on || {};
    if (step.type === "job") return on.ok;
    if (step.type === "effect") return on.sent;
    if (step.type === "fanout") return on.all_done;
    const tos = [...new Set(exitsOf(wf, step).filter((e) => e.kind !== "after" && e.to !== "manager").map((e) => e.to))];
    const at = (t) => wf.steps.findIndex((x) => x.id === t);
    const steps = tos.filter((t) => !t.startsWith("end.")).map((t) => [toDone(wf, t, step.id), t])
      .sort((x, y) => x[0] - y[0] || at(x[1]) - at(y[1]));
    if (steps.length) return steps[0][1];
    return tos.includes("end.done") ? "end.done" : tos[0] || null;
  }

  // The main path: from the start, the happy way to an end. A step whose hook moves the goal
  // without saying where (an older workflow file) falls through to the next step in the file.
  function mainPath(wf) {
    const path = [];
    let id = wf.start;
    while (id && !path.includes(id)) {
      const step = stepById(wf, id);
      if (!step) break;
      path.push(id);
      let next = happyTarget(wf, step);
      if (!next && step.type === "wait") {
        const after = wf.steps[wf.steps.indexOf(step) + 1];
        next = after ? after.id : null;
      }
      id = next;
    }
    return path;
  }

  // Where the main path ends: `end.done`, `end.dropped`, `end.parked`, or null.
  function pathEnd(wf, path) {
    const last = stepById(wf, path[path.length - 1]);
    const to = last ? happyTarget(wf, last) : null;
    return to && to.startsWith("end.") ? to : null;
  }

  function workerWords(step) {
    if (step.worker === "@route") return "the worker the pack picks for this goal";
    if (step.worker === "@same") return "the same worker as the job before";
    return step.worker || "a worker";
  }

  // One plain sentence per step, when the workflow file gives no `note`.
  function stepSentence(wf, step) {
    if (step.note) return step.note;
    const kind = stepKind(step);
    if (kind === "job") {
      return step.mode === "cleanup" ? cap(workerWords(step)) + " cleans up: it closes its session and its run folder."
                                     : cap(workerWords(step)) + " runs one session for this step.";
    }
    if (kind === "check") return NAME + " checks the result of the step before and picks the next step by rule.";
    if (kind === "wait") {
      const outside = (step.for || []).filter((t) => !INNER_EVENTS.has(t)).map(eventWords);
      return outside.length ? "Waits until " + outside.join(", or ") + "." : "Waits.";
    }
    if (kind === "ask") return "Asks you: “" + clip(step.text, 160) + "”";
    if (kind === "effect") return "Sends: " + effectName(step.effect) + ".";
    if (kind === "fanout") return "Starts one child goal per item" + (step.start_all ? ", all at once." : ", one after the other.");
    return "The manager agent takes one turn and picks an action.";
  }

  function cronWords(cron) {
    const p = String(cron || "").trim().split(/\s+/);
    if (p.length !== 5 || !/^\d+$/.test(p[0]) || !/^\d+$/.test(p[1]) || p[2] !== "*" || p[3] !== "*") return cron;
    const at = p[1].padStart(2, "0") + ":" + p[0].padStart(2, "0");
    if (p[4] === "*") return "every day at " + at;
    if (p[4] === "1-5") return "on weekdays at " + at;
    return cron;
  }

  // What starts a workflow, from the pack's own rows.
  function startRows(cat, wf) {
    const pack = cat.packs.find((p) => p.name === wf.pack) || {};
    const handles = new Set(wf.handles || []);
    const out = [];
    const said = !!wf.starts;   // the workflow file already says it in its own words
    for (const it of pack.intake || []) {
      if (it.workflow === wf.name && !said) out.push("You can ask the bot for it in your own words.");
    }
    for (const sc of pack.schedules || []) {
      if (handles.has(sc.goal_kind)) out.push("Schedule “" + sc.name + "”: " + cronWords(sc.cron) + (sc.enabled ? "." : " (switched off)."));
    }
    for (const r of pack.on_event || []) {
      if (handles.has(r.goal_kind) && !said) out.push("By itself when " + eventWords(r.type) + ".");
    }
    for (const r of pack.idle_ask || []) {
      if (handles.has(r.goal_kind) && !said) out.push("After a " + r.worker + " session sits idle " + plural(r.days, "day") + " and you tap End.");
    }
    return [...new Set(out)];
  }

  // --- live connection ----------------------------------------------------------------------

  function setOnline(on) {
    if (st.online === on) return;
    st.online = on;
    CONN.dataset.state = on ? "live" : "offline";
    CONN.textContent = on ? "live" : "offline · reconnecting";
    updateFreshness();
  }

  function lost() {
    const quiet = st.quiet;
    st.quiet = false;
    clearTimeout(st.stallTimer);
    st.stallTimer = null;
    setOnline(false);
    if (!quiet && VIEW.firstChild && document.body.dataset.stale !== "1") showStale(st.freshAt || Date.now());
    st.caughtUp = false;
    clearTimeout(st.retryTimer);
    st.retryTimer = setTimeout(openStream, RETRY_MS);
  }

  // Cut a hung or superseded stream without flashing offline, and open a fresh one immediately.
  function reopenStream() {
    clearTimeout(st.stallTimer);
    st.stallTimer = null;
    clearTimeout(st.retryTimer);
    st.retryTimer = null;
    const old = st.stream;
    st.stream = null;
    st.streamConnected = false;
    if (old) {
      try { old.abort(); } catch (_) {}
    }
    openStream();
  }

  async function openStream() {
    if (st.stream) return;
    const ctl = new AbortController();
    st.stream = ctl;
    st.streamOpenedAt = Date.now();
    st.streamConnected = false;
    let active = false;
    try {
      const after = st.lastSeq || 0;
      const q = after ? "?after=" + after : "";
      const r = await fetch("v1/stream" + q, { cache: "no-store", signal: ctl.signal,
                                                headers: { Accept: "text/event-stream" } });
      if (!r.ok || !r.body) throw new Error("stream answered " + r.status);
      if (st.stream !== ctl) return;
      st.streamConnected = true;
      if (after > st.streamSeq) st.streamSeq = after;
      setOnline(true);
      if (!st.caughtUp) {
        st.caughtUp = true;
        refreshNow();
      }
      const reader = r.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true }).replace(/\r\n/g, "\n");
        let i;
        while ((i = buf.indexOf("\n\n")) >= 0) {
          onBlock(buf.slice(0, i));
          buf = buf.slice(i + 2);
        }
      }
    } catch (_) {
      // the core went away or the watchdog cut a dead stream
    } finally {
      active = st.stream === ctl;
      if (active) {
        st.stream = null;
        st.streamConnected = false;
      }
    }
    if (active) lost();
  }

  const NOISE_EVENTS = new Set(["tick", "timer.set", "timer.fired"]);
  const WORKFLOW_EVENTS = new Set(["core.started", "goal.created", "goal.step", "goal.state"]);
  const MACHINE_EVENTS = new Set(["core.started", "core.paused", "core.resumed", "runner.online",
    "job.leased", "job.started", "job.result", "job.lost", "job.cancelled", "job.cleaned"]);
  const DECISION_EVENTS = new Set(["core.started", "manager.decided", "question.answered", "rule.added", "rule.deleted"]);
  const HISTORY_EVENTS = new Set(["core.started", "goal.state"]);

  function eventAffectsView(ev, r) {
    const t = ev && ev.type;
    if (!t) return true;
    if (t === "core.started" || t === "core.paused" || t === "core.resumed") return true;
    if (r.view === "events") {
      if (st.evFilter.type) return t === st.evFilter.type;
      if (st.evFilter.group === "all") return true;
      const grp = EVENT_GROUPS.find((g) => g[0] === st.evFilter.group);
      return !grp || !grp[2].length || grp[2].includes(t);
    }
    if (NOISE_EVENTS.has(t)) return false;
    if (r.view === "workflows" || r.view === "workflow") return WORKFLOW_EVENTS.has(t);
    if (r.view === "machines") return MACHINE_EVENTS.has(t);
    if (r.view === "decisions") return DECISION_EVENTS.has(t);
    if (r.view === "history") return HISTORY_EVENTS.has(t);
    if (r.view === "usage") return t !== "job.progress" && t !== "session.status" && t !== "runner.online";
    return true;
  }

  function onBlock(block) {
    let data = "";
    for (const line of block.split("\n")) {
      if (line.startsWith("data:")) data += line.slice(5).replace(/^ /, "");
    }
    if (!data) return;
    let ev;
    try { ev = JSON.parse(data); } catch (_) { return; }
    st.hasSeq = true;
    if (ev.seq > st.streamSeq) st.streamSeq = ev.seq;
    if (ev.seq > st.lastSeq) st.lastSeq = ev.seq;
    if (st.streamSeq >= st.lastSeq && st.stallTimer) {
      clearTimeout(st.stallTimer);
      st.stallTimer = null;
    }
    if (ev.type === "core.started") { st.catalog = null; st.workers = null; st.agents = null; }
    if (ev.type === "core.paused" || ev.type === "core.resumed") health();
    if (eventAffectsView(ev, route())) refreshSoon();
  }

  // A dead network path never closes the stream, and a proxy or backgrounded browser can buffer
  // it silently. The health check catches both: it advances `lastSeq`, refreshes the view, and
  // reopens a stalled stream when events move forward without arriving on SSE.
  async function health() {
    try {
      const hl = await api("v1/health", { timeout: HEALTH_TIMEOUT_MS, live: true });
      st.health = hl;
      st.skew = ms(hl.time) - Date.now() || 0;
      const seq = Number(hl.last_seq) || 0;
      const startedKey = hl.core_started ? JSON.stringify(hl.core_started) : null;
      const restarted = !!(st.coreStarted && startedKey && startedKey !== st.coreStarted);
      if (startedKey) st.coreStarted = startedKey;
      if (restarted) { st.catalog = null; st.workers = null; st.agents = null; }

      let drifted = false;
      if (!st.hasSeq) {
        st.hasSeq = true;
        st.lastSeq = seq;
        if (!st.streamSeq) st.streamSeq = seq;
      } else if (seq > st.lastSeq) {
        st.lastSeq = seq;
        drifted = true;
      }

      showPaused(hl.paused || []);

      const wasOffline = st.online === false || document.body.dataset.stale === "1";
      if (wasOffline) setOnline(true);

      if (drifted || restarted || wasOffline) {
        refreshSoon();
      } else if (document.body.dataset.stale !== "1") {
        st.syncedAt = Date.now();
        updateFreshness();
      }

      if (!st.stream) {
        clearTimeout(st.retryTimer);
        openStream();
      } else if (!st.streamConnected && Date.now() - st.streamOpenedAt > STREAM_CONNECT_TIMEOUT_MS) {
        reopenStream();
      } else if (seq > st.streamSeq && !st.stallTimer) {
        st.stallTimer = setTimeout(() => {
          st.stallTimer = null;
          if (st.stream && st.lastSeq > st.streamSeq) reopenStream();
        }, STREAM_STALL_MS);
      }
      return hl;
    } catch (_) {
      clearTimeout(st.stallTimer);
      st.stallTimer = null;
      if (st.stream) st.stream.abort();
      else lost();
      return null;
    }
  }

  async function manualRefresh() {
    const btn = $("#refresh");
    if (btn) btn.dataset.spinning = "1";
    try {
      const hl = await health();
      if (hl && (!st.stream || !st.streamConnected || st.lastSeq > st.streamSeq)) {
        reopenStream();
      }
      await render(true);
    } finally {
      if (btn) btn.dataset.spinning = "";
    }
  }

  function setupPullToRefresh() {
    const ptr = $("#ptr");
    const label = $("#ptr-label");
    if (!ptr || !label) return;
    let startY = 0, pulling = false, ready = false;
    const atTop = () => {
      if (st.sheetOpen) return false;
      if (window.scrollY > 0 || VIEW.scrollTop > 0) return false;
      for (const el of VIEW.querySelectorAll("[data-scroll], .pane, .page")) {
        if (el.scrollTop > 0) return false;
      }
      return true;
    };
    document.addEventListener("touchstart", (e) => {
      if (e.touches.length !== 1 || !atTop()) return;
      startY = e.touches[0].clientY;
      pulling = true;
      ready = false;
    }, { passive: true });
    document.addEventListener("touchmove", (e) => {
      if (!pulling || e.touches.length !== 1) return;
      const dy = e.touches[0].clientY - startY;
      if (dy <= 14) {
        ptr.hidden = true;
        ptr.style.height = "0px";
        ready = false;
        return;
      }
      const hPx = Math.min(54, Math.round((dy - 14) * 0.55));
      ptr.hidden = false;
      ptr.style.height = hPx + "px";
      ready = dy >= PTR_THRESHOLD;
      label.textContent = ready ? "Release to refresh" : "Pull to refresh";
    }, { passive: true });
    const reset = () => {
      pulling = false;
      ready = false;
      ptr.style.height = "0px";
      ptr.hidden = true;
    };
    document.addEventListener("touchend", () => {
      if (!pulling) return;
      const go = ready;
      if (!go) return reset();
      pulling = false;
      ready = false;
      ptr.hidden = false;
      ptr.style.height = "38px";
      label.textContent = "Refreshing…";
      manualRefresh().finally(reset);
    }, { passive: true });
    document.addEventListener("touchcancel", reset, { passive: true });
  }

  function watchdog() {
    health().finally(() => setTimeout(watchdog, HEALTH_EVERY_MS));
  }

  // --- rendering ----------------------------------------------------------------------------

  function refreshNow() {
    clearTimeout(st.refreshTimer);
    st.refreshTimer = null;
    render(true);
  }

  // Throttle, not debounce: a steady event stream still re-renders every RENDER_EVERY_MS after
  // the last render finished, and the pending timer is the trailing render that picks up the
  // last events of a burst. A soft render never cancels one in flight (a slow view would then
  // never show anything); it asks for one more render when the current one finishes.
  function refreshSoon() {
    if (st.refreshTimer) return;
    const every = route().view === "goal" ? GOAL_RENDER_EVERY_MS : RENDER_EVERY_MS;
    st.refreshTimer = setTimeout(refreshNow, Math.max(0, st.lastRender + every - Date.now()));
  }

  // A live refresh must not wipe what the owner is typing, which sections are open, or how far
  // a pane is scrolled.
  function saveKeep() {
    const out = { focus: null, caret: null, vals: {}, scroll: {} };
    for (const el of VIEW.querySelectorAll("[data-keep]")) {
      out.vals[el.dataset.keep] = el.tagName === "DETAILS" ? el.open : el.type === "radio" ? el.checked : el.value;
      if (el === document.activeElement) {
        out.focus = el.dataset.keep;
        try { out.caret = [el.selectionStart, el.selectionEnd]; } catch (_) { out.caret = null; }
      }
    }
    for (const el of VIEW.querySelectorAll("[data-scroll]")) {
      out.scroll[el.dataset.scroll] = [el.scrollTop, el.scrollLeft];
    }
    return out;
  }

  function restoreKeep(k, soft, same) {
    for (const el of VIEW.querySelectorAll("[data-keep]")) {
      if (!soft || !(el.dataset.keep in k.vals)) continue;
      if (el.tagName === "DETAILS") el.open = k.vals[el.dataset.keep];
      else if (el.type === "radio") el.checked = k.vals[el.dataset.keep];
      else if (el.value !== k.vals[el.dataset.keep]) el.value = k.vals[el.dataset.keep];
      if (k.focus === el.dataset.keep && document.activeElement !== el) {
        el.focus({ preventScroll: true });
        // without this the caret jumps to the end while the owner types mid-sentence
        if (k.caret && typeof k.caret[0] === "number") try { el.setSelectionRange(k.caret[0], k.caret[1]); } catch (_) { /* not a text field */ }
      }
    }
    for (const el of VIEW.querySelectorAll("[data-scroll]")) {
      const key = el.dataset.scroll;
      if (!(key in k.scroll)) continue;
      if (!same && !key.endsWith("-list")) continue;
      const [top, left] = k.scroll[key];
      if (el.scrollTop !== top) el.scrollTop = top;
      if (el.scrollLeft !== left) el.scrollLeft = left;
    }
  }

  // Stable identity for list items and sections so in-place morphing keeps nodes (and their
  // scroll, open folds, and focus) instead of tearing down and replacing the whole view.
  function nodeKey(el) {
    if (!(el instanceof Element)) return null;
    if (el.id) return "#" + el.id;
    const d = el.dataset;
    if (!d) return null;
    return d.keep || d.scroll || d.goalCard || d.job || d.question || d.effectCard ||
           d.prGoal || d.parked || d.harness || d.machineCard || d.check || d.window ||
           d.quota || d.decision || d.finished || d.rule || d.delegatedJob || d.workflow ||
           d.step || d.team || d.col || d.group || d.peekHost || d.peekDrawer || null;
  }

  function morphAttrs(cur, next, soft) {
    if (cur._ev) {
      for (const ev of Object.keys(cur._ev)) {
        if (!next._ev || !(ev in next._ev)) cur._ev[ev] = null;
      }
    }
    if (next._ev) {
      for (const [ev, fn] of Object.entries(next._ev)) {
        if (fn) bindEv(cur, ev, fn);
      }
    }
    const isDetails = cur.tagName === "DETAILS";
    const isCtl = /^(INPUT|TEXTAREA|SELECT)$/.test(cur.tagName);
    const keepVal = soft && isCtl && (cur === document.activeElement || !!(cur.dataset && cur.dataset.keep));
    for (const attr of [...cur.attributes]) {
      const name = attr.name;
      if (soft && isDetails && name === "open") continue;
      if (keepVal && (name === "value" || name === "checked")) continue;
      if (!next.hasAttribute(name)) cur.removeAttribute(name);
    }
    for (const attr of next.attributes) {
      const name = attr.name;
      if (soft && isDetails && name === "open") continue;
      if (keepVal && (name === "value" || name === "checked")) continue;
      if (cur.getAttribute(name) !== attr.value) cur.setAttribute(name, attr.value);
    }
    if (cur.tagName === "INPUT" && !keepVal) {
      if (cur.type === "checkbox" || cur.type === "radio") {
        if (cur.checked !== next.checked) cur.checked = next.checked;
      } else if (cur.value !== next.value) {
        cur.value = next.value;
      }
    } else if (cur.tagName === "TEXTAREA" && !keepVal) {
      if (cur.value !== next.value) cur.value = next.value;
    } else if (cur.tagName === "OPTION") {
      if (cur.selected !== next.selected) cur.selected = next.selected;
    }
    return keepVal;
  }

  function morphChildren(cur, next, soft) {
    const keyed = new Map();
    for (let ch = cur.firstChild; ch; ch = ch.nextSibling) {
      const k = nodeKey(ch);
      if (k) {
        const tk = ch.tagName + ":" + k;
        if (!keyed.has(tk)) keyed.set(tk, ch);
      }
    }
    const nextKids = [...next.childNodes];
    let c = cur.firstChild;
    for (const nk of nextKids) {
      const k = nodeKey(nk);
      let m = null;
      if (k) {
        const tk = nk.tagName + ":" + k;
        const hit = keyed.get(tk);
        if (hit && hit.parentNode === cur) {
          m = hit;
          keyed.delete(tk);
        }
      } else if (c && !nodeKey(c) && c.nodeType === nk.nodeType &&
                 (c.nodeType !== 1 || (c.tagName === nk.tagName && c.namespaceURI === nk.namespaceURI))) {
        m = c;
      }
      if (m) {
        if (m !== c) cur.insertBefore(m, c);
        c = m.nextSibling;
        morph(m, nk, soft);
      } else {
        cur.insertBefore(nk, c);
      }
    }
    while (c) {
      const nxt = c.nextSibling;
      cur.removeChild(c);
      c = nxt;
    }
  }

  function morph(cur, next, soft) {
    if (cur.nodeType === 3 && next.nodeType === 3) {
      if (cur.nodeValue !== next.nodeValue) cur.nodeValue = next.nodeValue;
      return;
    }
    if (cur.nodeType !== 1 || next.nodeType !== 1 ||
        cur.tagName !== next.tagName || cur.namespaceURI !== next.namespaceURI) {
      cur.replaceWith(next);
      return;
    }
    const keepVal = morphAttrs(cur, next, soft);
    morphChildren(cur, next, soft);
    if (cur.tagName === "SELECT" && !keepVal && cur.value !== next.value) cur.value = next.value;
  }

  function route() {
    const tag = decodeURIComponent(location.hash.replace(/^#/, "")) || "now";
    if (tag.startsWith("goal-")) return { view: "goal", id: tag.slice(5) };
    if (tag.startsWith("workflow-")) return { view: "workflow", id: tag.slice(9) };
    if (tag.startsWith("job-")) return { view: "job", id: tag.slice(4) };
    return { view: VIEWS[tag] ? tag : "now" };
  }

  const PARENT_VIEW = { goal: "now", job: "now", history: "now", workflow: "workflows" };
  const TITLES = { now: "Now", goal: "Goal", job: "Job", history: "Finished goals", workflows: "Workflows", workflow: "Workflow",
                   workers: "Workers", usage: "Usage", machines: "Machines", decisions: "Decisions", events: "Events" };

  // The top bar: the view's name, and on a detail page (phone) the way back to its list.
  function chrome(r) {
    const tab = PARENT_VIEW[r.view] || r.view;
    for (const a of document.querySelectorAll("#nav a")) {
      a.classList.toggle("on", a.dataset.view === tab);
      if (a.dataset.view === tab) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    }
    $("#title").replaceChildren(h("span", { class: "t-main" }, TITLES[tab]),
      h("span", { class: "t-sub" }, r.view === "goal" || r.view === "job" ? r.id : TITLES[r.view]));
    document.body.dataset.detail = PARENT_VIEW[r.view] ? "1" : "";
    document.body.dataset.solo = r.view === "history" ? "1" : "";   // a sub page with no list beside it
    const back = $("#back");
    back.hidden = !PARENT_VIEW[r.view];
    back.setAttribute("href", "#" + tab);
    $("#back-label").textContent = TITLES[tab];
    document.body.dataset.tab = tab;
  }

  async function render(soft) {
    if (soft && (st.rendering || st.touching)) {
      st.renderAgain = true;
      return;
    }
    const r = route();
    const n = ++st.renderN;
    st.rendering = true;
    st.renderAgain = false;
    chrome(r);
    document.body.dataset.loading = "1";
    st.staleAt = null;
    if (r.view !== "now" && r.view !== "goal") api("v1/now", { live: true }).then(setNeeds, () => {});
    const name = r.view + (r.id ? ":" + r.id : "");
    try {
      const node = await VIEWS[r.view](r);
      if (n !== st.renderN) return;
      const staleAt = st.staleAt;
      const same = document.body.dataset.view === name;
      const keep = saveKeep();
      const y = window.scrollY;
      const vy = VIEW.scrollTop;
      const py = VIEW.firstElementChild ? VIEW.firstElementChild.scrollTop : 0;
      if (soft && same && VIEW.firstElementChild && node instanceof Element &&
          VIEW.firstElementChild.tagName === node.tagName) {
        morph(VIEW.firstElementChild, node, true);
      } else {
        VIEW.replaceChildren(node);
      }
      restoreKeep(keep, soft, same);
      if (same) {
        if (window.scrollY !== y) window.scrollTo(0, y);
        if (VIEW.scrollTop !== vy) VIEW.scrollTop = vy;
        if (VIEW.firstElementChild && VIEW.firstElementChild.scrollTop !== py) VIEW.firstElementChild.scrollTop = py;
      } else {
        window.scrollTo(0, 0);
        VIEW.scrollTop = 0;
        if (VIEW.firstElementChild) VIEW.firstElementChild.scrollTop = 0;
      }
      showStale(staleAt);
      if (staleAt === null) {
        st.freshAt = Date.now();
        st.syncedAt = st.freshAt;
      }
      updateFreshness();
      document.body.dataset.renders = ++st.shown;
      document.body.dataset.view = name;
    } catch (e) {
      if (n !== st.renderN) return;
      if (soft && VIEW.firstChild && e.unreachable && document.body.dataset.stale !== "1") {
        showStale(st.freshAt || Date.now());
      }
      if (!soft || !VIEW.firstChild) {
        showStale(null);
        VIEW.replaceChildren(h("div", { class: "page" }, empty(e.unreachable
          ? NAME + " is unreachable, and this view has no saved copy yet. Open it once while connected."
          : "Cannot load this view: " + e.message)));
        document.body.dataset.view = name + ":error";
      }
    } finally {
      if (n === st.renderN) {
        document.body.dataset.loading = "";
        st.rendering = false;
        st.lastRender = Date.now();
        if (st.renderAgain) {
          st.renderAgain = false;
          refreshSoon();
        }
      }
    }
  }

  // A view drawn from the saved copy says so, and its buttons stay off until the core answers.
  function showStale(at) {
    const el = $("#stale");
    document.body.dataset.stale = at === null ? "" : "1";
    el.hidden = at === null;
    updateFreshness();
    const pb = $("#paused-bar");
    if (pb) for (const c of pb.querySelectorAll("button")) c.disabled = at !== null;
    if (at === null) return;
    el.textContent = "Offline. This is what " + NAME + " showed at " + when(new Date(at).toISOString()) +
      " (" + dur(Date.now() - at) + " ago), not live. Buttons are off until it reconnects.";
    for (const c of VIEW.querySelectorAll("button, input, select, textarea")) c.disabled = true;
  }

  function setNeeds(now) {
    if (!now) return;
    const n = now.questions.length + now.effects.length + now.parked.length;
    st.needs = n;
    const b = $("#badge");
    b.hidden = !n;
    b.textContent = n > 99 ? "99+" : String(n);
    document.title = n ? "(" + n + ") " + NAME : NAME;
    try {
      if (navigator.setAppBadge && !STALE.has(now)) (n ? navigator.setAppBadge(n) : navigator.clearAppBadge()).catch(() => {});
    } catch (_) {
      // no badge support
    }
  }

  // What the health check's `paused` list means, in plain words. Scopes that start `runner:`
  // are health notes of a machine (a logged-out agent, a silent runner); they pause nothing else.
  function pausedWords(scope) {
    const p = String(scope).split(":");
    if (p[0] === "runner" && p.length >= 3) {
      if (p[2] === "silent") return "The runner on " + p[1] + " is silent";
      if (p[3] === "model") return cap(p[2]) + " on " + p[1] + " lacks a model a worker needs";
      return cap(p[2]) + " is logged out on " + p[1];
    }
    const hm = (st.health && Array.isArray(st.health.machines)) ? st.health.machines : [];
    if (hm.some((m) => m.machine === scope)) return scope + " is off for new jobs";
    return scope === "all" ? NAME + " is paused" : "Paused: " + scope;
  }

  function showPaused(list) {
    const el = $("#paused");
    el.hidden = !list.length;
    el.replaceChildren(h("span", { class: "ap-ic" }, plural(list.length, "alert")),
      h("span", { class: "ap-t" }, list.length ? pausedWords(list[0]) + (list.length > 1 ? " +" + (list.length - 1) : "") : ""));
    el.title = list.map(pausedWords).join("\n");
    el.setAttribute("aria-label", list.map(pausedWords).join(". "));
    const bar = $("#paused-bar");
    if (!bar) return;
    const allPaused = list.includes("all");
    bar.hidden = !allPaused;
    if (allPaused) {
      const btn = h("button", {
        type: "button", class: "btn small primary", disabled: document.body.dataset.stale === "1",
        dataset: { adminResume: "all" },
        onclick: (e) => act(e.currentTarget, async () => {
          await post("v1/admin/resume", { scope: "all" });
          await health();
        }, "Resumed " + NAME),
      }, "Resume all");
      bar.replaceChildren(h("span", {}, NAME + " is paused. New jobs will not start."), btn);
    } else {
      bar.replaceChildren();
    }
  }

  const empty = (text, extra) => h("div", { class: "empty" }, h("p", {}, text), extra || null);

  // A section that folds. It keeps its open state across live refreshes.
  function fold(key, title, count, body, open) {
    return h("details", { class: "fold", open: !!open, dataset: { keep: "fold-" + key } },
      h("summary", {}, icon("chevron", "tw"), h("span", { class: "fold-t" }, title),
        count === null || count === undefined ? null : h("span", { class: "count" }, String(count))),
      h("div", { class: "fold-b" }, body));
  }

  const section = (title, count, ...kids) => h("section", { class: "sec" },
    h("h2", {}, title, count === null || count === undefined ? null : h("span", { class: "count" }, String(count))), kids);

  // Two panes: a list and a detail, side by side on a wide window. On a phone `show` picks
  // which one fills the screen ("both" stacks the detail above the list).
  function split(show, list, detail, keys) {
    return h("div", { class: "split", dataset: { show } },
      list ? h("div", { class: "pane pane-list", dataset: { scroll: keys[0] } }, list) : null,
      h("div", { class: "pane pane-detail", dataset: { scroll: keys[1] } }, detail));
  }

  // --- answering and approving --------------------------------------------------------------

  // One form for an ask with several questions: the recommended options are chosen, and one Submit
  // sends an answer for each question (`answers`: question id -> an option or words).
  function answersForm(q) {
    const part = (p) => {
      const opts = p.options || [];
      const keep = "answer-" + q.id + "-" + p.id;
      const pick = (value, label, note, checked) => h("label", { class: "pick" },
        h("input", { type: "radio", name: keep, value, checked, required: true, dataset: { keep: keep + "=" + value } }),
        h("span", {}, label, note ? h("small", { class: "muted" }, note) : null));
      const words = p.allow_text ? h("input", {
        type: "text", placeholder: "Type your answer", "aria-label": p.text, required: !opts.length, dataset: { keep },
        oninput: (e) => {
          const other = e.currentTarget.closest("fieldset").querySelector('input[type=radio][value=""]');
          if (other) other.checked = true;
        },
      }) : null;
      return h("fieldset", { dataset: { part: p.id } }, h("legend", {}, p.text),
        opts.map((o) => pick(o.id, o.label || o.id, [o.recommended ? "Recommended" : "", o.effect || ""].filter(Boolean).join(". "),
                             !!o.recommended)),
        words && opts.length ? pick("", "Other", "", false) : null, words);
    };
    const chosen = (box) => (box.querySelector("input[type=radio]:checked") || { value: "" }).value;
    return h("form", { class: "ask-form", dataset: { answerForm: q.id }, onsubmit: (e) => {
      e.preventDefault();
      const answers = {};
      for (const box of e.currentTarget.querySelectorAll("[data-part]")) {
        const option = chosen(box);
        answers[box.dataset.part] = option ? { option } : { text: box.querySelector("input[type=text]").value.trim() };
      }
      act(e.submitter, () => post("v1/questions/" + enc(q.id) + "/answer", { answers }), "Answers sent");
    } }, q.questions.map(part), h("button", { type: "submit", class: "primary", onclick: (e) => {
      // before the browser checks the form: words are needed where "Other" is chosen
      for (const box of e.currentTarget.closest("form").querySelectorAll("[data-part]")) {
        const words = box.querySelector("input[type=text]");
        if (words) words.required = !chosen(box);
      }
    } }, "Submit"));
  }

  function answerControls(q) {
    if (q.questions) return answersForm(q);
    const opts = (q.options || []).map((o) => h("button", {
      class: "opt" + (o.recommended ? " primary" : ""), title: o.effect || null,
      dataset: { answer: q.id, option: o.id },
      onclick: (e) => act(e.currentTarget, () => post("v1/questions/" + enc(q.id) + "/answer", { option: o.id }),
                          "Answer sent: " + clip(o.label, 40)),
    }, h("span", { class: "opt-l" }, clip(o.label, 80)),
       o.recommended || o.effect ? h("small", {}, [o.recommended ? "Recommended" : "", o.effect || ""].filter(Boolean).join(". ")) : null));
    let form = null;
    if (q.allow_text) {
      const input = h("input", { type: "text", placeholder: "Or type your answer", "aria-label": "Answer " + q.id,
                                 dataset: { keep: "answer-" + q.id } });
      form = h("form", { class: "inline", dataset: { answerText: q.id }, onsubmit: (e) => {
        e.preventDefault();
        const inp = e.currentTarget.querySelector("input");
        const text = inp.value.trim();
        if (!text) return;
        act(e.submitter, async () => {
          await post("v1/questions/" + enc(q.id) + "/answer", { text });
          inp.value = "";
        }, "Answer sent");
      } }, input, h("button", { type: "submit" }, "Answer"));
    }
    const hint = q.job && !isBlockedQuestion(q)
      ? h("p", { class: "muted small", dataset: { questionActionHint: q.id } },
          "Choosing an option only replies to the paused session; external writes still ask separately.")
      : null;
    return [hint, opts.length ? h("div", { class: "answers" }, opts) : null, form];
  }

  // Why the tap is asked (the goal's summary), or why Roci cannot send it at all.
  function effectWhy(d) {
    if (d.broken) return h("p", { class: "rejected" }, NAME + " cannot read this action, so it cannot be sent: " + clip(d.broken, 300));
    return d.why ? h("p", {}, clip(d.why, 700)) : null;
  }

  function isAutoFixing(e, d) {
    return !!(e && e.state === "waiting_tap" && d && d.broken && e.self_fix &&
      (e.self_fix.status === "running" || e.self_fix.status === "queued"));
  }

  function effectFixBanner(e, d) {
    if (!d || !d.broken || !e || e.state !== "waiting_tap") return null;
    const fx = e.self_fix;
    if (fx && fx.status === "running" && fx.id) {
      return h("p", { class: "muted", dataset: { selfFix: fx.id } },
        "Auto-fix ", h("a", { href: "#goal-" + fx.id }, fx.id), " is fixing this automatically. No tap needed yet.");
    }
    if (fx && fx.status === "queued") {
      return h("p", { class: "muted", dataset: { selfFix: "queued" } },
        "An automatic fix is queued for this card. No tap needed yet.");
    }
    if (fx && fx.status === "ended" && fx.id) {
      return h("p", { class: "muted", dataset: { selfFix: fx.id } },
        "Auto-fix ", h("a", { href: "#goal-" + fx.id }, fx.id), " (" + (fx.state || "ended") + ") ended without clearing this error.");
    }
    return h("p", { class: "muted", dataset: { selfFix: "pending" } },
      NAME + " checks broken cards automatically; wait a moment or Skip.");
  }

  // Previews stay visible while the full draft can be opened before approval.
  function effectDraft(e, d, limit) {
    if (!d.preview) return d.draft ? h("blockquote", { class: "draft" }, clip(d.draft, limit)) : null;
    return [h("ul", { class: "plain" }, d.preview.split("\n").map((line) => h("li", {}, line))),
      d.draft ? fold("draft-" + e.id, "Read details", null, h("blockquote", { class: "draft" }, d.draft)) : null];
  }

  function effectControls(e, d) {
    const reply = h("form", { class: "inline", dataset: { effectReply: e.id, keep: "reply-" + e.id },
      onsubmit: (ev) => {
        ev.preventDefault();
        const input = ev.currentTarget.querySelector("input");
        const text = input.value;
        if (!text.trim()) return;
        act(ev.currentTarget.querySelector("button"), async () => {
          await post("v1/say", { text, reply_to: e.id });
          if (input.value === text) input.value = "";
        }, "Sent to " + NAME + " — card stays waiting until you tap Send or Skip");
      },
    }, h("input", { type: "text", placeholder: "Message this goal (keeps card waiting)", "aria-label": "Reply to " + e.id,
                     enterkeyhint: "send", dataset: { keep: "reply-text-" + e.id } }),
       h("button", { type: "submit" }, "Reply"));
    const replyNote = h("p", { class: "muted small", dataset: { effectReplyHint: e.id } },
      "Replying messages " + NAME + "/the session without sending or skipping this card.");
    return [h("div", { class: "actions" },
      d && d.broken ? null : h("button", { class: "primary", dataset: { effect: e.id, action: "approve" },
                    onclick: (ev) => act(ev.currentTarget, () => post("v1/effects/" + enc(e.id) + "/approve"), "Sent " + e.id) },
        icon("send"), "Send"),
      h("button", { dataset: { effect: e.id, action: "decline" },
                    onclick: (ev) => act(ev.currentTarget, () => post("v1/effects/" + enc(e.id) + "/decline"), "Skipped " + e.id) }, "Skip")), reply, replyNote];
  }

  const goalTitle = (goals, id) => { const g = goals[id]; return g ? g.title || id : id; };

  function questionAgent(q) {
    return q.agent_title ? h("p", { class: "muted" }, "Asked by " + q.agent_title) : null;
  }

  const isBlockedQuestion = (q) => !!(q && q.state === "open" && q.job && Array.isArray(q.tags) && q.tags.includes("blocked"));

  function peekState(key) {
    return (st.peeks[key] = st.peeks[key] || { open: false, loading: false, data: null, error: "" });
  }

  function paintKeyFeedback(key) {
    const fb = st.keyFb[key];
    for (const el of VIEW.querySelectorAll('[data-key-fb="' + CSS.escape(key) + '"]')) {
      el.textContent = fb ? fb.text : "";
      el.className = "key-fb" + (fb && fb.bad ? " rejected" : "");
      el.hidden = !(fb && fb.text);
    }
  }

  function setKeyFeedback(key, text, bad) {
    const prev = st.keyFb[key];
    if (prev && prev.timer) clearTimeout(prev.timer);
    const timer = setTimeout(() => {
      if (st.keyFb[key] && st.keyFb[key].timer === timer) {
        delete st.keyFb[key];
        paintKeyFeedback(key);
      }
    }, 4000);
    st.keyFb[key] = { text, bad: !!bad, timer };
    paintKeyFeedback(key);
  }

  // `question`: the card of the dialog the key is for, when the buttons are on one
  function quickKeyBar(key, jobId, question) {
    const fb = st.keyFb[key];
    return h("div", { class: "key-bar", dataset: { keyBar: jobId } },
      QUICK_KEYS.map(([val, label, fbLabel]) => h("button", {
        type: "button", class: "btn small key-btn",
        dataset: { sendKey: val, keyJob: jobId },
        onclick: async (e) => {
          const btn = e.currentTarget;
          btn.disabled = true;
          try {
            const r = await post("v1/jobs/" + enc(jobId) + "/keys", question ? { keys: val, question } : { keys: val });
            problem("");
            if (r && r.unsure) setKeyFeedback(key, fbLabel + " may not have been pressed. Look at the session.", true);
            else setKeyFeedback(key, "Sent " + fbLabel + (r && r.queued ? " (queued)" : ""), false);
            const ps = st.peeks[key];
            if (ps && ps.open) {
              setTimeout(() => {
                if (st.peeks[key] && st.peeks[key].open) fetchPeek(key, jobId, ps.showKeysInPeek);
              }, 350);
            }
          } catch (err) {
            setKeyFeedback(key, "Failed: " + err.message, true);
          } finally {
            btn.disabled = false;
          }
        },
      }, label)),
      h("span", {
        class: "key-fb" + (fb && fb.bad ? " rejected" : ""), role: "status",
        hidden: !(fb && fb.text), dataset: { keyFb: key },
      }, fb ? fb.text : ""));
  }

  function renderPeekDrawer(key, jobId, showKeysInPeek) {
    const ps = peekState(key);
    ps.showKeysInPeek = !!showKeysInPeek;
    if (!ps.open) return null;
    const d = ps.data;
    const titleBits = [];
    if (d && d.terminal) titleBits.push(d.terminal);
    else titleBits.push("Terminal " + jobId);
    if (d && d.source) titleBits.push(d.source === "hc" ? "live" : d.source);
    return h("div", { class: "peek", dataset: { peekDrawer: key, peekJob: jobId } },
      h("div", { class: "peek-h" },
        h("span", { class: "code" }, titleBits.join(" · ")),
        h("button", {
          type: "button", class: "btn small", disabled: ps.loading || null,
          dataset: { peekRefresh: jobId },
          onclick: () => fetchPeek(key, jobId, showKeysInPeek),
        }, ps.loading ? "Reading…" : "Refresh")),
      ps.error ? h("p", { class: "rejected small" }, ps.error)
        : ps.loading && !d ? h("p", { class: "muted small" }, "Reading terminal…")
        : h("pre", { class: "peek-pre", dataset: { peekScreen: jobId } }, (d && d.screen) || "No screen output."),
      showKeysInPeek ? quickKeyBar(key, jobId) : null);
  }

  function paintPeek(key, jobId, showKeysInPeek) {
    const ps = peekState(key);
    const esc = CSS.escape(key);
    for (const btn of VIEW.querySelectorAll('[data-peek-key="' + esc + '"]')) {
      btn.setAttribute("aria-expanded", ps.open ? "true" : "false");
      btn.classList.toggle("on", ps.open);
      btn.textContent = ps.open ? "Hide peek" : "Peek";
    }
    const drawer = renderPeekDrawer(key, jobId, showKeysInPeek);
    for (const host of VIEW.querySelectorAll('[data-peek-host="' + esc + '"]')) {
      host.hidden = !drawer;
      if (drawer) host.replaceChildren(drawer.cloneNode ? renderPeekDrawer(key, jobId, showKeysInPeek) : drawer);
      else host.replaceChildren();
    }
  }

  async function fetchPeek(key, jobId, showKeysInPeek) {
    const ps = peekState(key);
    ps.loading = true;
    ps.error = "";
    paintPeek(key, jobId, showKeysInPeek);
    try {
      const r = await api("v1/jobs/" + enc(jobId) + "/screen", { live: true, timeout: 5000 });
      ps.data = r;
      ps.error = "";
    } catch (err) {
      ps.error = err.message;
    } finally {
      ps.loading = false;
      paintPeek(key, jobId, showKeysInPeek);
    }
  }

  function peekButton(key, jobId, showKeysInPeek) {
    const ps = peekState(key);
    return h("button", {
      type: "button", class: "btn small" + (ps.open ? " on" : ""),
      "aria-expanded": ps.open ? "true" : "false",
      dataset: { peekBtn: jobId, peekKey: key },
      onclick: () => {
        const cur = peekState(key);
        cur.open = !cur.open;
        if (cur.open) fetchPeek(key, jobId, showKeysInPeek);
        else paintPeek(key, jobId, showKeysInPeek);
      },
    }, ps.open ? "Hide peek" : "Peek");
  }

  function peekHost(key, jobId, showKeysInPeek) {
    const drawer = renderPeekDrawer(key, jobId, showKeysInPeek);
    return h("div", { class: "peek-host", hidden: !drawer, dataset: { peekHost: key } }, drawer);
  }

  function disarmCancel(jobId) {
    const arm = st.cancelArmed[jobId];
    if (arm && arm.timer) clearTimeout(arm.timer);
    delete st.cancelArmed[jobId];
  }

  function cancelJobControls(j) {
    if (!ACTIVE_JOB.includes(j.state)) return null;
    if (st.cancelArmed[j.id]) {
      return [
        h("button", {
          type: "button", class: "btn small danger cancel-confirm",
          dataset: { jobCancelConfirm: j.id },
          onclick: (e) => {
            disarmCancel(j.id);
            act(e.currentTarget, () => post("v1/jobs/" + enc(j.id) + "/cancel"), "Cancelled " + j.id);
          },
        }, "Confirm cancel"),
        h("button", {
          type: "button", class: "btn small",
          dataset: { jobCancelKeep: j.id },
          onclick: () => { disarmCancel(j.id); render(true); },
        }, "Keep"),
      ];
    }
    return h("button", {
      type: "button", class: "btn small danger",
      dataset: { jobCancel: j.id },
      onclick: () => {
        disarmCancel(j.id);
        const timer = setTimeout(() => {
          if (st.cancelArmed[j.id] && st.cancelArmed[j.id].timer === timer) {
            delete st.cancelArmed[j.id];
            render(true);
          }
        }, 6000);
        st.cancelArmed[j.id] = { timer };
        render(true);
      },
    }, "Cancel");
  }

  function jobControls(j, ss, hasBlockedQ, keyPrefix) {
    const isActive = ACTIVE_JOB.includes(j.state);
    const canPeek = isActive || !!(ss && !ss.closed);
    const showKeysInline = isActive && (hasBlockedQ || (ss && ss.status === "blocked"));
    const showKeysInPeek = isActive && !showKeysInline;
    const allowRetry = RETRYABLE_JOB.includes(j.state);
    const key = (keyPrefix || "job") + ":" + j.id;
    if (!canPeek && !allowRetry && !isActive) return null;
    return [
      h("div", { class: "job-actions", dataset: { jobActions: j.id } },
        canPeek ? peekButton(key, j.id, showKeysInPeek) : null,
        showKeysInline ? quickKeyBar(key, j.id) : null,
        allowRetry ? h("button", {
          type: "button", class: "btn small",
          dataset: { jobRetry: j.id },
          onclick: (e) => act(e.currentTarget, () => post("v1/jobs/" + enc(j.id) + "/retry"), "Retry started"),
        }, "Retry") : null,
        cancelJobControls(j)),
      canPeek ? peekHost(key, j.id, showKeysInPeek) : null,
    ];
  }

  function blockedQuestionControls(q, keyPrefix) {
    if (!isBlockedQuestion(q)) return null;
    const key = (keyPrefix || "q") + ":" + q.id;
    return [
      h("div", { class: "q-ctl", dataset: { blockedCtl: q.id } },
        peekButton(key, q.job, false),
        quickKeyBar(key, q.job, q.id)),
      peekHost(key, q.job, false),
    ];
  }

  // --- unified links, origin, files and usage helpers ----------------------------------------

  function parseUrl(url) {
    try { return new URL(url); } catch (_) { return null; }
  }

  function hostLabel(url) {
    const u = parseUrl(url);
    return u ? u.hostname.replace(/^www\./, "") : "Link";
  }

  function cleanChannelName(ch) {
    if (!ch || typeof ch !== "string") return "";
    return ch.trim().replace(/^#/, "");
  }

  function isDmChannelId(ch) {
    return /^D[A-Z0-9]{6,}$/.test(String(ch || "").trim());
  }

  function isSlackUrl(url) {
    const u = parseUrl(url);
    return Boolean(u && /(^|\.)slack\.com$/i.test(u.hostname) && u.pathname.startsWith("/archives/"));
  }

  // Jira Cloud sites live on <site>.atlassian.net; a self-hosted Jira is known by its /browse/KEY-1 path.
  function isJiraUrl(url) {
    const u = parseUrl(url);
    if (!u) return false;
    const host = u.hostname.toLowerCase();
    return host.endsWith(".atlassian.net") || /^\/browse\/[A-Z][A-Z0-9_]+-\d+(?:\/|$)/i.test(u.pathname);
  }

  function linkLabel(key, url, channelName) {
    const k = String(key || "").toLowerCase();
    const u = parseUrl(url);
    const host = u ? u.hostname.replace(/^www\./, "").toLowerCase() : "";
    const path = u ? u.pathname : "";
    if (k === "pr") return "Pull request";
    if (host === "github.com") {
      const ghPr = /^\/[^/]+\/[^/]+\/pull\/(\d+)/i.exec(path);
      if (ghPr) return k && !["source", "url", "permalink"].includes(k) ? human(key) : "PR #" + ghPr[1];
    }
    if (k === "slack" || isSlackUrl(url)) {
      const ch = cleanChannelName(channelName);
      if (ch && !isDmChannelId(ch)) return "Slack #" + ch;
      if (ch && isDmChannelId(ch)) return "Slack DM";
      return "Slack thread";
    }
    if (host === "linear.app") {
      const lin = /^\/[^/]+\/issue\/([A-Z][A-Z0-9]+-\d+)/i.exec(path);
      if (lin) return "Linear " + lin[1];
      return k && !["source", "url"].includes(k) ? human(key) : "Linear";
    }
    if (isJiraUrl(url)) {
      const jira = /^\/browse\/([A-Z][A-Z0-9_]+-\d+)/i.exec(path);
      if (jira) return "Jira " + jira[1].toUpperCase();
      return k && !["source", "url"].includes(k) ? human(key) : "Jira";
    }
    if (host === "solscan.io") {
      const sol = /^\/tx\/([A-Za-z0-9]+)/i.exec(path);
      if (sol) return "Solscan " + sol[1].slice(0, 6) + "…";
    }
    if (host === "claude.ai" && path.startsWith("/artifact/")) {
      return k && !["source", "url"].includes(k) ? human(key) : "Artifact";
    }
    if (k && !["permalink", "url", "start", "source"].includes(k)) return human(key);
    return host || "Link";
  }

  const TEXT_URL_RE = new RegExp("https?:" + "/" + "/[^\\s<>|\"')]+", "g");
  const SLACK_LINK_LABEL_RE = new RegExp("<(https?:" + "/" + "/[^|>]+)\\|([^>]+)>", "g");
  const SLACK_LINK_BARE_RE = new RegExp("<(https?:" + "/" + "/[^>]+)>", "g");

  function extractTextUrls(text) {
    if (typeof text !== "string" || !text) return [];
    const out = [];
    const seen = new Set();
    TEXT_URL_RE.lastIndex = 0;
    let m;
    while ((m = TEXT_URL_RE.exec(text)) !== null) {
      const u = m[0].replace(/[.,;:!?]+$/, "");
      if (!isUrl(u) || isSlackUrl(u)) continue;
      if (seen.has(u)) continue;
      seen.add(u);
      out.push(u);
      if (out.length >= 4) break;
    }
    return out;
  }

  function cleanSlackExcerpt(text) {
    if (typeof text !== "string") return "";
    return text
      .replace(SLACK_LINK_LABEL_RE, "$2 ($1)")
      .replace(SLACK_LINK_BARE_RE, "$1")
      .replace(/<@[A-Z0-9]+\|([^>]+)>/g, "@$1")
      .replace(/<#[A-Z0-9]+\|([^>]+)>/g, "#$1");
  }

  function goalLinks(g, d) {
    if (!g) return [];
    const facts = g.facts || {};
    const pg = (d && d.parent_goal) || null;
    const gi = g.inputs || {};
    const pi = (pg && pg.inputs) || {};
    const chName = gi.channel_name || pi.channel_name || "";
    const items = [];
    const seenUrls = new Set();

    const hasSourceUrl = [gi.permalink, gi.url, gi.start, pi.permalink, pi.url]
      .some((u) => isUrl(u));

    const pushUrl = (key, url, label, extra) => {
      if (!isUrl(url) || seenUrls.has(url)) return;
      seenUrls.add(url);
      items.push({ key: key || "link", url, label: label || linkLabel(key, url, chName), ...(extra || {}) });
    };

    // 1. Explicit goal.links first (preserves [data-link=pr], [data-link=ticket], etc.)
    for (const [k, v] of Object.entries(g.links || {})) {
      const url = isUrl(v) ? v : (facts[k] || {}).url;
      if (k === "subject" && !isUrl(url) && hasSourceUrl) continue;
      if (isUrl(url)) {
        const label = k === "pr" ? "Pull request"
          : k === "ticket" ? ("Ticket " + (isUrl(v) ? "" : v)).trim()
          : linkLabel(k, url, chName);
        pushUrl(k, url, label);
      } else {
        const label = k === "ticket" ? ("Ticket " + v).trim() : (human(k) + " " + v).trim();
        items.push({ key: k, url: null, label });
      }
    }

    // 2. URL-bearing inputs on this goal, then its parent goal
    for (const src of [gi, pi]) {
      for (const k of ["permalink", "url", "start", "parent_pr", "api_url"]) {
        const u = src[k];
        if (!isUrl(u)) continue;
        const key = isSlackUrl(u) ? "slack" : k === "permalink" ? "source" : k;
        pushUrl(key, u, linkLabel(key, u, chName), { primary: key === "slack" });
      }
    }

    // 3. Links created by effects (e.g. linear.create tickets, linear.comment, slack.reply)
    for (const e of (d && d.effects) || []) {
      // the store keeps `{dry_run, result}`; the receipt the effect returned is the inner `result`
      const outer = e && e.result;
      const res = outer && typeof outer.result === "object" && outer.result ? outer.result : outer;
      if (!res || typeof res !== "object") continue;
      if (Array.isArray(res.created)) {
        for (const c of res.created) {
          if (c && isUrl(c.url)) {
            const tid = c.ticket || c.ref || "";
            const tracker = isJiraUrl(c.url) ? "Jira" : "Linear";
            pushUrl((tid || "ticket").toLowerCase(), c.url, tid ? tracker + " " + tid : tracker + " ticket");
          }
        }
      }
      if (isUrl(res.comment)) pushUrl("comment", res.comment, (isJiraUrl(res.comment) ? "Jira" : "Linear") + " comment");
      if (isUrl(res.permalink)) pushUrl("slack_reply", res.permalink, "Slack reply");
    }

    // 4. External URLs emitted by job outputs
    for (const j of (d && d.jobs) || []) {
      for (const o of ((j && j.result && j.result.outputs) || [])) {
        if (o && isUrl(o.url)) {
          const k = String(o.name || "output").toLowerCase();
          pushUrl(k, o.url, linkLabel(o.name || "", o.url, chName));
        }
      }
    }

    // 5. External URLs mentioned inside the origin excerpt (e.g. Solscan tx, GitHub, docs)
    if (d) {
      const ex = gi.text_excerpt || pi.text_excerpt || "";
      for (const u of extractTextUrls(ex)) {
        pushUrl("ref", u, linkLabel("", u, chName), { secondary: true });
      }
    }

    return items;
  }

  function cardQuickLinks(g) {
    const urls = goalLinks(g, null).filter((x) => isUrl(x.url)).slice(0, 3);
    if (!urls.length) return null;
    return h("div", { class: "chips card-links", dataset: { cardLinks: g.id } },
      urls.map((x) => link(x.url, [x.label, icon("out")], "btn small")));
  }

  function fmtBytes(n) {
    const v = Number(n);
    if (!isFinite(v) || v < 0) return "";
    if (v < 1024) return v + " B";
    if (v < 1024 * 1024) return (v / 1024).toFixed(1).replace(/\.0$/, "") + " KB";
    return (v / (1024 * 1024)).toFixed(1) + " MB";
  }

  function fmtDurSec(s) {
    const sec = Math.round(Number(s) || 0);
    if (sec <= 0) return "";
    if (sec < 60) return sec + "s";
    const m = Math.floor(sec / 60);
    if (m < 60) return m + "m";
    const hr = Math.floor(m / 60), rem = m % 60;
    return rem ? hr + "h " + rem + "m" : hr + "h";
  }

  function shortModel(m) {
    const s = String(m || "").trim();
    if (!s) return "";
    if (/opus/i.test(s)) return "Opus";
    if (/sonnet/i.test(s)) return "Sonnet";
    if (/haiku/i.test(s)) return "Haiku";
    return s.startsWith("models/") ? s.slice(7) : s;
  }

  function matchGoalFile(rawPathOrName, files) {
    if (!rawPathOrName || !Array.isArray(files) || !files.length) return null;
    const norm = String(rawPathOrName).replace(/\\/g, "/").replace(/^\/+/, "");
    const base = norm.split("/").pop().toLowerCase();
    for (const f of files) {
      const fn = String(f.name || "");
      if (fn === norm || norm.endsWith("/" + fn)) return f;
    }
    for (const f of files) {
      const fb = String(f.name || "").split("/").pop().toLowerCase();
      if (fb === base || fb === base + ".md") return f;
    }
    return null;
  }

  function openFileSheet(f) {
    const bg = $("#sheet");
    if (!bg || !f || !f.url) return;
    stopChatPoll();
    st.sheetOpen = true;
    bg.hidden = false;
    const statusEl = h("p", { class: "muted small" }, "Loading file…");
    const preEl = h("pre", { class: "doc-pre", hidden: true, dataset: { fileContent: f.name } });
    const copyBtn = h("button", {
      type: "button", class: "btn small", disabled: true, dataset: { fileCopy: f.name },
      onclick: async () => {
        try {
          await navigator.clipboard.writeText(preEl.textContent || "");
          toast("Copied " + f.name);
        } catch (_) {
          toast("Could not copy to clipboard");
        }
      },
    }, "Copy");
    const metaBits = [
      f.source === "store" ? "Store: " + (f.namespace || f.pack || "") : f.job ? "Job " + f.job : "",
      f.size ? fmtBytes(f.size) : "",
    ].filter(Boolean);
    const dlg = h("section", {
      class: "sheet sheet-doc", role: "dialog", "aria-modal": "true", "aria-label": f.name,
      dataset: { fileSheet: f.name }, onclick: (e) => e.stopPropagation(),
    },
      h("header", { class: "sheet-h" },
        h("h2", { class: "doc-title" }, f.name),
        h("button", { type: "button", class: "sheet-x", "aria-label": "Close", onclick: closeQuickSheet }, icon("stop"))),
      h("div", { class: "doc-bar" },
        metaBits.length ? h("span", { class: "muted small" }, metaBits.join(" · ")) : h("span"),
        h("div", { class: "actions" },
          copyBtn,
          h("a", { class: "btn small", href: f.url, download: String(f.name || "file").split("/").pop() }, "Download"))),
      statusEl,
      preEl);
    bg.onclick = closeQuickSheet;
    bg.replaceChildren(dlg);

    (async () => {
      try {
        const r = await fetch(f.url, { cache: "no-store" });
        if (!r.ok) throw new Error("HTTP " + r.status);
        const text = await r.text();
        if (!st.sheetOpen) return;
        const limit = 200000;
        preEl.textContent = text.length > limit ? text.slice(0, limit) + "\n\n… (truncated; use Download for full file)" : text;
        preEl.hidden = false;
        statusEl.hidden = true;
        copyBtn.disabled = false;
      } catch (err) {
        if (!st.sheetOpen) return;
        statusEl.textContent = "Could not load file: " + (err && err.message ? err.message : String(err));
        statusEl.className = "rejected small";
      }
    })();
  }

  function questionCard(q, goals) {
    return h("article", { class: "card needs", dataset: { question: q.id } },
      h("header", { class: "card-h" }, badge("needs", "Question"),
        h("a", { class: "card-goal", href: "#goal-" + q.goal }, goalTitle(goals, q.goal)),
        liveTime(q.created, "since", "age")),
      questionAgent(q),
      h("p", { class: "lead q-lines" }, q.text),
      cardQuickLinks(goals[q.goal]),
      q.tried ? h("p", { class: "muted" }, "Already checked: " + q.tried) : null,
      blockedQuestionControls(q, "q"),
      answerControls(q));
  }

  function effectCard(e, goals) {
    const d = e.describe || {};
    const fixing = isAutoFixing(e, d);
    return h("article", { class: "card " + (fixing ? "run" : "needs"), dataset: { effectCard: e.id } },
      h("header", { class: "card-h" }, fixing ? badge("run", "Auto-fixing") : badge("needs", "Your tap"),
        e.goal ? h("a", { class: "card-goal", href: "#goal-" + e.goal }, goalTitle(goals, e.goal)) : h("span", { class: "card-goal" }, e.id),
        liveTime(e.created, "since", "age")),
      h("p", { class: "lead" }, "Send " + effectName(e.kind) + (d.target ? " to " + d.target : "") + "?"),
      cardQuickLinks(goals[e.goal]),
      effectWhy(d),
      effectFixBanner(e, d),
      e.job ? h("p", { class: "muted" }, "From ", h("a", { href: "#job-" + e.job }, "job " + e.job + " ›")) : null,
      effectDraft(e, d, 1200),
      effectControls(e, d));
  }

  function parkedCard(g, why, inGoal, wf) {
    const noManager = !!(wf && wf.manager === false && g.step === "end.parked");
    const skippedApproval = /^effect E-\d+ declined$/.test(why);
    return h("article", { class: "card bad", dataset: { parked: g.id } },
      h("header", { class: "card-h" }, badge("bad", "Parked"),
        inGoal ? h("span", { class: "card-goal" }, NAME + " stopped here and waits for you") : h("a", { class: "card-goal", href: "#goal-" + g.id }, g.title || g.id),
        liveTime(g.updated, "since", "age")),
      h("p", { class: "lead" }, skippedApproval ? "You skipped the approval."
        : why ? cap(why) + "." : NAME + " stopped working on this goal at step “" + stepTitle(g.step) + "” and waits for you."),
      h("p", { class: "muted" }, noManager ? "This workflow has no manager agent, so it cannot resume."
        : skippedApproval ? "Tap Resume to continue."
        : "Resume lets the manager agent try again."
          + (inGoal ? " The jobs below show what failed." : " Open the goal to see what failed.")),
      h("div", { class: "actions" },
        noManager
          ? null
          : h("button", { class: "primary", dataset: { resumeParked: g.id }, onclick: (e) => act(e.currentTarget, () => post("v1/goals/" + enc(g.id) + "/resume"), "Resumed") }, "Resume"),
        h("button", { class: "danger", dataset: { dropParked: g.id }, onclick: (e) => {
          if (!noManager && !window.confirm("Drop “" + clip(g.title || g.id, 60) + "”?")) return;
          act(e.currentTarget, () => post("v1/goals/" + enc(g.id) + "/stop"), "Dropped");
        } }, "Drop goal"),
        inGoal ? null : h("a", { class: "btn", href: "#goal-" + g.id }, "Open goal")));
  }

  // --- PRs waiting for review or merge -------------------------------------------------------

  // A goal's PR link: `links.pr` when it is a URL, else the URL its `pr` fact carries.
  function prUrl(g) {
    const l = (g.links || {}).pr;
    if (isUrl(l)) return l;
    const f = (g.facts || {}).pr;
    return f && isUrl(f.url) ? f.url : null;
  }

  const ENDED_PR = /^(merged|closed)$/i;

  function prCheckWords(checks) {
    const state = typeof checks === "string" ? checks : checks?.state;
    if (typeof state !== "string") return "";
    switch (state.toLowerCase()) {
      case "success": return "passing";
      case "failure": return "failing";
      case "none": return "not reported";
      default: return state;
    }
  }

  // How a PR stands, from the `pr` fact a pack keeps: [tone, word].
  function prStand(f) {
    f = f || {};
    const checks = prCheckWords(f.checks).toLowerCase();
    const review = String(f.review || "").toLowerCase();
    if (/fail|error|red/.test(checks)) return ["bad", "Checks failing"];
    if (/change/.test(review)) return ["bad", "Changes asked"];
    if (f.draft) return ["wait", "Draft"];
    if (/approv/.test(review) && !/pend|run|queue/.test(checks)) return ["ok", "Ready to merge"];
    if (/pend|run|queue/.test(checks)) return ["run", "Checks running"];
    return ["needs", "Ready for review"];
  }

  // The goal this one stacks on, when its pack records it (`facts.stack_parent`).
  function stackParent(g) {
    const sp = (g.facts || {}).stack_parent;
    if (!sp) return null;
    if (typeof sp === "string") return { id: sp, title: sp };
    return sp.id ? { id: sp.id, title: sp.title || sp.id } : null;
  }

  const prAgeTs = (g) => (g && (g.updated || g.created)) || null;

  function prCard(g, taps, goals) {
    const f = (g.facts || {}).pr || {};
    const [tone, wordText] = prStand(f);
    const checks = prCheckWords(f.checks);
    const sp = stackParent(g);
    const below = Object.values(goals).filter((x) => { const p = stackParent(x); return p && p.id === g.id; });
    const ageTs = prAgeTs(g);
    const ageMs = ageTs ? nowMs() - ms(ageTs) : NaN;
    const aging = isFinite(ageMs) && ageMs >= DAY_MS;
    const ageLabel = isFinite(ageMs) ? prAgeLabel(ageMs) : "";
    const agePill = ageTs
      ? h("span", {
          class: "chip pr-age" + (aging ? " warn" : " quiet"),
          title: (aging ? "Waiting 24h+: " : "Updated ") + when(ageTs) + (ago(ageTs) ? " (" + ago(ageTs) + ")" : ""),
          dataset: { ts: ageTs, fmt: "pr-age", prAge: ageLabel, prAging: aging ? "1" : "0" },
        }, ageLabel)
      : null;
    return h("article", { class: "card pr-card" + (aging ? " pr-aging" : ""), dataset: { prGoal: g.id, prState: wordText, prAging: aging ? "1" : "0" } },
      h("header", { class: "card-h" }, badge(tone, wordText),
        h("a", { class: "card-goal", href: "#goal-" + g.id }, g.title || g.id),
        agePill),
      h("div", { class: "chips" },
        link(prUrl(g), ["Open PR", icon("out")], "btn small"),
        checks ? chip("Checks " + checks) : null,
        f.review && f.review !== "none" ? chip("Review " + f.review) : null,
        f.draft ? chip("Draft", "warn") : null,
        sp ? h("a", { class: "chip link", href: "#goal-" + sp.id, dataset: { stackParent: sp.id } }, "Stacked on " + clip(goalTitle(goals, sp.id) || sp.title, 40)) : null,
        below.length ? chip("Has " + plural(below.length, "PR") + " stacked on it") : null,
        h("a", { class: "chip link", href: "#goal-" + g.id }, "Open goal")),
      // A send this PR waits on: the same tap as anywhere else, never sent without it.
      taps.map((e) => h("div", { class: "pr-tap", dataset: { prTap: e.id } },
        h("p", {}, badge("needs", "Your tap"), " Send " + effectName(e.kind) + ((e.describe || {}).target ? " to " + e.describe.target : "") + "?"),
        effectControls(e, e.describe || {}))));
  }

  // --- Quick Launch / Ask Roci modal -------------------------------------------------------

  function stopChatPoll() {
    clearTimeout(st.chatTimer);
    st.chatTimer = null;
  }

  function closeQuickSheet() {
    stopChatPoll();
    const bg = $("#sheet");
    if (!bg) return;
    st.sheetOpen = false;
    bg.hidden = true;
    bg.replaceChildren();
  }

  // The start form of an intake entry with `fields`: a title and one box per field. Every field is
  // an input of the new goal, an empty one too ("" or []), so a workflow can name it in a template;
  // a `watch` field with a value is a link of the goal as well.
  function fieldsForm(entry, showErr, selectors, hint) {
    const LINK = /^https?:\/\/\S+$/i;
    const list = (el) => el.value.split(/\s+/).filter(Boolean);
    const box = (f, i) => {
      const data = f.title ? { quickField: "title" } : { formField: f.name };
      const err = h("small", { class: "field-err", id: "field-err-" + i, dataset: { fieldError: f.name }, hidden: true });
      const attrs = { dataset: data, "aria-label": f.label, "aria-required": f.required ? "true" : null, "aria-describedby": err.id };
      const el = f.kind === "choice"
        ? h("select", attrs, h("option", { value: "" }, f.required ? "Choose…" : "None"),
            (f.options || []).map((o) => h("option", { value: o }, o)))
        : f.kind === "links" || f.kind === "long_text" ? h("textarea", Object.assign({ rows: "3" }, attrs))
        : h("input", Object.assign({ type: f.kind === "link" ? "url" : "text" }, attrs));
      const say = (msg) => {
        err.textContent = msg;
        err.hidden = !msg;
        if (msg) el.setAttribute("aria-invalid", "true"); else el.removeAttribute("aria-invalid");
      };
      el.addEventListener("input", () => say(""));
      el.addEventListener("change", () => say(""));
      const value = () => (f.kind === "links" ? list(el) : el.value.trim());
      const problem = () => {
        const v = value();
        if (!v.length) return f.required ? (f.kind === "choice" ? "Choose one." : "Fill this in.") : "";
        const bad = f.kind === "link" || f.kind === "links" ? [].concat(v).find((x) => !LINK.test(x)) : null;
        return bad ? "“" + clip(bad, 60) + "” is not a link (it must start with http:// or https://)." : "";
      };
      const unset = f.options_from && !(f.options || []).length
        ? h("small", { class: "muted", dataset: { fieldHint: f.name } },
            "No options yet. Set [pack." + entry.pack + "] " + f.options_from + " in the instance config.")
        : null;
      const row = h("label", { class: "field" },
        h("span", {}, f.label + (f.required ? "" : " (optional)") + (f.kind === "links" ? ", one link per line" : "")),
        el, unset, err);
      return { f, el, row, say, value, problem };
    };
    const title = box({ name: "title", label: "Title", kind: "text", required: true, title: true }, 0);
    const boxes = entry.fields.map((f, i) => box(f, i + 1));
    const inputs = (which) => Object.fromEntries(boxes.filter(which).map((b) => [b.f.name, b.value()]));
    const picked = () => {
      const o = {};
      for (const el of selectors.querySelectorAll("select")) if (el.value) o[el.dataset.quickField] = el.value;
      return o;
    };
    const submit = h("button", { type: "submit", class: "primary", dataset: { quickSubmit: "goal" } }, icon("plus"), "Start goal");
    const form = h("form", {
      class: "sheet-f", novalidate: true, dataset: { quickForm: "fields" },
      onsubmit: async (e) => {
        e.preventDefault();
        showErr("");
        const all = [title, ...boxes];
        for (const b of all) b.say(b.problem());
        const first = all.find((b) => b.problem());
        if (first) { first.el.focus(); return; }
        submit.disabled = true;
        try {
          const r = await post("v1/goals", {
            kind: entry.kind, title: title.value(), inputs: Object.assign(inputs(() => true), picked()),
            links: inputs((b) => b.f.watch && b.value().length), words: title.value(),
          });
          closeQuickSheet();
          toast("Started " + (r.goal || "goal"));
          if (r && r.goal) location.hash = "goal-" + r.goal;
          else refreshNow();
        } catch (err) {
          showErr(err.message);
          submit.disabled = false;
        }
      },
    },
      title.row, boxes.map((b) => b.row), selectors.childElementCount ? selectors : null, hint,
      h("div", { class: "actions" }, submit, h("button", { type: "button", onclick: closeQuickSheet }, "Cancel")));
    // What the routing preview is asked with: it travels in a URL, so no long text.
    form.hintInputs = () => inputs((b) => b.f.kind !== "long_text");
    return form;
  }

  async function openQuickSheet(initialMode) {
    const bg = $("#sheet");
    if (!bg) return;
    let mode = initialMode === "goal" ? "goal" : "ask";
    st.sheetOpen = true;
    bg.hidden = false;
    const [cat, agents] = await Promise.all([
      catalog().catch(() => ({ workflows: [], packs: [] })),
      loadAgents().catch(() => []),
    ]);
    if (!st.sheetOpen) return;

    // Gather intake kinds from loaded packs; prefer "ticket" first if present.
    const seen = new Set();
    const kinds = [];
    for (const p of cat.packs || []) {
      for (const it of p.intake || []) {
        if (!it || !it.kind || seen.has(it.kind)) continue;
        seen.add(it.kind);
        kinds.push({ kind: it.kind, describe: it.describe || "", fields: it.fields || [], pack: p.name });
      }
    }
    if (!kinds.length) {
      for (const wf of cat.workflows || []) {
        for (const k of wf.handles || []) {
          if (!k || seen.has(k)) continue;
          seen.add(k);
          kinds.push({ kind: k, describe: wf.description || "" });
        }
      }
    }
    kinds.sort((a, b) => (a.kind === "ticket" ? -1 : b.kind === "ticket" ? 1 : 0));
    let pickedKind = kinds.length ? kinds[0].kind : "";
    const agentNames = agents.map((a) => a.name).filter(Boolean);
    const agentTitle = (n) => ((agents.find((a) => a.name === n) || {}).title || cap(n));
    // Machines to offer: the online ones of the capability matrix, else every runner seen.
    const hm = (st.health || {}).machines;
    const machineNames = Array.isArray(hm) && hm.length ? hm.filter((m) => m.online).map((m) => m.machine)
                                                        : Object.keys((st.health || {}).runners || {});
    if (st.health && st.health.machine && !machineNames.includes(st.health.machine)) {
      machineNames.unshift(st.health.machine);
    }

    const errBox = h("div", { class: "sheet-err", hidden: true });
    const showErr = (msg) => { errBox.textContent = msg; errBox.hidden = !msg; };

    const body = h("div", { class: "sheet-f" });

    function drawBody() {
      stopChatPoll();
      showErr("");
      if (mode === "ask") {
        let lastSentAt = 0;
        let chatReq = 0;
        const chatLog = h("div", { class: "chat-log", role: "log", "aria-live": "polite", dataset: { chatHistory: "1" } },
          h("p", { class: "none" }, "Loading recent messages…"));
        const refreshBtn = h("button", {
          type: "button", class: "btn small", dataset: { chatRefresh: "1" },
          onclick: () => loadChat(true),
        }, "Refresh");
        const renderChat = (msgs, forceScroll) => {
          const nearBottom = forceScroll || (chatLog.scrollHeight - chatLog.scrollTop - chatLog.clientHeight < 48);
          if (!msgs.length) {
            chatLog.replaceChildren(h("p", { class: "none" }, "No recent messages yet. Ask " + NAME + " below."));
            return;
          }
          chatLog.replaceChildren(...msgs.map((m) => {
            const isOwner = m.role === "owner";
            const pending = isOwner && m.status === "pending";
            return h("div", {
              class: "chat-msg " + (isOwner ? "chat-owner" : "chat-roci"),
              dataset: { chatMsg: m.id || String(m.seq || ""), chatRole: m.role || "roci" },
            },
              h("div", { class: "chat-meta" },
                h("span", { class: "chat-who" }, isOwner ? "You" : NAME),
                pending ? h("span", { class: "chip warn" }, "thinking…") : null,
                m.goal ? h("a", { class: "chip link", href: "#goal-" + m.goal, onclick: closeQuickSheet }, m.goal) : null,
                h("span", { class: "chat-time" }, when(m.ts))),
              h("p", { class: "chat-text" }, m.text || ""));
          }));
          if (nearBottom) chatLog.scrollTop = chatLog.scrollHeight;
        };
        const schedulePoll = (fast) => {
          stopChatPoll();
          if (!st.sheetOpen || mode !== "ask") return;
          const soon = fast || (Date.now() - lastSentAt < 30000);
          st.chatTimer = setTimeout(() => loadChat(false), soon ? 1200 : 4000);
        };
        const loadChat = async (forceScroll) => {
          const id = ++chatReq;
          refreshBtn.disabled = true;
          let hasPending = false;
          try {
            const r = await api("v1/chat/recent?limit=30", { live: true, timeout: 4000 });
            if (id !== chatReq || !st.sheetOpen || mode !== "ask") return;
            const msgs = (r && r.messages) || [];
            hasPending = msgs.some((m) => m.role === "owner" && m.status === "pending");
            renderChat(msgs, forceScroll);
          } catch (_) {
            if (id !== chatReq || !st.sheetOpen || mode !== "ask") return;
            chatLog.replaceChildren(h("p", { class: "none" }, "Recent chat is unavailable on this core."));
          } finally {
            if (id === chatReq) refreshBtn.disabled = false;
          }
          schedulePoll(hasPending);
        };
        const ta = h("textarea", {
          rows: "3",
          placeholder: "Ask a question, check a ticket or PR, or tell " + NAME + " what to start…",
          "aria-label": "Message to " + NAME, dataset: { quickInput: "say" },
          onkeydown: (e) => {
            if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
              e.preventDefault();
              const f = e.currentTarget.form;
              if (f) f.requestSubmit();
            }
          },
        });
        const submit = h("button", { type: "submit", class: "primary", dataset: { quickSubmit: "say" } }, icon("send"), "Send to " + NAME);
        body.replaceChildren(
          h("div", { class: "chat-head" },
            h("p", { class: "muted small" }, "Recent conversation with " + NAME + "'s front door agent."),
            refreshBtn),
          chatLog,
          h("form", {
            class: "sheet-f", dataset: { quickForm: "say" },
            onsubmit: async (e) => {
              e.preventDefault();
              const text = ta.value.trim();
              if (!text) return showErr("Type a message first.");
              submit.disabled = true;
              showErr("");
              try {
                await post("v1/say", { text });
                ta.value = "";
                submit.disabled = false;
                lastSentAt = Date.now();
                toast("Sent to " + NAME);
                await loadChat(true);
                refreshNow();
                ta.focus();
              } catch (err) {
                showErr(err.message);
                submit.disabled = false;
              }
            },
          }, ta, h("div", { class: "actions" }, submit, h("button", { type: "button", onclick: closeQuickSheet }, "Close"))));
        loadChat(true);
        setTimeout(() => ta.focus(), 0);
        return;
      }

      if (!kinds.length) {
        body.replaceChildren(empty("No goal kind is loaded on this core."));
        return;
      }
      const kindSel = h("select", { "aria-label": "Goal kind", dataset: { quickField: "kind" } },
        kinds.map((k) => h("option", { value: k.kind, selected: k.kind === pickedKind }, human(k.kind) + " (" + k.kind + ")")));
      const kindDesc = h("p", { class: "muted small" });
      const fieldsBox = h("div", { class: "sheet-f" });

      const paintKind = () => {
        const cur = kinds.find((k) => k.kind === pickedKind) || kinds[0];
        kindDesc.textContent = cur && cur.describe ? clip(cur.describe, 220) : "";
        const agentSel = agentNames.length
          ? h("label", { class: "field" }, h("span", {}, "Agent"),
              h("select", { "aria-label": "Agent", dataset: { quickField: "agent" } },
                h("option", { value: "auto", selected: true }, "Auto (by quota)"),
                h("option", { value: "" }, "Use workflow settings"),
                agentNames.map((a) => h("option", { value: a }, agentTitle(a)))))
          : null;
        const machSel = machineNames.length
          ? h("label", { class: "field" }, h("span", {}, "Machine"),
              h("select", { "aria-label": "Machine", dataset: { quickField: "machine" } },
                h("option", { value: "" }, "Default (" + ((st.health && st.health.machine) || machineNames[0]) + ")"),
                h("option", { value: "auto" }, "Auto"),
                machineNames.map((m) => h("option", { value: m }, m))))
          : null;
        // Where Auto would run a new goal of this kind now, from `GET /v1/routing/preview`.
        const hint = h("p", { class: "route-hint muted small", dataset: { routeHint: "" }, hidden: true });
        let hintN = 0, hintTimer = null;
        const paintHint = (inputs) => {
          const ag = agentSel ? agentSel.querySelector("select").value : "";
          const ma = machSel ? machSel.querySelector("select").value : "";
          const n = ++hintN;
          clearTimeout(hintTimer);
          if (ag !== "auto" && ma !== "auto") { hint.hidden = true; hint.dataset.routeHint = ""; return; }
          hintTimer = setTimeout(async () => {
            const q = "kind=" + enc(pickedKind) + "&agent=" + enc(ag || "auto") + "&machine=" + enc(ma || "auto") +
                      "&inputs=" + enc(JSON.stringify(inputs ? inputs() : {}));
            let text, state;
            try {
              const r = await api("v1/routing/preview?" + q, { live: true, timeout: 4000 });
              const w = r.winner;
              if (w) { state = "pick"; text = "Auto will pick: " + agentTitle(w.agent) + " on " + w.machine + (w.remaining_pct !== null && w.remaining_pct !== undefined ? " (" + pct(w.remaining_pct) + " quota left)" : "") + "."; }
              else if (!r.worker) { state = "later"; text = "Auto picks when the goal starts: the pack chooses its worker first."; }
              else { state = "none"; text = "Auto cannot pick now: " + clip(r.reason, 200) + ". The job waits until a machine is free."; }
            } catch (e) {
              state = "error"; text = "";   // an older core has no kind preview: say nothing
            }
            if (n !== hintN || !st.sheetOpen) return;
            if (!text) { hint.hidden = true; hint.dataset.routeHint = state; return; }
            hint.textContent = text;
            hint.dataset.routeHint = state;
            hint.hidden = false;
          }, 250);
        };

        if (cur && (cur.fields || []).length) {
          const form = fieldsForm(cur, showErr, h("div", { class: "field-row" }, agentSel, machSel), hint);
          form.addEventListener("change", () => paintHint(form.hintInputs));
          fieldsBox.replaceChildren(form);
          paintHint(form.hintInputs);
          setTimeout(() => form.querySelector("input").focus(), 0);
        } else if (pickedKind === "ticket") {
          const ticketsIn = h("input", { type: "text", placeholder: "e.g. TCK-101, TCK-102", "aria-label": "Ticket IDs",
                                         dataset: { quickField: "tickets" } });
          const slugIn = h("input", { type: "text", placeholder: "Optional task slug", "aria-label": "Task slug",
                                      dataset: { quickField: "mc" } });
          const stackedIn = h("input", { type: "checkbox", dataset: { quickField: "stacked" } });
          const submit = h("button", { type: "submit", class: "primary", dataset: { quickSubmit: "goal" } }, icon("plus"), "Start build");
          const ticketInputs = () => {
            const first = ticketsIn.value.split(/[\s,]+/).map((x) => x.trim()).filter(Boolean)[0];
            const o = first ? { ticket: first } : {};
            if (slugIn.value.trim()) o.mc = slugIn.value.trim();
            return o;
          };
          for (const el of [agentSel, machSel]) if (el) el.querySelector("select").addEventListener("change", () => paintHint(ticketInputs));
          ticketsIn.addEventListener("input", () => paintHint(ticketInputs));
          fieldsBox.replaceChildren(
            h("form", {
              class: "sheet-f", dataset: { quickForm: "goal" },
              onsubmit: async (e) => {
                e.preventDefault();
                const ids = ticketsIn.value.split(/[\s,]+/).map((x) => x.trim()).filter(Boolean);
                if (!ids.length) return showErr("Enter at least one ticket ID.");
                const extra = {};
                const ag = agentSel ? agentSel.querySelector("select").value : "";
                const mc = slugIn.value.trim();
                const ma = machSel ? machSel.querySelector("select").value : "";
                if (ag) extra.agent = ag;
                if (mc) extra.mc = mc;
                if (ma) extra.machine = ma;
                if (stackedIn.checked) extra.stacked = true;
                submit.disabled = true;
                showErr("");
                try {
                  const created = [];
                  for (const t of ids) {
                    const r = await post("v1/goals", {
                      kind: "ticket", title: t, inputs: Object.assign({ ticket: t }, extra),
                      links: { ticket: t }, words: "build " + t,
                    });
                    if (r && r.goal) created.push(r.goal);
                  }
                  closeQuickSheet();
                  toast("Started " + (created.length ? created.join(", ") : plural(ids.length, "goal")));
                  if (created.length === 1) location.hash = "goal-" + created[0];
                  else refreshNow();
                } catch (err) {
                  showErr(err.message);
                  submit.disabled = false;
                }
              },
            },
              h("label", { class: "field" }, h("span", {}, "Ticket ID(s)"), ticketsIn),
              agentSel || machSel ? h("div", { class: "field-row" }, agentSel, machSel) : null,
              hint,
              h("label", { class: "field" }, h("span", {}, "Task / spec slug (optional)"), slugIn),
              h("label", { class: "check-row" }, stackedIn, h("span", {}, "Stacked (each ticket branches on the previous)")),
              h("div", { class: "actions" }, submit, h("button", { type: "button", onclick: closeQuickSheet }, "Cancel"))));
          paintHint(ticketInputs);
          setTimeout(() => ticketsIn.focus(), 0);
        } else {
          const titleIn = h("input", { type: "text", placeholder: "Short title for this goal", "aria-label": "Title",
                                       dataset: { quickField: "title" } });
          const wordsIn = h("textarea", { placeholder: "Optional instructions or context…", "aria-label": "Details",
                                          dataset: { quickField: "words" } });
          const submit = h("button", { type: "submit", class: "primary", dataset: { quickSubmit: "goal" } }, icon("plus"), "Start goal");
          for (const el of [agentSel, machSel]) if (el) el.querySelector("select").addEventListener("change", () => paintHint());
          fieldsBox.replaceChildren(
            h("form", {
              class: "sheet-f", dataset: { quickForm: "goal" },
              onsubmit: async (e) => {
                e.preventDefault();
                const title = titleIn.value.trim();
                if (!title) return showErr("Enter a title.");
                const inputs = {};
                const ag = agentSel ? agentSel.querySelector("select").value : "";
                const ma = machSel ? machSel.querySelector("select").value : "";
                if (ag) inputs.agent = ag;
                if (ma) inputs.machine = ma;
                submit.disabled = true;
                showErr("");
                try {
                  const r = await post("v1/goals", {
                    kind: pickedKind, title, inputs, words: wordsIn.value.trim() || title,
                  });
                  closeQuickSheet();
                  toast("Started " + (r.goal || "goal"));
                  if (r && r.goal) location.hash = "goal-" + r.goal;
                  else refreshNow();
                } catch (err) {
                  showErr(err.message);
                  submit.disabled = false;
                }
              },
            },
              h("label", { class: "field" }, h("span", {}, "Title"), titleIn),
              h("label", { class: "field" }, h("span", {}, "Details (optional)"), wordsIn),
              agentSel || machSel ? h("div", { class: "field-row" }, agentSel, machSel) : null,
              hint,
              h("div", { class: "actions" }, submit, h("button", { type: "button", onclick: closeQuickSheet }, "Cancel"))));
          paintHint();
          setTimeout(() => titleIn.focus(), 0);
        }
      };

      kindSel.addEventListener("change", () => { pickedKind = kindSel.value; paintKind(); });
      paintKind();
      body.replaceChildren(
        h("label", { class: "field" }, h("span", {}, "Goal kind"), kindSel),
        kindDesc,
        fieldsBox);
    }

    const tabsBox = h("div", {});
    const drawTabs = () => {
      tabsBox.replaceChildren(seg([["ask", "Ask " + NAME], ["goal", "Start goal"]], mode, (k) => {
        mode = k;
        drawTabs();
        drawBody();
      }, "Action"));
    };
    drawTabs();
    drawBody();

    const dlg = h("section", { class: "sheet", role: "dialog", "aria-modal": "true", "aria-label": "Quick launch",
                               dataset: { quickSheet: "1" }, onclick: (e) => e.stopPropagation() },
      h("header", { class: "sheet-h" },
        h("h2", {}, "Ask or launch"),
        h("button", { type: "button", class: "sheet-x", "aria-label": "Close", onclick: closeQuickSheet }, icon("stop"))),
      tabsBox,
      errBox,
      body);
    bg.onclick = closeQuickSheet;
    bg.replaceChildren(dlg);
  }

  // --- the list of goals (Now, and the left pane beside a goal) ---------------------------------

  const NOT_LIVE = "worker not live";

  function jobLine(j, needsYou) {
    if (j.state === "ready") {
      if (j.progress === NOT_LIVE) return ["warn", "Not started", "Its worker " + j.worker + " is switched off, so no session starts."];
      if (/^waiting:/i.test(j.progress || "")) return ["warn", "Blocked", cap(j.progress.replace(/^waiting:\s*/i, ""))];
      return ["wait", "Queued", "Waits for a free slot of " + j.worker + "."];
    }
    if (j.state === "leased") return ["run", "Starting", j.worker + " is starting its session."];
    if (j.state === "waiting") {
      const w = j.waiting_on || {};
      if (needsYou) return ["needs", "Needs you", j.worker + " waits for your answer."];
      if (w.on === "question") return ["wait", "Waiting", j.worker + " asked a question" + (w.ref ? " (" + w.ref + ")" : "") + ". " + NAME + " is finding the answer."];
      return ["wait", "Waiting", j.worker + " waits on " + (w.on === "you" ? "you" : w.on === "outside" ? "something outside" : w.on || "something") + "."];
    }
    return ["run", "Running", j.worker + (j.progress ? ": " + clip(j.progress, 140) : " is working.")];
  }

  // What an open goal with no active job waits for, in plain words.
  function goalLine(g, cat, kidCount) {
    const wf = wfByName(cat, g.workflow);
    const step = stepById(wf, g.step);
    if (g.step === "manager") return ["mgr", "Manager deciding", "No rule fits, so the manager agent decides what to do next."];
    if (!step) return ["wait", "Waiting", "At step “" + stepTitle(g.step || "?") + "”."];
    const kind = stepKind(step);
    if (kind === "fanout") return ["wait", "Waiting", "Waits for its " + (kidCount ? plural(kidCount, "child goal") : "child goals") + "."];
    if (kind === "ask") return ["needs", "Needs you", "Waits for your answer."];
    if (kind === "effect") return ["wait", "Waiting", "Waits to send: " + effectName(step.effect) + "."];
    if (kind === "job") return ["wait", "Queued", "Step “" + stepTitle(step.id) + "” is about to start."];
    if (kind === "wait") {
      const outside = (step.for || []).filter((t) => !INNER_EVENTS.has(t)).map(eventWords);
      const until = step.after ? " At most " + spanWords(step.after.split("->")[0].trim()) + "." : "";
      return ["wait", "Waiting", (outside.length ? "Waits for: " + outside.join(", ") + "." : stepSentence(wf, step)) + until];
    }
    return ["wait", "Waiting", stepSentence(wf, step)];
  }

  function row(o) {
    return h("a", { class: "row", href: "#goal-" + o.goal, "aria-current": o.current ? "true" : null, dataset: o.data },
      h("span", { class: "row-m" },
        h("span", { class: "row-t" }, o.title),
        h("span", { class: "row-s" }, badge(o.tone, o.word), h("span", { class: "row-x", dataset: o.textData || {} }, clip(o.text, 170))),
        o.parent ? h("span", { class: "row-p" }, "Part of " + clip(o.parent, 60)) : null),
      o.ageTs ? liveTime(o.ageTs, "since", "age") : h("span", { class: "age" }, o.age));
  }

  function group(key, title, rows, cls) {
    return h("section", { class: "grp" + (cls ? " " + cls : ""), id: "col-" + key, dataset: key === "needs-list" ? { group: "needs" } : { col: key } },
      h("h2", {}, title, h("span", { class: "count" }, String(rows.length))),
      rows.length ? h("div", { class: "rows" }, rows) : h("p", { class: "none" }, "Nothing here."));
  }

  async function loadBoard() {
    const [now, fin, cat] = await Promise.all([
      api("v1/now"),
      api("v1/goals?state=done,dropped&since=" + enc(startOfToday())).catch((e) => {
        if (!e.unreachable) throw e;
        st.staleAt = st.staleAt === null ? Date.now() : st.staleAt; // the list is unknown, not empty
        return { goals: [] };
      }),
      catalog()]);
    if (!STALE.has(now)) st.skew = ms(now.time) - Date.now() || 0;
    setNeeds(now);
    // Why each parked goal was parked: the reason of its last state change.
    const why = {};
    await Promise.all(now.parked.slice(0, 12).map(async (g) => {
      try {
        const r = await api("v1/events?goal=" + enc(g.id) + "&type=goal.state&order=desc&limit=1");
        why[g.id] = ((r.events[0] || {}).body || {}).reason || "";
      } catch (_) {
        why[g.id] = "";
      }
    }));
    return { now, fin, cat, why };
  }

  // Find any goal from what the owner has in hand: a goal or job id (G-607, J-607, j607), a
  // terminal name as Herdr shows it (g632-mc-j607), a ticket, a PR number or words of the title.
  const FIND_ID = /^\s*([gj])-?(\d+)\s*$/i;
  const FIND_TERM = /^\s*g\d+-[\w.-]*-j(\d+)\s*$/i;
  const FIND_MAX = 8;

  function findTarget(q) {
    let m = FIND_TERM.exec(q);
    if (m) return "job-J-" + m[1];
    m = FIND_ID.exec(q);
    if (m) return (m[1].toLowerCase() === "g" ? "goal-G-" : "job-J-") + m[2];
    return null;
  }

  async function findGoals() {
    if (st.findAll && Date.now() - st.findAt < 30000) return st.findAll;
    const r = await api("v1/goals");
    st.findAll = (r.goals || []).slice().sort((a, c) => ms(c.updated) - ms(a.updated));
    st.findAt = Date.now();
    return st.findAll;
  }

  function findHits(q) {
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length || !st.findAll) return [];
    const hay = (g) => [g.id, g.title, g.words, g.workflow, JSON.stringify(g.inputs || {}),
                        JSON.stringify(g.links || {}), JSON.stringify(g.facts || {})].join(" ").toLowerCase();
    return st.findAll.filter((g) => words.every((w) => hay(g).includes(w)));
  }

  function findResults(q) {
    const target = findTarget(q);
    if (target) {
      const id = target.replace(/^(goal|job)-/, "");
      return [h("a", { class: "row", href: "#" + target, dataset: { findHit: id } },
        h("span", { class: "row-m" }, h("span", { class: "row-t" }, "Open " + id),
          h("span", { class: "row-s" }, h("span", { class: "row-x" }, target.startsWith("job-")
            ? "The job page shows its result, its terminal and whether that terminal is still open."
            : "The goal page shows its step, its jobs and its terminal."))))];
    }
    if (q.length < 2) return [];
    if (!st.findAll) return [h("p", { class: "none" }, "Searching…")];
    const hits = findHits(q);
    if (!hits.length) return [h("p", { class: "none" }, "No goal matches “" + clip(q, 40) + "”.")];
    const rows = hits.slice(0, FIND_MAX).map((g) => row({ goal: g.id, data: { findHit: g.id }, title: g.title || g.id,
      tone: (GOAL_WORD[g.state] || ["off"])[0], word: (GOAL_WORD[g.state] || ["off", g.state])[1],
      text: g.id + (g.step ? ", step " + stepTitle(g.step) : "") + ".", ageTs: g.updated }));
    return hits.length > FIND_MAX ? rows.concat(h("p", { class: "muted" }, (hits.length - FIND_MAX) + " more. Type more words to narrow it."))
                                  : rows;
  }

  function findBox() {
    const out = h("div", { class: "rows find-hits", dataset: { findHits: "1" } }, findResults(st.findQ));
    const paint = () => {
      const el = VIEW.querySelector("[data-find-hits]") || out;
      el.replaceChildren(...findResults(st.findQ));
    };
    const input = h("input", { type: "search", placeholder: "Find a goal: G-607, J-607, a terminal, a ticket or words",
      "aria-label": "Find a goal or job", value: st.findQ, enterkeyhint: "go", autocomplete: "off",
      dataset: { keep: "find-q", find: "1" },
      oninput: async (e) => {
        st.findQ = e.target.value.trim();
        paint();
        if (st.findQ.length >= 2 && !findTarget(st.findQ)) {
          try { await findGoals(); } catch (err) { problem("Search failed: " + err.message); }
          paint();
        }
      },
      onkeydown: (e) => {
        if (e.key === "Escape") { st.findQ = ""; e.target.value = ""; paint(); return; }
        if (e.key !== "Enter") return;
        e.preventDefault();
        const target = findTarget(st.findQ);
        const hits = target ? [] : findHits(st.findQ);
        if (target) location.hash = target;
        else if (hits.length === 1) location.hash = "goal-" + hits[0].id;
      } });
    return h("section", { class: "find", dataset: { col: "find" } }, input, out);
  }

  function boardPanes(b, current) {
    const { now, fin, cat, why } = b;
    const goals = {};
    for (const g of [].concat(now.goals, now.parked, fin.goals)) goals[g.id] = g;
    const kids = {};
    for (const g of now.goals) if (g.parent) kids[g.parent] = (kids[g.parent] || 0) + 1;
    const parentOf = (id) => (goals[id] && goals[id].parent ? goalTitle(goals, goals[id].parent) : null);
    const needing = new Set([].concat(now.questions, now.effects).map((x) => x.goal));

    const cards = [], needRows = [], running = [], waiting = [], problems = [], done = [], runCards = [];
    for (const q of now.questions) {
      cards.push(questionCard(q, goals));
      needRows.push(row({ goal: q.goal, current: q.goal === current, title: goalTitle(goals, q.goal), tone: "needs", word: "Question",
                          text: clip(q.text, 90), ageTs: q.created, parent: parentOf(q.goal) }));
    }
    for (const e of now.effects) {
      cards.push(effectCard(e, goals));
      if (e.goal) needRows.push(row({ goal: e.goal, current: e.goal === current, title: goalTitle(goals, e.goal), tone: "needs", word: "Your tap",
                          text: "Send " + effectName(e.kind) + ((e.describe || {}).target ? " (" + clip(e.describe.target, 60) + ")" : "") + "?",
                          ageTs: e.created, parent: parentOf(e.goal) }));
    }
    for (const g of now.parked) {
      cards.push(parkedCard(g, why[g.id], false, wfByName(cat, g.workflow)));
      needRows.push(row({ goal: g.id, current: g.id === current, data: { goalCard: g.id }, title: g.title || g.id, tone: "bad", word: "Parked",
                          text: why[g.id] ? cap(why[g.id]) + "." : "Waits for you to resume it.", ageTs: g.updated, parent: parentOf(g.id) }));
    }
    const busy = new Set();
    for (const j of now.jobs) {
      const g = goals[j.goal];
      if (g && (g.state === "done" || g.state === "dropped")) continue;
      busy.add(j.goal);
      const [tone, wordText, text] = jobLine(j, needing.has(j.goal));
      const r = row({ goal: j.goal, current: j.goal === current, data: { job: j.id }, title: goalTitle(goals, j.goal), tone, word: wordText,
                      text, ageTs: j.created, parent: parentOf(j.goal) });
      if (tone === "run") {
        running.push(r);
        runCards.push(h("a", { class: "card run-card", href: "#goal-" + j.goal },
          h("header", { class: "card-h" }, badge("run", wordText), h("span", { class: "card-goal" }, goalTitle(goals, j.goal)),
            liveTime(j.created, "since", "age")),
          h("p", {}, clip(j.progress || progressOf(goals[j.goal]) || "Working.", 240)),
          h("p", { class: "muted" }, "Step “" + stepTitle(j.step) + "” on " + j.worker + (j.machine ? ", machine " + j.machine : "") + ".")));
      } else if (tone === "warn") problems.push(r);
      else if (tone !== "needs") waiting.push(r);
    }
    for (const g of now.goals) {
      if (busy.has(g.id) || g.state !== "open") continue;
      const [tone, wordText, text] = goalLine(g, cat, kids[g.id]);
      const r = row({ goal: g.id, current: g.id === current, data: { goalCard: g.id }, title: g.title || g.id, tone, word: wordText,
                      text: g.announce || progressOf(g) ? clip(g.announce || progressOf(g), 400) : text,
                      textData: g.announce ? { announce: g.id } : progressOf(g) ? { progress: g.id } : null,
                      ageTs: g.updated, parent: parentOf(g.id) });
      (tone === "warn" || tone === "mgr" ? problems : waiting).push(r);
    }
    for (const g of fin.goals.filter((x) => isToday(x.updated)).sort((a, c) => ms(c.updated) - ms(a.updated))) {
      done.push(row({ goal: g.id, current: g.id === current, data: { goalCard: g.id }, title: g.title || g.id,
                      tone: GOAL_WORD[g.state][0], word: GOAL_WORD[g.state][1],
                      text: "At " + clock(g.updated) + ", after " + dur(ms(g.updated) - ms(g.created)) + ".", age: "" }));
    }
    const jump = (key, n, label, tone) => h("a", { class: "sum" + (n ? " sum-" + tone : ""), href: "#now",
      dataset: { sum: key }, onclick: (e) => {
        if (route().view !== "now") return;
        e.preventDefault();
        const el = document.getElementById("col-" + key);
        if (el && el.tagName === "DETAILS") el.open = true;
        if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
      } }, h("b", {}, String(n)), h("span", {}, label));
    const list = [
      findBox(),
      h("div", { class: "summary" }, jump("needs", cards.length, cards.length === 1 ? "needs you" : "need you", "needs"),
        jump("running", running.length, "running", "run"), jump("waiting", waiting.length, "waiting", "wait"),
        problems.length ? jump("problems", problems.length, problems.length === 1 ? "problem" : "problems", "bad") : null,
        jump("done", done.length, "done today", "ok")),
      needRows.length && current ? group("needs-list", "Needs you", needRows, "only-wide") : null,
      group("running", "Running", running),
      problems.length ? group("problems", "Problems", problems) : null,
      group("waiting", "Waiting", waiting),
      // Folded: what finished is rarely what he came for. Older ones are on their own page.
      h("details", { class: "grp grp-fold", id: "col-done", dataset: { col: "done", keep: "fold-done" },
                     open: fin.goals.some((g) => g.id === current && isToday(g.updated)) },
        h("summary", {}, icon("chevron", "tw"), h("h2", {}, "Done today", h("span", { class: "count" }, String(done.length)))),
        done.length ? h("div", { class: "rows" }, done) : h("p", { class: "none" }, "Nothing finished today."),
        h("a", { class: "more", href: "#history", dataset: { history: "link" } }, "All finished goals", icon("chevron", "go")))];
    // Open goals that delivered a PR and wait on it: oldest-ready-first so aging PRs stand out.
    const prGoals = now.goals.filter((g) => (g.state === "open" || g.state === "waiting_you") && !busy.has(g.id) && prUrl(g) &&
                                            !ENDED_PR.test(String(((g.facts || {}).pr || {}).state || "")))
      .sort((a, c) => {
        const ta = ms(prAgeTs(a)), tc = ms(prAgeTs(c));
        return (isFinite(ta) ? ta : Infinity) - (isFinite(tc) ? tc : Infinity);
      });
    const prCards = prGoals.map((g) => prCard(g, now.effects.filter((e) => e.goal === g.id), goals));
    const quickBar = h("div", { class: "quick-bar", dataset: { quickBar: "1" } },
      h("button", { type: "button", class: "primary", dataset: { quickOpen: "ask" },
                    onclick: () => openQuickSheet("ask") }, icon("chat"), "Ask " + NAME),
      h("button", { type: "button", dataset: { quickOpen: "goal" },
                    onclick: () => openQuickSheet("goal") }, icon("plus"), "Start goal"));
    const inbox = h("div", { class: "inbox" },
      quickBar,
      h("section", { class: "sec", id: "col-needs", dataset: { col: "needs" } },
        h("h2", {}, "Needs you", h("span", { class: "count" + (cards.length ? " hot" : "") }, String(cards.length))),
        cards.length ? h("div", { class: "stack" }, cards)
                     : empty("Nothing waits on you.", h("p", { class: "muted" },
                         plural(running.length, "job") + " running, " + waiting.length + " waiting."))),
      prCards.length ? h("section", { class: "sec", id: "col-prs", dataset: { col: "prs" } },
        h("h2", {}, "Ready for review or merge", h("span", { class: "count" }, String(prCards.length))),
        h("div", { class: "stack" }, prCards)) : null,
      runCards.length && !cards.length ? h("section", { class: "sec only-wide" },
        h("h2", {}, "Running now", h("span", { class: "count" }, String(runCards.length))), h("div", { class: "stack" }, runCards)) : null);
    return { list, inbox };
  }

  async function viewNow() {
    const p = boardPanes(await loadBoard(), null);
    return split("both", p.list, p.inbox, ["list", "inbox"]);
  }

  // --- Finished goals: everything that ended, not only today's --------------------------------

  async function viewHistory() {
    const f = st.histFilter;
    const since = f.days !== "0" ? "&since=" + enc(startOfToday(Number(f.days))) : "";
    const [fin, cat] = await Promise.all([api("v1/goals?state=done,dropped" + since), catalog()]);
    const all = fin.goals.slice().sort((a, c) => ms(c.updated) - ms(a.updated));
    const titles = {};
    for (const g of all) titles[g.id] = g.title || g.id;
    const wfOf = (g) => wfTitle(cat.workflows.find((w) => w.name === g.workflow)) || g.workflow || "";
    const hay = (g) => [g.id, g.title, g.words, wfOf(g), JSON.stringify(g.inputs || {})].join(" ").toLowerCase();
    const shown = (g) => (f.state === "all" || g.state === f.state) && (!f.q || hay(g).includes(f.q.toLowerCase()));
    const line = (g) => row({ goal: g.id, data: { finished: g.id }, title: g.title || g.id,
      tone: (GOAL_WORD[g.state] || ["off"])[0], word: (GOAL_WORD[g.state] || ["off", g.state])[1],
      text: [wfOf(g), "Took " + dur(ms(g.updated) - ms(g.created))].filter(Boolean).join(". ") + ".",
      age: clock(g.updated), parent: g.parent ? titles[g.parent] || g.parent : null });
    const list = h("div", { class: "hist", dataset: { history: "list" } });
    const paint = (target) => {
      target = target || VIEW.querySelector("[data-history=list]") || list;
      const rows = all.filter(shown);
      const cut = rows.slice(0, f.limit);
      const days = [];
      for (const g of cut) {
        const d = dayLabel(g.updated);
        if (!days.length || days[days.length - 1][0] !== d) days.push([d, []]);
        days[days.length - 1][1].push(g);
      }
      target.replaceChildren(...(days.length
        ? days.map(([d, gs]) => h("section", { class: "grp" }, h("h2", { class: "day" }, d, h("span", { class: "count" }, String(gs.length))),
            h("div", { class: "rows" }, gs.map(line))))
        : [empty(all.length ? "No finished goal matches this filter." : "No goal finished in this time.")]),
        ...(rows.length > cut.length ? [h("div", { class: "actions" }, h("button", { type: "button", dataset: { older: "1" },
          onclick: () => { f.limit += HISTORY_PAGE; paint(); } }, "Show " + Math.min(HISTORY_PAGE, rows.length - cut.length) + " more"))] : []));
    };
    const search = h("input", { type: "search", placeholder: "Search by title, ticket or id", "aria-label": "Search finished goals", value: f.q,
                                dataset: { keep: "hist-q" }, oninput: (e) => { f.q = e.target.value.trim(); f.limit = HISTORY_PAGE; paint(); } });
    paint(list);
    const n = (state) => all.filter((g) => g.state === state).length;
    return h("div", { class: "page" },
      h("p", { class: "page-lead" }, "Every goal that ended, newest first. Open one for its jobs, its PR and its timeline."),
      h("div", { class: "filters" },
        seg([["7", "7 days"], ["30", "30 days"], ["0", "All time"]], f.days, (k) => { f.days = k; f.limit = HISTORY_PAGE; render(false); }, "How far back"),
        seg([["all", "All", all.length], ["done", "Done", n("done")], ["dropped", "Dropped", n("dropped")]],
            f.state, (k) => { f.state = k; f.limit = HISTORY_PAGE; render(false); }, "How it ended"),
        search),
      list);
  }

  // --- Goal ---------------------------------------------------------------------------------

  async function loadChildren(children, depth) {
    if (!children || !children.length || depth <= 0) return [];
    return Promise.all(children.slice(0, 50).map(async (c) => {
      const d = await api("v1/goals/" + enc(c.id));
      return { goal: d.goal, jobs: d.jobs, sessions: d.sessions, effects: d.effects, worker: d.worker,
               kids: await loadChildren(d.children, depth - 1) };
    }));
  }

  const lastSession = (sessions, job) => (sessions || []).filter((x) => x.job === job.id).slice(-1)[0] || null;

  function fact(label, value, data) {
    return value === null || value === undefined || value === "" ? null
      : [h("dt", {}, label), h("dd", { dataset: data || {} }, value)];
  }

  // A delegated job's role: `inputs.role`, else its `delegate:<role>` step.
  const delegateRole = (j) => (j.inputs || {}).role || (String(j.step || "").startsWith("delegate:") ? j.step.slice(9) : "");
  const isDelegated = (j) => j.mode === "delegate" || !!j.parent_job || String(j.step || "").startsWith("delegate:");

  // How long a job ran: start to its last change once it ended, else still counting.
  function jobTook(j) {
    if (ACTIVE_JOB.includes(j.state)) return j.created ? liveTime(j.created, "since") : null;
    const t = ms(j.updated) - ms(j.created);
    return isFinite(t) && t >= 0 ? dur(t) : null;
  }

  function delegatedItem(c, sessions) {
    const res = c.result || {};
    const ss = lastSession(sessions, c);
    const host = c.agent && c.agent !== "auto" ? c.agent : ss && ss.agent_host && ss.agent_host !== "none" ? ss.agent_host : null;
    const where = [host ? cap(host) : c.agent === "auto" ? "Auto" : null, c.machine || (ss && ss.machine)].filter(Boolean);
    const took = jobTook(c);
    return h("li", { class: "dg", dataset: { delegatedJob: c.id } },
      h("div", { class: "dg-h" }, word(JOB_WORD, c.state), chip(cap(delegateRole(c) || "delegated"), "link"),
        where.length ? h("span", { class: "dg-w" }, where.join(" on ")) : null,
        took ? h("span", { class: "age" }, took) : null),
      res.verdict || res.summary || c.progress
        ? h("p", { class: "dg-x" }, res.verdict ? [h("b", {}, cap(res.verdict)), res.summary ? ": " + clip(res.summary, 300) : ""] : clip(c.progress || res.summary, 240))
        : null,
      h("span", { class: "dg-meta" }, c.id + " · " + (c.worker || "?")));
  }

  function outputPill(o, goalFiles) {
    if (o.url) return link(o.url, [o.name || "Link", icon("out")], "btn small");
    const mf = matchGoalFile(o.file || o.name, goalFiles);
    if (mf) {
      return h("button", {
        type: "button", class: "btn small doc-btn", title: o.file || mf.name,
        dataset: { openFile: mf.name },
        onclick: () => openFileSheet(mf),
      }, o.name || mf.name);
    }
    const label = o.name || (o.file ? String(o.file).split("/").pop() : "file");
    return h("span", { class: "chip", title: o.file || null }, label);
  }

  function jobCard(j, sessions, g, kids, questions, goalFiles) {
    const res = j.result || {};
    const ss = lastSession(sessions, j);
    const host = j.agent || (ss && ss.agent_host && ss.agent_host !== "none" ? ss.agent_host : null);
    const text = res.summary || j.progress;
    const hasBlockedQ = (questions || []).some((q) => q.job === j.id && isBlockedQuestion(q));
    kids = kids || [];
    return h("article", { class: "card job" + (isDelegated(j) ? " job-dg" : ""), dataset: { job: j.id } },
      h("header", { class: "card-h" }, word(JOB_WORD, j.state),
        isDelegated(j) ? chip("Delegated " + (delegateRole(j) || "job"), "link") : null,
        h("span", { class: "card-goal" }, stepTitle(j.step) + (j.mode === "cleanup" ? " (cleanup)" : "")),
        h("a", { class: "age link", href: "#job-" + j.id, dataset: { jobLink: j.id } }, j.id + " ›")),
      text ? h("p", {}, res.verdict ? cap(res.verdict) + ": " + clip(res.summary || "", 400) : clip(j.progress, 300)) : null,
      (res.outputs || []).length ? h("div", { class: "chips" },
        res.outputs.map((o) => outputPill(o, goalFiles))) : null,
      (res.decided || []).length ? h("ul", { class: "plain" }, res.decided.map((x) => h("li", {}, "Decided: " + clip(x, 240)))) : null,
      jobControls(j, ss, hasBlockedQ, "job"),
      h("dl", { class: "facts" },
        fact("Worker", j.worker), fact("Agent", host ? cap(host) : null),
        fact("Machine", j.machine || (ss && ss.machine)),
        fact("Terminal", ss ? (ss.terminal_name || ss.id) + (ss.closed ? " (closed)" : ss.status ? " (" + ss.status + ")" : "") : null,
             ss ? { session: ss.id } : null),
        fact("Herdr space", (ss && ss.space) || (ss ? g.space : null)),
        fact("Attempt", (j.attempt || 1) > 1 ? String(j.attempt) : null),
        fact("Started", j.created ? liveTime(j.created, "when-ago") : null),
        fact("Took", ACTIVE_JOB.includes(j.state) ? null : jobTook(j))),
      kids.length ? h("div", { class: "delegated", dataset: { delegatedOf: j.id } },
        h("h4", {}, "Delegated from this job", h("span", { class: "count" }, String(kids.length))),
        h("ul", {}, kids.map((c) => delegatedItem(c, sessions)))) : null);
  }

  function childPrBadge(g) {
    const pr = g.facts && g.facts.pr;
    if (!pr || !pr.number) return null;
    let cls = "off", txt = "#" + pr.number;
    const state = String(pr.state || "").toLowerCase();
    const mergeable = String(pr.mergeable || "").toLowerCase();
    const checks = pr.checks && String(pr.checks.state || "").toLowerCase();
    const unres = Number((pr.threads && pr.threads.unresolved) || 0);
    if (state === "merged") { cls = "ok"; txt += " merged"; }
    else if (state === "closed") { cls = "off"; txt += " closed"; }
    else if (mergeable === "conflicting") { cls = "bad"; txt += " conflict"; }
    else if (checks === "failure") { cls = "bad"; txt += " CI failed"; }
    else if (unres > 0) { cls = "warn"; txt += " " + unres + " thread" + (unres === 1 ? "" : "s"); }
    else if (checks === "pending") { cls = "run"; txt += " checks"; }
    else if (checks === "success") { cls = "ok"; txt += " green"; }
    return badge(cls, txt);
  }

  function childTree(node, cat, workers) {
    const g = node.goal;
    const childWf = cat ? wfByName(cat, g.workflow) : null;
    const am = cat && workers ? goalAutoMergeInfo(node, childWf, workers) : null;
    const prBadge = childPrBadge(g);
    let amCtl = null;
    if (am) {
      const cb = h("input", {
        type: "checkbox", checked: am.enabled || null,
        "aria-label": "Auto-merge " + (g.title || g.id),
        dataset: { childAutoMergeInput: g.id },
        onchange: (e) => {
          const val = e.currentTarget.checked;
          act(e.currentTarget, () => post("v1/goals/" + enc(g.id) + "/inputs", { set: { auto_merge: val } }),
              (g.title || g.id) + ": auto-merge " + (val ? "enabled" : "disabled"));
        },
      });
      cb.checked = Boolean(am.enabled);
      amCtl = h("label", { class: "am-tick" + (am.enabled ? " on" : ""), dataset: { childAutoMerge: g.id },
                           title: am.refused ? "Refused: " + am.refused : "Auto-merge when green and ready" },
        cb, h("span", {}, "Auto-merge"));
    }
    return h("li", { dataset: { childGoal: g.id } },
      h("div", { class: "child-row-wrap" },
        h("a", { class: "row", href: "#goal-" + g.id },
          h("span", { class: "row-m" }, h("span", { class: "row-t" }, g.title || g.id),
            h("span", { class: "row-s" }, g.state !== "open" ? word(GOAL_WORD, g.state)
              : node.jobs.some((j) => j.state === "running" || j.state === "leased") ? badge("run", "Running") : badge("wait", "Waiting"),
              h("span", { class: "row-x" }, "Step “" + stepTitle(g.step || "?") + "”"),
              prBadge,
              am && am.refused ? h("span", { class: "am-refused" }, "Refused: " + clip(am.refused, 80)) : null)),
          h("span", { class: "age" }, g.id)),
        amCtl),
      node.jobs.length || node.kids.length
        ? h("ul", { class: "tree" },
            node.jobs.map((j) => h("li", { class: "tree-job", dataset: { job: j.id } }, word(JOB_WORD, j.state),
              h("a", { href: "#job-" + j.id }, stepTitle(j.step) + " on " + (j.worker || "?") + (j.progress ? ": " + clip(j.progress, 100) : "")))),
            node.kids.map((k) => childTree(k, cat, workers)))
        : null);
  }

  function collectAutoMergeKids(nodes, cat, workers, out) {
    for (const n of nodes || []) {
      const am = goalAutoMergeInfo(n, wfByName(cat, n.goal.workflow), workers);
      if (am) out.push({ node: n, am });
      collectAutoMergeKids(n.kids, cat, workers, out);
    }
    return out;
  }

  // One event in plain words: what happened, and the detail worth reading.
  function evPlain(ev) {
    const b = ev.body || {};
    const by = who(b.by || ev.actor);
    switch (ev.type) {
      case "you.said": return ["You said", clip(b.text, 240)];
      case "you.tapped": return ["You tapped “" + b.option + "”", b.ref || ""];
      case "goal.created": return ["Goal started", b.title || ""];
      case "goal.step": return ["Moved to step “" + stepTitle(b.to) + "”", b.reason || ""];
      case "goal.state": return ["Goal is now " + (GOAL_WORD[b.state] || ["", b.state])[1].toLowerCase(), b.reason || ""];
      case "goal.fact": return ["Noted a fact: " + (b.name || ""), ""];
      case "goal.link": return [(b.value ? "Linked: " : "Removed the link: ") + (b.name || ""), b.value || ""];
      case "goal.inputs": return ["Goal settings changed", clip(JSON.stringify(b.set || {}), 160)];
      case "goal.said": return ["You wrote to the goal", clip(b.text, 300)];
      case "goal.words": return ["Message updated", clip(b.words || b.title || "", 160)];
      case "job.created": return ["Job queued for " + (b.worker || "?"), "Step “" + stepTitle(b.step) + "”" + (b.mode === "cleanup" ? ", cleanup" : "")];
      case "job.leased": return ["A runner took the job", b.runner || ""];
      case "job.started": return ["Session started", b.session || ""];
      case "job.progress": return ["Progress", clip(b.text, 240)];
      case "job.waiting": return ["Job waits on " + (b.on || "something"), b.ref || ""];
      case "job.resumed": return ["Job goes on", ""];
      case "job.result": return ["Job finished: " + (b.verdict || "?"), clip(b.summary, 300)];
      case "job.lost": return ["Job lost", b.reason || ""];
      case "job.retry": return ["Job retried", "Attempt " + (b.attempt || "?")];
      case "job.cancelled": return ["Job cancelled", b.reason || ""];
      case "job.cleaned": return ["Job cleaned up", ""];
      case "job.handoff": return ["Job handed work on", clip(b.note || b.kind, 200)];
      case "job.worker": return ["Job moved to " + (b.worker || "?"), b.was ? "Was " + b.was : ""];
      case "session.started": return ["Terminal opened", b.terminal_name || ""];
      case "session.status": return ["Session is " + (b.status || "?"), ""];
      case "session.reattached": return ["Runner found the session again", ""];
      case "session.resumed": return ["Session resumed", b.how ? human(b.how) : ""];
      case "session.closed": return ["Session closed", b.reason || ""];
      case "session.input.queued": return ["Message queued for the session", clip(b.text, 200)];
      case "session.input.sent": return ["Message typed into the session", ""];
      case "session.input.typed": return [b.seen ? "The agent acted on the message" : "Typing the message worked", ""];
      case "session.input.unsure": return ["The message may not have arrived", b.error || ""];
      case "session.input.unconfirmed": return ["No sign that the message arrived", ""];
      case "session.input.withdrawn": return ["Message withdrawn", b.reason || ""];
      case "session.keys.queued": return ["Key press queued for the session", b.keys || ""];
      case "session.keys.sent": return ["Key press goes to the session", ""];
      case "session.keys.pressed": return [b.seen ? "The agent reacted to the key press" : "Key pressed", ""];
      case "session.keys.missed": return [b.unsure ? "The key may not have been pressed" : "Key not pressed", b.reason || ""];
      case "question.asked": return ["Question asked", clip(b.text, 240)];
      case "question.routed": return ["Question sent to " + who(b.to), b.note || ""];
      case "question.answered": return ["Answered by " + by, clip(b.answer || b.option, 200) + (b.source ? " (source: " + b.source + ")" : "")];
      case "question.withdrawn": return ["Question withdrawn", b.reason || ""];
      case "effect.requested": return [(b.policy === "tap" ? "Wants to send, needs your tap: " : "Will send: ") + effectName(b.kind), (b.describe || {}).target || ""];
      case "effect.approved": return ["You approved the send", b.effect || ""];
      case "effect.declined": return ["You skipped the send", b.effect || ""];
      case "effect.reconciled": return ["Delivery confirmed", b.effect || ""];
      case "effect.sent": return [b.dry_run ? "Dry run, nothing sent outside" : "Sent", b.effect || ""];
      case "effect.failed": return ["Send failed", clip(b.error, 200)];
      case "manager.decided": return ["Manager agent decided", clip(b.reason, 300)];
      case "agent.turn": return [cap(b.agent || "agent") + " agent took a turn", b.error ? clip(b.error, 160) : b.cost_usd !== undefined ? "Cost " + b.cost_usd + " USD" : ""];
      case "timer.set": return ["Timer set", b.due ? "Due " + when(b.due) : ""];
      case "timer.fired": return ["Timer fired", b.kind || ""];
      case "schedule.fired": return ["Schedule fired", b.name || ""];
      case "tick": return ["Minute tick", ""];
      case "linear.ticket.changed": return ["Linear ticket " + (b.ticket || "") + " changed", [b.was, b.state].filter(Boolean).join(" → ")];
      case "linear.mention": return ["Mention in Linear " + (b.ticket || ""), clip(b.text_excerpt, 200)];
      case "jira.issue.changed": return ["Jira issue " + (b.ticket || "") + " changed", [b.was, b.state].filter(Boolean).join(" → ")];
      case "jira.mention": return ["Mention in Jira " + (b.ticket || ""), clip(b.text_excerpt, 200)];
      case "github.pr.changed": {
        const checks = prCheckWords(b.checks);
        return ["PR changed", [b.state, b.draft ? "draft" : "", checks ? "checks " + checks : ""].filter(Boolean).join(", ")];
      }
      case "github.pr.merged": return ["PR merged", b.url || ""];
      case "github.pr.closed": return ["PR closed without a merge", b.url || ""];
      case "slack.conversation.new": return ["New Slack conversation", clip(b.text_excerpt, 200)];
      case "slack.conversation.answered": return ["You answered in Slack", ""];
      case "core.started": return [NAME + " core started", b.version ? "Version " + b.version : ""];
      case "runner.online": return ["Runner online", b.machine || ""];
      case "core.paused": return [pausedWords(b.scope || "all"), ""];
      case "core.resumed": return ["Back to normal: " + pausedWords(b.scope || "all").replace(/^Paused: /, ""), ""];
      default: {
        const t = JSON.stringify(Object.fromEntries(Object.entries(b).filter(([k]) => !k.startsWith("_"))));
        return [human(ev.type), t === "{}" ? "" : clip(t, 160)];
      }
    }
  }

  const EV_TONE = [[/^you\./, "you"], [/^question\./, "needs"], [/^effect\./, "run"], [/failed|lost|closed$/, "bad"],
                   [/^manager|^agent/, "mgr"], [/^(linear|jira|github|slack)\./, "out"]];
  const evTone = (t) => (EV_TONE.find(([re]) => re.test(t)) || [0, "off"])[1];

  function eventItem(ev, opts) {
    const [title, text] = evPlain(ev);
    const rej = ev.body && ev.body._rejected;
    const head = [
      h("span", { class: "ev-dot ev-" + evTone(ev.type) }),
      h("span", { class: "ev-m" },
        h("span", { class: "ev-t" }, title),
        text ? h("span", { class: "ev-x" }, text) : null,
        rej ? h("span", { class: "ev-x rejected" }, "Rejected: " + rej) : null,
        h("span", { class: "ev-meta" },
          opts.goal && ev.goal ? goalLink(ev.goal) : null,
          h("span", { class: "type" }, ev.type),
          ev.job ? h("span", {}, ev.job) : null, ev.question ? h("span", {}, ev.question) : null)),
      h("time", { class: "age" }, opts.day ? clock(ev.ts) : when(ev.ts))];
    if (!opts.raw) return h("li", { class: "ev", dataset: { seq: ev.seq } }, head);
    return h("li", { class: "ev", dataset: { seq: ev.seq } },
      h("details", { dataset: { keep: "ev-" + ev.seq } }, h("summary", {}, head),
        h("pre", {}, JSON.stringify(ev, null, 2))));
  }

  function questionBlock(q, evs) {
    const hops = evs.filter((e) => e.question === q.id && e.type === "question.routed" && !(e.body || {})._rejected);
    const open = q.state === "open";
    const mine = open && q.asked_of === "you";
    return h("article", { class: "card" + (mine ? " needs" : ""), dataset: { question: q.id } },
      h("header", { class: "card-h" }, mine ? badge("needs", "Needs you") : word(Q_WORD, q.state),
        h("span", { class: "card-goal" }, "Question " + q.id),
        (q.tags || []).map((t) => chip(t))),
      questionAgent(q),
      h("p", { class: "lead q-lines" }, q.text),
      q.tried ? h("p", { class: "muted" }, "Already checked: " + q.tried) : null,
      hops.length ? h("ol", { class: "hops" }, hops.map((e) =>
        h("li", { dataset: { hop: e.body.to } }, h("b", {}, "Went to " + who(e.body.to)),
          e.body.note ? " — " + e.body.note : "", h("span", { class: "age" }, when(e.ts))))) : null,
      q.state === "answered"
        ? h("p", { class: "answer" }, h("b", {}, "Answer: "), q.answers ? null : clip(q.answer || q.option || "", 400),
            h("span", { class: "muted" }, " By " + who(q.answered_by) + (q.source ? ". Source: " + q.source : "") + "."))
        : null,
      q.answers ? h("ol", { class: "plain", dataset: { answers: q.id } }, q.questions.map((p) =>
        h("li", {}, h("b", {}, p.text), h("div", {}, (q.answers[p.id] || {}).text)))) : null,
      open && !mine && q.asked_of ? h("p", { class: "muted" }, "Now with " + who(q.asked_of) + ".") : null,
      blockedQuestionControls(q, "qb"),
      mine ? answerControls(q) : null);
  }

  function effectBlock(e, cat) {
    const d = e.describe || {};
    const res = e.result || {};
    const tap = e.state === "waiting_tap";
    const fixing = isAutoFixing(e, d);
    return h("article", { class: "card" + (fixing ? " run" : tap ? " needs" : ""), dataset: { effect: e.id } },
      h("header", { class: "card-h" }, fixing ? badge("run", "Auto-fixing") : word(E_WORD, e.state),
        h("span", { class: "card-goal" }, cap(effectName(e.kind)) + (d.target ? " to " + d.target : "")),
        h("span", { class: "age" }, e.id)),
      effectWhy(d),
      effectFixBanner(e, d),
      effectDraft(e, d, 2000),
      h("div", { class: "chips" },
        chip(fixing ? "Auto-fixing" : e.policy === "tap" ? "Needs your tap" : "Automatic"),
        res.dry_run ? chip("dry run: nothing left " + NAME, "warn") : null,
        (e.attempts || 0) > 1 ? chip("attempts " + e.attempts) : null),
      res.error ? h("p", { class: "rejected" }, res.error) : null,
      tap ? effectControls(e, d) : null);
  }

  // Open the goal's session, or nudge it with one line, through the goal's talk plan
  // (`POST /v1/goals/{id}/open|message`). A successful message response can confirm that the
  // input is queued. The runner delivers it when the session is at rest.
  const talkTo = (() => {
    const done = (r, what) => {
      const p = (r && r.plan) || {};
      if (p.how === "refuse") throw new Error(p.text || NAME + " cannot do that for this goal.");
      if (p.how === "flow") return p.text || what;        // the goal's workflow took it, no session
      if (r && r.sent) {
        if (p.how === "busy") return "Message queued. It will go to the session when the agent is idle.";
        return clip(["Message queued.", p.text].filter(Boolean).join(" "), 160);
      }
      return clip(p.text || what, 160);
    };
    return async (btn, fn, what) => {
      btn.disabled = true;
      try {
        const msg = done(await fn(), what);
        problem("");
        toast(msg);
        return true;
      } catch (e) {
        problem("Not done: " + e.message);
        return false;
      } finally {
        btn.disabled = false;
        refreshNow();
      }
    };
  })();

  // The owner's words to a goal whose workflow takes them (`said` of the goal), or why it takes none now.
  function saidBox(g, said) {
    const send = (e) => {
      e.preventDefault();
      const box = e.currentTarget.querySelector("textarea"), det = e.currentTarget.closest("details"), text = box.value.trim();
      if (!text) return;
      talkTo(e.submitter || e.currentTarget.querySelector("button"), () => post("v1/goals/" + enc(g.id) + "/message", { text }), "Sent").then((ok) => {
        if (!ok) return;
        box.value = "";
        det.open = false;
      });
    };
    return h("details", { class: "steer edit-words", dataset: { keep: "said-" + g.id, said: g.id } },
      h("summary", {}, icon("chat"), said.label + "…"),
      said.refused ? h("p", { class: "muted" }, said.refused)
        : h("form", { class: "edit-words-f", onsubmit: send },
            h("textarea", { rows: "4", placeholder: "What should be different?", "aria-label": said.label + " for " + g.id, dataset: { keep: "said-text-" + g.id } }),
            h("div", { class: "actions" }, h("button", { type: "submit", class: "primary" }, icon("send"), "Send"))));
  }

  // "Open session" as far as it can go (`terminal` of the goal detail, `roci/terminal.py`): a window on
  // this Mac, the command to copy, the talk plan's answer (Herdr), or why there is nothing to open.
  function sessionOpen(g, term) {
    const button = (fn, what) => h("div", { class: "actions" },
      h("button", { type: "button", dataset: { sessionOpen: g.id }, onclick: (e) => talkTo(e.currentTarget, fn, what) },
        icon("out"), "Open session"));
    if (!term || term.how === "place") return button(() => post("v1/goals/" + enc(g.id) + "/open"), "Opening the session");
    if (term.opens) return button(() => post("v1/goals/" + enc(g.id) + "/terminal"), "Opening a Terminal window");
    if (!term.command) return h("p", { class: "muted", dataset: { nothingToOpen: g.id } }, term.text);
    return h("div", { class: "sess-cmd", dataset: { sessionCommand: g.id } },
      h("p", { class: "muted" }, term.text + " " + (term.why_not || "")),
      h("pre", { class: "doc-pre" }, term.command),
      h("div", { class: "actions" }, h("button", { type: "button", dataset: { copyCommand: g.id }, onclick: async () => {
        try {
          await navigator.clipboard.writeText(term.command);
          toast("Copied the command");
        } catch (_) {
          toast("Could not copy to clipboard");
        }
      } }, "Copy command")));
  }

  function sessionControls(g, said, term) {
    const input = h("input", { type: "text", placeholder: "Message to the session", "aria-label": "Message to the session " + g.id,
                               enterkeyhint: "send", dataset: { keep: "steer-text-" + g.id, steerInput: g.id } });
    const form = h("form", { class: "inline steer-f", dataset: { steerForm: g.id }, onsubmit: (e) => {
      e.preventDefault();
      const inp = e.currentTarget.querySelector("input");
      const text = inp.value.trim();
      if (!text) return;
      talkTo(e.submitter || e.currentTarget.querySelector("button"), () => post("v1/goals/" + enc(g.id) + "/message", { text }), "Message submitted").then((ok) => {
        if (ok) inp.value = "";
      });
    } }, input, h("button", { type: "submit", class: "primary" }, icon("send"), "Send"));
    return h("div", { class: "sess-ctl" },
      sessionOpen(g, term),
      said ? null : h("details", { class: "steer", dataset: { keep: "steer-" + g.id, steer: g.id } },
        h("summary", {}, icon("chat"), "Send message…"), form));
  }

  // A goal that ended but still holds open terminals: say so and offer to close them (the
  // goal's `clean` action cleans its finished jobs and the runner's sweep removes the terminals).
  function closeStale(g, open) {
    if (!open.length || (g.state !== "done" && g.state !== "dropped")) return null;
    return h("div", { class: "stale-sess", dataset: { staleSessions: g.id } },
      h("p", {}, "This goal is " + g.state + ", but " + plural(open.length, "terminal") + " of it " +
        (open.length === 1 ? "is" : "are") + " still open. Nothing will use " + (open.length === 1 ? "it" : "them") + " again."),
      h("div", { class: "actions" }, h("button", { type: "button", dataset: { closeStale: g.id },
        onclick: (e) => act(e.currentTarget, () => post("v1/goals/" + enc(g.id) + "/clean"),
                            "Closing. The terminal goes at the runner's next sweep.") },
        icon("stop"), open.length === 1 ? "Close terminal" : "Close terminals")));
  }

  // Where the goal's session is, so the owner can find it (the Herdr app, tmux, or no terminal at all),
  // with a way to open it or send it one line.
  function sessionBlock(g, jobs, sessions, said, term) {
    const rows = jobs.map((j) => ({ j, ss: lastSession(sessions, j) })).filter((x) => x.ss);
    if (!rows.length) {
      return h("p", { class: "muted", dataset: { noSession: g.id } },
        jobs.length ? "No session has started for this goal yet." : "This goal has no job yet, so it has no session.");
    }
    // a finished job's session is over too when its terminal is gone, and when it never had one (headless)
    const stateOf = (x) => (x.ss.closed ? "gone" : ACTIVE_JOB.includes(x.j.state) ? "live"
      : x.ss.status === "gone" || x.ss.backend === "headless" ? "gone" : "open");
    const rank = { live: 0, open: 1, gone: 2 };
    const order = rows.map((x, i) => [x, i]).sort((p, q) => rank[stateOf(p[0])] - rank[stateOf(q[0])] || q[1] - p[1]).map((p) => p[0]);
    const WORD = { live: ["run", "Live"], open: ["wait", "Open, job finished"], gone: ["off", "Gone"] };
    const agentOf = (ss) => (ss.agent_host && ss.agent_host !== "none" ? cap(ss.agent_host) : null);
    const main = order[0], state = stateOf(main), ss = main.ss, j = main.j;
    const terminal = (s) => s.terminal_name || s.id;
    const name = (s) => s.tab_title || terminal(s);
    const label = (s) => s.tab_title ? "tab" : "terminal";
    const locationName = (s) => h("b", { title: s.tab_title ? terminal(s) : null }, name(s));
    const space = ss.space || g.space;
    const machine = ss.machine || j.machine;
    const headless = ss.backend === "headless", tmux = ss.backend === "tmux";
    const finished = state === "open" ? " Its job is finished, but the terminal is still there." : "";
    const lead = headless
      ? (state === "gone" ? "This session has ended. It ran without a terminal (headless)." : "This session runs without a terminal (headless).")
      : state === "gone" ? (tmux ? "This tmux session is closed." : "This session is closed. There is nothing to open in Herdr.")
      : tmux ? ["In tmux" + (machine ? " on " + machine : "") + ", session ", h("b", {}, terminal(ss)), "." + finished]
      : ["In the Herdr app" + (machine ? " on " + machine : "") + ", open ", space ? ["space ", h("b", {}, space), ", "] : null,
         label(ss) + " ", locationName(ss), "." + finished];
    const others = order.slice(1);
    return h("article", { class: "card session", dataset: { sessionBlock: g.id, sessionState: state } },
      h("header", { class: "card-h" }, badge(...WORD[state]),
        h("span", { class: "card-goal" }, stepTitle(j.step) + (j.mode === "cleanup" ? " (cleanup)" : ""))),
      h("p", {}, lead),
      h("dl", { class: "facts" },
        // a live or open session names its place in the sentence above; a closed one only here
        state === "gone" && !headless ? [tmux ? null : fact("Herdr space", space), fact(cap(label(ss)), locationName(ss)), fact("Machine", machine)] : null,
        fact("Agent", agentOf(ss)), fact("Worker", j.worker),
        fact("Agent is", state === "gone" ? null : ss.status),
        fact("Last seen", state === "gone" || !ss.last_seen ? null : liveTime(ss.last_seen, "when-ago")),
        fact("Closed", ss.closed ? liveTime(ss.closed, "when-ago") : null)),
      others.length ? h("ul", { class: "plain sess-more" }, others.map((x) => h("li", { dataset: { sessionOf: x.j.id, sessionState: stateOf(x) } },
        badge(...WORD[stateOf(x)]), " " + stepTitle(x.j.step) + (x.j.mode === "cleanup" ? " (cleanup)" : "") + ": " + label(x.ss) + " ",
        locationName(x.ss), agentOf(x.ss) ? ", " + agentOf(x.ss) : ""))) : null,
      closeStale(g, order.filter((x) => stateOf(x) === "open")),
      sessionControls(g, said, term));
  }

  // Where the goal is in its workflow: the main path with the current step marked.
  function pathStrip(wf, current, finished) {
    const path = mainPath(wf);
    const at = path.indexOf(current);
    const items = path.map((id, i) => h("li", { class: "p-step " + (finished || (at >= 0 && i < at) ? "past" : i === at ? "here" : "next"),
                                                dataset: { pathStep: id } },
      h("span", { class: "p-dot" }, finished || (at >= 0 && i < at) ? icon("done") : String(i + 1)), h("span", { class: "p-name" }, stepTitle(id))));
    const end = pathEnd(wf, path);
    if (end) {
      items.push(h("li", { class: "p-step " + (finished ? "past" : "next pending") + " end t-" + targetTone(end) },
        h("span", { class: "p-dot" }, finished ? icon(end === "end.done" ? "done" : "stop") : null), h("span", { class: "p-name" }, targetWords(end))));
    }
    const off = !finished && current && at < 0
      ? h("p", { class: "p-off", dataset: { offPath: current } }, badge(current === "manager" ? "mgr" : "wait", "Now at"),
          " " + stepTitle(current) + (current === "manager" ? "" : ", a side step") + ". It is not on the usual path above.") : null;
    return [h("ol", { class: "path" }, items), off];
  }

  // The story of a goal: where it is, who it waits on, what happens next.
  function story(d, cat, wf) {
    const g = d.goal;
    const step = stepById(wf, g.step);
    const active = d.jobs.filter((j) => ACTIVE_JOB.includes(j.state));
    const myQ = d.questions.filter((q) => q.state === "open" && q.asked_of === "you");
    const taps = d.effects.filter((e) => e.state === "waiting_tap");
    const workingSess = (d.sessions || []).find((s) => !s.closed && s.status === "working");
    let nowText, waits;
    if (g.state === "done") { nowText = ["Finished ", liveTime(g.updated, "ago"), "."]; waits = "nothing"; }
    else if (g.state === "dropped") { nowText = ["Dropped ", liveTime(g.updated, "ago"), ". Nothing runs for it any more."]; waits = "nothing"; }
    else if (g.state === "parked") { nowText = "Parked at step “" + stepTitle(g.step) + "”. " + NAME + " does nothing until you resume it."; waits = "you"; }
    else if (myQ.length) { nowText = "A question waits for your answer."; waits = "you"; }
    else if (taps.length) {
      if (taps.every((e) => isAutoFixing(e, e.describe || {}))) {
        const fx = taps[0].self_fix;
        if (fx.status === "running" && fx.id) {
          nowText = [NAME + " is auto-fixing a broken action (", h("a", { href: "#goal-" + fx.id }, fx.id), "). No tap needed yet."];
          waits = "auto-fix (" + fx.id + ")";
        } else {
          nowText = NAME + " queued an automatic fix for a broken action. No tap needed yet.";
          waits = "auto-fix queue";
        }
      } else if (workingSess) {
        nowText = "Session " + (workingSess.terminal_name || workingSess.id) + " is working on your reply. Approval (" + taps.map((e) => effectName(e.kind)).join(", ") + ") stays waiting until you tap Send or Skip.";
        waits = "session " + (workingSess.terminal_name || workingSess.id) + " (and your tap)";
      } else {
        nowText = NAME + " wants to send: " + taps.map((e) => effectName(e.kind)).join(", ") + ". It waits for your tap.";
        waits = "you";
      }
    }
    else if (active.length) {
      const j = active[0];
      const line = jobLine(j, false);
      nowText = "Step “" + stepTitle(j.step) + "”: " + line[2];
      waits = j.state === "running" || j.state === "leased" ? "the worker " + j.worker : line[1] === "Blocked" ? "a fix on the machine" : "the worker " + j.worker;
    } else if (g.step === "manager") { nowText = "No rule fits here, so the manager agent decides what to do next."; waits = "the manager agent"; }
    else if (step) {
      nowText = "Step “" + stepTitle(step.id) + "”: " + stepSentence(wf, step);
      const kind = stepKind(step);
      waits = kind === "wait" ? "something outside " + NAME : kind === "fanout" ? "its child goals" : kind === "ask" ? "you" : NAME;
    } else { nowText = "At step “" + stepTitle(g.step || "?") + "”."; waits = NAME; }
    let next = null;
    if (step && !["done", "dropped"].includes(g.state)) {
      const to = happyTarget(wf, step);
      const ns = to ? stepById(wf, to) : null;
      if (to) next = targetWords(to) + (ns ? ": " + stepSentence(wf, ns) : ".");
    }
    return { nowText, waits, next };
  }

  function prWords(f) {
    if (!f || !f.state) return null;
    const bits = ["PR is " + f.state + (f.draft ? ", still a draft" : "")];
    const checks = prCheckWords(f.checks);
    if (checks) bits.push("checks " + checks);
    if (f.review && f.review !== "none") bits.push("review " + f.review);
    return bits.join(", ") + ".";
  }

  function goalAgentInfo(d, workers, agents) {
    const g = d.goal;
    const finished = g.state === "done" || g.state === "dropped";
    if (finished) return null;
    const busyJob = d.jobs.find((j) => ["leased", "running", "waiting"].includes(j.state) && j.mode !== "talk");
    if (busyJob) return null;
    const nonClean = d.jobs.filter((j) => j.mode !== "cleanup");
    const lastJob = (nonClean.length ? nonClean : d.jobs).slice(-1)[0] || null;
    const wname = (lastJob && lastJob.worker) || (g.inputs && g.inputs.worker) || null;
    let workerDef = null;
    if (wname && Array.isArray(workers)) {
      workerDef = workers.find((w) => w.name === wname || (w.aliases || []).includes(wname)) || null;
    }
    let options = [];
    let defaultAgent = null;
    if (workerDef) {
      options = agentsOf(workerDef);
      defaultAgent = workerDef.default_agent || options[0] || null;
    } else if (Array.isArray(agents) && agents.length) {
      options = agents.map((a) => a.name).filter(Boolean);
    }
    options = [...new Set(options)];
    if (options.length < 2) return null;
    const current = (g.inputs && (g.inputs.agent || g.inputs.ai)) || (lastJob && lastJob.agent) || defaultAgent || "";
    const retryable = d.jobs.some((j) => j.state === "failed" || j.state === "lost");
    return { options, current, retryable };
  }

  function goalAutoMergeInfo(d, wf, workers) {
    const g = d.goal;
    if (g.state === "done" || g.state === "dropped") return null;
    if (!wf || !wf.allow_auto_merge) return null;
    if (["cleanup", "cleanup_dropped", "finish", "finish_dropped"].includes(g.step)) return null;
    if ((d.effects || []).some((e) => e.kind === "github.pr.merge")) return null;
    const nonClean = (d.jobs || []).filter((j) => j.mode !== "cleanup" && j.mode !== "talk");
    const lastJob = (nonClean.length ? nonClean : (d.jobs || [])).slice(-1)[0] || null;
    const wname = (lastJob && lastJob.worker) || (g.inputs && g.inputs.worker) || d.worker || null;
    if (!wname || !Array.isArray(workers)) return null;
    const workerDef = workers.find((w) => w.name === wname || (w.aliases || []).includes(wname)) || null;
    if (!workerDef || !workerDef.allow_auto_merge) return null;
    const explicit = g.inputs && typeof g.inputs.auto_merge === "boolean" ? g.inputs.auto_merge : null;
    const jobAuto = nonClean.some((j) => Boolean(j.auto_merge));
    const enabled = explicit !== null ? explicit : jobAuto;
    const refused = (g.facts && g.facts.merge_refused && g.facts.merge_refused.reason) || "";
    return { enabled, refused };
  }

  function goalEditableWords(d, wf) {
    const g = d.goal;
    if (!g || g.state === "done" || g.state === "dropped") return false;
    if (!wf || !wf.allow_edit_words) return false;
    const jobs = (d.jobs || []).filter((j) => j.mode !== "talk");
    if (jobs.some((j) => j.state !== "ready" || Number(j.attempt || 1) > 1)) return false;
    const jobIds = new Set(jobs.map((j) => j.id));
    if ((d.sessions || []).some((s) => jobIds.has(s.job))) return false;
    return true;
  }

  // Each job with the jobs delegated from it (`parent_job`); a child sits under its parent only.
  function jobTree(jobs) {
    const ids = new Set(jobs.map((j) => j.id));
    const kidsOf = {};
    for (const j of jobs) if (j.parent_job && ids.has(j.parent_job)) (kidsOf[j.parent_job] = kidsOf[j.parent_job] || []).push(j);
    return jobs.filter((j) => !(j.parent_job && ids.has(j.parent_job))).map((j) => [j, kidsOf[j.id] || []]);
  }

  function originCard(g, pg) {
    const gi = g.inputs || {};
    const pi = (pg && pg.inputs) || {};
    const source = gi.source || pi.source || (isUrl(gi.permalink || pi.permalink) && /slack\.com/i.test(gi.permalink || pi.permalink) ? "slack" : "");
    const chRaw = gi.channel_name || pi.channel_name || "";
    const ch = cleanChannelName(chRaw);
    const author = gi.author || pi.author || gi.asked_by || pi.asked_by || "";
    const count = typeof gi.count === "number" ? gi.count : typeof pi.count === "number" ? pi.count : null;
    const excerpt = gi.text_excerpt || pi.text_excerpt || "";
    if (!source && !ch && !author && !excerpt) return null;
    const srcLabel = source ? cap(source) : "Source";
    const where = ch ? (isDmChannelId(ch) ? "DM" : "#" + ch) : "";
    const cleaned = excerpt ? cleanSlackExcerpt(excerpt) : "";
    const preview = cleaned ? clip(cleaned.replace(/\s+/g, " ").trim(), 220) : "";
    const meta = [
      where ? chip(where) : null,
      author ? chip(clip(author, 48)) : null,
      count ? chip(plural(count, "msg")) : null,
      pg ? h("a", { class: "chip link", href: "#goal-" + pg.id }, "From " + pg.id) : null,
    ].filter(Boolean);
    return h("section", { class: "card origin", dataset: { origin: g.id } },
      h("header", { class: "card-h" },
        badge("off", srcLabel),
        h("span", { class: "card-goal" }, "Where this came from"),
        h("div", { class: "chips" }, meta)),
      cleaned
        ? (cleaned.length > 220
            ? h("details", { class: "origin-ex", dataset: { keep: "origin-" + g.id } },
                h("summary", {}, preview),
                h("pre", { class: "origin-pre" }, cleaned))
            : h("p", { class: "muted origin-sn" }, cleaned))
        : null);
  }

  function queuedNextSection(g, d, kids) {
    if (kids && kids.length) return null;
    const items = [];
    for (const j of (d.jobs || []).slice().reverse()) {
      const nxt = ((j && j.result && j.result.next) || []).filter((n) => n && typeof n === "object");
      for (const n of nxt) {
        const title = n.title || (n.inputs || {}).title || n.id || "";
        if (!title) continue;
        items.push(n);
      }
      if (items.length) break;
    }
    if (!items.length) return null;
    const files = d.files || [];
    return section("Proposed work", items.length,
      h("ul", { class: "plain next-list", dataset: { proposedWork: g.id } }, items.map((n) => {
        const ni = n.inputs || {};
        const title = n.title || ni.title || n.id || "?";
        const draftRef = ni.ticket || n.id || "";
        const mf = matchGoalFile(draftRef, files);
        return h("li", { class: "next-item", dataset: { proposedItem: n.id || "" } },
          h("div", { class: "next-h" },
            n.team ? badge("wait", n.team) : null,
            h("strong", {}, clip(title, 120)),
            ni.repo ? chip(ni.repo) : null,
            (n.blocked_by || []).length ? chip("after " + n.blocked_by.join(", ")) : null,
            mf ? h("button", {
              type: "button", class: "btn small doc-btn", dataset: { openFile: mf.name },
              onclick: () => openFileSheet(mf),
            }, "Read spec") : null));
      })));
  }

  function filesSection(g, d) {
    const files = d.files || [];
    if (!files.length) return null;
    return section("Files & docs", files.length,
      h("div", { class: "chips file-list", dataset: { goalFiles: g.id } }, files.map((f) =>
        h("button", {
          type: "button", class: "btn small doc-btn",
          title: (f.source === "store" ? f.namespace + "/" : f.job ? f.job + "/" : "") + f.name,
          dataset: { openFile: f.name },
          onclick: () => openFileSheet(f),
        }, f.name, f.size ? h("span", { class: "file-sz" }, fmtBytes(f.size)) : null))));
  }

  function relatedSection(g, d) {
    const rel = d.related || [];
    if (!rel.length) return null;
    return fold("rel-" + g.id, "Related goals", rel.length,
      h("div", { class: "rows rel-rows", dataset: { relatedGoals: g.id } }, rel.map((rg) =>
        h("a", { class: "row", href: "#goal-" + rg.id, dataset: { relatedGoal: rg.id } },
          h("span", { class: "row-m" },
            h("span", { class: "row-t" }, rg.title || rg.id),
            h("span", { class: "row-s" },
              word(GOAL_WORD, rg.state),
              h("span", { class: "row-x" }, rg.id + (rg.step ? " · " + stepTitle(rg.step) : "")))),
          rg.updated ? liveTime(rg.updated, "since", "age") : null))),
      rel.length <= 4);
  }

  function goalRepos(g, d) {
    const out = [];
    const add = (r) => {
      if (typeof r === "string" && r.trim() && !out.includes(r.trim())) out.push(r.trim());
    };
    add((g.inputs || {}).repo);
    for (const j of (d.jobs || [])) {
      for (const n of ((j && j.result && j.result.next) || [])) {
        add(n && n.inputs && n.inputs.repo);
      }
    }
    return out.slice(0, 3);
  }

  // What a goal's own workflow says of how far it is: the fact `progress`, one line of text.
  const progressOf = (g) => { const p = g && g.facts && g.facts.progress; return typeof p === "string" ? p : ""; };

  function usageSection(g, u) {
    const roles = (u && u.roles) || [];
    if (roles.length < 2) return null;
    return fold("use-" + g.id, "Usage by role", roles.length, h("dl", { class: "facts wide" }, roles.map((r) => fact(human(r.role), [
      r.cost_usd > 0 ? "$" + (r.cost_usd >= 1 ? r.cost_usd.toFixed(2) : r.cost_usd.toFixed(3)) : "",
      (r.input_tokens + r.output_tokens).toLocaleString("en-US") + " tokens", plural(r.turns, "turn"),
    ].filter(Boolean).join(" · "), { usageRole: r.role }))), true);
  }

  function goalUsageChip(u) {
    if (!u) return null;
    const bits = [];
    if (u.cost_usd > 0) bits.push("$" + (u.cost_usd >= 1 ? u.cost_usd.toFixed(2) : u.cost_usd.toFixed(3)));
    const dur = fmtDurSec(u.duration_s);
    if (dur) bits.push(dur);
    if (Array.isArray(u.models) && u.models.length) {
      bits.push(u.models.map(shortModel).filter(Boolean).slice(0, 2).join("+"));
    }
    if (!bits.length) return null;
    const tip = [
      u.turns ? plural(u.turns, "turn") : "",
      u.input_tokens ? u.input_tokens.toLocaleString() + " in" : "",
      u.output_tokens ? u.output_tokens.toLocaleString() + " out" : "",
    ].filter(Boolean).join(" · ");
    return h("span", { class: "chip", title: tip || null, dataset: { goalUsage: "1" } }, bits.join(" · "));
  }

  function goalDetail(d, evs, cat, kids, workers, agents) {
    const g = d.goal;
    const wf = wfByName(cat, g.workflow);
    const retryable = d.jobs.filter((j) => RETRYABLE_JOB.includes(j.state)).slice(-1)[0];
    const finished = g.state === "done" || g.state === "dropped";
    const agentInfo = goalAgentInfo(d, workers, agents);
    const autoMergeInfo = goalAutoMergeInfo(d, wf, workers);
    const canEditWords = goalEditableWords(d, wf);
    const goalAct = (action, label, cls, ask, done) => h("button", { class: cls || "", dataset: { goalAction: action },
      onclick: (e) => {
        if (ask && !window.confirm(ask)) return;
        act(e.currentTarget, () => post("v1/goals/" + enc(g.id) + "/" + action), done);
      } }, label);
    const sto = wf ? story(d, cat, wf) : null;
    const facts = g.facts || {};
    const links = goalLinks(g, d);
    const linkRows = links.map((it) =>
      h("span", { dataset: { link: it.key } },
        isUrl(it.url) ? link(it.url, [it.label, icon("out")], it.secondary ? "btn small" : "btn") : chip(it.label)));
    const pr = prWords(facts.pr);
    const ticket = facts.ticket && facts.ticket.state ? "Ticket is “" + facts.ticket.state + "”." : null;
    const repos = goalRepos(g, d);
    const taskSlug = (g.inputs || {}).mc || ((d.files || []).find((f) => f.source === "store") || {}).namespace || "";
    const usageChip = goalUsageChip(d.usage);
    const pg = d.parent_goal || null;
    const myQ = d.questions.filter((q) => q.state === "open" && q.asked_of === "you");
    const otherQ = d.questions.filter((q) => !myQ.includes(q));
    const taps = d.effects.filter((e) => e.state === "waiting_tap");
    const otherE = d.effects.filter((e) => !taps.includes(e));
    const others = Object.entries(facts).filter(([k]) => k !== "pr" && k !== "ticket" && !(k === "progress" && progressOf(g)));
    const parkedWhy = g.state === "parked"
      ? ((evs.filter((e) => e.type === "goal.state" && (e.body || {}).state === "parked").slice(-1)[0] || {}).body || {}).reason || "" : "";
    const paused = ((st.health || {}).paused || []).includes(g.id);
    const agentCtl = agentInfo ? h("div", { class: "agent-ctl", dataset: { agentSwitch: g.id } },
      h("span", { class: "agent-ctl-l" }, "Agent"),
      h("div", { class: "seg", role: "group", "aria-label": "Switch agent" }, agentInfo.options.map((a) =>
        h("button", {
          type: "button", class: a === agentInfo.current ? "on" : "",
          "aria-pressed": a === agentInfo.current ? "true" : "false",
          dataset: { setAgent: a },
          onclick: (e) => {
            if (a === agentInfo.current) return;
            act(e.currentTarget, () => post("v1/goals/" + enc(g.id) + "/inputs", { set: { agent: a } }),
                "Switched agent to " + cap(a));
          },
        }, cap(a)))),
      h("span", { class: "agent-ctl-note" },
        agentInfo.retryable ? "Switch before retrying the failed job." : "Applies to the queued or next job.")) : null;
    const autoMergeCtl = autoMergeInfo ? h("div", { class: "agent-ctl", dataset: { autoMergeSwitch: g.id } },
      h("span", { class: "agent-ctl-l" }, "Auto-merge"),
      h("div", { class: "seg", role: "group", "aria-label": "Toggle auto-merge" }, [
        [false, "Off"],
        [true, "On"],
      ].map(([val, label]) =>
        h("button", {
          type: "button", class: val === autoMergeInfo.enabled ? "on" : "",
          "aria-pressed": val === autoMergeInfo.enabled ? "true" : "false",
          dataset: { setAutoMerge: String(val) },
          onclick: (e) => {
            if (val === autoMergeInfo.enabled) return;
            act(e.currentTarget, () => post("v1/goals/" + enc(g.id) + "/inputs", { set: { auto_merge: val } }),
                val ? "Auto-merge enabled" : "Auto-merge disabled");
          },
        }, label))),
      h("span", { class: "agent-ctl-note" },
        autoMergeInfo.refused ? "Auto-merge was refused: " + autoMergeInfo.refused + "."
          : autoMergeInfo.enabled ? "Marks the PR ready and squash-merges once checks pass and no review points block."
          : "You merge the PR yourself after review.")) : null;
    const editWordsCtl = canEditWords ? (() => {
      const ta = h("textarea", {
        rows: "4", maxlength: "4000", placeholder: "Updated message…",
        "aria-label": "Update message for " + g.id,
        dataset: { keep: "edit-words-text-" + g.id, editWordsInput: g.id },
      }, g.words || g.title || "");
      ta.value = g.words || g.title || "";
      const form = h("form", {
        class: "edit-words-f", dataset: { editWordsForm: g.id },
        onsubmit: (e) => {
          e.preventDefault();
          const box = e.currentTarget.querySelector("textarea");
          const words = (box ? box.value : "").trim();
          if (!words) return;
          const btn = e.submitter || e.currentTarget.querySelector("button[type=submit]");
          const det = e.currentTarget.closest("details");
          act(btn, async () => {
            await post("v1/goals/" + enc(g.id) + "/words", { words });
            if (det) det.open = false;
          }, "Message updated");
        },
      }, ta, h("div", { class: "actions" },
        h("button", { type: "submit", class: "primary", dataset: { saveWords: g.id } }, "Save message")));
      return h("details", { class: "steer edit-words", dataset: { keep: "edit-words-" + g.id, editWords: g.id } },
        h("summary", {}, "Edit message…"), form);
    })() : null;
    return h("div", { class: "detail", dataset: { goal: g.id } },
      h("header", { class: "d-head" },
        h("h1", {}, g.title || g.id),
        h("div", { class: "chips" }, g.state !== "open" ? word(GOAL_WORD, g.state)
            : d.jobs.some((j) => j.state === "running" || j.state === "leased") ? badge("run", "Running")
            : g.step === "manager" ? badge("mgr", "Manager deciding") : badge("wait", "Waiting"), chip(g.id),
          wf ? h("a", { class: "chip link", href: "#workflow-" + enc(g.workflow) }, wfTitle(wf)) : g.workflow ? chip(g.workflow) : null,
          g.parent ? h("a", { class: "chip link", href: "#goal-" + g.parent, title: pg && pg.title ? pg.title : null },
            "Part of " + g.parent + (pg && pg.title ? " · " + clip(pg.title, 44) : "")) : null,
          repos.map((rp) => chip(rp)),
          taskSlug ? h("span", { class: "chip", title: taskSlug }, clip(taskSlug, 36)) : null,
          usageChip,
          h("span", { class: "muted" }, "Started " + when(g.created))),
        g.words && g.words !== g.title ? h("p", { class: "quote" }, "You said: “" + clip(g.words, 600) + "”") : null,
        editWordsCtl,
        d.said ? saidBox(g, d.said) : null),
      sto ? h("section", { class: "card story" },
        pathStrip(wf, g.step, g.state === "done"),
        g.announce ? h("p", { class: "note", dataset: { announce: g.id } }, clip(g.announce, 1500)) : null,
        progressOf(g) ? h("p", { class: "note", dataset: { progress: g.id } }, clip(progressOf(g), 400)) : null,
        h("dl", { class: "story-l" },
          h("dt", {}, "Now"), h("dd", {}, sto.nowText),
          h("dt", {}, "Waits on"), h("dd", {}, cap(sto.waits)),
          sto.next ? [h("dt", {}, "Next"), h("dd", {}, sto.next)] : null)) :
        g.announce ? h("p", { class: "note", dataset: { announce: g.id } }, clip(g.announce, 1500)) : null,
      g.state === "parked" ? parkedCard(g, parkedWhy, true, wf) : null,
      myQ.length || taps.length ? h("div", { class: "stack" }, myQ.map((q) => questionBlock(q, evs)), taps.map((e) => effectBlock(e, cat))) : null,
      linkRows.length || pr || ticket ? h("section", { class: "links", dataset: { links: g.id } }, h("div", { class: "chips" }, linkRows),
        pr || ticket ? h("p", { class: "muted" }, [pr, ticket].filter(Boolean).join(" ")) : null) : null,
      originCard(g, pg),
      queuedNextSection(g, d, kids),
      filesSection(g, d),
      section("Session", null, !d.jobs.length && kids.length
        ? h("p", { class: "muted", dataset: { noSession: g.id } }, "This goal runs no session itself. Its child goals do: open one to see where its session is.")
        : sessionBlock(g, d.jobs, d.sessions, d.said, d.terminal),
        d.pending_messages ? h("p", { class: "note", role: "status", dataset: { sessionQueue: g.id } },
          d.pending_messages + (d.pending_messages === 1 ? " message queued" : " messages queued")) : null),
      d.jobs.length || !kids.length ? section("Jobs", d.jobs.length,
        d.jobs.length ? h("div", { class: "stack" }, jobTree(d.jobs).reverse().map(([j, ks]) => jobCard(j, d.sessions, g, ks, d.questions, d.files)))
                      : h("p", { class: "none" }, "No job has started yet.")) : null,
      kids.length ? (() => {
        const amKids = collectAutoMergeKids(kids, cat, workers, []);
        const amOn = amKids.filter((x) => x.am.enabled).length;
        const bulkBar = amKids.length ? h("div", { class: "kids-bar", dataset: { kidsAutoMerge: g.id } },
          h("span", { class: "kids-bar-l" }, amOn + " / " + amKids.length + " auto-merge"),
          h("div", { class: "kids-bar-a" },
            h("button", {
              type: "button", class: "btn small", disabled: amOn === amKids.length || null,
              dataset: { bulkAutoMerge: "all" },
              onclick: (e) => act(e.currentTarget, async () => {
                const targets = amKids.filter((x) => !x.am.enabled);
                for (const x of targets) await post("v1/goals/" + enc(x.node.goal.id) + "/inputs", { set: { auto_merge: true } });
              }, "Auto-merge enabled for " + (amKids.length - amOn) + " task" + (amKids.length - amOn === 1 ? "" : "s")),
            }, "Auto-merge all"),
            h("button", {
              type: "button", class: "btn small", disabled: amOn === 0 || null,
              dataset: { bulkAutoMerge: "none" },
              onclick: (e) => act(e.currentTarget, async () => {
                const targets = amKids.filter((x) => x.am.enabled);
                for (const x of targets) await post("v1/goals/" + enc(x.node.goal.id) + "/inputs", { set: { auto_merge: false } });
              }, "Auto-merge cleared for " + amOn + " task" + (amOn === 1 ? "" : "s")),
            }, "Clear all"))) : null;
        return section("Child goals", kids.length, bulkBar,
          h("ul", { class: "tree tree-root" }, kids.map((k) => childTree(k, cat, workers))));
      })() : null,
      relatedSection(g, d),
      usageSection(g, d.usage),
      h("section", { class: "sec" },
        agentCtl,
        autoMergeCtl,
        h("div", { class: "actions wrap" },
          finished || g.state === "parked" ? null : paused ? goalAct("resume", "Resume", "", null, "Resumed") : goalAct("pause", "Pause", "", null, "Paused"),
          retryable ? h("button", { dataset: { retry: retryable.id },
                        onclick: (e) => act(e.currentTarget, () => post("v1/jobs/" + enc(retryable.id) + "/retry"), "Retry started") },
            retryable.state === "waiting" ? "Retry waiting job" : "Retry failed job") : null,
          finished ? null : goalAct("stop", "Stop goal", "danger", "Stop “" + clip(g.title || g.id, 60) + "”? Its jobs are cancelled.", "Stopped"))),
      otherQ.length ? fold("q-" + g.id, "Questions and answers", otherQ.length, h("div", { class: "stack" }, otherQ.map((q) => questionBlock(q, evs)))) : null,
      otherE.length ? fold("e-" + g.id, "What " + NAME + " sent outside", otherE.length, h("div", { class: "stack" }, otherE.map((e) => effectBlock(e, cat)))) : null,
      others.length || (d.timers || []).length || g.space ? fold("x-" + g.id, "More details", null, h("dl", { class: "facts wide" },
        fact("Herdr space", g.space), fact("Kind", g.kind), fact("Workflow", g.workflow),
        others.map(([k, v]) => fact(human(k), clip(typeof v === "string" ? v : JSON.stringify(v), 300))),
        (d.timers || []).map((t) => fact("Timer " + t.id, human(t.kind) + ", due " + when(t.due) + (t.fired ? " (fired)" : ""))))) : null,
      fold("t-" + g.id, "Timeline", evs.length,
        h("ul", { class: "events", dataset: { timeline: g.id } }, evs.slice().reverse().map((ev) => eventItem(ev, {})))));
  }

  // One job in full: what it was asked, its whole result (summary, outputs, what needs you, the
  // tickets it hands on, the choice it offers), its sessions and its own timeline.
  async function viewJob(r) {
    const resp = await api("v1/jobs/" + enc(r.id));
    const j = resp.job || resp;
    const [d, evs] = await Promise.all([j.goal ? api("v1/goals/" + enc(j.goal)) : null, eventsFor("job=" + enc(r.id), 500)]);
    const res = j.result || {};
    const g = d ? d.goal : {};
    const sessions = (resp.sessions && resp.sessions.length) ? resp.sessions : (d ? (d.sessions || []).filter((x) => x.job === j.id) : []);
    const qs = resp.questions || (d ? (d.questions || []).filter((q) => q.job === j.id) : []);
    const ss = sessions.slice(-1)[0] || null;
    const hasBlockedQ = qs.some((q) => isBlockedQuestion(q));
    const str = (v) => (typeof v === "string" ? v : JSON.stringify(v));
    const nxt = (res.next || []).filter((n) => n && typeof n === "object");
    const choice = res.choice && (res.choice.options || []).length ? res.choice : null;
    const inputs = Object.entries(j.inputs || {}).filter(([, v]) => v !== "" && v !== null && v !== undefined);
    return h("div", { class: "detail", dataset: { jobPage: j.id } },
      h("header", { class: "d-head" },
        h("h1", {}, stepTitle(j.step) + " · " + j.id),
        h("div", { class: "chips" }, word(JOB_WORD, j.state),
          j.goal ? h("a", { class: "chip link", href: "#goal-" + j.goal }, "Goal " + j.goal + (g.title ? ": " + clip(g.title, 60) : "")) : null,
          h("span", { class: "muted" }, "Started " + when(j.created)))),
      jobControls(j, ss, hasBlockedQ, "jp"),
      section("Result", null,
        res.summary ? h("p", { class: "lead" }, (res.verdict ? cap(res.verdict) + ": " : "") + res.summary)
                    : h("p", { class: "none" }, j.progress ? clip(j.progress, 400) : "No result yet."),
        (res.outputs || []).length ? h("div", { class: "chips" },
          res.outputs.map((o) => outputPill(o, d ? d.files : []))) : null,
        (res.decided || []).length ? h("ul", { class: "plain" }, res.decided.map((x) => h("li", {}, "Decided: " + clip(str(x), 400)))) : null,
        (res.needs_you || []).length ? h("ul", { class: "plain" }, res.needs_you.map((x) =>
          h("li", {}, "Needs you: " + clip(typeof x === "object" && x ? (x.text || str(x)) : str(x), 400)))) : null),
      choice ? section("The choice it offers", choice.options.length,
        choice.brief ? h("p", { class: "quote" }, clip(choice.brief, 2000)) : null,
        h("ul", { class: "plain" }, choice.options.map((o) => h("li", {}, h("b", {}, o.label || o.id),
          o.effect ? " — " + o.effect : "", o.write && o.write.text ? h("blockquote", { class: "draft" }, clip(o.write.text, 1500)) : null)))) : null,
      nxt.length ? section("Tickets it hands on", nxt.length, h("ul", { class: "plain" }, nxt.map((n) =>
        h("li", { dataset: { nextItem: n.id || "" } }, h("b", {}, (n.team ? "[" + n.team + "] " : "") + (n.title || (n.inputs || {}).title || n.id || "?")),
          (n.inputs || {}).repo ? h("span", { class: "muted" }, " · " + n.inputs.repo) : null,
          (n.blocked_by || []).length ? h("span", { class: "muted" }, " · blocked by " + n.blocked_by.join(", ")) : null,
          n.description ? h("p", { class: "muted" }, clip(n.description, 600)) : null)))) : null,
      sessions.length ? section("Session", sessions.length, h("dl", { class: "facts" },
        sessions.map((ss) => fact("Terminal", (ss.terminal_name || ss.id) + (ss.closed ? " (closed)" : ss.status ? " (" + ss.status + ")" : ""), { session: ss.id })))) : null,
      fold("ji-" + j.id, "What it was asked", inputs.length, h("dl", { class: "facts wide" },
        fact("Worker", j.worker), fact("Agent", j.agent ? cap(j.agent) : null), fact("Machine", j.machine),
        fact("Attempt", String(j.attempt || 1)),
        inputs.map(([k, v]) => fact(human(k), clip(str(v), 600))))),
      fold("jt-" + j.id, "Timeline", evs.length,
        h("ul", { class: "events", dataset: { timeline: j.id } }, evs.slice().reverse().map((ev) => eventItem(ev, {})))));
  }

  async function viewGoal(r) {
    const [d, evs, board, workers, agents] = await Promise.all([
      api("v1/goals/" + enc(r.id)), eventsFor("goal=" + enc(r.id), 2000),
      loadBoard().catch((e) => { if (!e.unreachable) throw e; return null; }),
      loadWorkers(), loadAgents()]);
    const cat = board ? board.cat : await catalog();
    const kids = await loadChildren(d.children, 3);
    const panes = board ? boardPanes(board, r.id) : null;
    return split("detail", panes ? panes.list : null, goalDetail(d, evs, cat, kids, workers, agents), ["list", "goal-" + r.id]);
  }

  // --- Workflows ----------------------------------------------------------------------------

  function explainer(cat) {
    const names = (policy) => Object.keys(cat.effects || {}).filter((k) => cat.effects[k] === policy).sort().map((k) => effectName(k));
    const tap = names("tap"), auto = names("auto");
    const sends = tap.length || auto.length
      ? (tap.length ? "Waits for your tap: " + tap.join(", ") + ". " : "") + (auto.length ? "Goes out by itself: " + auto.join(", ") + ". " : "") +
        "A workflow can change this for one of its steps; its page marks each send “needs your tap” or “automatic”."
      : "Each kind of send either waits for your tap or goes out by itself. A workflow's page marks each one.";
    const point = (n, title, text) => h("li", {}, h("span", { class: "n" }, String(n)), h("div", {}, h("b", {}, title), h("p", {}, text)));
    const body = h("ol", { class: "points" },
        point(1, "Rules first.", "Every goal follows one workflow: a fixed list of steps. " + NAME + " moves a goal from step to step by the workflow's rules. No AI picks the next step."),
        point(2, "When no rule fits, the manager agent decides.", "A job failed, a wait took too long, or something unknown happened. The manager agent takes one turn and may only: retry or resume a job, answer a question with a source, ask you, restart an allowed step, or park the goal. It can never drop a goal or approve a send."),
        point(3, "Questions climb a ladder.", "A worker's question goes to earlier answers first, then to the answerer worker, then to the manager agent, then to you. A product question always reaches you."),
        point(4, "What " + NAME + " sends outside is automatic or needs your tap.", sends));
    const key = KEY + "explain.seen";
    let seen = true;
    try { seen = !!localStorage.getItem(key); localStorage.setItem(key, "1"); } catch (_) { /* private mode */ }
    // On a phone it fills the first screen, so it opens by itself only the first time.
    const open = window.matchMedia("(min-width: 900px)").matches || !seen;
    return h("details", { class: "card explain fold-card", open, dataset: { explain: "1", keep: "explain" } },
      h("summary", {}, h("h2", {}, "How " + NAME + " decides"), icon("chevron", "tw")), body);
  }

  function policyChip(cat, kind, forced) {
    const p = forced || cat.effects[kind];
    return p === "tap" ? chip("needs your tap", "tap") : p === "auto" ? chip("automatic", "auto") : null;
  }

  function effectRow(cat, label, entry, how) {
    const [kind, arg] = String(entry).split(":");
    const forced = how === "fires" ? arg : null;
    return h("li", { class: "fx", dataset: { fx: kind, fxWhen: how } }, icon("effect"),
      h("span", {}, h("span", { class: "muted" }, label + " "), h("b", {}, effectName(kind, how === "fires" ? "" : arg))),
      policyChip(cat, kind, forced));
  }

  function stepCard(cat, wf, step, n, here) {
    const kind = stepKind(step);
    const [ic, kindWord] = STEP_KIND[kind] || STEP_KIND.job;
    const exits = exitsOf(wf, step);
    const byTarget = [];
    for (const e of exits) {
      let t = byTarget.find((x) => x.to === e.to && x.move === (e.kind === "move"));
      if (!t) byTarget.push(t = { to: e.to, move: e.kind === "move", labels: [], texts: [] });
      t.labels.push(e.label);
      t.texts.push(e.text);
    }
    const usual = happyTarget(wf, step);
    const rank = (t) => (t.to === usual ? 0 : t.to === "manager" ? 4 : t.to === "end.done" ? 1 : !t.to.startsWith("end.") ? 2 : 3);
    byTarget.sort((x, y) => rank(x) - rank(y));
    const outside = (step.for || []).filter((t) => !INNER_EVENTS.has(t)).map(eventWords);
    return h("li", { class: "step" + (n ? "" : " alt"), id: "step-" + step.id, dataset: { step: step.id, count: here.length } },
      h("span", { class: "s-n" }, n ? String(n) : icon(ic)),
      h("div", { class: "s-b" },
        h("header", {}, h("h3", {}, stepTitle(step.id)), h("span", { class: "kind k-" + kind }, icon(ic), kindWord),
          here.length ? h("span", { class: "st st-run" }, h("i", {}), plural(here.length, "goal") + " here now") : null),
        h("p", { class: "s-note" }, stepSentence(wf, step)),
        h("ul", { class: "s-facts" },
          step.type === "job" ? h("li", {}, icon("job"), h("span", {}, h("span", { class: "muted" }, "Runs on "), h("b", {}, workerWords(step)),
            step.retries ? h("span", { class: "muted" }, ". Retries " + (step.retries === 1 ? "once" : step.retries + " times") + " by itself if the session is lost.") : null)) : null,
          (step.enter || []).map((e) => effectRow(cat, "On entry it sends", e, "enter")),
          step.type === "effect" ? effectRow(cat, "It sends", step.effect, "effect") : null,
          (step.fires || []).map((e) => effectRow(cat, "It may send", e, "fires")),
          kind === "wait" && outside.length && step.note ? h("li", {}, icon("wait"), h("span", {}, h("span", { class: "muted" }, "Listens for: "), outside.join(", "))) : null,
          step.type === "ask" ? h("li", {}, icon("ask"), h("span", {}, h("span", { class: "muted" }, "It asks you: "), "“" + clip(step.text, 200) + "”")) : null),
        byTarget.length ? h("ul", { class: "exits" }, byTarget.map((t) =>
          h("li", { dataset: t.move ? { move: step.id + ">" + t.to } : { edge: step.id + ">" + t.to, labels: t.labels.join("|") } },
            h("span", { class: "x-when" }, "When " + t.texts.join(", or ")),
            h("span", { class: "x-to t-" + targetTone(t.to) }, icon(t.to === "manager" ? "manager" : t.to === "end.done" ? "done" : t.to === "end.dropped" ? "stop" : t.to === "end.parked" ? "park" : "chevron"),
              targetWords(t.to))))) : null,
        here.length ? h("p", { class: "s-here" }, here.map((g) => h("a", { class: "chip link", href: "#goal-" + g.id }, clip(g.title || g.id, 40)))) : null));
  }

  function workflowDetail(cat, wf, active) {
    const path = mainPath(wf);
    const here = (id) => active.filter((g) => g.workflow === wf.name && g.step === id);
    const main = path.map((id) => stepById(wf, id)).filter(Boolean);
    const side = wf.steps.filter((x) => !path.includes(x.id));
    const finish = pathEnd(wf, path);
    const open = active.filter((g) => g.workflow === wf.name);
    const atManager = here("manager");
    const starts = startRows(cat, wf);
    const may = wf.manager_may || [];
    return h("div", { class: "detail wf", dataset: { flow: wf.name } },
      h("header", { class: "d-head" },
        h("h1", {}, wfTitle(wf)),
        h("div", { class: "chips" }, chip(wf.name, "code"), chip("pack " + (wf.pack || "?")),
          open.length ? h("span", { class: "st st-run" }, h("i", {}), plural(open.length, "open goal") + " now") : chip("no open goal now")),
        wf.description ? h("p", { class: "lead" }, rich(wf.description)) : null),
      h("section", { class: "card" },
        h("dl", { class: "story-l" },
          h("dt", {}, "Starts when"), h("dd", {}, wf.starts ? rich(wf.starts) : (starts.length ? null : "A goal of kind “" + (wf.handles || []).join(", ") + "” is created."),
            starts.length ? h("ul", { class: "plain" }, starts.map((x) => h("li", {}, x))) : null),
          h("dt", {}, "If it gets stuck"), h("dd", {}, wf.manager === false
            ? "This workflow has no manager agent. A failure ends the goal."
            : "The manager agent takes one turn." + (may.length ? " It may restart these steps: " + may.map(stepTitle).join(", ") + "." : " It may not restart any step."),
            atManager.length ? h("span", { class: "s-here" }, atManager.map((g) => h("a", { class: "chip link", href: "#goal-" + g.id }, clip(g.title || g.id, 40)))) : null))),
      h("section", { class: "sec" }, h("h2", {}, "The path"),
        h("ol", { class: "path big" }, path.map((id, i) => h("li", { class: "p-step next" },
          h("a", { href: "#workflow-" + enc(wf.name), onclick: (e) => { e.preventDefault(); const el = document.getElementById("step-" + id); if (el) el.scrollIntoView({ behavior: "smooth", block: "center" }); } },
            h("span", { class: "p-dot" }, String(i + 1)), h("span", { class: "p-name" }, stepTitle(id))))),
          finish ? h("li", { class: "p-step end t-" + targetTone(finish) }, h("span", { class: "p-dot" }, icon(finish === "end.done" ? "done" : "stop")), h("span", { class: "p-name" }, targetWords(finish))) : null)),
      h("section", { class: "sec" }, h("h2", {}, "Step by step"),
        h("ol", { class: "steps" }, main.map((x, i) => stepCard(cat, wf, x, i + 1, here(x.id))))),
      side.length ? h("section", { class: "sec" }, h("h2", {}, "Other paths", h("span", { class: "count" }, String(side.length))),
        h("p", { class: "muted" }, "Steps a goal reaches only when it leaves the main path."),
        h("ol", { class: "steps" }, side.map((x) => stepCard(cat, wf, x, 0, here(x.id))))) : null);
  }

  function workflowList(cat, active, current) {
    const counts = {};
    for (const g of active) counts[g.workflow] = (counts[g.workflow] || 0) + 1;
    const size = (p) => cat.workflows.filter((w) => (w.pack || "") === p.name).length;
    return cat.packs.slice().sort((x, y) => size(y) - size(x)).map((p) => {
      const mine = cat.workflows.filter((w) => (w.pack || "") === p.name)
        .sort((x, y) => (counts[y.name] || 0) - (counts[x.name] || 0) || wfTitle(x).localeCompare(wfTitle(y)));
      if (!mine.length) return null;
      return h("section", { class: "grp", dataset: { pack: p.name } },
        h("h2", {}, p.title || human(p.name) || "Workflows", h("span", { class: "count" }, String(mine.length))),
        p.description ? h("p", { class: "grp-d" }, rich(p.description)) : null,
        h("div", { class: "rows" }, mine.map((wf) => h("a", { class: "row", href: "#workflow-" + enc(wf.name),
          "aria-current": wf.name === current ? "true" : null, dataset: { workflow: wf.name } },
          h("span", { class: "row-m" }, h("span", { class: "row-t" }, wfTitle(wf)),
            h("span", { class: "row-x clamp" }, wf.description ? rich(wf.description) : "Handles: " + (wf.handles || []).join(", ")),
            h("span", { class: "row-s" }, counts[wf.name] ? h("span", { class: "st st-run" }, h("i", {}), plural(counts[wf.name], "open goal")) : null,
              h("span", { class: "muted" }, plural(wf.steps.length, "step")))),
          icon("chevron", "go")))));
    });
  }

  async function viewWorkflows(r) {
    const [cat, active] = await Promise.all([catalog(true), api("v1/goals?state=open,waiting_you")]);
    if (!cat.workflows.length) return h("div", { class: "page" }, empty("No workflow is loaded."));
    const wf = r.view === "workflow" ? wfByName(cat, r.id) : null;
    const list = workflowList(cat, active.goals, wf ? wf.name : null);
    if (r.view === "workflow") {
      return split("detail", list, wf ? workflowDetail(cat, wf, active.goals) : empty("No workflow is named “" + r.id + "”."),
                   ["wf-list", "wf-" + r.id]);
    }
    return split("both", list, h("div", { class: "detail" }, explainer(cat),
      h("p", { class: "muted only-wide" }, "Pick a workflow on the left to see its steps.")), ["wf-list", "wf-intro"]);
  }

  // --- Decisions ----------------------------------------------------------------------------

  const ACTION_WORDS = { retry_job: "retried the job", resume_job: "resumed the job", answer_question: "answered a question",
    ask_you: "asked you", start_step: "restarted a step", park_goal: "parked the goal", note: "left a note" };

  function byDay(items, render, tag) {
    const out = [];
    let day = null;
    for (const it of items) {
      const d = dayLabel(it.ts);
      if (d !== day) {
        day = d;
        out.push(h(tag || "h2", { class: "day" }, d));
      }
      out.push(render(it));
    }
    return out;
  }

  function seg(options, value, onpick, label) {
    return h("div", { class: "seg", role: "group", "aria-label": label }, options.map(([key, text, n]) =>
      h("button", { type: "button", class: key === value ? "on" : "", "aria-pressed": key === value ? "true" : "false",
                    dataset: { seg: key }, onclick: () => onpick(key) }, text,
        n === undefined ? null : h("span", { class: "count" }, String(n)))));
  }

  // The owner's standing rules: every agent turn reads them. Added here they count like a rule
  // added on the bot (`POST /v1/rules`); removing one asks first.
  function rulesCard(rules) {
    const input = h("input", { type: "text", placeholder: "From now on, …", "aria-label": "New standing rule",
                               maxlength: "300", dataset: { keep: "rule-new", ruleInput: "1" } });
    const form = h("form", { class: "inline", dataset: { ruleForm: "1" }, onsubmit: (e) => {
      e.preventDefault();
      const inp = e.currentTarget.querySelector("input");
      const text = inp.value.trim();
      if (!text) return;
      act(e.submitter || e.currentTarget.querySelector("button"), async () => {
        await post("v1/rules", { text });
        inp.value = "";
      }, "Rule added");
    } }, input, h("button", { type: "submit" }, icon("plus"), "Add rule"));
    return h("details", { class: "card fold-card rules", open: true, dataset: { rules: rules.length, keep: "rules" } },
      h("summary", {}, h("h2", {}, "Standing rules", h("span", { class: "count" }, String(rules.length))), icon("chevron", "tw")),
      h("p", { class: "muted small" }, NAME + "'s agents read every rule on each turn: the front door, the manager and triage."),
      rules.length ? h("ol", { class: "rule-list" }, rules.map((r, i) => h("li", { dataset: { rule: r.id } },
        h("span", { class: "rule-n" }, String(i + 1)), h("span", { class: "rule-t" }, r.text),
        h("button", { type: "button", class: "btn small danger", "aria-label": "Remove rule " + (i + 1), dataset: { ruleDelete: r.id },
                      onclick: (e) => {
                        if (!window.confirm("Remove this standing rule?\n\n" + r.text)) return;
                        act(e.currentTarget, () => api("v1/rules/" + enc(r.id), { method: "DELETE", body: { via: "board" } }), "Rule removed");
                      } }, "Remove"))))
        : h("p", { class: "none" }, "No standing rule yet."),
      form);
  }

  async function viewDecisions() {
    const from = startOfToday(DECISION_DAYS);
    const [decAll, qs, active, fin, rules] = await Promise.all([
      eventsFor("type=manager.decided", 500), api("v1/questions?state=answered&since=" + enc(from)),
      api("v1/goals?state=open,waiting_you,parked"), api("v1/goals?state=done,dropped&since=" + enc(from)),
      api("v1/rules").catch(() => null)]);
    const dec = decAll.filter((ev) => ev.ts >= from);
    const goals = {};
    for (const g of [].concat(active.goals, fin.goals)) goals[g.id] = g;
    const items = [];
    for (const ev of dec) {
      if ((ev.body || {})._rejected) continue;
      const b = ev.body || {};
      const did = (b.actions || []).map((a) => {
        const t = typeof a === "string" ? a : a.type || a.action || "action";
        const extra = typeof a === "object" && a ? a.reason || a.text || a.answer || a.step || "" : "";
        return (ACTION_WORDS[t] || human(t)) + (extra ? " (" + clip(String(extra), 80) + ")" : "");
      });
      items.push({ ts: ev.ts, who: "manager", node: h("article", { class: "card", dataset: { decision: ev.seq } },
        h("header", { class: "card-h" }, h("span", { class: "kind k-manager" }, icon("manager"), "Manager agent"),
          ev.goal ? h("a", { class: "card-goal", href: "#goal-" + ev.goal }, goalTitle(goals, ev.goal)) : h("span", { class: "card-goal" }),
          h("span", { class: "age" }, clock(ev.ts))),
        h("p", { class: "lead" }, b.reason || "(no reason given)"),
        did.length ? h("p", { class: "muted" }, "It " + did.join(", and ") + ".") : null) });
    }
    for (const q of qs.questions.filter((x) => !OWNERS.has(x.answered_by))) {
      const mgr = q.answered_by === "agent:manager";
      items.push({ ts: q.updated, who: mgr ? "manager" : "answerer", node: h("article", { class: "card", dataset: { decision: q.id } },
        h("header", { class: "card-h" },
          mgr ? h("span", { class: "kind k-manager" }, icon("manager"), "Manager agent") : h("span", { class: "kind k-job" }, icon("ask"), who(q.answered_by)),
          h("a", { class: "card-goal", href: "#goal-" + q.goal }, goalTitle(goals, q.goal)),
          h("span", { class: "age" }, clock(q.updated))),
        h("p", { class: "muted" }, "Asked: " + q.text),
        h("p", { class: "lead" }, clip(q.answer || q.option || "", 400)),
        h("p", { class: "muted" }, "Source: " + (q.source || "none given"))) });
    }
    items.sort((a, b) => ms(b.ts) - ms(a.ts));
    const f = st.decFilter;
    const shown = (it) => (f.who === "all" || it.who === f.who) &&
      (!f.q || it.node.textContent.toLowerCase().includes(f.q.toLowerCase()));
    const list = h("div", { class: "stack", dataset: { decisions: items.length } });
    const paint = (target) => {
      target = target || VIEW.querySelector("[data-decisions]") || list;
      const rows = items.filter(shown);
      target.replaceChildren(...(rows.length ? byDay(rows, (it) => it.node)
        : [empty(items.length ? "No decision matches this filter." : "No decisions yet. When the manager agent or an answerer settles something without you, it shows here.")]));
    };
    const search = h("input", { type: "search", placeholder: "Search decisions", "aria-label": "Search decisions", value: f.q,
                                dataset: { keep: "dec-q" }, oninput: (e) => { f.q = e.target.value.trim(); paint(); } });
    paint(list);
    return h("div", { class: "page" },
      rules ? rulesCard(rules.rules || []) : null,
      h("p", { class: "page-lead" }, "What " + NAME + " settled without you in the last " + DECISION_DAYS + " days: the manager agent's calls, and the questions other workers answered."),
      h("div", { class: "filters" },
        seg([["all", "All", items.length], ["manager", "Manager agent", items.filter((x) => x.who === "manager").length],
             ["answerer", "Answerer workers", items.filter((x) => x.who === "answerer").length]],
            f.who, (k) => { f.who = k; render(false); }, "Who decided"),
        search),
      list);
  }

  // --- Events -------------------------------------------------------------------------------

  async function viewEvents() {
    const f = st.evFilter;
    const grp = EVENT_GROUPS.find((g) => g[0] === f.group) || EVENT_GROUPS[0];
    const types = f.type ? [f.type] : grp[2];
    const q = [f.goal ? "goal=" + enc(f.goal) : "", types.length ? "type=" + types.map(enc).join(",") : ""].filter(Boolean).join("&");
    const evs = await eventsFor(q, f.limit);
    const goalIn = h("input", { type: "text", placeholder: "Goal, like G-12", value: f.goal, "aria-label": "Goal",
                                dataset: { keep: "ev-goal" } });
    const apply = (patch) => {
      const g = VIEW.querySelector("[data-keep=ev-goal]") || goalIn;
      const t = VIEW.querySelector("[data-keep=ev-type]") || typeIn;
      st.evFilter = Object.assign({ goal: g.value.trim().toUpperCase(), type: t.value, group: f.group, limit: EVENTS_PAGE }, patch || {});
      render(false);
    };
    const typeIn = h("select", { "aria-label": "Type", dataset: { keep: "ev-type" }, onchange: () => apply() },
      h("option", { value: "" }, "Any type in this group"),
      EVENT_TYPES.map((t) => h("option", { value: t, selected: t === f.type }, t)));
    // An event the store refused changed nothing: it only shows under "Everything".
    const newest = evs.slice().reverse().filter((ev) => f.group === "all" || f.type || !(ev.body || {})._rejected);
    return h("div", { class: "page" },
      h("p", { class: "page-lead" }, "Everything that happened, newest first. It opens on the main events; pick a group to see more. Tap an event for its full record."),
      h("div", { class: "filters" },
        seg(EVENT_GROUPS.map(([k, t]) => [k, t]), f.type ? "" : f.group, (k) => apply({ group: k, type: "" }), "Event group"),
        h("form", { class: "inline", onsubmit: (e) => { e.preventDefault(); apply(); } }, goalIn, typeIn,
          h("button", { type: "submit" }, "Filter"))),
      newest.length ? h("ul", { class: "events", dataset: { events: evs.length } },
        byDay(newest, (ev) => eventItem(ev, { raw: true, goal: true, day: true }), "li"))
        : h("ul", { class: "events", dataset: { events: 0 } }, h("li", { class: "none" }, "No event matches this filter.")),
      evs.length >= f.limit ? h("div", { class: "actions" }, h("button", { type: "button", dataset: { older: "1" },
        onclick: () => { f.limit += EVENTS_PAGE; render(true); } }, "Show older events")) : null);
  }

  // --- Workers: the crew --------------------------------------------------------------------
  //
  // Nothing here knows a worker's name. A worker file may say `title`, `role`, `team` and `icon`;
  // without them the page falls back to the worker's own name, its pack and its initials.

  const OFF_DUTY_TIP = "Off duty: " + NAME + " records this worker's jobs but starts no session for them.";
  const HELD = ["leased", "running", "waiting"];
  const RUNS_IN = { hc: "In a Herdr terminal you can open", headless: "In the background, with no terminal" };

  // Workers of one harness are one crew member: an explicit `harness`, else the cap they share,
  // else the name without its agent suffix.
  function harnessOf(w) {
    if (w.harness) return w.harness;
    if (w.cap_group) return w.cap_group;
    const host = w.host && w.host !== "none" ? "-" + w.host : "";
    return host && w.name.endsWith(host) && w.name.length > host.length ? w.name.slice(0, -host.length) : w.name;
  }

  function agentsOf(w) {
    if (Array.isArray(w.agents) && w.agents.length) {
      return w.agents.map((a) => (typeof a === "string" ? a : a && (a.name || a.host || a.ai)) || "").filter(Boolean);
    }
    const one = w.ai || (w.host && w.host !== "none" ? w.host : null);
    return one ? [one] : [];
  }

  // The model an agent runs on, when its arguments name one (`--model x` or `model=x`). A worker
  // with several agents serves its args per agent.
  function modelOf(w, agent) {
    const a = Array.isArray(w.args) ? w.args : (w.args && Array.isArray(w.args[agent]) ? w.args[agent] : []);
    for (let i = 0; i < a.length; i += 1) {
      if (a[i] === "--model" && a[i + 1]) return a[i + 1];
      const m = /^model=(.+)$/.exec(a[i]);
      if (m) return m[1];
    }
    return "";
  }

  const TINTS = 3;   // quiet tints a named team can have; a worker with no team stays gray
  const initials = (t) => words(t).slice(0, 2).map((x) => x.charAt(0).toUpperCase()).join("") || "?";
  const baseName = (p) => String(p || "").replace(/\/+$/, "").split("/").pop();

  function face(m, tag, more) {
    const text = m.icon || initials(m.title);
    return h(tag || "span", Object.assign({ class: "face", dataset: { face: m.state, tint: m.tint, long: [...text].length > 3 ? "1" : "" } },
      more || {}), text);
  }

  const CREW_WORD = {
    work: (m) => badge("run", m.held === 1 ? "Working" : m.held + " working"),
    queue: (m) => badge("warn", m.ready + " queued"),
    out: () => badge("warn", "Logged out"),
    free: () => badge("ok", "Free"),
    off: () => h("span", { class: "st st-off", title: OFF_DUTY_TIP }, h("i", {}), "Off duty"),
  };

  function crewCard(m, goals, pausedSet) {
    const memberNames = m.members.map((w) => w.name);
    const isPaused = pausedSet ? memberNames.some((n) => pausedSet.has(n)) : false;
    const seats = m.cap <= 8 ? h("span", { class: "seats", "aria-hidden": "true" },
      Array.from({ length: m.cap }, (_, i) => h("i", { class: i < m.held ? "on" : "" }))) : null;
    const agents = m.agents.map((a) => {
      const cls = !a.w.live ? " off" : a.out ? " warn" : a.held ? " on" : "";
      return h("span", { class: "chip ag" + cls, dataset: { worker: a.w.name, agent: a.name || "", live: a.w.live ? "1" : "0" } },
        h("i", {}), a.name ? cap(a.name) : "No AI", a.held ? h("b", {}, String(a.held)) : null,
        !a.w.live ? " off" : a.out ? " logged out" : null);
    });
    const jobs = m.jobs.slice(0, 3).map((j) => h("li", {},
      h("a", { class: "wk-job", href: "#goal-" + j.goal, dataset: { crewJob: j.id } },
        h("span", { class: "wk-job-t" }, clip(goalTitle(goals, j.goal), 70)),
        h("span", { class: "wk-job-s" }, (JOB_WORD[j.state] || ["", j.state])[1],
          j.created ? [" · ", liveTime(j.created, "since")] : null))));
    const fact = (k, v) => (v ? [h("dt", {}, k), h("dd", {}, v)] : null);
    const pauseBtn = m.liveN || isPaused ? h("button", {
      type: "button",
      class: "btn small" + (isPaused ? " primary" : ""),
      dataset: { workerToggle: m.key, paused: isPaused ? "1" : "0" },
      onclick: (e) => act(e.currentTarget, async () => {
        for (const n of memberNames) {
          await post("v1/admin/" + (isPaused ? "resume" : "pause"), { scope: n });
        }
        await health();
      }, (isPaused ? "Resumed " : "Paused ") + m.title),
    }, isPaused ? "Resume" : "Pause") : null;
    return h("article", { class: "card wk", id: "crew-" + m.key, dataset: { harness: m.key, crew: m.state, paused: isPaused ? "1" : "0" } },
      h("header", { class: "wk-h" }, face(m),
        h("div", { class: "wk-id" }, h("h3", {}, m.title),
          h("p", { class: "wk-sub" }, [m.title !== m.key ? m.key : "", baseName(m.folder)].filter(Boolean).join(" · "))),
        CREW_WORD[m.state](m)),
      isPaused ? h("div", { class: "chips" }, chip("Paused — new jobs held", "warn")) : null,
      m.role ? h("p", { class: "wk-role" }, m.role) : null,
      h("div", { class: "wk-load" },
        h("span", { class: "wk-seats" }, seats,
          h("span", { class: "wk-n" }, m.held + " of " + m.cap + " busy" + (m.ready && m.state !== "queue" ? ", " + m.ready + " queued" : ""))),
        h("span", { class: "wk-ags" }, agents)),
      jobs.length ? h("ul", { class: "wk-jobs" }, jobs,
        m.jobs.length > 3 ? h("li", { class: "muted small" }, "and " + (m.jobs.length - 3) + " more") : null) : null,
      m.state === "off" ? h("p", { class: "wk-warn" }, NAME + " starts no session for it" +
        (m.ready ? ", so " + (m.ready === 1 ? "its queued job waits" : "its " + m.ready + " queued jobs wait") : "") + ".") : null,
      m.liveN && m.liveN < m.members.length && m.ready ? h("p", { class: "wk-warn" }, "A queued job may wait on an agent that is off.") : null,
      h("div", { class: "wk-foot" },
        h("details", { class: "wk-more", dataset: { keep: "crew-" + m.key } },
          h("summary", {}, icon("chevron", "tw"), "Details"),
          h("dl", { class: "wk-facts" },
            m.agents.map((a) => fact(a.name ? cap(a.name) : "Runs", [a.w.name, modelOf(a.w, a.name), a.w.live ? "" : "off duty"].filter(Boolean).join(" · "))),
            fact("Folder", m.folder), fact("Runs", m.backends.map((b) => RUNS_IN[b] || b).join("; ")),
            fact("Pack", m.pack), fact("Last job", m.last ? liveTime(m.last, "ago") : "none yet"))),
        pauseBtn ? h("div", { class: "wk-ctl" }, pauseBtn) : null));
  }

  // --- Workers: quotas, machines and the auto-router's choices ---------------------------------

  const QUOTA_WORD = { ok: ["ok", "Healthy"], warn: ["warn", "Low"], critical: ["bad", "Critical"],
                       cooldown: ["bad", "Cooldown"], unknown: ["off", "No reading"] };

  function quotaBanner(alerts, title) {
    if (!alerts || !alerts.length) return null;
    const line = (x) => title(x.agent) + " (" + x.account + ") " + (x.status === "cooldown"
      ? "is in cooldown" + (x.cooldown_in ? ", " + x.cooldown_in + " left" : "")
      : "is " + (x.status === "critical" ? "almost out" : "low") + (typeof x.remaining_pct === "number" ? ", " + pct(x.remaining_pct) + " left" : ""));
    return h("div", { class: "banner" + (alerts.some((x) => x.status !== "warn") ? " banner-bad" : ""), dataset: { quotaAlert: alerts.length } },
      h("b", {}, "Quota: "), alerts.map(line).join(". ") + ". Auto routing skips an agent in cooldown and saves the last of a low one.");
  }

  // One machine of the capability matrix: online, priority, worker slots and its agents.
  function machineRow(m, title) {
    const ws = Object.entries(m.workers || {});
    const busy = ws.reduce((a, [, w]) => a + (w.busy || 0), 0);
    const capN = ws.reduce((a, [, w]) => a + (w.cap || 0), 0);
    const ags = Object.entries(m.agents || {});
    return h("li", { class: "bs-row mrow", dataset: { machine: m.machine, online: m.online ? "1" : "0" } },
      m.paused ? badge("warn", "Paused") : m.online ? badge("ok", "Online") : badge("off", "Offline"),
      h("span", { class: "bs-n" }, m.machine + (m.home ? " (core)" : "")),
      h("span", { class: "bs-w" }, "priority " + m.priority + (ws.length ? " · " + busy + " / " + capN + " slots busy" : "")),
      m.last_seen ? liveTime(m.last_seen, "seen-ago", "bs-w") : null,
      ags.length ? h("span", { class: "m-ags" }, ags.map(([n, a]) =>
        h("span", { class: "chip ag" + (a.logged_in === false ? " warn" : ""), dataset: { machineAgent: m.machine + ":" + n, loggedIn: a.logged_in === false ? "0" : "1" } },
          h("i", {}), title(n), a.logged_in === false ? " logged out" : ""))) : null,
      ws.length ? h("ul", { class: "m-ws" }, ws.map(([n, w]) => h("li", { dataset: { machineWorker: m.machine + ":" + n } },
        h("span", { class: "m-wn" }, n), h("span", { class: "m-slots" }, (w.busy || 0) + " / " + (w.cap || 0)),
        h("span", { class: "muted" }, (w.agents || []).length ? (w.agents || []).map(title).join(", ") : "no agent"),
        Object.keys(w.blocked || {}).length ? h("span", { class: "bs-e" }, Object.values(w.blocked).map((x) => clip(x, 80)).join("; ")) : null))) : null);
  }

  // One auto-router choice: the pick, estimated against actual, and why each other candidate lost.
  function routingRow(r, title, goals) {
    const won = !!r.selected_agent;
    const others = (r.candidates || []).filter((c) => !(c.machine === r.selected_machine && c.agent === r.selected_agent));
    const took = typeof r.actual_duration_s === "number" ? dur(r.actual_duration_s * 1000) : "";
    return h("li", { class: "ra", dataset: { routing: r.id, routingPick: won ? r.selected_agent + "@" + r.selected_machine : "" } },
      h("div", { class: "ra-h" },
        won ? badge("ok", title(r.selected_agent) + " on " + r.selected_machine) : badge("warn", "Waited"),
        h("span", { class: "ra-w" }, (r.worker || "?") + " · " + (r.role || "build") +
          (r.requested_agent && r.requested_agent !== "auto" ? " · asked " + title(r.requested_agent) : "")),
        h("time", { class: "age" }, when(r.ts))),
      h("p", { class: "ra-x" }, clip(r.reason, 300)),
      h("p", { class: "ra-n" },
        r.goal ? goalLink(r.goal, clip(goalTitle(goals, r.goal), 40)) : null, r.goal ? " · " : "",
        "est " + (usd(r.est_cost_usd) || "?") + (typeof r.est_pct === "number" ? " (" + r.est_pct.toFixed(1) + "% of quota)" : ""),
        " · actual " + (r.outcome ? (usd(r.actual_cost_usd) || "?") + (took ? ", " + took : "") + ", " + r.outcome : "still running")),
      others.length ? h("details", { class: "ra-c", dataset: { keep: "ra-" + r.id } },
        h("summary", {}, icon("chevron", "tw"), "Other candidates", h("span", { class: "count" }, String(others.length))),
        h("ul", {}, others.map((c) => h("li", { dataset: { candidate: c.machine + ":" + c.agent } },
          h("b", {}, title(c.agent) + " on " + c.machine), ": ",
          c.eligible ? "eligible, ranked lower (" + c.tier + (typeof c.remaining_pct === "number" ? ", " + pct(c.remaining_pct) + " left" : "") + ")"
                     : h("span", { class: "ra-rej" }, c.reject_reason || "not eligible"))))) : null);
  }

  function routingSection(audit, title, goals) {
    if (!audit) return null;
    const recs = audit.records || [];
    const sum = audit.summary || {};
    const byAgent = Object.entries(sum.by_agent || {}).sort((a, c) => c[1] - a[1]);
    return fold("routing", "Auto-router choices", recs.length, h("div", { class: "ra-box", dataset: { routingAudit: recs.length } },
      h("p", { class: "muted small" }, recs.length
        ? "The newest " + plural(recs.length, "choice") + ": " + byAgent.map(([a, n]) => title(a) + " " + n).join(", ") +
          (sum.blocked ? ", " + sum.blocked + " waited" : "") + ". Tune the reserve, headroom and priority in the [routing] config."
        : "No auto-router choice yet. Each job the router places shows here with why it won."),
      recs.length ? h("ul", { class: "ra-list" }, recs.map((r) => routingRow(r, title, goals))) : null), false);
  }

  function restartSummary(rst) {
    if (!rst) return "";
    if (rst.started) return "Restarting now…";
    if (!rst.wanted) return "";
    const blockers = Array.isArray(rst.blockers) ? rst.blockers : [];
    if (blockers.length) {
      return "Restart queued · waiting on " + plural(blockers.length, "blocker") + ": " + clip(blockers[0], 110);
    }
    if (rst.safe === true) return "Restart queued · idle now, restarting shortly.";
    return "Restart queued · waiting for an idle moment.";
  }

  function restartButton(rst) {
    if (!rst) return null;
    const queued = !!(rst.wanted || rst.started);
    return h("button", {
      type: "button",
      class: "btn small",
      disabled: queued || null,
      dataset: { safeRestart: "1", restartQueued: queued ? "1" : "0" },
      title: queued ? restartSummary(rst) : "Restart " + NAME + " at the next idle moment without losing in-flight work",
      onclick: (e) => act(e.currentTarget, async () => {
        await post("v1/restart", { reason: "safe restart from board" });
      }, "Safe restart queued"),
    }, icon("reset"), queued ? "Restart queued" : "Safe restart");
  }

  function restartBanner(rst) {
    const text = restartSummary(rst);
    if (!text) return null;
    const blockers = Array.isArray(rst.blockers) ? rst.blockers : [];
    return h("div", { class: "rst-status", role: "status", dataset: { restartStatus: rst.started ? "restarting" : "queued" } },
      badge("warn", rst.started ? "Restarting" : "Restart queued"),
      h("span", {}, text),
      blockers.length > 1 ? h("span", { class: "small muted" }, "(+" + (blockers.length - 1) + " more)") : null);
  }

  async function viewWorkers() {
    const [ws, jobs, hl, gs, cat, quotas, mach, audit, agentList, rst] = await Promise.all([
      api("v1/workers"), api("v1/jobs"), api("v1/health"), api("v1/goals"), catalog(),
      // an older core serves none of these: the page leaves their sections out
      api("v1/quotas").catch(() => null), api("v1/machines").catch(() => null),
      api("v1/routing/audit?limit=40&active=1").catch(() => null), loadAgents().catch(() => []),
      api("v1/restart", { live: true }).catch(() => null)]);
    const agentTitle = (n) => ((agentList.find((a) => a.name === n) || {}).title || cap(n || "?"));
    const goals = {};
    for (const g of gs.goals) goals[g.id] = g;
    // A job names its worker, or an older name of it.
    const nameOf = {};
    const defOf = {};
    for (const w of ws.workers) {
      defOf[w.name] = w;
      for (const n of [w.name].concat(w.aliases || [])) nameOf[n] = w.name;
    }
    // The agent a job runs on: its own `agent`, else the one its worker's older name ends with,
    // else the worker's first agent.
    const agentOfJob = (j, def) => {
      const names = def ? agentsOf(def) : [];
      return j.agent || names.find((a) => String(j.worker).endsWith("-" + a)) || names[0] || "";
    };
    const by = {};
    for (const j of jobs.jobs) {
      const n = nameOf[j.worker] || j.worker;
      const w = (by[n] = by[n] || { held: 0, ready: 0, jobs: [], last: null, agent: {} });
      if (HELD.includes(j.state)) {
        const a = agentOfJob(j, defOf[n]);
        w.held += 1;
        w.agent[a] = (w.agent[a] || 0) + 1;
        w.jobs.push(j);
      }
      if (j.state === "ready") w.ready += 1;
      if (!w.last || ms(j.updated) > ms(w.last)) w.last = j.updated;
    }
    // Health notes of machines: `runner:<machine>:<host>` = that agent is logged out there.
    const offAgents = new Set((quotas && quotas.agents_off) || []);
    const notes = (hl.paused || []).filter((x) => String(x).startsWith("runner:") && !offAgents.has(String(x).split(":")[2]))
      .map((x) => ({ p: String(x).split(":"), text: pausedWords(x) }));
    const pauses = (hl.paused || []).filter((x) => !String(x).startsWith("runner:"));
    const pausedSet = new Set(pauses);
    const allPaused = pausedSet.has("all");
    // An agent is logged out for a worker only when no machine is left where it is logged in.
    const outOn = {};
    for (const n of notes) if (n.p[2] && n.p[2] !== "silent") (outOn[n.p[2]] = outOn[n.p[2]] || new Set()).add(n.p[1]);
    const machineNames = Object.keys(hl.runners || {});
    const outHosts = new Set(Object.keys(outOn).filter((host) => !machineNames.some((k) => !outOn[host].has(k))));
    const anyOut = Object.keys(outOn).length > 0;
    const packTitle = {};
    for (const p of cat.packs) packTitle[p.name] = p.title || cap(p.name);

    const groups = new Map();
    for (const w of ws.workers) {
      const key = harnessOf(w);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(w);
    }
    const none = { held: 0, ready: 0, jobs: [], last: null, agent: {} };
    const crew = [...groups.entries()].map(([key, members]) => {
      const first = (k) => (members.find((w) => w[k]) || {})[k] || "";
      const x = members.map((w) => by[w.name] || none);
      const shared = members.length > 1 && members.every((w) => w.cap_group);
      const m = {
        key, members, title: first("title") || key, role: first("role"), icon: first("icon"), folder: first("cwd"),
        named: !!first("team"), pack: packTitle[first("pack")] || first("pack"), team: first("team") || packTitle[first("pack")] || "Other workers",
        cap: shared || members.length === 1 ? Math.max(...members.map((w) => w.cap || 1)) : members.reduce((a, w) => a + (w.cap || 1), 0),
        held: x.reduce((a, c) => a + c.held, 0), ready: x.reduce((a, c) => a + c.ready, 0),
        jobs: x.flatMap((c) => c.jobs).sort((a, c) => ms(c.updated) - ms(a.updated)),
        last: x.map((c) => c.last).filter(Boolean).sort((a, c) => ms(c) - ms(a))[0] || null,
        liveN: members.filter((w) => w.live).length,
        backends: [...new Set(members.map((w) => w.backend).filter(Boolean))],
        agents: members.flatMap((w, i) => {
          const names = agentsOf(w);
          return (names.length ? names : [null]).map((a) => ({ w, name: a, held: a ? x[i].agent[a] || 0 : x[i].held, out: !!a && outHosts.has(a) }));
        }),
      };
      const liveAgents = m.agents.filter((a) => a.w.live);
      m.state = m.held ? "work" : !m.liveN ? "off" : liveAgents.length && liveAgents.every((a) => a.out) ? "out" : m.ready ? "queue" : "free";
      return m;
    });
    // One tint per team a worker file names, by the team's place in the alphabet, so a team keeps
    // its tint whoever is busy.
    const teamNames = [...new Set(crew.filter((m) => m.named).map((m) => m.team))].sort((a, c) => a.localeCompare(c));
    for (const m of crew) m.tint = m.named ? String((teamNames.indexOf(m.team) % TINTS) + 1) : "0";
    const rank = { work: 0, queue: 1, out: 2, free: 3, off: 4 };
    crew.sort((a, c) => rank[a.state] - rank[c.state] || a.title.localeCompare(c.title));
    const teams = new Map();
    for (const m of crew) {
      if (!teams.has(m.team)) teams.set(m.team, []);
      teams.get(m.team).push(m);
    }
    const busy = (t) => t.reduce((a, m) => a + m.held, 0);
    // Teams with work first, then the teams a worker file names, then the pack fallbacks.
    const named = (t) => (t.some((m) => m.named) ? 1 : 0);
    const teamList = [...teams.entries()].sort((a, c) => busy(c[1]) - busy(a[1]) || named(c[1]) - named(a[1]) ||
      c[1].length - a[1].length || a[0].localeCompare(c[0]));

    const notLive = ws.workers.filter((w) => !w.live).length;
    const working = crew.filter((m) => m.state === "work");
    const off = crew.filter((m) => m.state === "off");
    const queued = crew.reduce((a, m) => a + m.ready, 0);
    const jump = (m) => () => {
      const el = document.getElementById("crew-" + m.key);
      if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
    };
    const roster = h("section", { class: "card crew", dataset: { crewBar: crew.length, working: working.length } },
      h("div", { class: "crew-t" },
        h("p", { class: "crew-big" }, !crew.length ? "No worker is loaded" : working.length
          ? working.length === 1 ? working[0].title + " is working" : working.length + " are working now"
          : off.length === crew.length ? "Everyone is off duty" : "Everyone is free"),
        h("p", { class: "crew-sub" }, [plural(crew.length - off.length, "worker") + " on duty", off.length ? off.length + " off duty" : "",
          queued ? plural(queued, "job") + " queued" : "", allPaused ? "all paused" : ""].filter(Boolean).join(", ") + ".")),
      h("div", { class: "crew-faces" }, teamList.flatMap(([, list]) => list).map((m) => face(m, "button",
        { type: "button", title: m.title, "aria-label": m.title + ": " + m.state, onclick: jump(m) }))),
      h("div", { class: "crew-actions" },
        h("button", {
          type: "button",
          class: "btn small" + (allPaused ? " primary" : ""),
          dataset: { adminToggle: "all", paused: allPaused ? "1" : "0" },
          onclick: (e) => act(e.currentTarget, async () => {
            await post("v1/admin/" + (allPaused ? "resume" : "pause"), { scope: "all" });
            await health();
          }, allPaused ? "Resumed " + NAME : "Paused " + NAME),
        }, allPaused ? "Resume all" : "Pause all"),
        restartButton(rst)));

    const cleanTrigger = (name) => {
      const parts = String(name).split(":").filter((p, i) => !(i === 0 && p === "trigger") && !packTitle[p]);
      return human(parts.join(" ")) || String(name);
    };
    let triggers;
    let triggerNote = null;
    if (Array.isArray(hl.cursors)) {
      triggers = hl.cursors.map((c) => h("li", { class: "bs-row", dataset: { trigger: c.name } },
        c.fails ? badge("bad", c.fails + " fails") : badge("ok", "ok"),
        h("span", { class: "bs-n" }, cleanTrigger(c.name)),
        c.last_poll ? liveTime(c.last_poll, "ago", "bs-w") : h("span", { class: "bs-w" }, "never"),
        c.last_error ? h("span", { class: "bs-e" }, clip(c.last_error, 300)) : null));
      if (!triggers.length) triggers = [h("li", { class: "none" }, "No trigger has polled yet.")];
    } else {
      // An older core without `cursors` also predates order=desc, so page by `after` from last_seq.
      const recent = (await api("v1/events?after=" + Math.max(0, (hl.last_seq || 0) - 1000) + "&limit=1000")).events;
      const seen = {};
      for (const e of recent) {
        if ((e.source || "").startsWith("trigger:")) {
          const t = (seen[e.source] = seen[e.source] || { n: 0, ts: null });
          t.n += 1;
          t.ts = e.ts;
        }
      }
      triggerNote = h("p", { class: "muted small" }, "Poll errors are not served by the API yet; this shows each trigger's latest events.");
      triggers = Object.entries(seen).map(([src, t]) => h("li", { class: "bs-row", dataset: { trigger: src.slice(8) } },
        h("span", { class: "bs-n" }, cleanTrigger(src)), h("span", { class: "bs-w" }, t.n + " recent events · last ", liveTime(t.ts, "ago"))));
      if (!triggers.length) triggers = [h("li", { class: "none" }, "No trigger events lately.")];
    }
    const runners = Object.entries(hl.runners || {});
    const seenAt = (v) => (typeof v === "string" ? v : v && v.ts);
    const started = hl.core_started ? hl.core_started.ts || hl.core_started : null;
    const matrix = (mach && mach.machines) || (Array.isArray(hl.machines) ? hl.machines : null);
    const machines = [h("li", { class: "bs-row" }, badge("ok", "Running"),
      h("span", { class: "bs-n" }, hl.machine ? "Core on " + hl.machine : "Core"),
      h("span", { class: "bs-w" }, "v" + hl.version, started ? liveTime(started, "up-since") : null),
      pauses.length ? h("span", { class: "bs-e" }, pauses.map(pausedWords).join(", ") + ".") : null)]
      .concat(matrix && matrix.length ? matrix.map((m) => machineRow(m, agentTitle)) : runners.map(([k, v]) => {
        const ts = seenAt(v);
        const late = nowMs() - ms(ts) > 5 * 60000;
        return h("li", { class: "bs-row", dataset: { runner: k } }, badge(late ? "warn" : "ok", late ? "Quiet" : "Online"),
          h("span", { class: "bs-n" }, "Runner on " + k),
          ts ? liveTime(ts, "seen-ago", "bs-w") : h("span", { class: "bs-w" }, "never"));
      }));

    // One line per provider; the windows, spend and tokens live on the Usage page.
    const allAccounts = ((quotas && quotas.accounts) || []).filter((a) => a.status !== "unknown" || (a.windows || []).length);
    const quotaSec = allAccounts.length ? h("a", { class: "card ustrip", href: "#usage", dataset: { quotaStrip: allAccounts.length } },
      h("span", { class: "us-h" }, "Limits"),
      allAccounts.slice().sort((a, c) => a.agent.localeCompare(c.agent) || a.account.localeCompare(c.account)).map((a) => {
        const [tone] = QUOTA_WORD[a.status] || QUOTA_WORD.unknown;
        const left = a.effective_remaining_pct;
        return h("span", { class: "chip us-c q-" + tone, dataset: { quotaChip: a.account + "/" + a.agent, quotaStatus: a.status } },
          h("i", {}), agentTitle(a.agent) + " ", h("b", {}, a.status === "cooldown" ? "cooldown" : typeof left === "number" ? pct(left) : "?"));
      }),
      h("span", { class: "us-go" }, "Usage", icon("chevron"))) : null;

    return h("div", { class: "page workers" },
      quotaBanner(quotas && quotas.alerts, agentTitle),
      restartBanner(rst),
      notes.length || pauses.length ? h("div", { class: "banner", dataset: { health: notes.length + pauses.length } },
        h("b", {}, "Needs a look: "), notes.map((n) => n.text).concat(pauses.map(pausedWords)).join(". ") + "." +
          (anyOut ? " Jobs for that agent on that machine wait until you log in there. Other machines keep working." : "")) : null,
      roster,
      quotaSec,
      teamList.map(([team, list]) => h("section", { class: "sec", dataset: { team } },
        h("h2", {}, team, h("span", { class: "count" }, String(list.length))),
        h("div", { class: "grid" }, list.map((m) => crewCard(m, goals, pausedSet))))),
      notLive ? h("p", { class: "note", dataset: { notLiveNote: notLive } },
        h("b", {}, "Off duty"), " means " + NAME + " records the job but starts no session, so the job stays queued. " +
        "A worker goes on duty when its worker file says it is live.") : null,
      h("section", { class: "sec" }, h("h2", {}, "Behind the scenes"),
        h("div", { class: "grid bs" },
          h("article", { class: "card" }, h("h3", { class: "bs-h" }, NAME + " watches outside"), triggerNote, h("ul", { class: "bs-list" }, triggers)),
          h("article", { class: "card" }, h("h3", { class: "bs-h" }, "Machines"), h("ul", { class: "bs-list", dataset: { machines: matrix ? matrix.length : 0 } }, machines))),
        routingSection(audit, agentTitle, goals)));
  }

  // --- Usage: each provider's live limit windows, spend and tokens ------------------------------

  const USAGE_KEY = KEY + "usage.v1";
  const USAGE_MODES = [["limits", "Limits"], ["cost", "Cost"], ["tokens", "Tokens"]];
  function usagePrefs() {
    if (!st.usage) {
      st.usage = { machine: "", agent: "", mode: "limits" };
      try { Object.assign(st.usage, JSON.parse(localStorage.getItem(USAGE_KEY) || "{}")); } catch (_) { /* no storage */ }
      if (!USAGE_MODES.some(([k]) => k === st.usage.mode)) st.usage.mode = "limits";
    }
    return st.usage;
  }
  function setUsage(change) {
    Object.assign(usagePrefs(), change);
    try { localStorage.setItem(USAGE_KEY, JSON.stringify(st.usage)); } catch (_) { /* no storage */ }
    render(true);
  }

  // One tint per provider, by its place among the registry's agents, so neighbours never share one.
  function tintOf(name) {
    const names = (st.agents || []).map((a) => a.name).sort();
    const i = names.indexOf(name);
    let n = 0;
    for (const ch of String(name || "")) n = (n * 31 + ch.charCodeAt(0)) >>> 0;
    return String(((i >= 0 ? i : n) % 5) + 1);
  }

  const PACE = { under: ["down", "under pace", "Less used than the time gone in this window"],
                 over: ["up", "burning fast", "More used than the time gone: at this rate it runs out before the reset"],
                 on: ["gauge", "on pace", "Used about as fast as the window goes"] };

  // One limit window: what is left, a bar with the even-pace marker, and the reset countdown.
  function windowCard(a, w) {
    const known = typeof w.remaining_pct === "number";
    const left = known ? Math.max(0, Math.min(100, w.remaining_pct)) : 0;
    // the marker sits where the bar would end if the window were used evenly: 100 - elapsed
    const even = typeof w.elapsed_pct === "number" && !w.expired ? Math.max(0, Math.min(100, 100 - w.elapsed_pct)) : null;
    const tone = !known ? "off" : left <= (a.critical_remaining_pct || 10) ? "bad" : left <= (a.warn_remaining_pct || 20) ? "warn" : "ok";
    const pace = known && PACE[w.pace];
    const note = w.expired ? "Reset since the last reading. Refresh reads the new window."
      : w.stale ? ["Last read ", liveTime(w.probed_at, "ago"), ". Refresh reads it again."]
      : w.source && w.source !== "live_probe" ? "From " + (w.source === "codex_session_log" ? "the newest Codex session log" : human(w.source)) + ", not a live read."
      : null;
    return h("article", { class: "uwin u-" + tone + (w.stale ? " u-stale" : "") + (w.expired ? " u-expired" : ""),
                          dataset: { window: a.agent + ":" + w.bucket, pace: w.pace || "", expired: w.expired ? "1" : "" } },
      h("div", { class: "uw-l" },
        h("h4", { class: "uw-t" }, w.label, w.active === false ? h("span", { class: "chip quiet", title: "The provider says this limit is not in use now" }, "idle") : null),
        h("p", { class: "uw-n" }, known
          ? [h("b", {}, Math.round(left) + "%"), h("span", { class: "uw-left" }, "left"),
             pace ? h("span", { class: "uw-pace p-" + w.pace, title: pace[2] }, icon(pace[0]), h("span", {}, pace[1])) : null]
          : h("b", { class: "uw-none" }, w.expired ? "Reset" : "No reading"))),
      h("div", { class: "ubar", role: "meter", "aria-label": w.label + " left", "aria-valuemin": "0", "aria-valuemax": "100",
                 "aria-valuenow": known ? String(Math.round(left)) : null },
        h("i", { class: "ub-fill", style: "width:" + left + "%" }),
        even !== null ? h("span", { class: "ub-mark", style: "left:" + even + "%", dataset: { elapsed: String(w.elapsed_pct) },
                                    title: "Even pace: " + Math.round(even) + "% would be left now" }) : null,
        w.resets_at && !w.expired ? h("span", { class: "ub-reset", title: "Resets " + when(w.resets_at) }, icon("reset"),
          liveTime(w.resets_at, "left")) : null),
      note ? h("p", { class: "uw-note" }, note) : null);
  }

  // Where an account's numbers come from, said honestly in one chip.
  function freshChip(a) {
    if (a.status === "cooldown") return h("span", { class: "chip src src-cooldown", dataset: { usageFresh: "cooldown" } }, "cooldown · ends ", liveTime(a.cooldown_until, "in"));
    const wins = a.windows || [];
    if (wins.length && wins.every((w) => w.expired)) return h("span", { class: "chip src src-estimated", dataset: { usageFresh: "expired" } }, "reset since the last read");
    if (wins.length) {
      const stale = a.stale || wins.some((w) => w.stale);
      return h("span", { class: "chip src " + (stale ? "src-estimated" : "src-probe"), dataset: { usageFresh: stale ? "stale" : "live" },
                         title: "Read from the agent's own CLI" }, stale ? "stale · " : "live · ", liveTime(a.probed_at, "ago"));
    }
    if (a.source === "ledger_estimate") return h("span", { class: "chip src src-estimated", dataset: { usageFresh: "estimate" } }, "estimate from " + NAME + "'s jobs");
    return h("span", { class: "chip src src-none", dataset: { usageFresh: "none" } }, "no live reading");
  }

  function providerSection(agent, accts, title) {
    return h("section", { class: "usec", dataset: { usageProvider: agent, tint: tintOf(agent) } },
      h("h2", { class: "u-h" }, h("i", { class: "u-dot" }), title(agent)),
      accts.map((a) => {
        const wins = a.windows || [];
        const summary = !wins.length ? h("article", { class: "uwin u-off" },
          h("div", { class: "uw-l" }, h("h4", { class: "uw-t" }, "Quota"),
            h("p", { class: "uw-n" }, typeof a.effective_remaining_pct === "number"
              ? [h("b", {}, pct(a.effective_remaining_pct)), h("span", { class: "uw-left" }, "left (estimate)")]
              : h("b", { class: "uw-none" }, "No reading"))),
          h("p", { class: "uw-note" }, a.source === "ledger_estimate"
            ? "This is " + NAME + "'s own job ledger against the configured budget, not the provider's number. It misses work done outside " + NAME + "."
            : "The agent's CLI gave no live limits yet. Refresh asks it again; a runner reads it at least every few minutes.")) : null;
        return h("div", { class: "uacct", dataset: { quota: a.account + "/" + a.agent, quotaStatus: a.status } },
          h("div", { class: "u-meta" }, chip(a.account, "code"), freshChip(a),
            a.plan ? chip(cap(a.plan), "quiet") : null,
            a.machine ? h("span", { class: "muted small" }, "read on " + a.machine) : null),
          a.status === "cooldown" && a.cooldown_reason ? h("p", { class: "muted small" }, clip(a.cooldown_reason, 160)) : null,
          wins.map((w) => windowCard(a, w)), summary);
      }));
  }

  function usageLimits(accounts, title) {
    if (!accounts.length) return empty("No quota reading for this filter yet. Refresh asks each agent's CLI for its limits.");
    const by = new Map();
    for (const a of accounts) {
      if (!by.has(a.agent)) by.set(a.agent, []);
      by.get(a.agent).push(a);
    }
    // providers with a live reading first, then by name
    const order = [...by.entries()].sort((x, y) => (y[1].some((a) => (a.windows || []).length) ? 1 : 0) - (x[1].some((a) => (a.windows || []).length) ? 1 : 0) ||
      title(x[0]).localeCompare(title(y[0])));
    return h("div", { class: "ulimits", dataset: { usageLimits: accounts.length } }, order.map(([ag, list]) => providerSection(ag, list, title)));
  }

  const tile = (label, value, sub, key) => h("div", { class: "utile", dataset: { usageTile: key || label } },
    h("span", { class: "ut-l" }, label), h("b", { class: "ut-v" }, value), sub ? h("span", { class: "ut-s" }, sub) : null);

  // A table that scrolls sideways inside its card on a phone.
  function utable(cols, rows, key) {
    return h("div", { class: "utbl", dataset: { usageTable: key } }, h("table", {},
      h("thead", {}, h("tr", {}, cols.map((c) => h("th", { class: c.num ? "num" : null }, c.label)))),
      h("tbody", {}, rows.map((r) => h("tr", {}, r.map((v, i) => h("td", { class: cols[i].num ? "num" : null }, v)))))));
  }

  const tok = (n) => (typeof n !== "number" || !isFinite(n) ? "" : n >= 1e9 ? (n / 1e9).toFixed(1) + "B" : n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? Math.round(n / 1e3) + "k" : String(n));

  // ---- trend charts (Cost and Tokens tabs) ----
  const median = (xs) => {
    if (!xs.length) return null;
    const a = xs.slice().sort((p, q) => p - q), m = a.length >> 1;
    return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2;
  };
  const dayOf = (ts) => String(ts || "").slice(0, 10);
  const shortDay = (d) => new Date(d + "T12:00:00Z").toLocaleDateString(undefined, { month: "short", day: "numeric" });
  const niceMax = (v) => {
    const p = Math.pow(10, Math.floor(Math.log10(v))), f = v / p;
    return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
  };

  function showTip(wrap, anchor, lines) {
    let tip = wrap.querySelector(".ch-tip");
    if (!tip) { tip = h("div", { class: "ch-tip", role: "status" }); wrap.append(tip); }
    tip.replaceChildren(...lines.map((l, i) => (i ? h("div", {}, l) : h("b", {}, l))));
    tip.hidden = false;
    const wr = wrap.getBoundingClientRect(), ar = anchor.getBoundingClientRect();
    const x = ar.left - wr.left + ar.width / 2;
    tip.style.left = Math.max(0, Math.min(wr.width - tip.offsetWidth, x - tip.offsetWidth / 2)) + "px";
  }
  const hideTip = (wrap) => { const t = wrap.querySelector(".ch-tip"); if (t) t.hidden = true; };

  // Thirty daily columns stacked by provider; the part with no reported number is hatched.
  function dailyStack(jobs, now, val, fmt, title, key) {
    const end = Date.parse(dayOf(now) + "T00:00:00Z");
    const days = Array.from({ length: 30 }, (_, i) => new Date(end - (29 - i) * DAY_MS).toISOString().slice(0, 10));
    const agents = [...new Set(jobs.map((j) => j.agent))].sort();
    const cell = {};
    for (const j of jobs) {
      const c = ((cell[dayOf(j.ts)] ||= {})[j.agent] ||= { rep: 0, est: 0, n: 0 });
      c[j.actual ? "rep" : "est"] += val(j);
      c.n++;
    }
    const tot = days.map((d) => Object.values(cell[d] || {}).reduce((a, c) => a + c.rep + c.est, 0));
    const max = Math.max(0, ...tot);
    if (!max) return empty("Nothing in the last 30 days.");
    const top = niceMax(max);
    const anyEst = jobs.some((j) => !j.actual && val(j) > 0);
    const wrap = h("div", { class: "dstack", dataset: { usageChart: key } });
    const cols = days.map((d, i) => {
      const segs = [];
      for (const a of agents) {
        const c = (cell[d] || {})[a];
        if (!c) continue;
        if (c.rep > 0) segs.push(h("i", { class: "dseg", dataset: { tint: tintOf(a) }, style: `height:${(100 * c.rep) / top}%` }));
        if (c.est > 0) segs.push(h("i", { class: "dseg est", dataset: { tint: tintOf(a) }, style: `height:${(100 * c.est) / top}%` }));
      }
      const lines = [shortDay(d) + " · " + (fmt(tot[i]) || "0")].concat(agents.filter((a) => (cell[d] || {})[a]).map((a) => {
        const c = cell[d][a];
        return a + ": " + fmt(c.rep + c.est) + " · " + plural(c.n, "job") + (c.est ? " (" + fmt(c.est) + " estimated)" : "");
      }));
      const on = (e) => {
        const w = e.currentTarget.closest(".dstack");
        if (!w) return;
        if (tot[i]) showTip(w, e.currentTarget, lines);
        else hideTip(w);
      };
      const off = (e) => { const w = e.currentTarget.closest(".dstack"); if (w) hideTip(w); };
      return h("div", { class: "dcol", tabindex: tot[i] ? "0" : null, "aria-label": lines.join(", "),
        onmouseenter: on, onfocus: on, onclick: on, onmouseleave: off, onblur: off }, h("div", { class: "dbar" }, segs));
    });
    const last7 = tot.slice(-7).reduce((a, b) => a + b, 0), prev7 = tot.slice(-14, -7).reduce((a, b) => a + b, 0);
    wrap.append(
      h("div", { class: "dplot" },
        h("div", { class: "dgrid" }, h("span", {}, fmt(top)), h("span", {}, fmt(top / 2)), h("span", {}, "0")),
        h("div", { class: "dcols" }, cols)),
      h("div", { class: "dx" }, h("span", {}, shortDay(days[0])), h("span", {}, shortDay(days[15])), h("span", {}, "Today")),
      h("div", { class: "dlegend" }, agents.map((a) => h("span", { class: "dl", dataset: { tint: tintOf(a) } }, h("i", {}), title(a))),
        anyEst ? h("span", { class: "dl est" }, h("i", {}), "estimated (no number reported)") : null));
    return [h("div", { class: "dhead" }, h("span", { class: "muted small" }, "Last 7 days " + (fmt(last7) || "0") + " · the 7 before " + (fmt(prev7) || "0")),
      prev7 > 0 ? change(last7, prev7) : null), wrap];
  }

  // A change chip: up is the warning colour (more spend or tokens), down the good one.
  function change(now, before) {
    const pct = Math.round((100 * (now - before)) / before);
    if (Math.abs(pct) < 15) return h("span", { class: "uchg flat" }, "steady");
    return h("span", { class: "uchg " + (pct > 0 ? "up" : "down") }, icon(pct > 0 ? "up" : "down"), (pct > 0 ? "+" : "") + pct + "%");
  }

  // One row per worker · role · provider: each job as a dot over 30 days, the median before and
  // in the last 7 days as two lines, and the change between them.
  function trendRows(jobs, now, opt, title, key) {
    const t0 = Date.parse(now) - 30 * DAY_MS, cut = Date.parse(now) - 7 * DAY_MS;
    const groups = new Map();
    for (const j of jobs) {
      const k = j.worker + "\u0000" + j.role + "\u0000" + j.agent;
      if (!groups.has(k)) groups.set(k, { worker: j.worker, role: j.role, agent: j.agent, all: [], pts: [] });
      const g = groups.get(k);
      g.all.push(j);
      if (opt.counts(j)) g.pts.push(j);
    }
    const rows = [...groups.values()].map((g) => {
      const rec = g.pts.filter((j) => Date.parse(j.ts) >= cut).map(opt.val), pri = g.pts.filter((j) => Date.parse(j.ts) < cut).map(opt.val);
      const mr = median(rec), mp = median(pri);
      const pct = rec.length >= 3 && pri.length >= 3 && mp > 0 ? Math.round((100 * (mr - mp)) / mp) : null;
      return { ...g, mr, mp, pct, med: median(g.pts.map(opt.val)), sum: g.all.reduce((a, j) => a + opt.val(j), 0), nrec: rec.length, npri: pri.length };
    }).sort((a, b) => b.sum - a.sum || b.all.length - a.all.length);
    if (!rows.length) return empty("No job finished in the last 30 days.");
    const name = (r) => r.worker + " " + r.role + " (" + title(r.agent) + ")";
    const up = rows.filter((r) => r.pct !== null && r.pct >= 15), down = rows.filter((r) => r.pct !== null && r.pct <= -15);
    const sumLine = [];
    if (up.length) sumLine.push(h("p", { class: "utrend-sum up" }, icon("up"), h("span", {}, opt.upWord + " this week: " + up.map((r) => name(r) + " +" + r.pct + "%").join(", ") + ".")));
    if (down.length) sumLine.push(h("p", { class: "utrend-sum down" }, icon("down"), h("span", {}, opt.downWord + " this week: " + down.map((r) => name(r) + " " + r.pct + "%").join(", ") + ".")));
    if (!sumLine.length) sumLine.push(h("p", { class: "muted small" }, "No worker changed by 15% or more against its earlier jobs."));
    const W = 300, H = 56, P = 5;
    const spark = (r) => {
      // scaled to this worker's own range, so a change in its cost per job is visible
      const vals = r.pts.map(opt.val), hi = Math.max(...vals), lo0 = Math.min(...vals);
      const lo = hi > lo0 ? Math.max(0, lo0 - (hi - lo0) * 0.5) : 0, top = hi - lo || hi || 1;
      const x = (ts) => P + ((Math.max(t0, Date.parse(ts)) - t0) / (30 * DAY_MS)) * (W - 2 * P);
      const y = (v) => H - P - ((v - lo) / top) * (H - 2 * P);
      const xc = x(new Date(cut).toISOString());
      return s("svg", { class: "uspark", width: W, height: H, viewBox: `0 0 ${W} ${H}`, "aria-hidden": "true", dataset: { tint: tintOf(r.agent) } },
        s("rect", { class: "sp-wk", x: xc, y: 0, width: W - xc, height: H, rx: 4 }),
        r.mp !== null && r.npri ? s("line", { class: "sp-med before", x1: P, x2: xc, y1: y(r.mp), y2: y(r.mp) }) : null,
        r.mr !== null && r.nrec ? s("line", { class: "sp-med", x1: xc, x2: W - P, y1: y(r.mr), y2: y(r.mr) }) : null,
        r.pts.map((j) => s("circle", { class: "sp-dot", cx: x(j.ts), cy: y(opt.val(j)), r: 3 },
          s("title", {}, shortDay(dayOf(j.ts)) + " · " + opt.fmt(opt.val(j)) + (j.job ? " · " + j.job : "")))));
    };
    const chip = (r) => (r.pct === null ? h("span", { class: "uchg few", title: "Needs 3 jobs both in the last 7 days and before" }, "too few jobs")
      : Math.abs(r.pct) < 15 ? h("span", { class: "uchg flat" }, "steady")
        : h("span", { class: "uchg " + (r.pct > 0 ? "up" : "down") }, icon(r.pct > 0 ? "up" : "down"), (r.pct > 0 ? "+" : "") + r.pct + "%"));
    return [sumLine, h("div", { class: "utrend", dataset: { usageTrend: key } }, rows.map((r) => h("div", { class: "utr", dataset: { tint: tintOf(r.agent), trend: r.pct === null ? "few" : r.pct >= 15 ? "up" : r.pct <= -15 ? "down" : "flat" } },
      h("div", { class: "utr-n" }, h("b", {}, r.worker + " · " + r.role), h("span", { class: "utr-p" }, h("i", { class: "u-dot" }), title(r.agent)),
        h("span", { class: "muted small" }, opt.sub(r))),
      r.pts.length ? spark(r) : h("span", { class: "muted small utr-none" }, opt.none),
      h("div", { class: "utr-v" }, h("b", {}, r.pts.length ? opt.fmt(r.med) : "—"), h("span", { class: "muted small" }, opt.unit), chip(r))))),
    h("p", { class: "muted small" }, "Each dot is one job. The dashed line is the median before the last 7 days, the solid line the median in them (shaded).")];
  }

  function usageCost(u, audit, title) {
    const t = u.total;
    const est = (u.estimates || []).slice().sort((a, c) => ({ build: 0, review: 1 }[a.role] ?? 2) - ({ build: 0, review: 1 }[c.role] ?? 2) ||
      a.worker.localeCompare(c.worker) || a.agent.localeCompare(c.agent));
    const recs = (audit && audit.records) || [];
    const sum = (audit && audit.summary) || {};
    const jobs = u.jobs || [];
    const shareNote = t.estimated_jobs ? plural(t.estimated_jobs, "job") + " had no reported cost: their cost is the historical median." : "Every cost here was reported by the agent.";
    return h("div", { class: "ucost" },
      h("div", { class: "utiles" }, tile("Last 24 h", usd(t.cost_usd_24h), plural(t.jobs_24h, "job"), "cost-24h"),
        tile("Last 7 days", usd(t.cost_usd_7d), plural(t.jobs_7d, "job"), "cost-7d"),
        tile("Last 30 days", usd(t.cost_usd_30d), plural(t.jobs_30d, "job"), "cost-30d")),
      h("p", { class: "muted small" }, "Spend of the jobs " + NAME + " ran. " + shareNote),
      h("section", { class: "card" }, h("h3", { class: "bs-h" }, "Daily spend"), dailyStack(jobs, u.time, (j) => j.cost_usd, usd, title, "cost-daily")),
      h("section", { class: "card" }, h("h3", { class: "bs-h" }, "By provider"),
        u.by_agent.length ? utable([{ label: "Provider" }, { label: "Account" }, { label: "24 h", num: 1 }, { label: "7 d", num: 1 }, { label: "30 d", num: 1 }, { label: "Jobs (30 d)", num: 1 }],
          u.by_agent.map((r) => [title(r.agent), r.account, usd(r.cost_usd_24h), usd(r.cost_usd_7d), usd(r.cost_usd_30d), String(r.jobs_30d)]), "cost-agent")
          : empty("No job finished in the last 30 days.")),
      h("section", { class: "card" }, h("h3", { class: "bs-h" }, "Build and review, per worker"),
        trendRows(jobs, u.time, { val: (j) => j.cost_usd, counts: (j) => j.cost_usd > 0, fmt: usd, unit: "median per job",
          upWord: "Costlier", downWord: "Cheaper", none: "no cost reported",
          sub: (r) => { const e = est.find((x) => x.worker === r.worker && x.role === r.role && x.agent === r.agent);
            return plural(r.all.length, "job") + (e && e.median_duration_s ? " · " + dur(e.median_duration_s * 1000) + " median" : "") +
              (e && typeof e.est_pct === "number" ? " · " + e.est_pct.toFixed(1) + "% of quota" : ""); } }, title, "cost"),
        est.length ? h("details", { class: "u-raw" }, h("summary", {}, "Table"),
          utable([{ label: "Worker" }, { label: "Role" }, { label: "Provider" }, { label: "Jobs", num: 1 }, { label: "Median $", num: 1 }, { label: "Median time", num: 1 }, { label: "Of quota", num: 1 }],
            est.map((e) => [e.worker, e.role, title(e.agent), String(e.samples), usd(e.median_cost_usd), dur((e.median_duration_s || 0) * 1000),
              typeof e.est_pct === "number" ? e.est_pct.toFixed(1) + "%" : "—"]), "cost-roles")) : null),
      h("section", { class: "card" }, h("h3", { class: "bs-h" }, "Recent routing"),
        recs.length ? [h("p", { class: "muted small", dataset: { usageRouting: recs.length } }, "The newest " + plural(recs.length, "choice") + ": " +
            Object.entries(sum.by_agent || {}).sort((a, c) => c[1] - a[1]).map(([a, n]) => title(a) + " " + n).join(", ") + (sum.blocked ? ", " + sum.blocked + " waited" : "") + "."),
          h("ul", { class: "ra-list" }, recs.slice(0, 6).map((r) => h("li", { class: "ra" },
            h("div", { class: "ra-h" }, r.selected_agent ? badge("ok", title(r.selected_agent) + " on " + r.selected_machine) : badge("warn", "Waited"),
              h("span", { class: "ra-w" }, (r.worker || "?") + " · " + (r.role || "build")), h("time", { class: "age" }, when(r.ts))),
            h("p", { class: "ra-n" }, "est " + (usd(r.est_cost_usd) || "?") + " · actual " + (r.outcome ? (usd(r.actual_cost_usd) || "?") + ", " + r.outcome : "still running")))))]
          : empty("No auto-router choice yet.")));
  }

  function usageTokens(u, title) {
    const t = u.total;
    const jobs = u.jobs || [];
    const rep = (r) => (r.actual_jobs ? tok(r.actual_tokens) : h("span", { class: "muted" }, "not reported"));
    return h("div", { class: "utok" },
      h("div", { class: "utiles" }, tile("Last 24 h", tok(t.tokens_24h) || "0", plural(t.jobs_24h, "job"), "tok-24h"),
        tile("Last 7 days", tok(t.tokens_7d) || "0", plural(t.jobs_7d, "job"), "tok-7d"),
        tile("Reported (30 d)", t.actual_jobs ? tok(t.actual_tokens) : "—", t.actual_jobs ? "in " + tok(t.input_tokens) + " · out " + tok(t.output_tokens) : "no agent reported counts", "tok-actual")),
      h("p", { class: "muted small" }, "Totals count the historical median for a job whose agent reported no token count; the reported column counts only real numbers."),
      h("section", { class: "card" }, h("h3", { class: "bs-h" }, "Daily tokens"), dailyStack(jobs, u.time, (j) => j.tokens, tok, title, "tok-daily")),
      h("section", { class: "card" }, h("h3", { class: "bs-h" }, "By provider"),
        u.by_agent.length ? utable([{ label: "Provider" }, { label: "Account" }, { label: "Total (30 d)", num: 1 }, { label: "Reported", num: 1 }, { label: "In", num: 1 }, { label: "Out", num: 1 }, { label: "Estimated jobs", num: 1 }],
          u.by_agent.map((r) => [title(r.agent), r.account, tok(r.tokens_30d) || "0", rep(r), r.actual_jobs ? tok(r.input_tokens) : "—", r.actual_jobs ? tok(r.output_tokens) : "—", String(r.estimated_jobs)]), "tok-agent")
          : empty("No job finished in the last 30 days.")),
      h("section", { class: "card" }, h("h3", { class: "bs-h" }, "By worker and role"),
        trendRows(jobs, u.time, { val: (j) => j.tokens, counts: (j) => j.actual && j.tokens > 0, fmt: tok, unit: "median per job",
          upWord: "More tokens", downWord: "Fewer tokens", none: "not reported",
          sub: (r) => plural(r.all.length, "job") + " · " + (r.pts.length ? tok(r.pts.reduce((a, j) => a + j.tokens, 0)) + " reported" : "none reported") }, title, "tok"),
        u.by_worker.length ? h("details", { class: "u-raw" }, h("summary", {}, "Table"),
          utable([{ label: "Worker" }, { label: "Role" }, { label: "Provider" }, { label: "Jobs", num: 1 }, { label: "Total", num: 1 }, { label: "Reported", num: 1 }],
            u.by_worker.map((r) => [r.worker, r.role, title(r.agent), String(r.jobs_30d), tok(r.tokens_30d) || "0", rep(r)]), "tok-worker")) : null));
  }

  async function refreshUsage(btn) {
    const p = usagePrefs();
    btn.classList.add("spin");
    await act(btn, async () => {
      const r = await post("v1/quotas/refresh", p.machine ? { machine: p.machine } : {});
      const f = r.refresh || {};
      const said = [];
      if ((f.probed || []).length) said.push("read live: " + f.probed.join(", "));
      if ((f.failed || []).length) said.push("no answer: " + f.failed.join(", "));
      if ((f.pending || []).length) said.push(f.pending.join(", ") + " report on their next heartbeat");
      toast(said.length ? cap(said.join("; ")) : "Asked for fresh limits");
    });
    btn.classList.remove("spin");
  }

  async function viewUsage() {
    const p = usagePrefs();
    const [quotas, mach, agentList] = await Promise.all([
      api("v1/quotas").catch(() => null), api("v1/machines").catch(() => null), loadAgents().catch(() => [])]);
    // A saved provider filter may outlive the instance disabling that provider.
    if (((quotas && quotas.agents_off) || []).includes(p.agent)) {
      p.agent = "";
      try { localStorage.setItem(USAGE_KEY, JSON.stringify(p)); } catch (_) { /* no storage */ }
    }
    const q = (p.machine ? "machine=" + enc(p.machine) + "&" : "") + (p.agent ? "agent=" + enc(p.agent) : "");
    const [usage, audit] = await Promise.all([
      p.mode === "limits" ? null : api("v1/usage?" + q).catch(() => null),
      p.mode === "cost" ? api("v1/routing/audit?limit=40&active=1" + (p.agent ? "&agent=" + enc(p.agent) : "")).catch(() => null) : null]);
    const title = (n) => ((agentList.find((a) => a.name === n) || {}).title || cap(n || "?"));
    const machines = (mach && mach.machines) || [];
    const all = (quotas && quotas.accounts) || [];
    const providers = [...new Set(all.map((a) => a.agent).concat(agentList.map((a) => a.name)))]
      .filter((n) => !((quotas && quotas.agents_off) || []).includes(n)).sort((a, c) => title(a).localeCompare(title(c)));
    // an account belongs to a machine that reads it or maps that agent to it
    const onMachine = (a, m) => a.machine === m || ((machines.find((x) => x.machine === m) || {}).accounts || {})[a.agent] === a.account;
    const accounts = all.filter((a) => (!p.agent || a.agent === p.agent) && (!p.machine || onMachine(a, p.machine)) &&
      ((a.windows || []).length || a.status !== "unknown" || ((a.rolling_window || {}).jobs) || p.agent));
    const select = (key, label, value, opts) => h("label", { class: "u-sel" }, h("span", { class: "sr" }, label),
      h("select", { dataset: { usageFilter: key }, "aria-label": label, onchange: (e) => setUsage({ [key]: e.target.value }) },
        opts.map(([v, t]) => h("option", { value: v, selected: v === value ? "" : null }, t))));
    const btn = h("button", { type: "button", class: "icon-btn u-refresh", title: "Ask each agent for fresh limits", "aria-label": "Refresh limits",
                              dataset: { usageRefresh: "" }, onclick: (e) => refreshUsage(e.currentTarget) },
      s("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" }, s("path", { d: "M20 12a8 8 0 10-2.3 5.6M20 4v5.5h-5.5" })));
    const bar = h("div", { class: "u-bar", dataset: { usageBar: "" } },
      h("div", { class: "u-filters" },
        select("machine", "Machine", p.machine, [["", "All machines"]].concat(machines.map((m) => [m.machine, m.machine + (m.online ? "" : " (offline)")]))),
        select("agent", "Provider", p.agent, [["", "All providers"]].concat(providers.map((n) => [n, title(n)])))),
      h("div", { class: "u-acts" }, seg(USAGE_MODES, p.mode, (k) => setUsage({ mode: k }), "Usage view"), btn));
    let body;
    if (p.mode === "limits") body = quotas ? usageLimits(accounts, title) : empty("This core serves no quota data.");
    else if (!usage) body = empty("This core serves no usage ledger yet.");
    else body = p.mode === "cost" ? usageCost(usage, audit, title) : usageTokens(usage, title);
    return h("div", { class: "page usage", dataset: { usageMode: p.mode } },
      bar, quotaBanner(quotas && quotas.alerts && quotas.alerts.filter((x) => !p.agent || x.agent === p.agent), title), body);
  }

  // --- Machines: each machine's switch, harness versions, tools, sign-ins and keys -------------

  const CHECK_GROUPS = [["harness", "Harness versions"], ["repo", "Repos"], ["tool", "Tools and sign-ins"],
                        ["secret", "Secret files and keys"], ["queue", "Build queues"]];
  const CHECK_TONE = { ok: "ok", warn: "warn", fail: "bad", off: "off" };

  function machineSwitch(m) {
    const post2 = (path, body, done) => (e) => act(e.currentTarget, async () => { await post(path, body); await health(); }, done);
    if (m.turned_off) {
      return h("div", { class: "mc-sw" },
        h("p", { class: "muted small" }, m.until_back
          ? "Off: takes no new jobs. Turns on by itself when it reconnects after being away."
          : "Off: takes no new jobs until you turn it on. Running jobs go on."),
        h("button", { type: "button", class: "btn small primary", dataset: { machineOn: m.machine },
                      onclick: post2("v1/admin/resume", { scope: m.machine, via: "board" }, m.machine + " turned on") }, "Turn on"));
    }
    if (m.home) return null;     // the core's machine: pause everything from the Workers page instead
    return h("div", { class: "mc-sw" },
      h("button", { type: "button", class: "btn small", dataset: { machineOffBack: m.machine },
                    onclick: post2("v1/admin/pause", { scope: m.machine, until_back: true, via: "board" }, m.machine + " off until it is back") },
        "Off until back"),
      h("button", { type: "button", class: "btn small", dataset: { machineOff: m.machine },
                    onclick: post2("v1/admin/pause", { scope: m.machine, via: "board" }, m.machine + " turned off") }, "Turn off"),
      h("p", { class: "muted small" }, "Off: no new jobs; running jobs go on. “Off until back” turns on again by itself after the machine reconnects."));
  }

  function machineCard(m, title) {
    const ws = Object.entries(m.workers || {});
    const busy = ws.reduce((a, [, w]) => a + (w.busy || 0), 0);
    const capN = ws.reduce((a, [, w]) => a + (w.cap || 0), 0);
    const st = m.status;
    const fails = st ? (st.checks || []).filter((c) => c.state === "fail" || c.match === false).length : 0;
    return h("article", { class: "card mc", dataset: { machineCard: m.machine, online: m.online ? "1" : "0", off: m.turned_off ? "1" : "0" } },
      h("header", { class: "mc-h" },
        m.turned_off ? badge("warn", "Off") : m.online ? badge("ok", "Online") : badge("off", "Offline"),
        h("h3", {}, m.machine + (m.home ? " (core)" : "")),
        m.last_seen ? liveTime(m.last_seen, "seen-ago", "muted small") : h("span", { class: "muted small" }, "never seen")),
      h("p", { class: "mc-l" }, ws.length ? busy + " of " + capN + " seats busy · " : "", "workers: ",
        ws.length ? ws.map(([n, w]) => n + " " + (w.busy || 0) + "/" + (w.cap || 0)).join(", ") : "none reported"),
      h("p", { class: "mc-l" }, "agents: ", Object.keys(m.agents || {}).length ? Object.entries(m.agents).map(([n, a]) =>
        title(n) + (a.logged_in === false ? " (logged out)" : "")).join(", ") : "none"),
      st ? h("p", { class: "mc-l" + (st.stale ? " mc-stale" : "") }, "checked ", liveTime(st.ts, "ago"),
        st.stale ? " — old: the machine has not reported since" : "",
        fails ? h("b", { class: "mc-bad" }, " · " + plural(fails, "problem")) : " · all good")
        : h("p", { class: "mc-l muted" }, "No checks reported yet (needs a runner with [status] probe)."),
      machineSwitch(m));
  }

  function checkCell(c, stale) {
    if (!c) return h("td", { class: "mc-c muted" }, "—");
    const tone = CHECK_TONE[c.state] || "off";
    return h("td", { class: "mc-c" + (stale ? " mc-stale" : "") }, badge(tone, c.value || c.state));
  }

  function checkSection(group, heading, machines) {
    const names = [];
    const byM = machines.map((m) => {
      const map = {};
      for (const c of ((m.status && m.status.checks) || [])) {
        if (c.group !== group) continue;
        map[c.name] = c;
        if (!names.includes(c.name)) names.push(c.name);
      }
      return map;
    });
    if (!names.length) return null;
    const isKey = (n) => group === "secret" && n.includes(" · ");
    const rowFor = (n) => {
      const cells = byM.map((map) => map[n]);
      const differs = cells.some((c) => c && c.match === false);
      return h("tr", { dataset: { check: group + ":" + n, differs: differs ? "1" : "0" } },
        h("th", { scope: "row" }, isKey(n) ? n.split(" · ").slice(1).join(" · ") : n,
          differs ? h("span", { class: "chip warn mc-diff" }, "differs") : null),
        cells.map((c, i) => checkCell(c, machines[i].status && machines[i].status.stale)));
    };
    const head = h("tr", {}, h("th", {}, ""), machines.map((m) => h("th", { scope: "col" }, m.machine)));
    const plain = names.filter((n) => !isKey(n));
    const issues = names.filter((n) => byM.some((map) => map[n] && (map[n].state === "fail" || map[n].match === false))).length;
    const rows = [];
    for (const n of plain) {
      rows.push(rowFor(n));
      const keys = names.filter((k) => isKey(k) && k.startsWith(n + " · "));
      if (!keys.length) continue;
      const bad = keys.filter((k) => byM.some((map) => map[k] && (map[k].match === false || map[k].state !== "ok")));
      rows.push(h("tr", { class: "mc-keys" }, h("td", { colspan: String(machines.length + 1) },
        h("details", { dataset: { keep: "mck-" + n } },
          h("summary", {}, icon("chevron", "tw"), keys.length + " keys" + (bad.length ? ", " + bad.length + " differ or empty" : ", all match"),
            h("span", { class: "muted small" }, " — compared by fingerprint, values never shown")),
          h("table", { class: "mc-t" }, h("tbody", {}, keys.map(rowFor)))))));
    }
    const tbl = h("div", { class: "mc-twrap" }, h("table", { class: "mc-t" }, h("thead", {}, head), h("tbody", {}, rows)));
    return h("details", { class: "fold mc-sec", open: issues > 0, dataset: { checkGroup: group, keep: "mc-" + group } },
      h("summary", {}, icon("chevron", "tw"), h("span", { class: "fold-t" }, heading),
        issues ? badge("bad", plural(issues, "problem")) : null,
        h("span", { class: "count" }, String(plain.length))),
      h("div", { class: "fold-b" }, tbl));
  }

  async function viewMachines() {
    const [mach, agentList, rst] = await Promise.all([
      api("v1/machines").catch(() => null),
      loadAgents().catch(() => []),
      api("v1/restart", { live: true }).catch(() => null),
    ]);
    const title = (n) => ((agentList.find((a) => a.name === n) || {}).title || cap(n || "?"));
    const machines = (mach && mach.machines) || [];
    if (!machines.length) return empty("This core reports no machines.");
    clearInterval(st.machTimer);
    st.machTimer = setInterval(() => { if ((location.hash || "").startsWith("#machines")) refreshNow(); else clearInterval(st.machTimer); }, 30000);
    const rstText = restartSummary(rst);
    const topBar = rst ? h("div", { class: "mc-top", dataset: { machinesBar: "1" } },
      h("span", { class: "rst-note", dataset: rstText ? { restartStatus: rst.started ? "restarting" : "queued" } : {} },
        rstText || "Safe restart waits until no headless job is in flight; open sessions stay attached."),
      restartButton(rst)) : null;
    return h("div", { class: "page machines" },
      topBar,
      h("div", { class: "mc-cards" }, machines.map((m) => machineCard(m, title))),
      CHECK_GROUPS.map(([g, t]) => checkSection(g, t, machines)),
      h("p", { class: "muted small" }, "Each runner re-checks every few minutes. Copy differing harness files to the machine that is behind; sign in on that machine."));
  }

  const VIEWS = { now: viewNow, goal: viewGoal, history: viewHistory, workflows: viewWorkflows, workflow: viewWorkflows,
                  decisions: viewDecisions, events: viewEvents, workers: viewWorkers, usage: viewUsage, machines: viewMachines, job: viewJob };

  // An installed desktop window opens small; give it a working size once.
  function sizeWindow() {
    try {
      const alone = window.matchMedia("(display-mode: standalone)").matches;
      if (!alone || window.innerWidth < 600 || localStorage.getItem(KEY + "sized")) return;
      localStorage.setItem(KEY + "sized", "1");
      if (window.innerWidth < 1180 && screen.availWidth >= 1280) window.resizeTo(Math.min(1440, screen.availWidth), Math.min(940, screen.availHeight));
    } catch (_) {
      // not allowed here: the window keeps its size
    }
  }

  // --- coming back from the background, and app updates ---------------------------------------

  // iOS freezes a backgrounded app and its stream can hang without an error. On return, drop
  // the stream, check the core at once and redraw from fresh data.
  function wake() {
    if (document.visibilityState === "hidden") return;
    reopenStream();
    health();
    refreshNow();
    if (navigator.serviceWorker && navigator.serviceWorker.getRegistration) {
      navigator.serviceWorker.getRegistration().then((reg) => reg && reg.update()).catch(() => {});
    }
  }

  let hiddenAt = 0;
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      hiddenAt = Date.now();
      if (st.snapTimer) { clearTimeout(st.snapTimer); snapFlush(); }
    }
    else if (Date.now() - hiddenAt > 1000) wake();
  });
  window.addEventListener("pageshow", (e) => { if (e.persisted) wake(); });
  window.addEventListener("pagehide", () => { if (st.snapTimer) { clearTimeout(st.snapTimer); snapFlush(); } });
  window.addEventListener("online", wake);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && st.sheetOpen) closeQuickSheet(); });

  // A new board version took over: offer the reload button instead of yanking the page
  // away mid-read with a full reload.
  function updated() {
    if (!st.hadWorker) {
      st.hadWorker = true; // the first worker taking over a fresh page is not an update
      return;
    }
    if (st.updateReady) return;
    st.updateReady = true;
    const b = $("#update");
    b.hidden = false;
    b.onclick = () => location.reload();
  }

  function registerWorker() {
    if (!("serviceWorker" in navigator) || !window.isSecureContext) return;
    st.hadWorker = !!navigator.serviceWorker.controller;
    navigator.serviceWorker.addEventListener("controllerchange", updated);
    navigator.serviceWorker.register("sw.js").then((reg) => {
      if (reg.active) st.hadWorker = true; // a hard reload leaves the page uncontrolled
    }).catch(() => {});
  }

  document.addEventListener("touchstart", () => { st.touching = true; }, { passive: true });
  const endTouch = () => {
    if (!st.touching) return;
    st.touching = false;
    if (st.renderAgain) {
      st.renderAgain = false;
      refreshSoon();
    }
  };
  document.addEventListener("touchend", endTouch, { passive: true });
  document.addEventListener("touchcancel", endTouch, { passive: true });

  const refreshBtn = $("#refresh");
  if (refreshBtn) refreshBtn.addEventListener("click", manualRefresh);
  setupPullToRefresh();
  setInterval(tickTimes, TICK_EVERY_MS);
  setInterval(updateFreshness, FRESH_EVERY_MS);

  window.addEventListener("hashchange", () => { problem(""); render(false); });
  CONN.dataset.state = "connecting";
  registerWorker();
  sizeWindow();
  render(false);
  watchdog();
})();
