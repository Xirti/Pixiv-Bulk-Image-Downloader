"use strict";

// A desktop close and an update share one preparation. Only its owner can
// release the page, including after a native timeout or failed restart.
globalThis.createDesktopExit = function ({
  selection, downloads, isSearching, cancelSearch, cloud, workspace,
  settings, forms, showDialog, report,
}) {
  let current = null;

  function cancel(owner = current) {
    if (!owner || owner !== current) return;
    current = null;
    document.body.inert = false;
    for (const dialog of owner.pausedDialogs) dialog.inert = false;
    selection.metadataPaused = false;
    if (owner.dialog?.open) owner.dialog.close("cancel");
  }

  function checkActivity(update) {
    if (forms.some(form => form.choosingFolder)) throw Error("请先完成或取消目录选择");
    if (update && (downloads.busy || selection.locked)) throw Error("请等待下载任务完成或中断后再更新");
    if (update && isSearching()) throw Error("请等待当前搜索完成或取消后更新");
    if (cloud.busy) throw Error("请等待收藏或关注操作完成");
  }

  async function waitForSaves(update) {
    // Subscribe before the first await. A form can release its promise while
    // another write is still in flight, including when that write fails.
    const failures = new Map();
    const writes = [
      ["程序设置", () => cloud.settled()],
      [null, () => workspace.waitForSave({retryOnce: !update, requireRead: update})],
      ...Object.entries(settings).map(([label, view]) => [label, () => view.waitForSave()]),
    ];
    const results = await Promise.allSettled(writes.map(async ([, wait]) => wait()));
    for (const [i, result] of results.entries()) {
      if (result.status !== "rejected") continue;
      const label = writes[i][0];
      // A form and the shared preference queue may report the same rejection.
      failures.set(result.reason, label ? `未能确认${label}已保存。` : result.reason.message);
    }
    return failures;
  }

  async function withProgress(owner, work) {
    let timer, progress;
    const cancelled = new Promise(resolve => {
      timer = setTimeout(() => {
        progress = document.querySelector("#desktopSaveProgress");
        owner.dialog = progress;
        progress.addEventListener("close", () => resolve(null), {once:true});
        showDialog(progress);
      }, 400);
    });
    try {
      const result = await Promise.race([work, cancelled]);
      // A dialog closes immediately, but its close event may still be queued.
      return progress && !progress.open ? null : result;
    } finally {
      clearTimeout(timer);
      if (progress?.open) progress.close();
    }
  }

  function confirm(owner, failures) {
    const dialog = document.querySelector("#desktopCloseDialog");
    owner.dialog = dialog;
    document.querySelector("#desktopCloseTitle").textContent = failures.size ? "有改动尚未确认保存" : "要保存对设置的更改吗？";
    document.querySelector("#desktopCloseDescription").textContent = failures.size
      ? `${[...failures.values()].join("")}直接退出可能丢失这些改动。`
      : "直接退出会放弃本次修改。";
    dialog.querySelector('[value="save"]').hidden = Boolean(failures.size);
    dialog.returnValue = "cancel";
    return new Promise(resolve => {
      dialog.addEventListener("close", () => resolve(dialog.returnValue), {once:true});
      showDialog(dialog);
    });
  }

  async function prepare({update = false, requestId = null} = {}) {
    if (current || document.body.inert) throw Error("正在准备退出，请稍候");
    // Open modal dialogs escape body.inert. Pause only those we own and
    // leave the confirmation dialog (opened later) interactive.
    const owner = {requestId, pausedDialogs: document.querySelectorAll("dialog[open]:not([inert])")};
    current = owner;
    document.body.inert = true;
    for (const dialog of owner.pausedDialogs) dialog.inert = true;
    selection.metadataPaused = true;
    try {
      checkActivity(update);
      if (isSearching()) cancelSearch();
      const failures = await (update ? waitForSaves(true) : withProgress(owner, waitForSaves(false)));
      if (failures === null) {
        cancel(owner);
        return null;
      }
      if (owner !== current) throw Error("退出准备已取消，请重试");
      if (update && failures.size) throw failures.keys().next().value;
      if (failures.size || forms.some(form => form.dirty)) {
        if (update) throw Error("请先保存设置改动");
        const choice = await confirm(owner, failures);
        if (owner !== current) return null;
        if (choice === "save" && !failures.size) {
          for (const form of forms) {
            if (!form.dirty) continue;
            const saved = await withProgress(owner, form.saveForExit());
            if (owner !== current) return null;
            if (saved === null) {
              cancel(owner);
              return null;
            }
            if (!saved) throw Error("有设置未保存，请检查设置后重试");
          }
          if (forms.some(form => form.dirty)) throw Error("有设置未保存，请检查设置后重试");
        } else if (choice !== "discard") {
          cancel(owner);
          return null;
        }
      }
      checkActivity(update);
      return owner;
    } catch (error) {
      cancel(owner);
      throw error;
    }
  }

  async function close(requestId = null) {
    try {
      const owner = await prepare({requestId});
      return owner !== null && current === owner;
    } catch (error) {
      report(error.message);
      return false;
    }
  }

  function unavailable(requestId = null) {
    if (current && current.requestId !== requestId) return;
    cancel();
    report("无法确认本机记录是否已保存。请检查后再关闭窗口。");
  }

  return {prepare, cancel, close, unavailable};
};
