"use strict";

// Own each choice as one record. Callers receive snapshots, never writable Sets.
globalThis.createSelectionStore = function ({maxPages = 1000, onChange = () => {}} = {}) {
  if (!Number.isSafeInteger(maxPages) || maxPages < 1) throw new Error("Invalid selection limit");
  const records = new Map();
  const metadata = new Map();
  let pageCount = 0;
  let locked = false;
  let metadataPaused = false;
  const idOf = (item) => item?.id == null ? "" : String(item.id);
  const countOf = (item) => Number.isSafeInteger(Number(item?.pages)) && Number(item.pages) > 0 ? Number(item.pages) : null;
  const reject = (reason, additional = 0) => ({accepted: false, reason, additional});
  const snapshot = (row) => row ? {...row, pages: new Set(row.pages), context: {...row.context}} : null;

  function rememberMetadata(item, fresh = false) {
    const id = idOf(item);
    if (!id || countOf(item) === null) return null;
    const previous = metadata.get(id) || records.get(id)?.item;
    // Explicit detail refreshes win; result summaries and captured callbacks don't.
    const latest = fresh || !previous || (!previous.pageImages && item.pageImages) ? item : previous;
    metadata.delete(id);
    metadata.set(id, latest);
    for (const key of metadata.keys()) {
      if (metadata.size <= maxPages + 32) break;
      if (!records.has(key)) metadata.delete(key);
    }
    return latest;
  }

  function commit(id, item, pages, origin) {
    const previous = records.get(id);
    pageCount += pages.size - (previous?.pages.size || 0);
    if (!pages.size) { records.delete(id); return; }
    records.set(id, {
      id, item, pages,
      context: {...(previous?.context || origin?.context || {kind: "tags", value: "原创"})},
      resultPage: previous?.resultPage || origin?.resultPage || 1,
      archived: previous?.archived || false,
    });
  }

  function remove(ids, forced = false) {
    if (locked && !forced) return reject("locked");
    const removed = [];
    for (const raw of ids) {
      const id = String(raw), row = records.get(id);
      if (!row) continue;
      pageCount -= row.pages.size;
      records.delete(id);
      if (forced) metadata.delete(id);
      removed.push(id);
    }
    if (removed.length) onChange(removed);
    return {accepted: true, count: removed.length};
  }

  function remember(item) {
    if (metadataPaused) return false;
    const latest = rememberMetadata(item, true);
    if (!latest) return false;
    const id = String(latest.id), row = records.get(id), count = Number(latest.pages);
    if (!row) return false;
    commit(id, latest, new Set([...row.pages].filter(page => page < count)), row);
    return true;
  }

  return {
    get size() { return records.size; },
    get pageCount() { return pageCount; },
    get locked() { return locked; },
    get metadataPaused() { return metadataPaused; },
    set metadataPaused(value) { metadataPaused = Boolean(value); },
    get archivedCount() { return [...records.values()].filter(row => row.archived).length; },
    setLocked(value) { locked = Boolean(value); },
    has(id) { return records.has(String(id)); },
    pageCountFor(id) { return records.get(String(id))?.pages.size || 0; },
    selectedPages(id, limit) {
      const pages = records.get(String(id))?.pages;
      return pages ? [...pages].filter(page => page < limit).sort((a, b) => a - b) : [];
    },
    downloadGroups() {
      return Array.from(records.values(), ({id, item, pages, context}) => ({
        id, workType: item.workType, context: {...context}, pages: [...pages].sort((a, b) => a - b),
      }));
    },
    isPageSelected(id, page) { return records.get(String(id))?.pages.has(page) || false; },
    get(id) { return snapshot(records.get(String(id))); },
    item(id) { return records.get(String(id))?.item; },
    *items() { for (const row of records.values()) yield row.item; },
    unarchivedBefore(context, firstPage) {
      const ids = [];
      if (firstPage <= 1) return ids;
      for (const row of records.values()) {
        if (!row.archived && row.resultPage < firstPage
            && row.context.kind === context.kind && row.context.value === context.value) {
          ids.push(row.id);
        }
      }
      return ids;
    },
    snapshot(ids) {
      if (!ids) return Array.from(records.values(), snapshot);
      return ids.map(id => snapshot(records.get(id))).filter(Boolean);
    },
    choose(items, origin, {fill = false} = {}) {
      if (locked) return reject("locked");
      const plan = new Map();
      for (const item of items) {
        const id = idOf(item), count = countOf(item);
        if (!id || count === null) return reject("pages");
        const latest = metadata.get(id) || records.get(id)?.item;
        const chosen = !latest || (!latest.pageImages && item.pageImages) ? item : latest;
        plan.set(id, {item: chosen, count: countOf(chosen)});
      }
      let additional = 0;
      for (const [id, {count}] of plan) {
        const old = records.get(id);
        const validCount = old ? [...old.pages].filter(page => page < count).length : 0;
        additional += (fill || !old ? count : validCount) - (old?.pages.size || 0);
      }
      if (pageCount + additional > maxPages) return reject("capacity", additional);
      for (const [id, {item, count}] of plan) {
        const old = records.get(id);
        const pages = !fill && old ? new Set([...old.pages].filter(page => page < count)) : new Set(Array.from({length: count}, (_, page) => page));
        commit(id, rememberMetadata(item, true), pages, origin);
      }
      if (plan.size) onChange([...plan.keys()]);
      return {accepted: true, count: plan.size};
    },
    setPage(item, page, checked, origin) {
      if (locked) return reject("locked");
      const latest = typeof item === "object" ? rememberMetadata(item) : metadata.get(String(item)) || records.get(String(item))?.item;
      const id = idOf(latest), count = countOf(latest);
      if (!id || count === null || !Number.isInteger(page) || page < 0 || page >= count) return reject("pages");
      const previous = records.get(id);
      if (checked && !previous?.pages.has(page) && pageCount >= maxPages) return reject("capacity", 1);
      const pages = new Set([...(previous?.pages || [])].filter(value => value < count));
      if (checked) pages.add(page); else pages.delete(page);
      commit(id, latest, pages, origin);
      onChange([id]);
      return {accepted: true};
    },
    remove(ids) { return remove(ids); },
    // Completion owns the download lock. A resumed task may cover only part
    // of today's basket, including just a few pages of a selected work.
    removeDownloaded(groups) {
      const before = pageCount, changed = new Set();
      for (const {id, pages} of groups) {
        const row = records.get(String(id));
        if (!row) continue;
        for (const page of pages) {
          if (row.pages.delete(page)) { pageCount--; changed.add(row.id); }
        }
        if (!row.pages.size) records.delete(row.id);
      }
      if (changed.size) onChange([...changed]);
      return before - pageCount;
    },
    // Revocation must clear old-account choices even while a download is locked.
    revoke(ids = records.keys()) {
      const result = remove(ids, true);
      metadata.clear();
      return result;
    },
    clear() { return remove(records.keys()); },
    archive(ids) {
      if (locked) return reject("locked");
      const changed = [];
      for (const id of ids) {
        const row = records.get(String(id));
        if (row && !row.archived) {
          row.archived = true;
          changed.push(row.id);
        }
      }
      if (changed.length) onChange(changed);
      return {accepted: true, count: changed.length};
    },
    remember(item) {
      if (!remember(item)) return false;
      onChange([idOf(item)]);
      return true;
    },
    rememberMany(items) {
      const changed = [];
      for (const item of items) if (remember(item)) changed.push(idOf(item));
      if (changed.length) onChange(changed);
      return changed.length;
    },
    restore(rows, {allowOverflow = false} = {}) {
      if (locked || !Array.isArray(rows)) return reject("locked");
      const plan = new Map();
      let total = 0;
      for (const row of rows) {
        const id = idOf(row.item), count = countOf(row.item);
        const pages = new Set(row.pages);
        if (!id || count === null || plan.has(id) || !pages.size || [...pages].some(page => !Number.isInteger(page) || page < 0 || page >= count)) return reject("pages");
        total += pages.size;
        plan.set(id, {...row, id, pages, context: {...row.context}});
      }
      if (total > maxPages && !allowOverflow) return reject("capacity");
      records.clear();
      metadata.clear();
      for (const [id, row] of plan) records.set(id, row);
      for (const row of plan.values()) rememberMetadata(row.item, true);
      pageCount = total;
      onChange();
      return {accepted: true};
    },
  };
};
