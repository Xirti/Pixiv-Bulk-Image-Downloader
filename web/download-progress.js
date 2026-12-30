"use strict";

// Single, batch and retry share one lifecycle through the final workspace write.
globalThis.createDownloadProgress = function ({
  downloads, selection, singleLabel, start, finish, record, finishBasket, showTaskDock, dismissTaskDock,
  contextNavigationLocked, resumeSavedTask, adjustSavedTask, esc,
}) {
  const $ = selector => document.querySelector(selector);
  let current = null, pendingTasksMarkup = null;

  function downloadCompletionWarnings(task) {
    return `${task.skippedCount ? `。另有 ${task.skippedCount} 页已存在，已跳过` : ""}${task.cleanupPending ? "。临时文件清理未完成，请检查日志" : ""}${task.historyWarning ? "。文件已保存，但未能写入下载历史" : ""}${task.catalogWarning ? "。未能记录文件位置，下次可能会重复下载" : ""}${task.stateWarning ? "。文件已保存，任务记录未更新" : ""}`;
  }

  function savedDownloadPages(task) {
    // savedCount is the persisted processed-page cursor, including skipped pages.
    return Math.max(0, task.savedCount - task.skippedCount);
  }

  function renderDownloadStatus() {
    const running = downloads.active;
    if (!running) return;
    const elapsed = Math.floor((performance.now() - running.startedAt) / 1000);
    $("#pendingDownloadStatus").textContent = running.pauseRequested
      ? "正在暂停…"
      : running.cooldownUntil ? `Pixiv 限制了请求频率 · 剩余 ${Math.max(0, Math.ceil((running.cooldownUntil - performance.now()) / 1000))} 秒 · 可点击暂停`
      : running.checking ? `正在核对旧任务进度 · 已用 ${elapsed} 秒…`
      : `已处理 ${running.task.savedCount} 张 · ${elapsed} 秒`;
  }

  async function runDownload(task, {resume = false} = {}) {
    if (current || !downloads.owns(task) || downloads.busy || selection.locked) return;
    const operation = {task};
    current = operation;
    operation.done = transfer(task, resume);
    return operation.done;
  }

  // At this point the files are published, but queue removal can still be
  // awaiting its reply and the basket edit may not have been enqueued yet.
  function waitForPublished() {
    if (current && !current.task.remainingChunks.length) return current.done;
  }

  async function transfer(task, resume) {
    const single = !resume && task.kind === "single";
    const button = resume ? null : $(single ? "#download" : "#batchDownload");
    const status = $("#pendingDownloadStatus");
    const title = resume ? "继续下载" : single ? "正在保存" : "批量下载";
    if (button) {
      button.disabled = true;
      button.textContent = single ? "正在保存…" : "准备保存…";
    }
    let timer;
    try {
      start(resume);
      timer = setInterval(renderDownloadStatus, 1000);
      record(task, "running");
      showTaskDock(title, resume ? "正在继续下载…" : "正在准备保存…", 0);
      await downloads.run(task, () => {
        renderDownloadStatus();
        if (button) button.textContent = "正在保存…";
        const progress = task.kind === "batch" && !resume
          ? `已处理 ${task.savedCount} / ${downloadTotalPages(task)} 张`
          : `第 ${task.completedBatches + 1}/${task.totalBatches} 批 · 已保存 ${savedDownloadPages(task)} 页`;
        showTaskDock(title, progress, 0);
      });
      if (!downloads.owns(task)) return;
      const outcome = task.kind === "batch" ? await finishBasket(task) : null;
      const basketWarning = outcome === "unknownPreference" ? "。无法确认自动清空设置，已保留采集篮"
        : outcome === "unknownSelection" ? "。无法确认原任务选中的图片，已保留采集篮" : "";
      if (!downloads.owns(task)) return;
      record(task, "success");
      const saved = savedDownloadPages(task);
      const summary = resume ? `任务完成，已保存 ${saved} 页`
        : single ? `已保存 ${saved} 页，${task.fileCount} 个文件` : `已保存 ${saved} 张图片`;
      const warnings = downloadCompletionWarnings(task) + basketWarning;
      status.textContent = summary + (single && task.firstSaved ? `：${task.firstSaved}` : "") + warnings;
      showTaskDock(resume ? "下载完成" : single ? "保存完成" : "批量下载完成", summary + warnings, task.historyWarning ? 8000 : 3200);
    } catch (error) {
      if (!downloads.owns(task)) return;
      record(task, error.paused ? "paused" : "error");
      const saved = savedDownloadPages(task);
      const reason = error.paused ? `下载已暂停，已保存 ${saved} 页。` : `已保存 ${saved} 页。保存失败：${error.message.replace(/。$/, "")}。`;
      const hint = error.taskConflict ? "请从更新后的任务列表继续。"
        : error.conversionFailure && task.persisted ? `作品 ${error.conversionFailure.artworkId} 转换未完成，可调整参数后继续剩余批次。`
        : resume ? "点「继续」重试未完成的批次。"
        : `再次点击只继续剩余 ${task.remainingChunks.length} 批。`;
      status.textContent = reason + hint;
      showTaskDock(error.paused || resume ? "下载已暂停" : single ? "保存失败" : "批量下载中断", status.textContent, 8000);
    } finally {
      clearInterval(timer);
      if (button) button.textContent = single ? singleLabel() : "下载已勾选图片";
      current = null;
      finish();
    }
  }

  function renderPendingTasks() {
    const holder = $("#pendingDownloads");
    if (!holder) return;
    const runningTask = downloads.active;
    const current = runningTask?.task;
    const visibleTasks = new Map();
    if (current) visibleTasks.set(current.id, current);
    for (const task of downloads.pending) if (task !== current) visibleTasks.set(task.id, task);
    holder.hidden = !visibleTasks.size;
    $("#pendingDownloadSummary").textContent=current
      ? `下载中 · ${current.savedCount} / ${downloadTotalPages(current)} 张`
      : `未完成任务 · ${visibleTasks.size} 项`;
    const locked = contextNavigationLocked() || downloads.busy || selection.locked;
    const markup = [...visibleTasks.values()].map(task => {
      if (task.unavailable) {
        return `<div class="pending-task"><div><b>任务记录不完整 · ${esc(task.id.slice(-8))}</b>
          <small>无法继续，请移除后重新发起下载。已保存的文件会保留。</small></div>
          <button type="button" data-remove-task="${esc(task.id)}" ${locked ? "disabled" : ""}>移除</button></div>`;
      }
      const options = task.kind === "single" ? task.taskOptions.body : task.taskOptions;
      const title = task.kind === "single" ? `作品 ${options.id}` : "采集篮下载";
      const running = current === task;
      return `<div class="pending-task"><div><b>${esc(title)} · ${running ? "下载中 · " : ""}剩余 ${task.remainingChunks.length} 批</b><small>${options.quality === "regular" ? "标准预览" : "原图"} · ${esc(options.ugoiraFormat === "source" ? "源格式" : (options.ugoiraFormat || "source").toUpperCase())} · ${esc(options.saveRoot || "默认下载目录")}</small></div>${task.conversionFailure ? `<button type="button" data-adjust-task="${esc(task.id)}" ${locked ? "disabled" : ""}>调整参数</button>` : ""}${running ? `<button type="button" data-pause-task="${esc(task.id)}" ${runningTask.pauseRequested ? "disabled" : ""}>${runningTask.pauseRequested ? "正在暂停…" : "暂停"}</button>` : `<button type="button" data-resume-task="${esc(task.id)}" ${locked || !task.remainingChunks.length ? "disabled" : ""}>继续</button>`}<button type="button" data-remove-task="${esc(task.id)}" ${locked ? "disabled" : ""}>移除</button></div>`;
    }).join("");
    if (markup === pendingTasksMarkup) return;
    pendingTasksMarkup = markup;
    $("#pendingDownloadList").innerHTML = markup;
    $("#pendingDownloadList").querySelectorAll("[data-resume-task]").forEach(button => {
      button.onclick = () => resumeSavedTask(downloads.get(button.dataset.resumeTask));
    });
    $("#pendingDownloadList").querySelectorAll("[data-adjust-task]").forEach(button => {
      button.onclick = () => adjustSavedTask(downloads.get(button.dataset.adjustTask));
    });
    $("#pendingDownloadList").querySelectorAll("[data-pause-task]").forEach(button => {
      button.onclick = () => downloads.pause(button.dataset.pauseTask);
    });
    $("#pendingDownloadList").querySelectorAll("[data-remove-task]").forEach(button => {
      button.onclick = async () => {
        if (contextNavigationLocked()) return;
        try { await downloads.remove(button.dataset.removeTask); }
        catch (error) { $("#pendingDownloadStatus").textContent = error.message; }
      };
    });
  }

  function resetProgress() {
    dismissTaskDock();
    $("#pendingDownloadStatus").textContent = "";
    downloads.reset();
    renderPendingTasks();
  }

  return {runDownload, waitForPublished, renderDownloadStatus, renderPendingTasks, resetProgress};
};
