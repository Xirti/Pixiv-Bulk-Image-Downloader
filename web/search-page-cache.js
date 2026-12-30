"use strict";

// Foreground pagination can adopt a prepared page or its existing request.
globalThis.createSearchPageCache = function ({cancelRequest, promoteRequest, request, maxPages=8}) {
  const entries=new Map();
  let revision;
  function setRevision(current) {
    if (revision === current) return;
    revision = current;
    for (const [identity, entry] of entries) {
      if (entry.data?.searchSource && entry.data.webSearchRevision !== current) drop(identity);
    }
  }
  function requireCurrentPage(data) {
    if (data?.webSearchRevision < revision) {
      throw Object.assign(new Error("检索方式已更改，请从第一页重新搜索。"), {errorKind:"search_source"});
    }
    return data;
  }

  const key=(query,page,filters,snapshot)=>JSON.stringify([query,snapshot,page,filters]);
  function drop(identity, owner) {
    const entry = entries.get(identity);
    if (!entry || (owner && entry !== owner)) return;
    entries.delete(identity);
    entry.controller?.abort();
    if (entry.pending) cancelRequest(entry.id);
  }

  function retain(identity, entry) {
    entries.delete(identity);
    entries.set(identity, entry);
    if (entries.size > maxPages) drop(entries.keys().next().value);
  }

  function remember(identity, data) {
    if (entries.get(identity)?.pending) drop(identity);
    retain(identity, {...entries.get(identity), data, warm:false, pending:false, promise:null});
  }

  function promote(identity) {
    const entry = entries.get(identity);
    if (!entry) return null;
    entry.warm = false;
    retain(identity, entry);
    return entry;
  }

  function fetchPage({tag, page, filters, snapshotId, searchRoute, requestId}, signal, warm = false) {
    const query = new URLSearchParams({
      tag, page:String(page), mode:filters.mode, workType:filters.workType,
      includeAi:String(filters.includeAi), fuzzy:String(filters.fuzzy),
      startDate:filters.startDate || "", endDate:filters.endDate || "", requestId, snapshotId,
    });
    if (searchRoute) {
      query.set("searchSource", searchRoute.searchSource);
      query.set("webSearchRevision", searchRoute.webSearchRevision);
    }
    if (warm) query.set("warm", "1");
    return request("/api/pixiv/search?" + query, {signal}, 90000);
  }

  // Promote before begin() cancels other warm reads. Keep the exact entry
  // until the foreground task runs, even if the warm request settles first.
  function foreground(identity) {
    const prepared = identity && promote(identity);
    return async (query, signal) => {
      if (prepared?.data) return prepared.data;
      if (prepared?.pending) {
        const cancel = () => drop(identity, prepared);
        signal.addEventListener("abort", cancel, {once:true});
        void promoteRequest(prepared.id, signal).catch(() => { /* Original read remains valid. */ });
        try {
          const data = await prepared.promise;
          if (data) return data;
        } catch (error) {
          if (error.timedOut) void cancelRequest(prepared.id);
          if ([400, 401, 403, 429].includes(error.status) ||
              ["verification_required", "authentication_required", "upstream_rate_limit", "search_source"].includes(error.errorKind)) throw error;
        } finally {
          signal.removeEventListener("abort", cancel);
        }
      }
      signal.throwIfAborted();
      signal.addEventListener("abort", () => cancelRequest(query.requestId), {once:true});
      return fetchPage(query, signal);
    };
  }

  function prefetch(identity, query, onReady) {
    return warm(identity, query.requestId, signal => fetchPage(query, signal, true).then(requireCurrentPage), onReady);
  }
  function warm(identity, id, read, onReady) {
    const previous = entries.get(identity);
    if (previous) return previous.pending ? previous.promise : Promise.resolve(previous.data);
    const controller = new AbortController();
    const entry = {id, warm:true, pending:true, controller};
    retain(identity, entry);
    entry.promise = read(controller.signal).then(data => {
      if (controller.signal.aborted || entries.get(identity) !== entry) return null;
      if (data.prefetchSkipped) {
        entries.delete(identity);
        return null;
      }
      entry.data = data;
      entry.pending = false;
      onReady(data, controller.signal);
      return data;
    }).catch(error => {
      if (entries.get(identity) === entry) entries.delete(identity);
      throw error;
    });
    return entry.promise;
  }
  function cancelWarm(keep = null) {
    for (const [identity, entry] of entries) {
      if (identity === keep) continue;
      if (entry.warm) drop(identity);
      else if (!entry.pending) entry.controller?.abort();
    }
  }

  function prune(retained) {
    for (const [identity, entry] of entries) {
      if (!entry.warm && !entry.pending && !retained.has(identity)) drop(identity);
    }
  }

  function warmKeys() {
    return [...entries].filter(([, entry]) => entry.warm).map(([identity]) => identity);
  }

  function clear() {
    for (const identity of entries.keys()) drop(identity);
  }

  return {key, setRevision, requireCurrentPage, remember, promote, warm, foreground, prefetch,
    cancelWarm, prune, warmKeys, cancel:drop, clear, has:identity => entries.has(identity)};
};
