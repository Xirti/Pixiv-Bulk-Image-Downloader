// Own local-record synchronization, including unacknowledged edits and account changes.
globalThis.createWorkspaceSync = function ({request, readBasket, applyWorkspace, canRestore, onStatus, onScopeChanged, onRecent = () => {},
  getAuthorizationGeneration = () => null}) {
  const fields = ["context", "resultPage", "archived"];
  const itemFields = ["source", "title", "artist", "pages", "workType", "restriction", "loginOnly", "tags"];

  // Own the mutable fields once. Edits and pending saves can share these snapshots
  // because a subsequent edit always replaces the row.
  function snapshot(row) {
    const id = String(row.id), item = row.item;
    return {
      id, pages: [...row.pages].sort((a, b) => a - b),
      context: {...row.context}, resultPage: row.resultPage || 1, archived: Boolean(row.archived),
      item: {id, source: item.source || "pixiv", title: item.title, artist: item.artist,
        pages: item.pages, workType: item.workType, restriction: item.restriction,
        loginOnly: item.loginOnly === true || undefined, tags: item.tags?.slice()},
    };
  }

  function snapshotMap(rows) {
    const result = new Map();
    for (const row of rows) {
      const saved = snapshot(row);
      result.set(saved.id, saved);
    }
    return result;
  }

  function same(field, left, right) {
    if (left === right) return true;
    if (left == null || right == null) return false;
    if (field === "context") return left.kind === right.kind && left.value === right.value;
    if (Array.isArray(left)) return left.length === right.length && left.every((value, i) => value === right[i]);
    return false;
  }

  let ready = false, loading = false, needsRestore = false;
  let scope = null, revision = 0, epoch = 0, readGeneration = 0, sequence = 0;
  let applying = false, scheduled = false, error = null;
  let pendingBasket = null, recentError = null;
  let recentSequence = 0, recentWriter;
  const pendingRecent = [];
  let tail = Promise.resolve(), lastWrite = null;
  let observed = new Map(), pageChecks = new Map();
  const edits = new Map(), controllers = new Set();
  const notify = () => onStatus({ready, loading, needsRestore, scope, revision, error: error || recentError, basketError:error, recentError});

  async function send(url, options = {}) {
    const controller = new AbortController();
    controllers.add(controller);
    try { return await request(url, {...options, signal: controller.signal}); }
    finally { controllers.delete(controller); }
  }

  function captureEdits(ids) {
    const current = snapshotMap(readBasket(ids));
    for (const id of ids || new Set([...observed.keys(), ...current.keys()])) {
      const before = observed.get(id), after = current.get(id);
      const changedFields = after && fields.filter(key => !same(key, before?.[key], after[key]));
      const changedItem = after && itemFields.filter(key => !same(key, before?.item[key], after.item[key]));
      const pagesChanged = !same("pages", before?.pages, after?.pages);
      if (!pagesChanged && !changedFields?.length && !changedItem?.length) continue;

      const delta = edits.get(id) || {pages: new Map(), fields: new Map(), item: new Map()};
      const number = ++sequence;
      if (!after) {
        // Record the removal now, even if confirmation is still in flight or its reply is lost.
        const disputed = pageChecks.get(id)?.pages || [];
        for (const page of [...before.pages, ...disputed]) delta.pages.set(page, {number, checked: false});
        delta.fields.clear();
        delta.item.clear();
      } else {
        delta.seed = after;
        if (pagesChanged) {
          const removed = new Set(before?.pages);
          for (const page of after.pages) {
            if (!removed.delete(page)) delta.pages.set(page, {number, checked: true});
          }
          for (const page of removed) delta.pages.set(page, {number, checked: false});
        }
        for (const field of changedFields) delta.fields.set(field, {number, value: after[field]});
        for (const field of changedItem) {
          const previous = delta.item.get(field);
          delta.item.set(field, {number, value: after.item[field],
            before: previous ? previous.before : before?.item[field]});
        }
      }
      edits.set(id, delta);
      if (after) observed.set(id, after);
      else observed.delete(id);
    }
    // A full restore can also reorder otherwise identical rows.
    if (!ids) observed = current;
  }

  function mergeEdits(rows) {
    const merged = snapshotMap(rows);
    for (const [id, delta] of edits) {
      let row = merged.get(id);
      const pages = new Set(row?.pages || []);
      for (const [page, action] of delta.pages) {
        if (action.checked) pages.add(page); else pages.delete(page);
      }
      if (!pages.size) { merged.delete(id); continue; }
      const remoteItem = row?.item;
      row ??= snapshot(delta.seed);
      for (const [field, action] of delta.fields) {
        row[field] = field === "context" ? {...action.value} : action.value;
      }
      for (const [field, action] of delta.item) {
        // A title refresh must not roll back another window's page count (or
        // restriction). Keep conflicting remote metadata, but apply our pages.
        if (remoteItem && !same(field, remoteItem[field], action.before) && !same(field, remoteItem[field], action.value)) {
          continue;
        }
        row.item[field] = field === "tags" ? action.value?.slice() : action.value;
      }
      row.pages = [...pages].sort((a, b) => a - b);
      if (row.pages.at(-1) >= row.item.pages) {
        throw new Error("作品的图片张数有变化，已保留你的选择。请打开作品详情，核对后再保存。");
      }
      merged.set(id, row);
    }
    return [...merged.values()];
  }

  function acknowledge(number, basket) {
    if (number === sequence) {
      edits.clear();
      return;
    }
    const saved = new Map(basket.map(row => [row.id, row]));
    for (const [id, delta] of edits) {
      for (const actions of [delta.pages, delta.fields, delta.item]) {
        for (const [key, action] of actions) if (action.number <= number) actions.delete(key);
      }
      // Later edits were made against this successful save, not the older
      // snapshot. Rebase them so a retry does not mistake our own metadata
      // update for a conflicting change from another window.
      for (const [field, action] of delta.item) action.before = saved.get(id)?.item[field];
      if (!delta.pages.size && !delta.fields.size && !delta.item.size) edits.delete(id);
    }
  }

  function reset() {
    epoch++;
    readGeneration++;
    controllers.forEach(controller => controller.abort());
    controllers.clear();
    edits.clear();
    observed.clear();
    pageChecks.clear();
    pendingBasket = null;
    recentError = null;
    pendingRecent.length = 0;
    recentWriter = null;
    recentSequence = 0;
    ready = false;
    loading = true;
    needsRestore = true;
    scope = null;
    revision = 0;
    error = null;
    scheduled = false;
    tail = Promise.resolve();
    lastWrite = null;
    notify();
  }

  function fail(reason, token) {
    if (token !== epoch) return;
    error = reason;
    ready = Boolean(reason.basketCapacity);
    notify();
  }

  async function load(token) {
    if (!canRestore()) {
      needsRestore = true;
      loading = true;
      ready = false;
      notify();
      return false;
    }
    const generation = ++readGeneration, previousScope = scope;
    needsRestore = false;
    loading = true;
    ready = false;
    notify();
    try {
      const data = await send("/api/workspace");
      if (token !== epoch || generation !== readGeneration) return false;
      const authorizationGeneration = getAuthorizationGeneration();
      if ((previousScope !== null && data.scope !== previousScope && data.priorScope !== previousScope)
        || (authorizationGeneration !== null && Number.isInteger(data.authorizationGeneration)
          && data.authorizationGeneration !== authorizationGeneration)) {
        reset();
        const changedEpoch = epoch;
        const rechecked = await onScopeChanged();
        if (changedEpoch !== epoch || ready) return false;
        if (rechecked) return load(changedEpoch);
        loading = false;
        fail(new Error("暂时无法确认 Pixiv 账号，请重试"), changedEpoch);
        return false;
      }
      if (pendingBasket !== null) {
        const original = pendingBasket;
        let committedRevision;
        try {
          committedRevision = await writeBasket(original, data.scope);
        } catch (reason) {
          if (!reason.basketConflict) throw reason;
        }
        if (token !== epoch || generation !== readGeneration) return false;
        pendingBasket = null;
        if (committedRevision !== undefined) acknowledge(original.number, original.basket);
        if (committedRevision > data.revision ||
            (committedRevision === undefined && original.revision === data.revision)) {
          return load(token);
        }
      }
      const basket = mergeEdits(data.basket || []);
      applying = true;
      pageChecks = new Map(Object.entries(data.basketPageChecks || {}));
      applyWorkspace({...data, basket});
      onRecent(data.recent || []);
      observed = snapshotMap(readBasket());
      if (previousScope !== null && previousScope === data.priorScope) {
        for (const {body} of pendingRecent) if (body.scope === previousScope) body.scope = data.scope;
      }
      scope = data.scope;
      revision = data.revision || 0;
      ready = true;
      error = null;
      return true;
    } catch (reason) {
      if (token === epoch && generation === readGeneration) fail(reason, token);
      return false;
    } finally {
      if (token === epoch && generation === readGeneration) {
        applying = false;
        loading = false;
        notify();
      }
    }
  }

  async function writeBasket(attempt, owner) {
    const {basket, revision, requestId} = attempt;
    try {
      const data = await send("/api/workspace/basket", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({basket, revision, requestId, scope: owner})});
      return data.revision;
    } catch (reason) {
      // Only an uncertain outcome needs the exact request replayed on reconnect.
      if (pendingBasket === attempt && (reason.basketCapacity || reason.basketConflict || reason.status === 400)) {
        pendingBasket = null;
      }
      throw reason;
    }
  }

  async function save(token) {
    try {
      if (!ready && !await load(token)) return;
      while (token === epoch && ready && edits.size) {
        const number = sequence;
        // Edits replace whole rows. This save keeps its exact payload for retries.
        const basket = [...observed.values()];
        const requestId = [Date.now().toString(36), number.toString(36),
          Math.random().toString(36).slice(2).padEnd(14, "0")].join("-");
        pendingBasket = {basket, revision, number, requestId};
        const committedRevision = await writeBasket(pendingBasket, scope);
        if (token !== epoch) return;
        revision = committedRevision;
        acknowledge(number, basket);
        pendingBasket = null;
        error = null;
        notify();
      }
    } catch (reason) {
      fail(reason, token);
    }
  }

  function enqueue(operation, {refresh = false, reportFailure = false} = {}) {
    const token = epoch;
    const result = tail.then(() => token === epoch ? operation(token) : false);
    tail = result.catch(reason => {
      if (reportFailure && token === epoch) { recentError = reason; notify(); }
      else fail(reason, token);
    });
    if (!refresh) {
      const write = lastWrite = tail;
      write.then(() => { if (lastWrite === write) lastWrite = null; });
    }
    return reportFailure ? result : tail;
  }

  function changeRecent(change) {
    const authorization = getAuthorizationGeneration();
    return enqueue(async token => {
      // A confirmed Web session may adopt its account scope while this action waits.
      // An actual account switch resets the queue and invalidates its token.
      if (authorization !== getAuthorizationGeneration())
        throw new Error("最近搜索尚未就绪或账号已改变，请重试");
      recentWriter ||= globalThis.crypto?.randomUUID?.() || [Date.now().toString(36), Math.random().toString(36).slice(2).padEnd(14,"0")].join("-");
      pendingRecent.push({authorization, body:{...structuredClone(change), scope, writer:recentWriter, sequence:++recentSequence}});
      await flushRecent(token);
    }, {reportFailure: true});
  }

  async function flushRecent(token) {
    while (token === epoch && pendingRecent.length) {
      const {authorization, body} = pendingRecent[0];
      if (authorization !== getAuthorizationGeneration()) throw new Error("最近搜索的账号已改变，请重新读取");
      if (scope === null) throw new Error("最近搜索尚未就绪，请重新读取");
      body.scope ??= scope;
      if (body.scope !== scope) throw new Error("最近搜索的账号已改变，请重新读取");
      const data = await send("/api/workspace/recent", {method: "POST",
        headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
      if (token !== epoch || authorization !== getAuthorizationGeneration()) return;
      pendingRecent.shift();
      onRecent(data.recent);
    }
    if (token === epoch) { recentError = null; notify(); }
  }

  function scheduleSave() {
    if (scheduled || loading || !edits.size || (!ready && !error)) return tail;
    scheduled = true;
    return enqueue(async token => {
      try { await save(token); }
      finally { if (token === epoch) scheduled = false; }
    });
  }

  async function restoreAndSave(token) {
    if (await load(token) && edits.size) await save(token);
  }

  function restore() { return enqueue(restoreAndSave, {refresh: true}); }

  function retry() {
    const basket = ready ? scheduleSave() : restore();
    if (!recentError && !pendingRecent.length) return basket;
    return enqueue(async token => { if (ready) await flushRecent(token); }, {reportFailure: true}).catch(()=>{});
  }

  return {
    get ready() { return ready; }, get loading() { return loading; }, get scope() { return scope; },
    get needsRestore() { return needsRestore; },
    get active() { return ready || loading || error !== null || edits.size > 0; },
    changed(ids) {
      if (applying) return tail;
      captureEdits(ids);
      return scheduleSave();
    },
    finishBatch(shouldClear, removeDownloaded) {
      // Enter the save queue before the setting resolves. Closing the window
      // must also wait for the save scheduled by the resulting selection edit.
      return enqueue(async token => {
        if (await shouldClear && token === epoch) removeDownloaded();
      });
    },
    pageCheck: id => pageChecks.get(String(id)),
    confirmPages(id, check, pages) {
      return enqueue(async token => {
        if (!ready || pageChecks.get(id) !== check || !observed.has(id)) return;
        await send("/api/workspace/basket/confirm-pages", {method:"POST", headers:{"Content-Type":"application/json"},
          body:JSON.stringify({scope, id, token:check.token, pages})});
        if (token === epoch) await restoreAndSave(token);
      });
    },
    restore, changeRecent, retry,
    reset,
    settled() { return tail; },
    async waitForSave({retryOnce=false,requireRead=true}={}) {
      let current;
      let retried=false;
      do {
        // A plain refresh cannot lose data. Keep waiting for queued mutations,
        // including edits restored from an interrupted write. Updates require both.
        current = requireRead ? tail : lastWrite;
        if (!current) {
          if (!edits.size && !pendingBasket && !pendingRecent.length) break;
          current = tail;
        }
        await current;
        if (current===tail && retryOnce && !retried && ((edits.size && !error?.basketCapacity) || pendingRecent.length)) {
          retried=true;
          await retry();
        }
      } while (current !== tail);
      const unsaved=[];
      if (recentError || pendingRecent.length) unsaved.push("最近搜索");
      if (edits.size || pendingBasket !== null) unsaved.push("采集篮");
      if (unsaved.length || requireRead && error) {
        // Strict callers also use the original cause to report or test a failed save.
        if (requireRead) throw error || recentError || new Error("本机记录尚未保存");
        throw new Error(`未能确认${unsaved.join("和")}已保存到本机。`, {cause:error || recentError});
      }
    },
  };
};
