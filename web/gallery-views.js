"use strict";

// Order changes reuse just the gallery payload. A history entry owns its own copy.
globalThis.createGalleryViews = function (authorization) {
  const defaults = new Map();
  const popular = new Map();
  // A refresh survives eviction of the default view. Otherwise the server can
  // silently reuse the previous persistent index when the user returns.
  const pending = new Map();

  function key(query, {order, popularityIndex, ...filters}) {
    return JSON.stringify([authorization(), query, filters]);
  }

  function get(key, order) {
    if (order !== "popular") return defaults.get(key);
    return pending.has(key) ? null : popular.get(key);
  }

  // A detached request can outlive the cards in history. Only the same
  // committed page can supply its rollback data, never a newer search.
  function matchingPage(source) {
    if (!source.ready || !source.snapshot) return null;
    const saved = get(key(source.query, source.filters), source.filters.order);
    if (!saved || saved.source.snapshot !== source.snapshot || saved.source.page !== source.page
        || saved.source.loadedAt !== source.loadedAt) return null;
    return saved;
  }

  function invalidate(key) {
    popular.delete(key);
    pending.set(key, {index: "", refresh: true});
  }

  function acceptDefault(key, snapshot, manualRefresh) {
    const previous = defaults.get(key)?.source.snapshot;
    if ((manualRefresh || previous) && previous !== snapshot) invalidate(key);
  }

  function remember(key, view) {
    view.source.intent = null;
    const views = view.source.filters.order === "popular" ? popular : defaults;
    views.delete(key);
    views.set(key, view);
    if (views.size > 8) views.delete(views.keys().next().value);
  }

  function switchOrder(key, view, order) {
    if (order === "default") {
      remember(key, view);
    } else if (view.source.filters.order !== "popular") {
      view.artist.sort = "default";
      view.artist.sortMessage = "";
      remember(key, view);
    }
    return get(key, order);
  }

  function beginPopularity(key, {refresh, restoring, page, index}) {
    if (refresh) invalidate(key);
    // Restoring an evicted history page must use its own exact index. It
    // neither consumes nor overwrites a different request's checkpoint.
    const queued = restoring ? null : pending.get(key);
    return {
      page: queued?.refresh ? 1 : page,
      index: queued ? queued.index : index || "",
      refresh: Boolean(queued?.refresh),
      checkpoint(index) {
        if (!restoring) pending.set(key, {index, refresh: false});
      },
      complete() {
        if (!restoring) pending.delete(key);
      },
    };
  }

  function clearPopularity() {
    popular.clear();
    pending.clear();
  }

  function clear() {
    defaults.clear();
    clearPopularity();
  }

  return {key, get, matchingPage, remember, switchOrder, acceptDefault, beginPopularity, invalidate, clearPopularity, clear};
};

// Current, interrupted and historical pages each contain a separate source.
// Keep the user's choice and linked entry, but discard the expired index.
globalThis.invalidateSortedSource = function (source) {
  if (source.filters.order !== "popular" || !["uid", "tags"].includes(source.context.kind)) return false;
  const {order, popularityIndex, ...filters} = source.filters;
  const intent = source.linked
    ? {...source.intent, tag: source.query, page: 1, filters, order, preferenceKind: source.preferenceKind}
    : null;
  Object.assign(source, {
    filters, intent, snapshot: null, items: [], ready: false, page: 1, pages: [1], first: 1, through: 1,
    hasMore: false, ordering: false, loadedAt: 0, sortMessage: "", count: "账号缓存已清除，请重新加载",
  });
  return true;
};

// Linked entries can be paused before reading. The user's stop belongs to the
// navigation snapshot, while cancelling a pending request only affects its UI.
globalThis.createGalleryEntry = function (views, loads) {
  let intent = null;
  let linked = false;
  let draft = "default";
  let preferenceKind = "tags";
  let stopping = false;

  function snapshot() {
    return {intent: intent ? structuredClone(intent) : null, linked, draft, preferenceKind};
  }

  function restore(source) {
    intent = source.intent || null;
    linked = Boolean(source.linked);
    draft = source.draft || source.filters.order || "default";
    preferenceKind = source.preferenceKind || source.context.kind;
  }

  function open(next) {
    intent = next;
    linked = true;
    draft = next.order;
    preferenceKind = next.preferenceKind;
    stopping = false;
  }

  function reset() {
    intent = null;
    linked = false;
    stopping = false;
  }

  function lookup(target) {
    const key = views.key(target.tag, target.filters);
    const loadKey = JSON.stringify([key, draft, target.page]);
    const running = loads.has(loadKey);
    return {loadKey, running, saved: running ? null : views.get(key, draft)};
  }

  function resume(kind, automatic) {
    if (!intent || intent.stopped) return null;
    const {running, saved} = lookup(intent);
    if (running || (kind === "uid" && saved?.source.linked)) return "artist";
    return automatic || intent.waitingForDownload ? "automatic" : null;
  }

  function start(kind, fallback, refresh) {
    if (intent?.stopped || intent?.waitingForDownload) intent = {...intent, stopped:false, waitingForDownload:false};
    const target = intent || fallback;
    const {loadKey, saved} = lookup(target);
    if (!refresh && saved) {
      intent = null;
      return {saved: {...saved, source: {...saved.source, ...snapshot()}}};
    }
    const artistLoad = loads.acquire(loadKey, {...target, order: draft}, refresh);
    return {target, artistLoad, manualRefresh: artistLoad?.refresh ?? refresh};
  }

  return {
    open, reset, snapshot, restore, resume, start,
    get intent() { return intent; },
    get linked() { return linked; },
    get order() { return draft; },
    get preferenceKind() { return preferenceKind; },
    get stopping() { return stopping; },
    updatePendingFilters(filters) {
      if (!intent || intent.stopped || lookup(intent).running) return false;
      intent = {...intent, filters};
      return true;
    },
    waitForDownload() {
      if (intent) intent = {...intent, waitingForDownload:true, stopped:false};
    },
    setOrder(order) { draft = order; },
    reading(order, kind = preferenceKind) {
      stopping = false;
      draft = order;
      preferenceKind = kind;
    },
    waitForStart(order) {
      stopping = true;
      if (intent) intent = {...intent, order};
    },
    stop() {
      stopping = true;
      if (intent) intent = {...intent, stopped: true};
    },
    leave(load) {
      // A cancelled reload can still be unwinding when navigation begins.
      if (load && !intent && !stopping) intent = load.intent;
    },
    committed() { intent = null; },
  };
};
