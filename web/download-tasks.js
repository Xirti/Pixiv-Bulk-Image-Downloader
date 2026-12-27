// One owner per window for queue identity, recovery and transfer state.
// Page controls and timers belong to the caller. This module never reads the DOM.
globalThis.createDownloadTasks = function ({
  request: fetchJson, workspace, chooseDirect, blocked, onChange, onPublished, onNotice,
}) {
  const DOWNLOAD_CHUNK_ARTWORKS = 20;
  const DOWNLOAD_CHUNK_PAGES = 200;
  const DOWNLOAD_BATCH_IMAGE_PAGES = {safe: 1, normal: 4, fast: 8};
  const pending = new Map();
  // Registered retries live on the queue entries themselves. Only a failed
  // registration or a direct transfer needs a separate per-button retry.
  const unregistered = new Map();
  let active = null;
  let generation = 0;
  let sequence = 0;

  function nextDownloadRequestId() {
    return globalThis.crypto?.randomUUID?.() ||
      `download-${Date.now().toString(36)}-${(++sequence).toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  }

  function owns(task) {
    return task.authorizationRevision === generation;
  }

  function reset() {
    generation++;
    unregistered.clear();
    pending.clear();
  }

  function register(task) {
    if (unregistered.get(task.kind)?.id === task.id) unregistered.delete(task.kind);
    pending.set(task.id, task);
  }

  function restore(tasks, unavailable = []) {
    const previous = new Map(pending);
    pending.clear();
    for (const saved of tasks) {
      const local = previous.get(saved.id) ?? unregistered.get(saved.kind);
      const restored = {revision: 0, ...saved, persisted: true, authorizationRevision: generation};
      // The queue persists the original single-work pages or the verified
      // basket selection, even after completed chunks leave the transfer list.
      restored.signature = retrySignature(restored.kind, restored.taskOptions, restored.selectionKey);
      if (local?.id === saved.id && !local.unavailable && local.remainingChunks.length) {
        const head = saved.remainingChunks[0].requestId;
        // Only an unchanged queue can still be waiting for our local write.
        if (local.persisted && local.revision === restored.revision
            && (local.selectionKey ?? null) === (saved.selectionKey ?? null)
            && (local.pendingEdit || head === (local.pendingCheckpoint || local.remainingChunks[0].requestId))) {
          register(local);
          continue;
        }
        // Use the server's progress even if another window saved several
        // batches. A parameter change replaces the remaining request IDs.
        const offset = restored.completedBatches - local.completedBatches;
        if (local.remainingChunks[offset]?.requestId === head) {
          const {signature, cleanupPending, historyWarning, catalogWarning, stateWarning} = local;
          Object.assign(restored, {signature, cleanupPending, historyWarning, catalogWarning, stateWarning});
        }
      }
      register(restored);
    }
    for (const task of unavailable) {
      forgetTaskRetry(task.id);
      register({...task, unavailable: true, persisted: true, authorizationRevision: generation});
    }
  }

  function planDownloadChunks(groups, maxPages = DOWNLOAD_CHUNK_PAGES) {
    const chunks = [];
    let current = [];
    let pageCount = 0;
    for (const group of groups) {
      for (let offset = 0; offset < group.pages.length;) {
        if (pageCount >= maxPages || current.length >= DOWNLOAD_CHUNK_ARTWORKS) {
          chunks.push({ groups: current, pageCount });
          current = [];
          pageCount = 0;
        }
        const part = { ...group, pages: group.pages.slice(offset, offset + maxPages - pageCount) };
        current.push(part);
        pageCount += part.pages.length;
        offset += part.pages.length;
      }
    }
    if (current.length) chunks.push({ groups: current, pageCount });
    return chunks;
  }

  function single(item, pages, context, options, mode) {
    const maxPages = ["illustration", "manga"].includes(item.workType) ? DOWNLOAD_BATCH_IMAGE_PAGES[mode] : 1;
    const chunks = planDownloadChunks([{id: item.id, pages}], maxPages);
    const body = {id: item.id, pages, ...options, context};
    return prepare(chunks, {endpoint: "/api/pixiv/download", body}, "single");
  }

  function contextKey(context) {
    return `${context?.kind || "tags"}\u0000${context?.value || ""}`;
  }

  function batch(groups, options, mode) {
    const buckets = new Map();
    for (const group of groups) {
      const key = contextKey(group.context);
      if (!buckets.has(key)) buckets.set(key, { context: group.context, groups: [] });
      buckets.get(key).groups.push(group);
    }
    const planned = [...buckets.values()].flatMap(bucket => {
      const chunks = [];
      let images = [];
      const flushImages = () => {
        chunks.push(...planDownloadChunks(images, DOWNLOAD_BATCH_IMAGE_PAGES[mode]));
        images = [];
      };
      for (const {id, pages, workType} of bucket.groups) {
        const group = {id, pages};
        if (["illustration", "manga"].includes(workType)) {
          images.push(group);
        } else {
          flushImages();
          chunks.push(...planDownloadChunks([group]));
        }
      }
      flushImages();
      return chunks.map(chunk => ({...chunk, context: bucket.context}));
    });
    return prepare(planned, options, "batch");
  }

  function selectionKey(groups) {
    const pagesByArtwork = new Map();
    for (const group of groups) {
      if (!pagesByArtwork.has(group.id)) pagesByArtwork.set(group.id, new Set());
      for (const page of group.pages) pagesByArtwork.get(group.id).add(page);
    }
    const sorted = [...pagesByArtwork].sort(([a], [b]) => String(a).localeCompare(String(b)));
    return JSON.stringify(sorted.map(([id, pages]) => ({id, pages: [...pages].sort((a, b) => a - b)})));
  }

  function retrySignature(kind, taskOptions, selection) {
    if (kind === "batch" && !selection) return null;
    const options = kind === "single" ? taskOptions.body : taskOptions;
    const target = kind === "single" ? [options.id, options.pages, contextKey(options.context)] : selection;
    // Restoring a task can reorder JSON fields. Transfer mode and the current
    // naming preset may change, but resuming keeps the original chunks and rule.
    return JSON.stringify([target, options.quality, options.ugoiraFormat, options.saveRoot,
      options.createFolder, options.groupArtworks, options.skipExisting]);
  }

  function prepare(chunks, taskOptions, kind) {
    const selection = kind === "batch" ? selectionKey(chunks.flatMap(chunk => chunk.groups)) : null;
    const signature = retrySignature(kind, taskOptions, selection);
    const origins = new Map();
    if (kind === "batch") {
      for (const chunk of chunks) {
        for (const group of chunk.groups) origins.set(group.id, contextKey(chunk.context));
      }
    }
    for (const task of [...pending.values(), ...unregistered.values()]) {
      if (task.kind !== kind || task.signature !== signature || !task.remainingChunks.length) continue;
      if (kind === "batch" && task.remainingChunks.some(chunk =>
        chunk.groups.some(group => origins.get(group.id) !== contextKey(chunk.context)))) continue;
      return task;
    }
    return {
      id: nextDownloadRequestId(),
      kind,
      chunkPolicy: "animation-artwork-v1",
      taskOptions: JSON.parse(JSON.stringify(taskOptions)),
      signature,
      selectionKey: selection,
      authorizationRevision: generation,
      remainingChunks: chunks.map((chunk) => ({ ...chunk, context: chunk.context || {kind: "tags", value: "原创"}, requestId: nextDownloadRequestId() })),
      savedCount: 0,
      fileCount: 0,
      firstSaved: "",
      cleanupPending: false,
      historyWarning: false,
      catalogWarning: false,
      skippedCount: 0,
      completedBatches: 0,
      totalBatches: chunks.length,
    };
  }

  async function pause(id) {
    const running = active;
    if (!running || !owns(running.task) || running.task.id !== id || running.pauseInFlight) return;
    running.pauseRequested = true;
    if (running.cooldownUntil) { onChange(); return; }
    running.pauseInFlight = true;
    onChange();
    let requestId;
    try {
      // The pause can race the initial POST. Retry until its owner is registered
      // or the local operation ends; never abort the response that confirms the
      // batch was rolled back or successfully published.
      while (active === running && owns(running.task) && running.chunk) {
        requestId = running.chunk.requestId;
        const result = await fetchJson("/api/pixiv/download/cancel", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({requestId}),
        }, 8000);
        if (result.cancelled) { running.pauseSentForId = requestId; return; }
        await new Promise(resolve => setTimeout(resolve, 300));
      }
    } catch (error) {
      // A late cancel failure must not start the next batch while this one
      // is already published and the checkpoint is still being saved.
      if (active === running && owns(running.task) && running.chunk?.requestId === requestId && !running.cooldownUntil) {
        running.pauseRequested = false;
        onNotice(`暂停请求失败：${error.message}。可再次点击暂停。`);
      }
    } finally { running.pauseInFlight = false; onChange(); }
  }

  function forgetTaskRetry(id) {
    const existing = pending.get(id);
    if (existing) delete existing.signature;
    for (const [kind, task] of unregistered) {
      if (task.id === id) unregistered.delete(kind);
    }
  }

  async function writeTaskState(path, payload, timeout = 12000) {
    const authorization = generation;
    const body = JSON.stringify(payload);
    for (let attempt = 0; ; attempt++) {
      try {
        return await fetchJson(path, {method: "POST", headers: {"Content-Type": "application/json"}, body}, timeout);
      } catch (error) {
        if (authorization !== generation || payload.scope !== workspace.scope) throw error;
        // advance_task treats the same revision and request ID as a replay.
        // A lost reply can be recovered without repeating the transfer.
        if (payload.checkpoint && error.timedOut && attempt === 0) continue;
        if (error.taskConflict) {
          forgetTaskRetry(payload.task?.id ?? payload.checkpoint?.id ?? payload.id);
          await workspace.restore();
        }
        throw error;
      }
    }
  }

  // Signatures, warnings and the window generation belong to this UI only.
  function queueRecord(task) {
    const {id, kind, revision, chunkPolicy, taskOptions, remainingChunks, selectionKey,
      completedBatches, totalBatches, savedCount, fileCount, skippedCount, firstSaved, conversionFailure} = task;
    return {id, kind, revision, chunkPolicy, taskOptions, remainingChunks, selectionKey,
      completedBatches, totalBatches, savedCount, fileCount, skippedCount, firstSaved, conversionFailure};
  }

  async function saveDownloadTask(task, expectedTask = null) {
    if (task.transient) return;
    if (!owns(task)) throw new Error("Pixiv 账户状态已变更，请重新读取任务");
    if (!workspace.ready && !task.persisted) throw new Error("本机任务尚未同步，请先重试采集篮同步，再开始下载");
    const scope = workspace.scope;
    const {id, revision, savedCount, fileCount, skippedCount, firstSaved} = task;
    const payload = task.pendingCheckpoint
      ? {scope, checkpoint: {id, revision, requestId: task.pendingCheckpoint,
          progress: {savedCount, fileCount, skippedCount, firstSaved}}}
      : {scope, task: queueRecord(task), updateOnly: Boolean(task.persisted),
          expectedTask: expectedTask ? queueRecord(expectedTask) : undefined};
    const result = await writeTaskState("/api/workspace/task", payload);
    if (!owns(task) || scope !== workspace.scope) throw new Error("Pixiv 账户状态已变更，请重新读取任务");
    task.revision = result.task.revision;
    task.persisted = true;
    delete task.pendingCheckpoint;
    delete task.pendingEdit;
    register(task);
    onChange();
  }

  async function remove(id) {
    const task = pending.get(id);
    if (!task) return;
    // A basket conflict defers workspace reads while the download owns the UI.
    // Its final queue write still uses the registered task's scope and revision.
    const finishing = active?.task === task && owns(task) && task.persisted && !task.remainingChunks.length;
    if (!workspace.ready && !finishing) throw new Error("本机任务尚未同步，请稍后重试");
    const revision = task.revision;
    const scope = workspace.scope;
    const result = await writeTaskState("/api/workspace/task/delete", {id, scope, revision});
    if (!owns(task) || scope !== workspace.scope
        || pending.get(id) !== task || task.revision !== revision) return;
    pending.delete(id);
    forgetTaskRetry(id);
    onChange();
    if (result.pauseWarning) onNotice(result.pauseWarning);
  }

  function savedTaskRequest(task, chunk) {
    return task.kind === "single"
      ? {endpoint: task.taskOptions.endpoint, body: {...task.taskOptions.body, pages: chunk.groups[0].pages}, timeout: 1800000}
      : {endpoint: "/api/pixiv/batch-download", body: {...task.taskOptions, groups: chunk.groups, context: chunk.context}, timeout: 1800000};
  }

  async function adjust(task, quality, ugoiraFormat) {
    if (task.pendingEdit) await saveDownloadTask(task);
    const updated = {...task, taskOptions: structuredClone(task.taskOptions),
      remainingChunks: task.remainingChunks.map(chunk => ({...chunk, requestId: nextDownloadRequestId()}))};
    const options = updated.kind === "single" ? updated.taskOptions.body : updated.taskOptions;
    options.quality = quality;
    options.ugoiraFormat = ugoiraFormat;
    updated.signature = retrySignature(updated.kind, updated.taskOptions, updated.selectionKey);
    delete updated.conversionFailure;
    // Keep the old task and request IDs intact if the write fails.
    await saveDownloadTask(updated, task);
    return updated;
  }

  async function waitForDownloadCooldown(task, seconds) {
    const running = active;
    if (!running || running.task !== task) throw new Error("下载状态已更新，请重新读取任务");
    running.cooldownUntil = performance.now() + seconds * 1000;
    try {
      while (performance.now() < running.cooldownUntil) {
        if (running.pauseRequested) throw paused();
        if (!owns(task)) throw new Error("Pixiv 账户状态已变更，请重新确认下载");
        if (blocked()) throw new Error("Pixiv 要求完成登录或页面验证，请处理后继续任务");
        await new Promise(resolve => setTimeout(resolve, 200));
      }
    } finally { running.cooldownUntil = 0; }
  }

  function filesMatchPages(files, pages) {
    // An animation saved as source has a ZIP and a separate frame manifest.
    return Array.isArray(files) && files.length >= pages && files.length <= pages * 2
      && files.every(path => typeof path === "string" && path.length > 0);
  }

  async function fetchDownloadResult(request, chunk, task) {
    const body = JSON.stringify({ ...request.body, requestId: chunk.requestId,
      ...(task.persisted ? {queueId: task.id, scope: workspace.scope} : {}) });
    let timeoutRetries = 0;
    let cooldownRetries = 0;
    let observeOnly = false;
    while (true) {
      if (!owns(task)) {
        throw new Error("Pixiv 账户状态已变更，下载已中断，请重新发起");
      }
      let data;
      try {
        data = await fetchJson(request.endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json", ...(observeOnly ? {"X-MOKU-Download-Probe": "1"} : {}) },
          body,
        }, request.timeout);
      } catch (error) {
        if (!owns(task)) throw error;
        // A slow local save may outlive the response. Reconnect once using the
        // same identity; the backend returns pending or the completed result.
        if (error.errorKind === "upstream_rate_limit" && cooldownRetries++ < 2) {
          await waitForDownloadCooldown(task, error.retryAfterSeconds);
          if (active.pauseRequested) throw paused();
          continue;
        }
        if (error.timedOut && timeoutRetries++ === 0) {
          if (active.pauseRequested) observeOnly = true;
          continue;
        }
        if (error.taskConflict) {
          forgetTaskRetry(task.id);
          await workspace.restore();
        }
        if (error.requestIdConflict) {
          chunk.requestId = nextDownloadRequestId();
          task.pendingEdit = true;
        }
        throw error;
      }
      if (data.inactive) {
        if (active.pauseRequested) throw paused();
        throw new Error("上一下载尝试已结束，请继续重试此批");
      }
      if (!data.pending) {
        const skipped = data.skippedPages ?? 0;
        const savedPages = chunk.pageCount - skipped;
        if (data.ok === false || data.pages !== chunk.pageCount || !Number.isInteger(skipped) || skipped < 0 || savedPages < 0
            || !filesMatchPages(data.saved, savedPages) || !filesMatchPages(data.skippedFiles ?? [], skipped)) {
          throw new Error("下载回执不完整，请核对文件后重试");
        }
        return data;
      }
      // Once another owner is active, observe its receipt without starting a
      // replacement operation if it fails or finishes cancellation.
      observeOnly = true;
      const delay = Math.max(250, Math.min(3000, Number(data.retryAfterMs) || 1000));
      await new Promise((resolve) => setTimeout(resolve, delay));
    }
  }

  function paused() {
    return Object.assign(new Error("下载已暂停，已完成批次保留"), {paused: true});
  }

  async function migrate(running) {
    const {task} = running;
    running.checking = true;
    onChange();
    while (true) {
      const state = await writeTaskState("/api/workspace/task/migrate", {id: task.id, scope: workspace.scope}, 30000);
      if (!owns(task)) throw new Error("Pixiv 账户状态已变更，请重新确认下载");
      if (state.pending) {
        running.chunk = {requestId: state.requestId};
        if (running.pauseRequested && running.pauseSentForId !== state.requestId) void pause(task.id);
        await new Promise(resolve => setTimeout(resolve, 500));
        continue;
      }
      if (state.removed) {
        pending.delete(task.id);
        throw Object.assign(new Error("任务已移除，列表已更新"), {taskConflict: true});
      }
      // Migration may have discovered that the old basket selection is unverifiable.
      delete task.selectionKey;
      Object.assign(task, state.task);
      task.signature = retrySignature(task.kind, task.taskOptions, task.selectionKey);
      if (task.remainingChunks.length) pending.set(task.id, task);
      else pending.delete(task.id);
      running.checking = false;
      running.chunk = null;
      onChange();
      return;
    }
  }

  async function run(task, reportProgress = () => {}) {
    if (task.unavailable) throw new Error("任务记录不完整，请移除后重新发起下载");
    if (active) throw new Error("已有下载正在运行");
    if (!owns(task)) throw new Error("Pixiv 账户状态已变更，请重新确认下载");
    const running = {task, chunk: null, pauseRequested: false, pauseInFlight: false, startedAt: performance.now()};
    active = running;
    try {
      onChange();
      if (task.persisted && !task.chunkPolicy) {
        await migrate(running);
        if (!task.remainingChunks.length) return;
        if (running.pauseRequested) throw paused();
      }
      if (task.pendingEdit) await saveDownloadTask(task);
      const previousFailure = task.conversionFailure;
      delete task.conversionFailure;
      // The server checks a registered queue's head on every transfer. Only a
      // local edit or an unacknowledged checkpoint needs a write before resume.
      if (!task.transient && (!task.persisted || previousFailure || task.pendingCheckpoint)) {
        try {
          await saveDownloadTask(task);
        } catch (error) {
          if (previousFailure) task.conversionFailure = previousFailure;
          if (!owns(task) || !error.taskCapacity || task.persisted || !await chooseDirect(error)) throw error;
          if (!owns(task)) throw new Error("Pixiv 账户状态已变更，请重新确认下载");
          task.transient = true;
          task.persisted = false;
        }
      }
      while (task.remainingChunks.length) {
        if (running.pauseRequested) throw paused();
        const chunk = task.remainingChunks[0];
        running.chunk = chunk;
        running.startedAt = performance.now();
        reportProgress();
        const request = savedTaskRequest(task, chunk);
        let data;
        try {
          data = await fetchDownloadResult(request, chunk, task);
        } catch (error) {
          if (running.pauseRequested && !error.taskConflict) throw paused();
          throw error;
        }
        if (!owns(task)) throw new Error("Pixiv 账户状态已变更，请重新确认下载");
        running.chunk = null;
        task.savedCount += data.pages;
        task.fileCount += data.saved.length;
        task.firstSaved ||= data.saved[0] || "";
        task.cleanupPending ||= Boolean(data.cleanupPending);
        task.historyWarning ||= Boolean(data.historyWarning);
        task.catalogWarning ||= Boolean(data.catalogWarning);
        task.stateWarning ||= Boolean(data.recoveryWarning);
        task.skippedCount += data.skippedPages || 0;
        task.completedBatches++;
        task.remainingChunks.shift();
        if (task.persisted && task.remainingChunks.length) task.pendingCheckpoint = chunk.requestId;
        onPublished(task);
        if (!task.persisted) continue;
        if (task.remainingChunks.length) {
          await saveDownloadTask(task);
        } else {
          try {
            await remove(task.id);
          } catch {
            // Files are published. A lost reply may hide a completed removal.
            task.stateWarning = true;
            if (owns(task) && !workspace.needsRestore) await workspace.restore();
          }
        }
      }
    } catch (error) {
      if (error.conversionFailure && owns(task)) {
        task.conversionFailure = error.conversionFailure;
        if (task.persisted) {
          task.pendingEdit = true;
          try { await saveDownloadTask(task); }
          catch (reason) {
            if (reason.taskConflict) throw reason;
            task.stateWarning = true;
          }
        }
      }
      if (owns(task) && task.signature && !task.persisted && !error.taskConflict) unregistered.set(task.kind, task);
      throw error;
    } finally {
      active = null;
      if (!task.remainingChunks.length) forgetTaskRetry(task.id);
      onChange();
    }
  }

  return {
    single, batch, selectionKey, run, pause, adjust, remove, owns, restore, reset,
    get: id => pending.get(id),
    get pending() { return [...pending.values()]; },
    get busy() { return Boolean(active); },
    get active() { return active && owns(active.task) ? active : null; },
  };
};
