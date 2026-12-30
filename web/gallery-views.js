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
    const generation = authorization();
    let requestedIndex = queued ? queued.index : index || "";
    let requestedPage = queued?.refresh ? 1 : page;
    return {
      get page() { return requestedPage; },
      get index() { return requestedIndex; },
      refresh: Boolean(queued?.refresh),
      async read(parameters, signal, notify, fetchPage) {
        const events = {signal, progress(state) {
          requestedIndex = state.index;
          notify(state);
        }};
        try {
          return await fetchPage(parameters, events);
        } catch (error) {
          if (restoring || !requestedIndex || signal.aborted || generation !== authorization() ||
              !["cache_miss", "source_changed"].includes(error.errorKind)) throw error;
          invalidate(key);
          requestedPage = 1;
          return fetchPage({...parameters, index:"", page:"1", refresh:"1"}, events);
        }
      },
      checkpoint(index) {
        if (!restoring) pending.set(key, {index, refresh: false});
      },
      complete() {
        if (!restoring) pending.delete(key);
      },
    };
  }

  function clearPopularity(views) {
    popular.clear();
    pending.clear();
    if (!views) return;
    const {current, previous, history, restore} = views;
    if (previous) invalidateSortedSource(previous.source);
    if (invalidateSortedSource(current)) restore(current);
    history?.invalidateCachedViews(state => invalidateSortedSource(state.source));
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

  function revisit({source, artist, detachedSearchKey, baseView}) {
    // An evicted fallback must never replace the request we are reattaching.
    const running = loads.has(detachedSearchKey);
    const cached = running && source.items === null ? views.matchingPage(source) : null;
    if (cached) return {source:{...source, items:cached.source.items}, artist:cached.artist ?? artist};
    const reload = source.items === null && baseView === "gallery" && !source.intent && !running;
    const sorted = source.filters.order === "popular" && ["tags", "uid"].includes(source.context.kind);
    return {source, artist, reload:reload && (sorted ? "popular" : "search")};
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
    revisit,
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

// A search has a single displayed page. The pending read and its rollback
// point belong to search-lifecycle, never to the navigation stack.
globalThis.GalleryPage = class {
  constructor(query = "") {
    this.open(query, {kind:"tags", value:query},
      {mode:"safe", workType:"all", includeAi:false, fuzzy:false, startDate:"", endDate:""});
  }

  open(query, context, filters, snapshot = null, page = 1) {
    Object.assign(this, {
      query, context, filters, snapshot, searchRoute:null, page, pages:[page], through:page, perPage:0,
      ready:false, hasMore:false, ordering:false, items:[], loadedAt:snapshot ? Date.now() : 0,
    });
  }

  get incomplete() {
    return this.context.kind !== "pid" && this.hasMore && this.items.length < this.perPage;
  }

  beginRead() { this.ready = false; }
  setFilters(filters) { this.filters = filters; }

  commit(query, context, filters, snapshot, data) {
    const page = Number(data.page) || 1;
    const pages = Array.isArray(data.availablePages) ? data.availablePages : data.pageNumbers;
    Object.assign(this, {
      query, context, filters, snapshot:data.snapshotId || snapshot, page,
      searchRoute:data.searchSource ? {searchSource:data.searchSource, webSearchRevision:data.webSearchRevision} : null,
      pages:Array.isArray(pages) ? pages : [page], through:Number(data.preloadedThrough) || page,
      hasMore:Boolean(data.hasMore), perPage:data.perPage, ordering:Boolean(data.orderingPending),
      items:Array.isArray(data.items) ? data.items : [], ready:true, loadedAt:Date.now(),
    });
  }

  popular(result, filters) {
    this.commit(this.query, this.context, {...filters, order:"popular", popularityIndex:result.index},
      "pop-" + result.index, {items:result.items, page:result.page, availablePages:[1,result.pages], preloadedThrough:result.pages});
  }

  preloaded(data) {
    if (!Array.isArray(data.availablePages)) return false;
    this.pages = data.availablePages;
    this.through = Math.max(Number(data.preloadedThrough) || this.page, Number(data.page) || this.page);
    this.hasMore = Boolean(data.hasMore);
    return true;
  }

  capture() {
    return {...this, context:{...this.context}, filters:{...this.filters}, items:this.items.slice(), pages:this.pages.slice()};
  }

  restore(source) {
    const {query, filters, context, snapshot, page, pages, through, items, hasMore, perPage, ordering, loadedAt} = source;
    const ready = source.ready && items !== null;
    const retain = ready && this.ready && this.items.length > 0 && query === this.query &&
      snapshot === this.snapshot && page === this.page && JSON.stringify(filters) === JSON.stringify(this.filters) &&
      items.length === this.items.length && items.every((item, i) => item === this.items[i]);
    Object.assign(this, {
      query, context:{...context}, filters:{...filters}, snapshot, searchRoute:source.searchRoute, page, pages:pages.slice(),
      items:items?.slice() || [], through, hasMore, perPage, ordering, ready, loadedAt,
    });
    return retain;
  }

  remember(item) {
    const index = this.items.findIndex(row => String(row.id) === String(item.id));
    if (index >= 0) this.items[index] = item;
  }
};

globalThis.galleryContext = function (query) {
  const match = query.match(/^\s*(pid|uid|author)\s*[:：]\s*(.+)$/i);
  return match ? {kind:match[1].toLowerCase(), value:match[2].trim()} : {kind:"tags", value:query};
};

// The displayed page remains unchanged until its request is accepted.
globalThis.prepareGalleryQuery = function (tag, filters, order) {
  const query = String(tag || "").trim() || "原创";
  const options = {
    mode:filters.mode || "safe", workType:filters.workType || "all",
    includeAi:Boolean(filters.includeAi), fuzzy:Boolean(filters.fuzzy),
    startDate:filters.startDate || "", endDate:filters.endDate || "",
  };
  if (order === "popular") options.order = order;
  return {query, context:galleryContext(query), filters:options};
};
