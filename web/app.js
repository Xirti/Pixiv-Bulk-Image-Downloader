let items = [];
const ARTWORK_DETAIL_TIMEOUT_MS = 60000;
const normalDetail = {item: null, context: null, artworkId: null, pageOffset: 0, loadedAt: 0, needsRender: false, controller: null};
let deferredDetail = null;
const basketDetail = {...normalDetail, originWorkspace: null};
let currentPage = 1;
let pageNumbers = [1];
let firstAvailablePage = 1;
let preloadedThrough = 1;
let searchHasMore = false;
let searchOrderingPending = false;
let activeTagQuery = "猫耳";
let activeSearchSnapshotId = null;
let searchRequestSequence = 0;
let searchGeneration = 0;
let lastPageInteraction = performance.now();
const requestPolicy = createRequestPolicy({
  request: (...args) => fetchJson(...args),
  cancelPrefetch: cancelSearchPrefetch,
  resumePrefetch: () => scheduleSearchPrefetch(activeTagQuery, currentPage, activeSearchFilters, searchGeneration),
});
let animationFormats = {gif: true, mp4: null};
// Classic scripts share these entry points with the preview cache and page controllers.
var {fetchJson, fetchBytes, notifySearchCancellation, waitForPromiseOrAbort} = createRequestClient({
  onReady({version, animationFormats: formats}) {
    $("#appVersion").textContent = `MOKU · v${version}`;
    if (formats) animationFormats = formats;
  },
  currentPolicyRead: requestPolicy.currentPolicyRead,
  onError: requestPolicy.noteError,
  startArtworkRead() {
    const id = nextSearchRequestId();
    cancelSearchPrefetch();
    return id;
  },
});
let viewGeneration = 0;
let pendingNavigationPage = null;
let activeSearchContext = { kind: "tags", value: "猫耳" };
let activeSearchFilters = { mode: "safe", workType: "all", includeAi: false, fuzzy: false, startDate: "", endDate: "" };
let batchCandidateItems = [];
let basketReturnMode = "summary";
let basketArtworkOffset = 0;
let viewerPageOffset = 0;
let paginationDockFrame = null;
let searchPending = false;
let detachedSearchKey = null;
let pageRefreshPending = false;
let navigationRevision = 0;
let pageRefreshController = null;
let resultSelectionEnabled = false;
let detailDownloadProgress = null;
let batchDownloadProgress = null;
let batchDraftId = 0;
let activeWorkspace = null;
let accountOrigin = false;
let renderedAuthorWorks = null;
let contextReturns = {};
let workspaceReturn = null;
let lastKnownLoggedIn = null;
let lastKnownAuthState = "unauthenticated";
let lastKnownAuthorizationGeneration = null;
let lastKnownBrowsingGeneration = null;
let lastKnownBrowsingPolicyStatus = "ready";
let authStatusGeneration = 0;
let appConnection = null;
let loginMethod = "app";
let authActionBusy = false;
let webLoginConfirmationPending = false;
let authMethodConfirmation = null;
let authMethodNeedsRepair = false;
let appConnectionTimer = null;
let appConnectionRevision = 0;
let appConnectionBusy = false;
let pendingTasksMarkup = null;
let savedRecentSearches = [];
const batchCandidateContextByArtwork = new Map();
const batchCandidateResultPageByArtwork = new Map();
const MAX_SELECTED_PAGES = 1000;
const DETAIL_PAGE_WINDOW = 48;
const DETAIL_REFRESH_COOLDOWN_MS = 30000;
const BASKET_ARTWORK_WINDOW = 120;
const VIEWER_PAGE_WINDOW = 80;
const SEARCH_KEEP_BEHIND = 6;
const selection = createSelectionStore({maxPages: MAX_SELECTED_PAGES, onChange: () => workspaceSync.changed()});
const galleryPreviewCache = createPreviewImageCache({reuseDetached:true});
const basketPreviewCache = createPreviewImageCache({retainUnused:true,maxImages:240,priority:2});
const searchPageCache = createSearchPageCache({cancelRequest:notifySearchCancellation});
const artistLoads = createArtistLoads(waitForPromiseOrAbort);
const searchLifecycle = createSearchLifecycle({
  cancelRequest: notifySearchCancellation,
  pages: searchPageCache,
});
const detailRefreshes = new Map();
const detailRefreshAttempts = new Map();
const staleBasketPreviewIds = new Set();
let basketThumbnailObserver = null;
let basketCardSizeObserver = null;
const basketThumbnailControllers = new Set();
let basketThumbnailQueue = [];
let basketThumbnailWindow = 0;
const detailImageIdleTimers = new Map();
let pendingViewerDetail = null;
let pageHistory = null;
let navigationRecordFrame = null, navigationRecordTimer = null;
let searchSurface = "home";
let searchLoadedAt = 0;

const $ = (selector) => document.querySelector(selector);
const windowControls = $("#windowControls");
const openDialogs = [];
let windowStateTimer = null;
let windowActionRevision = 0;

function showAppDialog(modal) {
  if (modal.open) return;
  modal.showModal();
  openDialogs.push(modal);
}

function syncWindowState(state) {
  document.documentElement.classList.toggle("window-maximized", state.maximized);
  if (state.maximized) delete document.documentElement.dataset.windowResize;
  const button = $("#windowMaximize");
  button.dataset.maximized = String(state.maximized);
  const label = state.maximized ? "还原窗口" : "最大化窗口";
  button.setAttribute("aria-label", label);
  button.title = label;
}

async function performWindowAction(action) {
  const revision = ++windowActionRevision;
  try {
    const state = await window.pywebview.api.window_action(action);
    if (!state.ok) throw new Error(state.error || "窗口操作失败，请重试");
    if (revision === windowActionRevision && action !== "close") syncWindowState(state);
  } catch (error) {
    if (revision === windowActionRevision) announceToast(error.message);
  }
}

function bindWindowControls() {
  if (!window.pywebview?.api?.window_action) return;
  document.documentElement.classList.add("desktop-window");
  windowControls.hidden = false;
  void performWindowAction("state");
  schedulePaginationDockUpdate();
}

windowControls.querySelectorAll("[data-window-action]").forEach(button => {
  button.onclick = () => {
    const modal = openDialogs.at(-1);
    if (button.dataset.windowAction === "close" && modal?.open) modal.close();
    else void performWindowAction(button.dataset.windowAction);
  };
});

function windowResizeEdge(event) {
  if (windowControls.hidden || document.documentElement.classList.contains("window-maximized")) return "";
  const vertical = event.clientY < 5 ? "top" : event.clientY >= innerHeight - 5 ? "bottom" : "";
  const horizontal = event.clientX < 5 ? "left" : event.clientX >= innerWidth - 5 ? "right" : "";
  return [vertical, horizontal].filter(Boolean).join("-");
}
document.addEventListener("mousemove", event => {
  const edge = windowResizeEdge(event), html = document.documentElement;
  if (edge) {
    if (html.dataset.windowResize !== edge) html.dataset.windowResize = edge;
  } else delete html.dataset.windowResize;
});
document.addEventListener("mousedown", event => {
  const edge = windowResizeEdge(event);
  if (event.button !== 0 || !edge) return;
  event.preventDefault();
  event.stopImmediatePropagation();
  void performWindowAction(`resize-${edge}`);
}, true);
document.addEventListener("mouseleave", () => { delete document.documentElement.dataset.windowResize; });
window.addEventListener("blur", () => { delete document.documentElement.dataset.windowResize; });
document.querySelectorAll(".app-header, .viewer-bar, .workspace-bar").forEach(header => {
  const draggable = event => !windowControls.hidden
    && !event.target.closest("button, a, input, select, textarea, label, [contenteditable]");
  header.addEventListener("mousedown", event => {
    if (event.button === 0 && event.detail === 1 && draggable(event)) {
      event.preventDefault();
      void performWindowAction("drag");
    }
  });
  header.addEventListener("dblclick", event => {
    if (event.button === 0 && draggable(event)) void performWindowAction("toggle-maximize");
  });
});
window.addEventListener("pywebviewready", bindWindowControls);
window.addEventListener("resize", () => {
  clearTimeout(windowStateTimer);
  windowStateTimer = setTimeout(() => {
    if (!windowControls.hidden) void performWindowAction("state");
  }, 100);
});
const grid = $("#grid");
const gallery = $("#gallery");
const searchButton = $("#searchSubmit");
const cancelSearchButton = $("#cancelSearch");
document.documentElement.classList.add("conservative");

const searchInput = $("#tag");
const searchKind = $("#searchKind");
// A dropdown choice survives replacing the whole input. A prefix typed in
// tag mode applies only to that query.
let chosenSearchKind = "tags";
const searchPrefixPattern = /^\s*(pid|uid|author)\s*[:：]\s*/i;
const searchPlaceholders = {
  tags: "标签用 ; 分隔",
  pid: "输入作品 ID",
  uid: "输入画师 ID",
  author: "输入画师名称",
};

function syncSearchKind(choice = "tags") {
  const match = searchInput.value.match(searchPrefixPattern);
  const kind = match ? match[1].toLowerCase() : choice;
  chosenSearchKind = kind === choice ? choice : "tags";
  if (searchKind.value !== kind) {
    searchKind.value = kind;
    searchKind.dispatchEvent(new Event("input", {bubbles: true}));
  }
  syncHomeSortControl();
  searchInput.placeholder = searchPlaceholders[kind];
}

function searchQueryFromForm() {
  const text = searchInput.value.trim();
  if (searchKind.value === "tags" || searchPrefixPattern.test(text)) return text;
  return `${searchKind.value}:${text}`;
}

searchKind.onchange = () => {
  const match = searchInput.value.match(searchPrefixPattern);
  const text = match ? searchInput.value.slice(match[0].length) : searchInput.value;
  const prefix = searchKind.value === "tags" ? "" : `${searchKind.value}:`;
  searchInput.value = prefix + text;
  syncSearchKind(searchKind.value);
  searchInput.focus();
  searchInput.setSelectionRange(prefix.length, searchInput.value.length);
};
searchInput.addEventListener("input", event => { if (!event.isComposing) syncSearchKind(chosenSearchKind); });
searchInput.addEventListener("compositionend", () => syncSearchKind(chosenSearchKind));
syncSearchKind();

function readSearchFilters() {
  return {
    mode: $("#safety").value || "safe",
    workType: $("#workType").value || "all",
    includeAi: Boolean($("#includeAi").checked),
    fuzzy: Boolean($("#fuzzySearch")?.checked),
    ...publicationDateBounds($("#datePreset").value, $("#startDate").value, $("#endDate").value),
  };
}

function publicationDateBounds(preset, startDate = "", endDate = "", now = new Date()) {
  if (preset === "custom") return { startDate, endDate };
  if (!["1", "7", "30"].includes(preset)) return { startDate: "", endDate: "" };
  const day = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Tokyo", year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(now);
  const part = (type) => day.find((row) => row.type === type).value;
  const end = `${part("year")}-${part("month")}-${part("day")}`;
  const start = new Date(`${end}T00:00:00Z`);
  start.setUTCDate(start.getUTCDate() - Number(preset) + 1);
  return { startDate: start.toISOString().slice(0, 10), endDate: end };
}

function syncDateInputs() {
  const custom = $("#datePreset").value === "custom";
  $("#customDates").hidden = !custom;
  for (const input of [$("#startDate"), $("#endDate")]) {
    input.disabled = !custom;
    input.required = custom;
  }
  const start = $("#startDate").value;
  const end = $("#endDate").value;
  $("#endDate").setCustomValidity(custom && start && end && start > end ? "结束日期不能早于开始日期" : "");
}

$("#datePreset").onchange = syncDateInputs;
$("#startDate").oninput = syncDateInputs;
$("#endDate").oninput = syncDateInputs;
syncDateInputs();

function readRecentSearches() {
  return savedRecentSearches.slice(0, 8);
}
function rememberSearch(tag, filters) {
  const {order,popularityIndex,...criteria}=filters;
  const authorization = lastKnownAuthorizationGeneration;
  void workspaceSync.changeRecent({search:{tag, filters:criteria}}).catch(error => {
    console.warn("Recent search could not be saved", error);
    if (authorization === lastKnownAuthorizationGeneration) {
      $("#recentSearches").title = "最近搜索暂未保存，重开窗口后可能丢失";
    }
  });
}

function restoreSearch(row) {
  if (contextNavigationLocked() || selection.locked) return;
  const filters = row.filters;
  $("#tag").value = row.tag;
  syncSearchKind();
  $("#safety").value = lastKnownLoggedIn === true ? filters.mode : "safe";
  $("#workType").value = filters.workType;
  $("#includeAi").checked = Boolean(filters.includeAi);
  $("#fuzzySearch").checked = Boolean(filters.fuzzy);
  $("#datePreset").value = filters.startDate ? "custom" : "all";
  $("#startDate").value = filters.startDate || "";
  $("#endDate").value = filters.endDate || "";
  syncDateInputs();
  $("#searchForm").requestSubmit();
}

function recentSearchLabel(row, rows) {
  const same = rows.filter(other => other.tag === row.tag);
  if (same.length < 2) return row.tag;
  const filters = row.filters;
  const differs = key => same.some(other => other.filters[key] !== filters[key]);
  const parts = [row.tag];
  if (differs("workType")) parts.push({all:"全部类型", illustration:"插画", manga:"漫画", ugoira:"动图"}[filters.workType]);
  if (differs("mode")) parts.push({safe:"全年龄", r18:"R-18", r18g:"R-18G", all:"全部范围"}[filters.mode]);
  if (differs("includeAi")) parts.push(filters.includeAi ? "含 AI" : "不含 AI");
  if (differs("fuzzy")) parts.push(filters.fuzzy ? "模糊" : "精确");
  if (differs("startDate") || differs("endDate")) {
    parts.push(filters.startDate ? [filters.startDate, filters.endDate].join(" 至 ") : "不限时间");
  }
  return parts.join(" · ");
}

function renderRecentSearches() {
  const holder = $("#recentSearches");
  if (!holder) return;
  const rows = readRecentSearches();
  holder.hidden = !rows.length;
  holder.innerHTML = '<span class="recent-search-heading"><span>最近搜索</span><button type="button" class="recent-search-clear" data-recent-clear title="清空最近搜索" aria-label="清空最近搜索"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 10v7m4-7v7"/></svg></button></span>' + rows.map((row, index) => {
    const label = recentSearchLabel(row, rows);
    return `<span class="recent-search-chip"><button type="button" data-recent-search="${index}" title="${esc(label)}"><span class="recent-search-label">${esc(label)}</span></button><button type="button" class="recent-search-remove" data-recent-remove="${index}" aria-label="删除最近搜索：${esc(label)}" title="删除">×</button></span>`;
  }).join("");
  async function removeRecent(button, ids, clear) {
    const authorization = lastKnownAuthorizationGeneration;
    button.disabled = true;
    try {
      await workspaceSync.changeRecent({action:clear ? "clear" : "remove", ids});
    } catch (error) {
      button.disabled = false;
      if (authorization === lastKnownAuthorizationGeneration) {
        announceToast(`${clear ? "清空" : "删除"}最近搜索失败：${error.message}`);
      }
    }
  }
  const clear = holder.querySelector("[data-recent-clear]");
  clear.onclick = () => rows.length ? removeRecent(clear, rows.map(row => row.id), true) : undefined;
  holder.querySelectorAll("[data-recent-search]").forEach(button => {
    button.onclick = () => restoreSearch(rows[Number(button.dataset.recentSearch)]);
  });
  holder.querySelectorAll("[data-recent-remove]").forEach(button => {
    button.onclick = event => {
      event.stopPropagation();
      return removeRecent(button, [rows[Number(button.dataset.recentRemove)].id], false);
    };
  });
}

const esc = (value) => String(value).replace(
  /[&<>"']/g,
  (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char],
);
const historyView = createDownloadHistoryView({
  fetchJson: (url, options) => fetchJson(url, options), showDialog: showAppDialog,
});

const workspaceSync = createWorkspaceSync({
  request: (url, options) => fetchJson(url, options),
  getAuthorizationGeneration: () => lastKnownAuthorizationGeneration,
  readBasket: () => selection.snapshot(),
  canRestore: () => !selection.locked,
  onRecent: rows => {
    savedRecentSearches = rows;
    $("#recentSearches").title = "";
    renderRecentSearches();
  },
  applyWorkspace: data => {
    restoreBasketView(data.basket);
    downloads.restore(data.tasks || [], data.unavailableTasks);
    updateSelectionBar();
    renderPendingTasks();
    if (selectedPageCount() > MAX_SELECTED_PAGES) {
      showTaskDock("采集篮选择已保留", `当前 ${selectedPageCount()} 张，请减少至 ${MAX_SELECTED_PAGES} 张以内再保存或批量下载。`, 8000);
    } else if (data.unavailableTasks?.length) {
      showTaskDock("部分任务无法继续", `${data.unavailableTasks.length} 项任务记录不完整，可在下载页查看。已保存的文件不受影响。`, 8000);
    } else if (downloads.pending.length) showTaskDock("有未完成的下载", `${downloads.pending.length} 项任务已暂停，可在下载页继续。`, 8000);
  },
  onStatus: state => {
    $("#workspaceNotice").hidden = !state.basketError || state.basketError===dismissedWorkspaceError;
    workspaceNoticeError=state.basketError;
    $("#workspaceNoticeText").textContent = state.basketError?.basketCapacity
      ? "采集篮超过容量，当前选择仍保留在窗口中。" : "本机采集篮暂未同步。";
    $("#recentSearchStatus").textContent=state.recentError ? "最近搜索暂未保存" : "";
    $("#recentSearchRetry").disabled=state.loading;
    syncSearchScopedControls();
    if (!state.loading) resumeUnlockedSearch();
    if (state.ready && !state.loading) scheduleSearchPrefetch(activeTagQuery, currentPage, activeSearchFilters, searchGeneration);
  },
  onScopeChanged: () => {
    handleAuthorizationLoss("Pixiv 账户状态已变更");
    return syncAuthStatus();
  },
});

const downloads = createDownloadTasks({
  request: (url, options, timeout) => fetchJson(url, options, timeout),
  workspace: workspaceSync,
  blocked: () => Boolean(requestPolicy.blockedKind),
  chooseDirect: chooseDirectDownload,
  onChange() {
    renderPendingTasks();
    renderDownloadStatus();
  },
  onPublished(task) {
    historyView.refresh();
    dispatchEvent(new Event("moku-download-history-changed"));
    updateDetailDownloadProgress(task, "running");
  },
  onNotice: announceToast,
});

let workspaceNoticeError=null, dismissedWorkspaceError=null;
$("#workspaceRetry").onclick = () => workspaceSync.retry();
$("#recentSearchRetry").onclick = () => workspaceSync.retry();
$("#workspaceNoticeDismiss").onclick=()=>{
  dismissedWorkspaceError=workspaceNoticeError;
  $("#workspaceNotice").hidden=true;
};

function restoreWorkspace() { return workspaceSync.restore(); }

function restoreBasketView(rows) {
  // Disk records contain durable metadata, not preview URLs. Keep previews
  // already loaded by this account. Selection-only restores keep the deck;
  // changed metadata must also reach the visible fields and page controls.
  const previewItems = new Map([...items, ...batchCandidateItems, ...selection.snapshot().map(row => row.item),
    normalDetail.item, basketDetail.item].filter(Boolean).map(item => [String(item.id), item]));
  const restored = rows.map(row => ({...row, item: {...previewItems.get(String(row.id)), ...row.item}}));
  if (!selection.restore(restored, {allowOverflow: true}).accepted) throw new Error("采集篮记录不完整");
  const records = new Map(selection.snapshot().map(row => [row.id, row]));
  const changedDetailIds = new Set();
  const latestItem = item => item ? records.get(String(item.id))?.item || item : null;
  for (const row of records.values()) {
    const preview = previewItems.get(row.id);
    const audienceChanged = Boolean(preview?.loginOnly) !== Boolean(row.item.loginOnly);
    if (["title", "artist", "pages", "workType", "restriction", "tags"].some(
      field => JSON.stringify(preview?.[field]) !== JSON.stringify(row.item[field]),
    ) || audienceChanged) changedDetailIds.add(row.id);
    if (!preview?.pageImages || preview.pages !== row.item.pages || preview.workType !== row.item.workType
      || preview.restriction !== row.item.restriction || audienceChanged) {
      staleBasketPreviewIds.add(row.id);
    }
  }
  normalDetail.item = latestItem(normalDetail.item);
  basketDetail.item = latestItem(basketDetail.item);
  const changed = item => item && changedDetailIds.has(String(item.id));
  normalDetail.needsRender ||= Boolean(changed(normalDetail.item));
  if (normalDetail.item) bindCollectionPageInputs($("#collectionPages"), normalDetail.item);
  if (!basketPageOpen()) {
    if (changed(normalDetail.item)) refreshDetailControls(normalDetail.item, false);
  } else {
    const candidates = new Map(batchCandidateItems.map(item => [String(item.id), item]));
    for (const row of records.values()) {
      candidates.set(row.id, row.item);
      batchCandidateContextByArtwork.set(row.id, {...row.context});
      batchCandidateResultPageByArtwork.set(row.id, row.resultPage);
    }
    batchCandidateItems = [...candidates.values()];
    if (basketReturnMode === "picker") openBasketArtworkPicker();
    else {
      if (changed(basketDetail.item)) refreshDetailControls(basketDetail.item, true);
      else if (basketDetail.item) bindCollectionPageInputs($("#basketPages"), basketDetail.item);
      if (basketDetail.item && records.has(String(basketDetail.item.id))) {
        basketDetail.context = {...records.get(String(basketDetail.item.id)).context};
      }
      syncBasketHeader();
      syncBasketArtworkMeta();
    }
  }
  const visibleDetail = basketPageOpen() ? (basketReturnMode === "detail" ? basketDetail.item : null)
    : ((activeWorkspace === "download" || !$("#allViewer").hidden) ? normalDetail.item : null);
  if (changed(visibleDetail) && visibleDetail.source === "pixiv" && staleBasketPreviewIds.has(String(visibleDetail.id))) {
    detailRefreshAttempts.delete(String(visibleDetail.id));
    void refreshArtworkPreview(visibleDetail.id);
  }
}

async function restoreWorkspaceWhenUnlocked() {
  if (workspaceSync.needsRestore && !selection.locked) await workspaceSync.restore();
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

// Change only the failed/remaining work. Completed files and counters stay put.
function adjustSavedTask(task) {
  if (!task?.conversionFailure || contextNavigationLocked() || downloads.busy || selection.locked || !workspaceSync.ready) return;
  let modal = $("#adjustTaskDialog");
  if (!modal) {
    modal = document.createElement("dialog");
    modal.id = "adjustTaskDialog";
    modal.className = "capacity-dialog";
    modal.innerHTML = `<h2>调整剩余任务</h2><p>已完成的文件保留，仅修改剩余批次的清晰度和动图格式。</p>
      <label>清晰度<select id="adjustTaskQuality"><option value="original">原图（原始分辨率）</option><option value="regular">标准（缩小预览；动图 600px）</option></select></label>
      <label>动图格式<select id="adjustTaskFormat"></select></label><p id="adjustTaskStatus" role="status"></p>
      <div class="dialog-actions"><button id="adjustTaskConfirm" type="button">应用并继续</button><button id="adjustTaskCancel" type="button">取消</button></div>`;
    document.body.append(modal);
  }
  const expectedRevision = task.revision;
  const options = task.kind === "single" ? task.taskOptions.body : task.taskOptions;
  $("#adjustTaskQuality").value = options.quality;
  $("#adjustTaskFormat").innerHTML = downloadFormatOptions([
    {id:"source", label:"原始帧 ZIP + JSON"}, {id:"gif", label:"GIF 动图"}, {id:"mp4", label:"MP4 视频"},
  ]);
  $("#adjustTaskFormat").value = options.ugoiraFormat;
  $("#adjustTaskStatus").textContent = `作品 ${task.conversionFailure.artworkId} 转换未完成。`;
  $("#adjustTaskCancel").onclick = () => modal.close();
  $("#adjustTaskConfirm").disabled = false;
  $("#adjustTaskConfirm").onclick = async () => {
    if (contextNavigationLocked() || !downloads.owns(task)) {
      $("#adjustTaskStatus").textContent = "账户或任务状态已变更，请重新打开任务。";
      return;
    }
    const quality = $("#adjustTaskQuality").value;
    const format = $("#adjustTaskFormat").value;
    if (quality === options.quality && format === options.ugoiraFormat) {
      $("#adjustTaskStatus").textContent = "请选择新的清晰度或格式，或取消后使用原参数继续。";
      return;
    }
    $("#adjustTaskConfirm").disabled = true;
    $("#adjustTaskCancel").disabled = true;
    modal.oncancel = event => event.preventDefault();
    setDownloadSelectionLocked(true);
    let saveError = null;
    try {
      task = await downloads.adjust(task, quality, format);
      if (!downloads.owns(task)) return;
      modal.close();
    } catch (error) {
      saveError = error;
    } finally {
      setDownloadSelectionLocked(false);
      $("#adjustTaskConfirm").disabled = false;
      $("#adjustTaskCancel").disabled = false;
      modal.oncancel = null;
      renderPendingTasks();
    }
    if (saveError) {
      // A disconnected response can hide a committed edit. Re-read through the
      // workspace owner, preserving any local basket edits and account checks.
      await workspaceSync.restore();
      if (!downloads.owns(task)) { modal.close(); return; }
      if (!workspaceSync.ready) {
        $("#adjustTaskStatus").textContent = "任务状态读取失败，请关闭此窗口并重试本机记录同步。";
        return;
      }
      const latest = downloads.get(task.id);
      if (!latest?.conversionFailure || latest.revision !== expectedRevision) {
        modal.close();
        announceToast(latest ? "任务状态已重新读取，请从任务列表继续或调整。" : "任务已移除，列表已更新。");
        return;
      }
      $("#adjustTaskStatus").textContent = saveError.message || "任务参数保存失败，请重试";
      return;
    }
    await resumeSavedTask(task);
  };
  showAppDialog(modal);
}

function resumeSavedTask(task) {
  if (!task || task.unavailable || contextNavigationLocked() || !workspaceSync.ready) return;
  return runDownload(task, {resume: true});
}

function namingKey(rule) {
  return rule ? JSON.stringify([rule.fields, rule.separator, rule.dateFormat, rule.pageWidth]) : "";
}

// The form can rediscover a queued task whose original preset has since changed.
// Only the explicit Continue action in the queue always means "use saved settings".
function submitDownload(task, options) {
  const saved = task.kind === "single" ? task.taskOptions.body : task.taskOptions;
  const original = namingKey(saved.namingRule);
  if (original === namingKey(options.namingRule)) return runDownload(task);

  const modal = document.createElement("dialog");
  modal.id = "retryNamingDialog";
  modal.className = "capacity-dialog";
  modal.innerHTML = '<h2>继续使用原任务的文件名？</h2><p></p><p>续传会保留原来的命名规则。如需使用新规则，请先移除未完成任务，再重新下载。已保存的文件会保留。</p>'
    + '<div class="dialog-actions"><button type="button" id="retryNamingContinue">按原命名继续</button><button type="button" autofocus>取消</button></div>';
  const item = task.kind === "single" ? normalDetail.item : undefined;
  const preview = downloadNaming.preview(saved.namingRule, item, saved.pages?.[0] ?? 0, saved.ugoiraFormat);
  modal.querySelector("p").textContent = "原任务命名示例　" + preview;
  modal.querySelector("button[autofocus]").onclick = () => modal.close();
  modal.addEventListener("close", () => modal.remove(), {once:true});
  modal.querySelector("#retryNamingContinue").onclick = () => {
    modal.close();
    if (!downloads.owns(task) || (task.persisted && downloads.get(task.id) !== task)) {
      showTaskDock("任务已更新", "请在未完成任务中重新选择。", 4000);
      return;
    }
    const preset = visibleNamingPresets.find(row => namingKey(row.rule) === original);
    if (preset) {
      $("#downloadNamingPreset").value = preset.id;
      updateDownloadNamingPreview();
    }
    void runDownload(task);
  };
  document.body.append(modal);
  showAppDialog(modal);
}

function renderDownloadStatus() {
  const running = downloads.active;
  if (!running) return;
  const elapsed = Math.floor((performance.now() - running.startedAt) / 1000);
  $("#pendingDownloadStatus").textContent = running.pauseRequested
    ? "正在暂停…"
    : running.cooldownUntil ? `正在等待 Pixiv 限频冷却 · 剩余 ${Math.max(0, Math.ceil((running.cooldownUntil - performance.now()) / 1000))} 秒 · 可点击暂停`
    : running.checking ? `正在核对旧任务进度 · 已用 ${elapsed} 秒…`
    : `已处理 ${running.task.savedCount} 张 · ${elapsed} 秒`;
}

// All three entry points share one owner for controls, retries and completion.
// A retired account still releases the controls, but cannot publish a result.
async function runDownload(task, {resume = false} = {}) {
  if (!downloads.owns(task) || downloads.busy || selection.locked) return;
  const single = !resume && task.kind === "single";
  const button = resume ? null : $(single ? "#download" : "#batchDownload");
  const status = $("#pendingDownloadStatus");
  const title = resume ? "继续下载" : single ? "正在保存" : "批量下载";
  if (button) {
    announceToast("");
    setDownloadButtonState(button, single ? "正在保存…" : "准备保存…", true);
  }
  setDownloadSelectionLocked(true);
  const timer = setInterval(renderDownloadStatus, 1000);
  try {
    updateDetailDownloadProgress(task, "running");
    cancelSearchPrefetch();
    showTaskDock(title, resume ? "正在继续保存的任务…" : "正在准备保存…", 0);
    await downloads.run(task, () => {
      renderDownloadStatus();
      if (button) setDownloadButtonState(button, "正在保存…", true);
      const progress = task.kind === "batch" && !resume
        ? `已处理 ${task.savedCount} / ${downloadTotalPages(task)} 张`
        : `第 ${task.completedBatches + 1}/${task.totalBatches} 批 · 已保存 ${savedDownloadPages(task)} 页`;
      showTaskDock(title, progress, 0);
    });
    if (!downloads.owns(task)) return;
    let basketWarning = "";
    if (task.kind === "batch" && task.selectionKey) {
      // A second window may have opted out during the transfer. Failure to
      // confirm a preference must not turn published files into a failed job.
      const shouldClear = cloudControls.shouldClearBasket().catch(error => {
        console.warn("Could not confirm basket preference", error);
        basketWarning = "；未能确认清空设置，已保留采集篮";
        return false;
      });
      await workspaceSync.finishBatch(shouldClear, () => {
        if (downloads.owns(task)) clearCompletedBatch(task.selectionKey);
      });
      if (!downloads.owns(task)) return;
    } else if (task.kind === "batch" && cloudControls.getPreferences().clearBasketAfterDownload) {
      basketWarning = "；无法核对原任务的全部选页，已保留采集篮";
    }
    updateDetailDownloadProgress(task, "success");
    const saved = savedDownloadPages(task);
    const summary = resume ? `任务完成，已保存 ${saved} 页`
      : single ? `已保存 ${saved} 页，${task.fileCount} 个文件` : `已保存 ${saved} 张图片`;
    const warnings = downloadCompletionWarnings(task) + basketWarning;
    status.textContent = summary + (single && task.firstSaved ? `：${task.firstSaved}` : "") + warnings;
    showTaskDock(resume ? "下载完成" : single ? "保存完成" : "批量下载完成", summary + warnings, task.historyWarning ? 8000 : 3200);
  } catch (error) {
    if (!downloads.owns(task)) return;
    updateDetailDownloadProgress(task, error.paused ? "paused" : "error");
    const saved = savedDownloadPages(task);
    const reason = error.paused ? `下载已暂停，已保存 ${saved} 页。` : `已保存 ${saved} 页；保存失败：${error.message}。`;
    const hint = error.taskConflict ? "请从更新后的任务列表继续。"
      : error.conversionFailure && task.persisted ? `作品 ${error.conversionFailure.artworkId} 转换未完成，可调整参数后继续剩余批次。`
      : resume ? "点击继续会重试未完成的批次。"
      : `再次点击只继续剩余 ${task.remainingChunks.length} 批。`;
    status.textContent = reason + hint;
    showTaskDock(error.paused || resume ? "下载已暂停" : single ? "保存失败" : "批量下载中断", status.textContent, 8000);
  } finally {
    clearInterval(timer);
    if (button) button.textContent = single ? downloadButtonLabel(normalDetail.item) : "下载已勾选图片";
    setDownloadSelectionLocked(false);
  }
}

function announceToast(message) {
  // The basket page covers #detail, so shared flows report in both places.
  $("#toast").textContent = message;
  $("#basketToast").textContent = message;
}

let taskDockTimer = null;
function dismissTaskDock() {
  clearTimeout(taskDockTimer);
  taskDockTimer=null;
  $("#taskDock").classList.remove("is-visible");
}
$("#taskDockDismiss").onclick=dismissTaskDock;
function showTaskDock(title, text, holdMs = 3200) {
  $("#taskDockTitle").textContent = title;
  $("#taskDockText").textContent = text;
  $("#taskDockText").title = text;
  $("#taskDock").classList.add("is-visible");
  if (taskDockTimer) clearTimeout(taskDockTimer);
  taskDockTimer = holdMs > 0 ? setTimeout(dismissTaskDock, holdMs) : null;
}

function nextSearchRequestId() {
  searchRequestSequence += 1;
  return `${Date.now().toString(36)}-${searchRequestSequence.toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

async function chooseSaveFolder(initial) {
  try {
    // The native helper may wait five minutes for a choice; leave time for the HTTP response.
    return await fetchJson("/api/system/select-folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ initial }),
    }, 305000);
  } catch (error) {
    if (error.timedOut) throw new Error("目录选择超时，请重新打开目录选择窗口");
    throw error;
  }
}

async function promotePixivRead(requestId, signal) {
  try{
    return await fetchJson("/api/pixiv/read/promote", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({requestId}),
      signal,
    }, 5000);
  }catch(error){
    if(!signal?.aborted)console.warn("Background read could not be promoted",error);
    throw error;
  }
}

function cancelActiveSearch(keepPage = null) {
  return searchLifecycle.cancel(keepPage);
}

function cancelSearchPrefetch(keepPage = null) {
  searchLifecycle.cancelPrefetch(keepPage);
}

function currentPageNeedsMoreResults() {
  return activeSearchContext.kind !== "pid" && searchHasMore && items.length < 36;
}

function searchPrefetchPaused() {
  return !resultSelectionEnabled || searchPending || pageRefreshPending || normalDetail.controller || basketDetail.controller || detailRefreshes.size
    || selection.locked || workspaceSync.loading || downloads.busy
    || requestPolicy.blockedKind || activeWorkspace || basketPageOpen() || document.hidden
    || Date.now() < requestPolicy.cooldownUntil;
}

function scheduleSearchPrefetch(tag, page, filters, generation, ahead = 1, intent = false) {
  const snapshotId = activeSearchSnapshotId;
  const identity = searchPageCache.key(tag, page + 1, filters, snapshotId);
  const stillCurrent = () => generation === searchGeneration && currentPage === page
    && identity === searchPageCache.key(activeTagQuery, currentPage + 1, activeSearchFilters, activeSearchSnapshotId);
  searchLifecycle.prefetch({
    enabled: filters.order !== "popular" && !searchPrefetchPaused() && searchHasMore
      && !currentPageNeedsMoreResults() && activeSearchContext.kind !== "pid" && !searchPageCache.has(identity),
    delay: intent ? 120 : 2000 + Math.random() * 500,
    ready: () => {
      if (searchPrefetchPaused() || !stillCurrent()) return false;
      if (!intent && performance.now() - lastPageInteraction < 1800) {
        scheduleSearchPrefetch(tag, page, filters, generation, ahead);
        return false;
      }
      return true;
    },
    run: async task => {
      const requestId = nextSearchRequestId();
      const query = new URLSearchParams({
        tag, page: String(page + 1), mode: filters.mode, workType: filters.workType,
        includeAi: String(filters.includeAi), fuzzy: String(filters.fuzzy), requestId, warm: "1",
        startDate: filters.startDate || "", endDate: filters.endDate || "", snapshotId,
      });
      try {
        const data = await searchPageCache.warm(identity, requestId,
          signal => fetchJson(`/api/pixiv/search?${query}`, {signal}, 90000),
          (ready, signal) => {void galleryPreviewCache.prepare(identity, ready.items, signal);});
        if (!task.isCurrent() || !data || !stillCurrent()) return;
        if (!Array.isArray(data.availablePages)) return;
        pageNumbers = data.availablePages;
        firstAvailablePage = Number(pageNumbers[0]) || page;
        preloadedThrough = Math.max(Number(data.preloadedThrough) || page, Number(data.page) || page);
        searchHasMore = Boolean(data.hasMore);
        renderPagination();
      } catch (error) {
        if (task.isCurrent()) console.debug("下一页预加载未完成", error);
      }
    },
  });
}

for (const eventName of ["pointerover", "focusin"]) {
  $("#pagination").addEventListener(eventName, event => {
    const button = event.target.closest("button[data-page]");
    if (button && !button.disabled && Number(button.dataset.page) === currentPage + 1) {
      scheduleSearchPrefetch(activeTagQuery, currentPage, activeSearchFilters, searchGeneration, 1, true);
    }
  });
}

for (const eventName of ["pointermove", "pointerdown", "scroll", "keydown"]) {
  document.addEventListener(eventName, () => { lastPageInteraction = performance.now(); }, {passive: true, capture: true});
}

function abortDetailRefreshes() {
  detailRefreshes.forEach((entry) => entry.controller.abort());
  detailRefreshes.clear();
  detailRefreshAttempts.clear();
  stopBasketThumbnails();
}

function invalidateDetailView({keepNormalRead=false}={}) {
  viewGeneration += 1;
  galleryInteraction.reset({immediate:true});
  normalDetailView.suspend();
  abortDetailRefreshes();
  basketDetail.controller?.abort();
  basketDetail.controller = null;
  if (!keepNormalRead) {
    normalDetail.controller?.abort();
    normalDetail.controller = null;
  }
}

function activeDetail() {
  return basketPageOpen() ? basketDetail : normalDetail;
}

async function readArtworkDetail(id, options={}, refresh=false) {
  if(selection.metadataPaused)throw Object.assign(new Error("正在准备退出"),{name:"AbortError"});
  const check=workspaceSync.pageCheck(id);
  const query=refresh || check ? "?refresh=1" : "";
  const item=await fetchJson(`/api/pixiv/artwork/${id}${query}`,options,ARTWORK_DETAIL_TIMEOUT_MS);
  if(selection.metadataPaused)throw Object.assign(new Error("正在准备退出"),{name:"AbortError"});
  if(check && item.id===String(id) && !options.signal?.aborted){
    await workspaceSync.confirmPages(String(id),check,item.pages);
    options.signal?.throwIfAborted();
  }
  return item;
}

function rememberArtworkDetail(item, {supersedePreview=false}={}) {
  const artworkId = String(item.id);
  if(supersedePreview)detailRefreshes.get(artworkId)?.controller.abort();
  if (String(normalDetail.artworkId) === String(item.id)) {
    normalDetail.item = item;
    normalDetail.loadedAt = Date.now();
    normalDetail.needsRender = true;
  }
  const itemIndex = items.findIndex((row) => String(row.id) === artworkId);
  if (itemIndex >= 0) items[itemIndex] = item;
  const candidateIndex = batchCandidateItems.findIndex((row) => String(row.id) === artworkId);
  if (candidateIndex >= 0) batchCandidateItems[candidateIndex] = item;
  selection.remember(item);
  if (String(basketDetail.item?.id || "") === artworkId) {
    basketDetail.item = item;
    basketDetail.needsRender = true;
  }
  staleBasketPreviewIds.delete(artworkId);
}

function detailStageVisible(surface, inBasket) {
  return !document.hidden && (inBasket
    ? surface === $("#basketPage") && basketReturnMode === "detail"
    : surface === $("#downloadPage") && !document.body.classList.contains("batch-mode"));
}

function refreshDetailControls(item, inBasket = basketPageOpen(), {sync = true} = {}) {
  if (document.hidden) {
    (inBasket ? basketDetail : normalDetail).needsRender = true;
    if (!$("#allViewer").hidden) pendingViewerDetail = item;
    return;
  }
  if (inBasket && String(basketDetail.item?.id) === String(item.id)) {
    basketDetail.needsRender = false;
    const visible = basketDetailView.render(item, undefined, {preserve: true});
    renderCollectionWindowInto(item, $("#basketPages"), $("#basketPageMore"), basketDetail);
    $("#basketViewAll").hidden = item.pages <= visible;
    syncBasketArtworkMeta();
  } else if (!inBasket) {
    normalDetail.needsRender = false;
    const visible = normalDetailView.render(item, undefined, {preserve: true});
    renderCollectionPageWindow(item);
    $("#viewAll").hidden = item.pages <= visible;
    renderSingleDownloadOptions(item, true);
    updateFormatHint();
  }
  if (!$("#allViewer").hidden) renderViewerWindow(item);
  if (normalDetail.item) $("#download").textContent = downloadButtonLabel(normalDetail.item);
  updateSelectionBar();
  if(sync)syncPreviewResources();
}

async function refreshArtworkPreview(rawArtworkId) {
  const artworkId = String(rawArtworkId || "");
  const detail = activeDetail();
  if (!/^\d+$/.test(artworkId) || String(detail.artworkId || "") !== artworkId) return false;
  const existing = detailRefreshes.get(artworkId);
  if (existing) return existing.promise;
  const now = Date.now();
  const lastAttempt = detailRefreshAttempts.get(artworkId) || 0;
  if (now - lastAttempt < DETAIL_REFRESH_COOLDOWN_MS) return false;
  detailRefreshAttempts.set(artworkId, now);
  const controller = new AbortController();
  const generation = viewGeneration;
  let task;
  task = (async () => {
    try {
      const fresh = await readArtworkDetail(artworkId,{ signal: controller.signal });
      if (
        controller.signal.aborted
        || generation !== viewGeneration
        || String(detail.artworkId || "") !== artworkId
        || String(fresh?.id || "") !== artworkId
        || !Array.isArray(fresh.pageImages)
      ) return false;

      rememberArtworkDetail(fresh);
      detail.item = fresh;
      detail.needsRender = true;
      const surface = activeScrollSurface(), inBasket = detail === basketDetail;
      if (detailStageVisible(surface, inBasket)) refreshDetailControls(fresh, inBasket);
      else if (surface === $("#allViewer")) {
        if (document.hidden) pendingViewerDetail = fresh;
        else renderViewerWindow(fresh);
      }
      announceToast("预览授权已刷新");
      return true;
    } catch (error) {
      if (!controller.signal.aborted && generation === viewGeneration) {
        announceToast(error.message || "预览刷新失败");
      }
      return false;
    } finally {
      if (detailRefreshes.get(artworkId)?.promise === task) {
        detailRefreshes.delete(artworkId);
        scheduleSearchPrefetch(activeTagQuery, currentPage, activeSearchFilters, searchGeneration);
      }
    }
  })();
  detailRefreshes.set(artworkId, { controller, promise: task });
  return task;
}

function installImageFallbacks(root = document) {
  root.querySelectorAll("img").forEach((img) => {
    if (img.dataset.fallbackReady === "1") return;
    img.dataset.fallbackReady = "1";
    img.addEventListener("load",()=>{
      img.classList.remove("image-unavailable");
      img.closest(".poster,.batch-collection,.page-select,.deck-card,figure,.source-candidate-image")?.classList.remove("image-unavailable");
      delete img.dataset.failedPreviewSrc;
      delete img.dataset.previewRetryAttempted;
    });
    img.addEventListener("error", async () => {
      if (!img.isConnected || img.hasAttribute("data-suspended-src")) return;
      const artworkId = img.dataset.detailArtwork;
      const basketArtworkId = img.dataset.basketArtwork;
      const failedUrl = img.currentSrc || img.getAttribute?.("src") || img.src || "";
      const failedSource = img.getAttribute?.("src") || img.src || "";
      const generation = viewGeneration;
      if (artworkId && failedUrl && img.dataset.detailRefreshAttemptedUrl !== failedUrl) {
        img.dataset.detailRefreshAttemptedUrl = failedUrl;
        if (await refreshArtworkPreview(artworkId)) return;
      }
      if (
        generation !== viewGeneration
        || img.isConnected === false
        || (img.getAttribute?.("src") || img.src || "") !== failedSource
      ) return;
      img.dataset.failedPreviewSrc=failedSource;
      img.removeAttribute("src");
      img.classList.add("image-unavailable");
      if (basketArtworkId) staleBasketPreviewIds.add(String(basketArtworkId));
      img.closest(".poster,.batch-collection,.page-select,.deck-card,figure,.source-candidate-image")?.classList.add("image-unavailable");
    });
  });
}

installPreviewImageRetry({root:document,allowed:()=>!contextNavigationLocked(),report:announceToast,
  loadArtwork:id=>readArtworkDetail(id,{})});

const ugoiraPreview = createUgoiraPreview({
  hoverDelay: 180,
  fetchJson: (url, options) => fetchJson(url, options, 30000),
  fetchBytes: (...args) => fetchBytes(...args),
  cancelRequest: requestId => notifySearchCancellation(requestId, "/api/pixiv/ugoira/cancel"),
  onError: (message) => announceToast(message),
});

document.addEventListener("visibilitychange", () => {
  syncPreviewResources();
  if (document.hidden) { ugoiraPreview.stop(); cancelSearchPrefetch(); }
  else void syncAuthStatus().then(() => scheduleSearchPrefetch(activeTagQuery, currentPage, activeSearchFilters, searchGeneration));
});
window.addEventListener("pagehide", () => {
  ugoiraPreview.clear();
  cancelSearchPrefetch();
  stopBasketThumbnails();
  for (const timer of detailImageIdleTimers.values()) clearTimeout(timer);
  detailImageIdleTimers.clear();
});

function attachUgoiraHoverTargets(root) {
  root.querySelectorAll("[data-ugoira-preview]").forEach((host) => {
    if (host.dataset.ugoiraHoverReady === "1") return;
    host.dataset.ugoiraHoverReady = "1";
    host.addEventListener("mouseenter", () => {if(!host.classList.contains("is-sensitive-masked"))ugoiraPreview.start(host, host.dataset.ugoiraPreview);});
    host.addEventListener("mouseleave", () => ugoiraPreview.stop(host));
  });
}

function syncSearchScopedControls() {
  renderPendingTasks();
  syncSearchSortControl();
  const pageBusy = searchPending || pageRefreshPending;
  const selectionActionsDisabled = selection.locked || pageBusy || workspaceSync.loading;
  const resultActionsDisabled = selectionActionsDisabled || !resultSelectionEnabled || items.length === 0;
  $("#selectAllPage").disabled = resultActionsDisabled;
  $("#clearPageSelection").disabled = resultActionsDisabled;
  $("#clearSelection").disabled = selectionActionsDisabled || selection.size === 0;
  $("#openBatch").disabled = selectionActionsDisabled || selection.size === 0;
  $("#batchDownload").disabled = selectionActionsDisabled || selectedPageCount() === 0;
  $("#workspaceRetry").disabled = workspaceSync.loading || pageRefreshPending || selection.locked;
  $("#basketClear").disabled = contextNavigationLocked() || selection.locked || batchCandidateItems.length === 0;
  $("#basketDownload").disabled = contextNavigationLocked() || selection.locked || selectedPageCount() === 0;
  searchButton.disabled = selectionActionsDisabled;
  const detailReady = Boolean(
    normalDetail.item
    && normalDetail.artworkId !== null
    && String(normalDetail.item.id) === String(normalDetail.artworkId),
  );
  $("#download").disabled = selectionActionsDisabled || !detailReady;
  if (detailReady && !selection.locked) {
    $("#download").disabled ||= currentDownloadPages(normalDetail.item).length === 0;
    $("#download").textContent = downloadButtonLabel(normalDetail.item);
    updateDownloadNamingPreview();
  }
  document.querySelectorAll("[data-select],[data-batch-select],[data-collection-page]").forEach(box=>{box.disabled=selection.locked || workspaceSync.loading;});
  syncNavigationAvailability();
  renderDetailDownloadProgress();
}

function clearDetail(message = "选择一件作品查看详情") {
  deferredDetail = null;
  normalDetail.controller?.abort();
  normalDetail.controller = null;
  closeBasketPage();
  document.body.classList.remove("batch-mode");
  normalDetailView.reset();
  normalDetail.artworkId = null;
  normalDetail.item = null;
  normalDetail.context = null;
  $("#dTitle").textContent = message;
  $("#dWorkType").hidden = true;
  $("#dDesc").textContent = "";
  $("#dArtist").textContent = "—";
  $("#dSize").textContent = "—";
  $("#dBookmarks").textContent = "—";
  $("#dDate").textContent = "—";
  $("#dTags").innerHTML = "";
  $("#deck").innerHTML = "";
  $("#collectionPages").innerHTML = "";
  $("#collectionPageMore").hidden = true;
  $("#quality").innerHTML = "";
  $("#format").innerHTML = "";
  $("#viewAll").hidden = true;
  $("#download").disabled = true;
  syncSearchScopedControls();
}

function clearBrowsingCaches() {
  detachedSearchKey = null;
  artistLoads.clear();
  cancelGalleryPopularity();
  galleryEntry.reset();
  galleryViews.clear();
  searchPageCache.clear();
  galleryInteraction.clear();
  galleryPreviewCache.clear();
  basketPreviewCache.clear();
  artistPage.clear();
  discoveryView?.clear();
  normalDetailView.clear();
}

function discardPreviousAccountSelections() {
  clearBrowsingCaches();
  clearTimeout(appConnectionTimer);
  appConnectionRevision++;
  appConnectionBusy=false;
  syncAppConnection(null);
  accountView.clear();
  accountOrigin=false;
  contextReturns={};
  detailDownloadProgress = null;
  batchDownloadProgress = null;
  // A public-looking work can still contain this account's private choices.
  selection.revoke(selection.snapshot().map(row => row.id));
  batchCandidateItems = [];
  batchCandidateContextByArtwork.clear();
  batchCandidateResultPageByArtwork.clear();
  staleBasketPreviewIds.clear();
}

function invalidateBrowsingViews() {
  invalidateDetailView();
  searchLifecycle.reset();
  searchPending=false;
  clearBrowsingCaches();
  accountView.clearContent();
  contextReturns={};
  workspaceReturn=null;
  imageViewer.clear();
  ugoiraPreview.clear();
  closeAllViewer();
  for(const row of selection.snapshot())staleBasketPreviewIds.add(row.id);
  items=[];
  currentPage=1;
  pageNumbers=[1];
  firstAvailablePage=1;
  preloadedThrough=1;
  searchHasMore=false;
  resultSelectionEnabled=false;
  searchLoadedAt=0;
  $("#pagination").innerHTML="";
  $("#count").textContent="浏览设置已更新，请重新加载";
  grid.replaceChildren();
  clearDetail("浏览设置已更新，请重新选择作品");
  updateSelectionBar();
  searchButton.textContent="开始寻找";
  cancelSearchButton.hidden=true;
  syncSearchScopedControls();
  pageHistory?.clear();
  queueNavigationRecord();
}

function handleAuthorizationLoss(reason = "Pixiv 已断开") {
  dismissTaskDock();
  $("#pendingDownloadStatus").textContent = "";
  downloads.reset();
  ugoiraPreview.clear();
  savedRecentSearches = [];
  renderRecentSearches();
  renderPendingTasks();
  invalidateDetailView();
  searchLifecycle.reset();
  searchPending = false;
  resultSelectionEnabled = false;
  $("#safety").value = "safe";
  activeSearchFilters = { ...activeSearchFilters, mode: "safe" };
  closeAllViewer();
  discardPreviousAccountSelections();
  items = [];
  currentPage = 1;
  pageNumbers = [1];
  firstAvailablePage = 1;
  preloadedThrough = 1;
  searchHasMore = false;
  $("#pagination").innerHTML = "";
  $("#count").textContent = `${reason}，请重新搜索`;
  $("#tagTitle").textContent = "等待搜索";
  grid.innerHTML = `<div class="empty-state"><b>${esc(reason)}</b><p>受限预览已清理，请重新搜索。</p></div>`;
  clearDetail(`${reason}，请重新搜索`);
  updateSelectionBar();
  searchButton.disabled = selection.locked;
  searchButton.textContent = "开始寻找";
  cancelSearchButton.disabled = false;
  cancelSearchButton.hidden = true;
  syncSearchScopedControls();
  searchLoadedAt = 0;
  pageHistory?.clear();
  queueNavigationRecord();
}

function updateSelectionBar() {
  // An auto-cleared result belongs to the empty basket immediately after this task.
  if (batchDownloadProgress?.cleared && selection.size) {
    batchDownloadProgress = null;
    batchDraftId++;
    if (document.body.classList.contains("batch-mode")) applyDownloadDefaults();
  }
  // Sidebar navigation reuses mounted cards and detail pages, including hidden ones.
  syncResultSelectionControls();
  $("#pageSelectionStatus").textContent = "";
  const count = selection.size;
  const pages = selectedPageCount();
  $("#selectionBar").hidden = items.length === 0 && count === 0;
  $("#selectionCount").textContent = count
    ? `采集篮 ${count} 个作品 · ${pages}/${MAX_SELECTED_PAGES} 张图片`
    : `当前页 ${items.length} 个作品`;
  if (document.body.classList.contains("batch-mode")) updateBatchDetailSummary();
  updateFloatingChrome();
  syncSearchScopedControls();
}

function selectedPageCount() {
  return selection.pageCount;
}

function showSelectionLimitDialog(attemptedPages = 1) {
  const remaining = Math.max(0, MAX_SELECTED_PAGES - selectedPageCount());
  $("#selectionLimitText").textContent = `采集篮最多保存 ${MAX_SELECTED_PAGES} 张图片的下载选择。当前还可加入 ${remaining} 张，本次尝试新增 ${attemptedPages} 张。请先取消部分图片。`;
  const dialog = $("#selectionLimitDialog");
  if (dialog?.showModal && !dialog.open) showAppDialog(dialog);
}

function unarchivedSelectionIds() {
  return new Set(selection.snapshot().filter(row => !row.archived).map(row => row.id));
}

function detachSelection(ids) {
  const result = selection.archive(ids);
  if (result.accepted) updateSelectionBar();
  return result.count || 0;
}

function clearSelection(ids) {
  const result = selection.remove(ids);
  if (result.accepted) updateSelectionBar();
  return result.count || 0;
}

function clearAllSelection() {
  if (!selection.clear().accepted) return false;
  batchCandidateItems = [];
  batchCandidateContextByArtwork.clear();
  batchCandidateResultPageByArtwork.clear();
  updateSelectionBar();
  return true;
}

function clearCompletedBatch(selectionKey) {
  // The persisted selection includes completed chunks, unlike remainingChunks.
  const groups = JSON.parse(selectionKey).filter(group => !workspaceSync.pageCheck(group.id));
  if (!selection.removeDownloaded(groups)) return;
  batchCandidateItems = batchCandidateItems.filter(item => selection.has(item.id));
  for (const {id} of groups) {
    if (selection.has(id)) continue;
    batchCandidateContextByArtwork.delete(id);
    batchCandidateResultPageByArtwork.delete(id);
  }
  if (basketPageOpen()) openBasketArtworkPicker();
  updateSelectionBar();
}

function reportSelectionRejection(result) {
  if (result.reason === "capacity") showSelectionLimitDialog(result.additional);
  else announceToast(result.reason === "locked"
    ? "下载任务进行中，本次任务已锁定当前勾选。"
    : "作品页数异常，已阻止加入采集篮");
}

function toggleArtworkSelection(item, checked, origin = {context: activeSearchContext, resultPage: currentPage}) {
  const result = checked ? selection.choose([item], origin) : selection.remove([item.id]);
  if (!result.accepted) { reportSelectionRejection(result); return false; }
  updateSelectionBar();
  return true;
}

function selectAllCurrentPage() {
  if (selection.locked || searchPending || !resultSelectionEnabled) return false;
  const result = selection.choose(items, {context: activeSearchContext, resultPage: currentPage}, {fill: true});
  if (!result.accepted) {
    $("#pageSelectionStatus").textContent = result.reason === "capacity"
      ? `无法全选：采集篮最多 ${MAX_SELECTED_PAGES} 张图片`
      : "无法全选：搜索结果包含异常页数";
    reportSelectionRejection(result);
    return false;
  }
  updateSelectionBar();
  $("#pageSelectionStatus").textContent = `已全选当前页 ${items.length} 个作品及其全部图片`;
  return true;
}

function clearAllCurrentPage() {
  if (selection.locked || searchPending || !resultSelectionEnabled) return;
  clearSelection(items.map(item => item.id));
  $("#pageSelectionStatus").textContent = "已取消当前页全部选择";
}

async function search(tag, page = 1, filters = readSearchFilters(), snapshotId = null, {artistLoad=null,manualRefresh=false,continuePage=false,returnTarget=undefined,order=filters.order || "default",preferenceKind=null,recordRecent=page===1 && !snapshotId && !manualRefresh}={}) {
  if (selection.locked || workspaceSync.loading || (pageRefreshPending && !manualRefresh)) return;
  cancelGalleryPopularity();
  detachedSearchKey = null;
  checkpointNavigation();
  const previousReturns={...contextReturns};
  const preparedKey=!manualRefresh && !continuePage && snapshotId?searchPageCache.key(String(tag || "").trim(),page,filters,snapshotId):null;
  const prepared=preparedKey?searchPageCache.promote(preparedKey):null;
  ugoiraPreview.stop();
  const previousView = searchLifecycle.active?.previous || {
    artist: artistPage.snapshot(),
    contextReturns:previousReturns,
    source:captureSearchState(),
  };
  if(returnTarget!==undefined)contextReturns.gallery=returnTarget;
  invalidateDetailView();
  const generation = ++searchGeneration;
  const requestId = nextSearchRequestId();
  const requestedSnapshotId = snapshotId || nextSearchRequestId();
  const load = artistLoad || artistLoads.acquire(requestId, {
    direct:true, tag, page, filters, snapshotId:requestedSnapshotId, order,
    manualRefresh, continuePage, returnTarget, preferenceKind, recordRecent,
  }, manualRefresh);
  const task = searchLifecycle.begin(previousView, {requestId, load});
  const cleanTag = String(tag || "").trim() || "原创";
  const requestedFilters = {
    mode: filters?.mode || "safe",
    workType: filters?.workType || "all",
    includeAi: Boolean(filters?.includeAi),
    fuzzy: Boolean(filters?.fuzzy),
    startDate: filters?.startDate || "",
    endDate: filters?.endDate || "",
  };
  const contextMatch = cleanTag.match(/^\s*(pid|uid|author)\s*[:：]\s*(.+)$/i);
  const requestedContext = contextMatch
    ? { kind: contextMatch[1].toLowerCase(), value: contextMatch[2].trim() }
    : { kind: "tags", value: cleanTag };
  let resultTag=cleanTag,resultContext=requestedContext;
  galleryEntry.reading(order, preferenceKind || requestedContext.kind);
  if(order==="popular")requestedFilters.order="popular";
  const keepGrid = previousView.source.ready && cleanTag === activeTagQuery
    && JSON.stringify(requestedFilters) === JSON.stringify(activeSearchFilters);
  task.page = keepGrid ? page : null;
  let committed = false;

  searchPending = true;
  $("#searchFailure").replaceChildren();
  $("#pageSelectionStatus").textContent = "";
  resultSelectionEnabled = false;
  searchButton.disabled = true;
  searchButton.textContent = "正在寻找…";
  cancelSearchButton.hidden = false;
  cancelSearchButton.disabled = false;
  $("#download").disabled = true;
  syncSearchScopedControls();
  grid.setAttribute("aria-busy", "true");
  if (!keepGrid) {
    galleryInteraction.clear();
    grid.innerHTML = '<p class="loading-state">正在连接 Pixiv，可随时继续操作页面…</p>';
    $("#pagination").innerHTML = "";
  } else {
    renderPagination();
  }
  $("#count").textContent = `正在加载第 ${page} 页…`;

  try {
    if(requestedContext.kind==="author"){
      artistPage.showName(requestedContext.value);
      const candidateRequestId=nextSearchRequestId();
      const candidates=await load.readCandidates(task.signal, signal => {
        signal.addEventListener("abort",()=>notifySearchCancellation(candidateRequestId),{once:true});
        return fetchJson(`/api/pixiv/artists?${new URLSearchParams({name:requestedContext.value,page:String(page),requestId:candidateRequestId,...(manualRefresh?{refresh:"1"}:{})})}`,{signal},60000);
      });
      if(task!==searchLifecycle.active)return;
      if(page!==1 || candidates.candidates.length!==1 || candidates.hasMore){
        activeTagQuery=cleanTag;activeSearchContext=requestedContext;activeSearchFilters=requestedFilters;
        activeSearchSnapshotId=requestedSnapshotId;searchLoadedAt=Date.now();searchSurface="gallery";
        items=[];currentPage=page;pageNumbers=[page];firstAvailablePage=page;preloadedThrough=page;searchHasMore=false;searchOrderingPending=false;
        artistPage.showName(requestedContext.value,candidates);grid.innerHTML="";$("#pagination").innerHTML="";
        $("#tagTitle").textContent=requestedContext.value;$("#count").textContent="";
        if(recordRecent)rememberSearch(cleanTag,requestedFilters);
        clearDetail();committed=true;return true;
      }
      resultTag=`uid:${candidates.candidates[0].userId}`;
      resultContext={kind:"uid",value:candidates.candidates[0].userId};
    }
    if(resultContext.kind==="uid"){
      const refreshProfile=manualRefresh && !load.started;
      artistPage.showProfile(resultContext.value,refreshProfile,refreshProfile);
    }
    else artistPage.clear();
    artistPage.setLoading(galleryEntry.linked,galleryEntry.linked,browseOptions.buttonVisible());
    if(order==="popular" && resultContext.kind!=="pid"){
      activeTagQuery=resultTag;activeSearchContext=resultContext;activeSearchFilters=requestedFilters;
      activeSearchSnapshotId=requestedSnapshotId;searchSurface="gallery";
      $("#tagTitle").textContent=resultContext.value;
      committed=await loadGalleryPopularity(1,{artistLoad:load,refresh:manualRefresh,signal:task.signal,throwOnFailure:true});
      task.signal.throwIfAborted();
      if(!committed)throw new Error($("#searchSortStatus").textContent || artistPage.snapshot().sortMessage || "排序准备失败，请重试");
      if(recordRecent)rememberSearch(cleanTag,requestedFilters);
      return committed;
    }
    const query = new URLSearchParams({
      tag: resultTag,
      page: String(page),
      mode: requestedFilters.mode,
      workType: requestedFilters.workType,
      includeAi: String(requestedFilters.includeAi),
      fuzzy: String(requestedFilters.fuzzy),
      startDate: requestedFilters.startDate,
      endDate: requestedFilters.endDate,
      requestId,
      snapshotId: requestedSnapshotId,
    });
    const data=await load.read(task.signal,async signal=>{
      if(prepared?.data)return prepared.data;
      if(prepared?.pending){
        const cancelPrepared=()=>searchPageCache.cancel(preparedKey);
        signal.addEventListener("abort",cancelPrepared,{once:true});
        void promotePixivRead(prepared.id,signal).catch(()=>{/* The warm read may still succeed. */});
        try{
          const result=await prepared.promise;
          if(result)return result;
        }catch(error){
          if(error.timedOut)void notifySearchCancellation(prepared.id);
          if(error.status===400 || error.status===401 || error.status===403 || error.status===429
            || ["verification_required","authentication_required","upstream_rate_limit"].includes(error.errorKind))throw error;
        }finally{
          signal.removeEventListener("abort",cancelPrepared);
        }
      }
      signal.throwIfAborted();
      signal.addEventListener("abort",()=>notifySearchCancellation(requestId),{once:true});
      return fetchJson(`/api/pixiv/search?${query}`,{signal},90000);
    });
    task.signal.throwIfAborted();
    if (task !== searchLifecycle.active) return;
    task.page = null;

    if(recordRecent)rememberSearch(cleanTag, requestedFilters);
    activeTagQuery = resultTag;
    searchLoadedAt = Date.now();
    searchSurface = "gallery";
    activeSearchContext = resultContext;
    activeSearchFilters = requestedFilters;
    activeSearchSnapshotId = data.snapshotId || requestedSnapshotId;
    if(["uid","tags"].includes(resultContext.kind)){
      galleryViews.acceptDefault(gallerySortKey(), activeSearchSnapshotId, manualRefresh);
    }
    searchPageCache.remember(searchPageCache.key(resultTag,page,requestedFilters,activeSearchSnapshotId),data);
    items = Array.isArray(data.items) ? data.items : [];
    reconcileSelectedArtworkPreviews(items);
    currentPage = Number(data.page) || 1;
    pageNumbers = Array.isArray(data.availablePages) ? data.availablePages : (Array.isArray(data.pageNumbers) ? data.pageNumbers : [currentPage]);
    firstAvailablePage = pageNumbers.length ? Number(pageNumbers[0]) : currentPage;
    preloadedThrough = Number(data.preloadedThrough) || currentPage;
    searchHasMore = Boolean(data.hasMore);
    searchOrderingPending = Boolean(data.orderingPending);
    $("#tagTitle").textContent = data.label || (Array.isArray(data.tags) && data.tags.length ? data.tags.join(" + ") : (data.tag || cleanTag));
    $("#count").textContent = `${data.total} 件${data.truncatedDates?.length ? ` · ${data.truncatedDates.length} 天的结果受 Pixiv 上限限制` : ""}`;
    resultSelectionEnabled = true;
    setGallerySort(order);
    render();
    renderPagination();
    clearDetail();
    committed = true;
  } catch (error) {
    if (task === searchLifecycle.active) task.page = null;
    if (task.signal.aborted) {
      if (task === searchLifecycle.active) {
        restoreInterruptedSearch(previousView);
        if (!previousView.source.ready) {
          grid.innerHTML = '<div class="empty-state"><b>搜索已取消</b><p>调整条件后可以重新开始寻找。</p></div>';
          $("#count").textContent = "搜索已取消";
        }
      }
      return;
    }
    if (task !== searchLifecycle.active) return;
    const retry=!load.intent.direct?()=>startGalleryLoad({refresh:manualRefresh}):()=>search(cleanTag,page,requestedFilters,requestedSnapshotId,{manualRefresh,continuePage,returnTarget,order,preferenceKind,recordRecent});
    if(previousView.source.ready || previousView.artist.kind==="candidates"){
      contextReturns={...previousView.contextReturns};
      artistPage.restore(previousView.artist);
      restoreResultPage(previousView.source);
      showSearchFailure(keepGrid ? `第 ${page} 页未能加载` : "搜索未完成",error,retry);
    }else if(requestedContext.kind==="author"){
      activeTagQuery=cleanTag;activeSearchContext=requestedContext;activeSearchFilters=requestedFilters;
      activeSearchSnapshotId=requestedSnapshotId;searchLoadedAt=Date.now();searchSurface="gallery";
      items=[];currentPage=page;pageNumbers=[page];firstAvailablePage=page;preloadedThrough=page;searchHasMore=false;searchOrderingPending=false;
      artistPage.showName(requestedContext.value,{query:requestedContext.value,page,candidates:[],hasMore:false,error:`${error.message || "作者搜索失败"}。也可输入 UID 直接打开作者页。`});
      grid.innerHTML="";$("#pagination").innerHTML="";$("#count").textContent="";$("#tagTitle").textContent=requestedContext.value;
    } else {
      const visibilityDenied = error.errorKind === "artwork_visibility";
      grid.replaceChildren();
      $("#count").textContent = "";
      showSearchFailure(visibilityDenied ? "作品无法显示" : "搜索未完成",error,retry);
    }
  } finally {
    if (searchLifecycle.finish(task)) {
      searchPending = false;
      grid.setAttribute("aria-busy", "false");
      searchButton.disabled = false;
      searchButton.textContent = "开始寻找";
      cancelSearchButton.disabled = false;
      cancelSearchButton.hidden = true;
      syncSearchScopedControls();
      if(committed && resultSelectionEnabled)rememberGalleryView();
      if (committed && resultSelectionEnabled) scheduleSearchPrefetch(resultTag, currentPage, requestedFilters, generation);
      queueNavigationRecord();
    }
  }
  return committed;
}

function showSearchFailure(title,error,retry){
  const notice=$("#searchFailure"),message=document.createElement("span");
  message.textContent=`${title}：${error.message || "Pixiv 搜索失败"}`;
  notice.replaceChildren(message);
  notice.dataset.navigationRevision=String(navigationRevision);
  if(error.status===400 || error.errorKind==="artwork_visibility")return;
  const button=document.createElement("button");
  button.id="retrySearch";button.type="button";button.textContent="重试搜索";
  button.onclick=()=>{if(notice.dataset.navigationRevision===String(navigationRevision))void retry();};
  notice.append(button);
}

function syncResultSelectionControls() {
  accountView.syncSelection();
  discoveryView?.syncSelection();
  grid.querySelectorAll("[data-select]").forEach((box) => {
    const item = items[Number(box.dataset.select)];
    box.checked = Boolean(item && selection.has(item.id));
  });
  for (const [root, detail] of [[$("#collectionPages"), normalDetail], [$("#basketPages"), basketDetail]]) {
    root.querySelectorAll("[data-collection-page]").forEach(box => {
      box.checked = selection.isPageSelected(detail.item?.id, Number(box.dataset.collectionPage));
    });
  }
}

function reconcileSelectedArtworkPreviews(freshItems) {
  const freshById = new Map(freshItems.map((item) => [String(item.id), item]));
  const mergePreview = (existing) => {
    const fresh = freshById.get(String(existing.id));
    if (!fresh) return existing;
    // Cached searches may contain old details. Only a new detail read can
    // change the selected work's page count and trim its selected pages.
    if (fresh === existing || fresh.pageImages) return existing;
    return {...fresh, ...existing, thumb: fresh.thumb || existing.thumb,
      bookmarks: existing.bookmarks ?? fresh.bookmarks ?? null,
      loginOnly: Boolean(fresh.loginOnly || existing.loginOnly),
      restriction: ["r18","r18g"].includes(fresh.restriction) ? fresh.restriction : existing.restriction ?? fresh.restriction};
  };
  const updated = [];
  selection.snapshot().forEach(({item}) => {
    const merged = mergePreview(item);
    if (merged !== item) updated.push(merged);
  });
  selection.rememberMany(updated);
  batchCandidateItems = batchCandidateItems.map(mergePreview);
  freshItems.forEach((item, index) => {
    const detail = selection.get(item.id)?.item;
    const sameFilters = detail?.pageImages?.length
      && ["workType","aiGenerated","restriction","date","userId"].every(key=>detail[key]===item[key])
      && Boolean(detail.loginOnly) === Boolean(item.loginOnly)
      && JSON.stringify(detail.tags)===JSON.stringify(item.tags);
    if (sameFilters) freshItems[index] = detail;
  });
}

let settingsView=null;
let pixivDisplayView=null;
let discoveryView=null;
let downloadDefaultsTouched=false;
let initialDownloadDefaultsApplied=false;
let namingPreferences=null,visibleNamingPresets=[];
let sensitiveMaskScope="both";
let recentlyRevealedPoster=null,searchMaskRevealedAt=-Infinity;
const searchImageReveals=createSensitiveImageReveals({root:grid,onHide:id=>{
  const card=grid.querySelector(`[data-sensitive-image="${id}"]`);
  if(!card)return;
  const poster=card.querySelector(".poster");
  if(card.classList.contains("gallery-expanded") || card.classList.contains("adaptive-expanded"))galleryInteraction.reset({slow:true});
  ugoiraPreview.stop(poster);
  poster.classList.add("is-sensitive-masked");
  poster.querySelector(".sensitive-image-mask").hidden=false;
}});
function applySensitiveMask(scope) {
  if(scope===sensitiveMaskScope)return;
  sensitiveMaskScope=scope;recentlyRevealedPoster=null;searchImageReveals.clear();
  galleryInteraction.reset({immediate:true});ugoiraPreview.stop();
  grid.querySelectorAll(".gallery-card").forEach((card,index)=>{
    const item=items[index],poster=card.querySelector(".poster");
    const masked=["search","both"].includes(scope) && item.restriction!=="safe";
    poster.classList.toggle("is-sensitive-masked",masked);
    let overlay=poster.querySelector(".sensitive-image-mask");
    if(masked && !overlay){poster.insertAdjacentHTML("beforeend",sensitiveImageMaskMarkup(["r18","r18g"].includes(item.restriction)?"敏感内容":"分级待确认"));overlay=poster.querySelector(".sensitive-image-mask");}
    if(overlay)overlay.hidden=!masked;
  });
  sourceSearchView.setMaskSensitive(["source","both"].includes(scope));
}
for(const name of ["click","dblclick","keydown"])grid.addEventListener(name,event=>{
  const poster=event.target.closest(".poster");
  if(!poster || name==="keydown" && !["Enter"," "].includes(event.key))return;
  if(!poster.classList.contains("is-sensitive-masked") && (poster!==recentlyRevealedPoster || performance.now()-searchMaskRevealedAt>650))return;
  event.preventDefault();event.stopImmediatePropagation();
  if(!poster.classList.contains("is-sensitive-masked"))return;
  poster.classList.remove("is-sensitive-masked");
  poster.querySelector(".sensitive-image-mask").hidden=true;
  searchImageReveals.reveal(poster.closest("[data-sensitive-image]").dataset.sensitiveImage);
  recentlyRevealedPoster=poster;searchMaskRevealedAt=performance.now();
},true);
function applyDownloadDefaults(){
  const prefs=cloudControls.getPreferences();
  $("#saveRoot").value=prefs.saveRoot;$("#createFolder").checked=prefs.createFolder;downloadDefaultsTouched=false;
}
function configureDownloadNaming(config=downloadNaming.defaults){
  if(JSON.stringify(namingPreferences)===JSON.stringify(config))return;
  const select=$("#downloadNamingPreset");
  const selected=namingPreferences?.defaultId===config.defaultId && config.visible.includes(select.value)
    ? select.value : config.defaultId;
  const presets=downloadNaming.presets(config);
  visibleNamingPresets=config.visible.map(id=>presets.find(preset=>preset.id===id));
  select.replaceChildren(...visibleNamingPresets.map(preset=>new Option(preset.label,preset.id)));
  select.value=selected;
  namingPreferences=config;
  updateDownloadNamingPreview();
}
function updateDownloadNamingPreview(){
  const preset=visibleNamingPresets.find(row=>row.id===$("#downloadNamingPreset").value);
  const item=document.body.classList.contains("batch-mode") ? undefined : normalDetail.item || undefined;
  const page=currentDownloadPages(item)[0] ?? 0;
  $("#downloadNamingPreview").textContent=downloadNaming.preview(preset?.rule,item,page,$("#format").value || "source");
}
const browseOptions=createBrowseOptions({ready:async()=>{if(lastKnownLoggedIn===null)await syncAuthStatus();await cloudControls.ready();},save:patch=>cloudControls.savePreferences(patch),report:announceToast});
const cloudControls=createCloudControls({
  request:fetchJson,session:()=>({logged:lastKnownLoggedIn===true,generation:lastKnownAuthorizationGeneration,method:loginMethod}),
  login:()=>{void openAccount("home");},report:message=>showTaskDock("Pixiv",message,4500),
  captureAccountCounts:()=>accountView.captureCounts(),
  changed:(kind,id,state,previous,beforeCounts)=>{
    accountView.cloudChanged(kind,id,state,previous,beforeCounts);
    if(kind==="follow")discoveryView?.followingChanged(id,state);
  },
  cachedTags:()=>accountView.cachedTags(),cleared:clearAccountViews,
  prepareAccount:options=>Promise.all([accountView.prepare(options),discoveryView?.prepare(options)]),
  checkUpdates:options=>accountView.checkUpdates(options),
  clearStarted:()=>Promise.all([accountView.stopBackground(),discoveryView?.stopBackground()]),
  preferencesChanged:(prefs,sync,loaded,namingStamp)=>{
    if(loaded){mokuTheme.setMode(prefs.themeMode);configureDownloadNaming(prefs.downloadNaming);}
    browseOptions.configure(prefs,loaded);syncHomeSortControl();syncSearchSortControl();
    settingsView?.update(prefs,sync,loaded,namingStamp);
    const syncAction=accountSyncPresentation(prefs,sync,loaded);
    const syncButton=$("#accountSync");
    syncButton.disabled=lastKnownLoggedIn!==true || syncAction.disabled;
    syncButton.textContent=syncAction.busy?"正在同步…":"同步账号状态";
    $("#accountSyncStatus").textContent=lastKnownLoggedIn===true && syncAction.status!=="等待首次同步"?syncAction.status:"";
    accountView.configure(prefs,loaded);
    discoveryView?.configure(prefs,loaded);
    if(loaded){mediaBudget.configure(prefs.mediaMemory);applyPreviewLayout(prefs.previewLayout);applyPreviewAction(prefs.previewAction);imageViewer.setSize(prefs.previewSize);applySensitiveMask(prefs.sensitiveMask);}
    if(loaded && !initialDownloadDefaultsApplied){initialDownloadDefaultsApplied=true;if(!downloadDefaultsTouched)applyDownloadDefaults();}
  },
  official:async id=>{
    if(!window.pywebview?.api?.pixiv_official_author)return {ok:false,error:"请在 MOKU 桌面窗口中打开官网"};
    return window.pywebview.api.pixiv_official_author(id);
  },
});
settingsView=createAccountSettings({root:$("[data-account-settings]"),save:(patch,expected)=>cloudControls.savePreferences(patch,expected),
  syncNow:()=>cloudControls.refresh(),clearCache:()=>cloudControls.clearCache(),
  browse:chooseSaveFolder,
  report:announceToast});
mokuTheme.bindSave(async themeMode => {
  if (lastKnownLoggedIn === null) await syncAuthStatus();
  await cloudControls.savePreferences({themeMode});
}, error => showTaskDock("界面主题", error.message, 4500));
configureDownloadNaming();
$("#downloadNamingPreset").onchange=updateDownloadNamingPreview;
for (const id of ["saveRoot","quality","format","downloadNamingPreset","createFolder","groupArtworks","skipExisting"]) {
  $("#" + id).addEventListener(id === "saveRoot" ? "input" : "change", renderDetailDownloadProgress);
}
pixivDisplayView=createPixivDisplaySettings({root:$("[data-pixiv-display]"),request:requestAccount,
  session:()=>({logged:lastKnownLoggedIn===true,method:loginMethod,generation:lastKnownAuthorizationGeneration,browsingGeneration:lastKnownBrowsingGeneration}),
  reconcile:async result=>{
    if(result===null || result.authorizationGeneration!==lastKnownAuthorizationGeneration
      || result.browsingGeneration!==lastKnownBrowsingGeneration
      || (typeof result.workspaceScope==="string" && workspaceSync.scope!==result.workspaceScope))await syncAuthStatus();
  },
  login:async()=>{await openAccount("home");$("#authMethod").scrollIntoView({block:"center",behavior:"smooth"});$("#authMethod").focus({preventScroll:true});}});
$("#accountSync").onclick=()=>cloudControls.refresh();
document.querySelectorAll("[data-open-project-notice]").forEach(button=>{
  button.onclick=()=>showAppDialog($("#projectNotice"));
});
document.querySelectorAll("a[data-project-external]").forEach(link=>{
  link.onclick=event=>{
    if(event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey)return;
    const api=window.pywebview?.api;if(!api?.open_source_link)return;
    event.preventDefault();
    void api.open_source_link(link.href).then(result=>{if(!result.ok)showTaskDock("项目链接",result.error || "链接打开失败",5000);})
      .catch(()=>showTaskDock("项目链接","链接打开失败，可右键复制链接",5000));
  };
});
for(const id of ["saveRoot","createFolder"])$("#"+id).addEventListener("input",()=>{downloadDefaultsTouched=true;});
$("#openRequestSettings").onclick=()=>{helpDialog.close();void openAccount("settings");};

const artistPage = createArtistPage({
  root:$("#artistPanel"),fetchJson:(url,options)=>fetchJson(url,options,60000),nextRequestId:nextSearchRequestId,
  cancelRequest:id=>notifySearchCancellation(id),openArtist:openArtistPage,
  openArtwork:item=>{void select(-1,item);openDownloadPage();},
  onSort:order=>void changeGallerySort(order),onLoad:()=>void startGalleryLoad({refresh:galleryLoadComplete()}),
  changed:queueNavigationRecord,allowed:()=>!contextNavigationLocked(),escape:esc,
});

const galleryViews = createGalleryViews(() => lastKnownAuthorizationGeneration);
const galleryEntry = createGalleryEntry(galleryViews, artistLoads);
// Only an unstarted link for this exact query follows edits on the home form.
$("#searchForm").addEventListener("change", event => {
  if (searchPending || resultSelectionEnabled || !galleryEntry.intent || searchQueryFromForm() !== activeTagQuery) return;
  if (!["safety","workType","includeAi","fuzzySearch","datePreset","startDate","endDate"].includes(event.target.id)) return;
  if (!event.currentTarget.checkValidity()) return;
  const filters = readSearchFilters();
  if (galleryEntry.updatePendingFilters(filters)) activeSearchFilters = filters;
});
$("#homeSortControl").innerHTML=popularitySortMarkup("data-home-sort");
$("#homeSortControl").dataset.ready="1";
$("#homeSortControl").querySelector("[data-home-sort]").onclick=()=>{
  const kind=searchKind.value;
  browseOptions.choose(kind,browseOptions.order(kind)==="popular"?"default":"popular");syncHomeSortControl();
};

$("#searchSortControl").innerHTML=popularitySortMarkup("data-search-sort")+'<span id="searchSortStatus" class="popularity-status" role="status"></span>';
$("#searchSortControl").dataset.ready="1";
$("#searchSortControl").querySelectorAll("[data-search-sort]").forEach(button=>button.onclick=()=>void changeGallerySort(galleryEntry.order==="popular"?"default":"popular"));
$("#searchSortControl").querySelector("[data-popularity-start]").onclick=()=>void startGalleryLoad({refresh:galleryLoadComplete()});
function syncHomeSortControl(){
  const root=$("#homeSortControl");if(root.dataset.ready!=="1")return;
  setPopularitySort(root,browseOptions.order(searchKind.value));setPopularityLoad(root,false);
}

function galleryLoadComplete(){
  return resultSelectionEnabled && !galleryEntry.intent && galleryEntry.order===(activeSearchFilters.order || 'default');
}
function syncSearchSortControl(message){
  const root=$("#searchSortControl");
  if(root.dataset.ready!=="1")return;
  // Home and results share one scroll surface. Sorting belongs to the result list.
  root.hidden=activeSearchContext.kind==="uid" || (!resultSelectionEnabled && !galleryEntry.intent && !searchPending);
  const order=galleryEntry.order;
  setPopularitySort(root,order);
  const busy=galleryEntry.linked && !galleryEntry.stopping && Boolean(searchPending || searchLifecycle.sorting);
  setPopularityLoad(root,galleryEntry.linked,busy,browseOptions.buttonVisible(),galleryLoadComplete());artistPage.setLoading(galleryEntry.linked,busy,browseOptions.buttonVisible(),galleryLoadComplete());
  if(activeSearchContext.kind==="uid"){
    const snapshot=artistPage.snapshot();if(snapshot.sort!==order)artistPage.setSort(order,snapshot.sortMessage);
  }
  if(message!==undefined)$("#searchSortStatus").textContent=message;
}
function setGallerySort(order,message=""){
  galleryEntry.setOrder(order);
  if(activeSearchContext.kind==="uid")artistPage.setSort(order,message);
  else{
    setPopularitySort($("#searchSortControl"),order);
    $("#searchSortStatus").textContent=message;
  }
  syncSearchSortControl();
}

function gallerySortKey() {
  return galleryViews.key(activeTagQuery, activeSearchFilters);
}
function rememberGalleryView() {
  galleryViews.remember(gallerySortKey(), captureGalleryView());
}
function cancelGalleryPopularity(detach = false) {
  if (searchLifecycle.cancelSort(detach)) setGallerySort(activeSearchFilters.order === "popular" ? "popular" : "default");
}

function clearAccountViews(){
  accountView.clearCache();
  discoveryView?.clear();
  if(searchLifecycle.sorting){
    if(searchPending)cancelActiveSearch();
    cancelGalleryPopularity();
  }
  artistLoads.clear("popular");
  galleryViews.clearPopularity();

  const previous=searchLifecycle.active?.previous;
  if(previous)invalidateSortedSource(previous.source);
  const current=captureSearchState();
  if(invalidateSortedSource(current))restoreResultPage(current);
  pageHistory?.invalidateCachedViews(state=>invalidateSortedSource(state.source));
}

async function changeGallerySort(order){
  if(contextNavigationLocked())return;
  browseOptions.choose(galleryEntry.preferenceKind,order);
  if(galleryEntry.intent || galleryEntry.linked && !browseOptions.automatic() || activeSearchContext.kind==="author"){
    galleryEntry.waitForStart(order);
    cancelGalleryPopularity();
    cancelActiveSearch();
    artistPage.suspend();
    setGallerySort(order, "已选择，点击开始加载");
    return;
  }
  if(activeSearchContext.kind==="pid"){
    activeSearchFilters={...activeSearchFilters,order};setGallerySort(order);queueNavigationRecord();return;
  }
  if(!resultSelectionEnabled)return;
  const key=gallerySortKey();
  cancelGalleryPopularity();
  preserveViewport(window,preparePageNavigation);checkpointNavigation();
  if (order === "default" && activeSearchFilters.order !== "popular") {
    setGallerySort("default");
    return;
  }
  const saved = galleryViews.switchOrder(key, captureGalleryView(), order);
  if (saved) {
    restoreSortedView(saved);
    queueNavigationRecord();
    return;
  }
  if (order === "default") {
    const {order, popularityIndex, ...filters} = activeSearchFilters;
    await search(activeTagQuery, 1, filters, null, {preferenceKind: galleryEntry.preferenceKind});
    return;
  }
  await loadGalleryPopularity(1);
}
function restoreSortedView(saved){
  preserveViewport(window,()=>{artistPage.restore(saved.artist);restoreResultPage(saved.source);});
}
async function loadGalleryPopularity(page,{artistLoad=null,refresh=false,signal=null,restoring=false,throwOnFailure=false}={}){
  // A standalone sort must not replace the child sort of a live search.
  if (searchPending && !signal) return false;
  cancelGalleryPopularity();cancelSearchPrefetch();
  $("#searchFailure").replaceChildren();
  const load=restoring ? null : artistLoad || artistLoads.acquire(nextSearchRequestId(), {
    direct:true, sortOnly:true, order:"popular", page, refresh,
  },refresh);
  // A search owns its sort. Only a standalone sort releases its own load.
  const task=searchLifecycle.beginSort(signal,signal ? null : load);
  galleryEntry.reading("popular");
  const account=lastKnownAuthorizationGeneration,uid=activeSearchContext.value,filters={...activeSearchFilters};
  const author=activeSearchContext.kind==="uid",key=gallerySortKey();
  if (resultSelectionEnabled && filters.order === "popular") {
    task.page = page;
    renderPagination();
  }
  const request = galleryViews.beginPopularity(key, {refresh, restoring, page, index: filters.popularityIndex});
  page = request.page;
  let requestedIndex = request.index;
  setGallerySort("popular",author?"正在准备作者作品元数据…":"正在准备搜索候选池 · 最多 500 件…");
  try{
    const parameters={kind:author?"author":"search",uid:author?uid:"",query:author?"":activeTagQuery,fuzzy:String(Boolean(filters.fuzzy)),mode:filters.mode,workType:filters.workType,
      includeAi:String(filters.includeAi),startDate:filters.startDate || "",endDate:filters.endDate || "",page:String(page),
      index:requestedIndex,refresh:request.refresh?"1":"0"};
    const progress=state=>{
      if(task.isCurrent()){
        request.checkpoint(state.index);
        setGallerySort("popular",state.ready?`${author?"全部可见作品":"本次搜索候选池"} · ${state.total} 件`:`已读取 ${state.loaded} 件${state.counted?` · 已核对 ${state.counted} 件收藏数`:""}${state.missing?` · ${state.missing} 件缺少收藏数`:""}，正在准备…`);
      }
    };
    const read=async (signal,notify)=>{
      const events={signal,progress(state){requestedIndex=state.index;notify(state);}};
      try{
        return await readPopularityPage(requestAccount,parameters,events);
      }catch(error){
        if(restoring || !requestedIndex || !["cache_miss","source_changed"].includes(error.errorKind) ||
          signal.aborted || account!==lastKnownAuthorizationGeneration)throw error;
        galleryViews.invalidate(key);
        page=1;
        return readPopularityPage(requestAccount,{...parameters,index:"",page:"1",refresh:"1"},events);
      }
    };
    const result=await (load?load.read(task.signal,read,progress):read(task.signal,progress));
    if(!task.isCurrent() || account!==lastKnownAuthorizationGeneration)return false;
    task.page = null;
    request.complete();
    searchGeneration++;
    items=result.items;currentPage=result.page;pageNumbers=[1,result.pages];firstAvailablePage=1;preloadedThrough=result.pages;
    searchHasMore=false;searchOrderingPending=false;resultSelectionEnabled=true;
    activeSearchFilters={...filters,order:"popular",popularityIndex:result.index};activeSearchSnapshotId=`pop-${result.index}`;
    searchLoadedAt=Date.now();reconcileSelectedArtworkPreviews(items);
    $("#count").textContent=`${result.total} 件`;
    render();renderPagination();setGallerySort("popular",`${author?"全部可见作品":"本次搜索候选池"} · ${result.total} 件`);
    if(!searchPending && !restoring)rememberGalleryView();
    queueNavigationRecord();
    return true;
  }catch(error){
    if(throwOnFailure)throw error;
    if(!task.signal.aborted && task.isCurrent()){
      setGallerySort(activeSearchFilters.order==="popular"?"popular":"default");
      if(!restoring)showSearchFailure("排序未完成",error,()=>loadGalleryPopularity(page));
    }
    return false;
  } finally {
    if (task.finish()) {
      if (task.page != null) renderPagination();
      syncSearchSortControl();
    }
  }
}

async function openLinkedSearch(tag,returnTarget,options={}){
  const revision=navigationRevision;
  try{
    try{await browseOptions.ready();}
    catch(error){console.warn("Linked search will use the last available browsing preferences",error);}
    if(revision!==navigationRevision)return;
    detachedSearchKey=null;
    const match=tag.match(/^\s*(pid|uid|author)\s*[:：]\s*(.+)$/i);
    const context=match?{kind:match[1].toLowerCase(),value:match[2].trim()}:{kind:"tags",value:tag};
    const filters=readSearchFilters(),order=options.order || browseOptions.order(context.kind);
    galleryEntry.open({tag, page: options.page || 1, filters, returnTarget, order, preferenceKind: context.kind});
    cancelSearchPrefetch();
    activeTagQuery=tag;activeSearchContext=context;activeSearchFilters={...filters};activeSearchSnapshotId=null;
    items=[];currentPage=1;pageNumbers=[1];preloadedThrough=1;firstAvailablePage=1;searchHasMore=false;searchOrderingPending=false;resultSelectionEnabled=false;
    contextReturns.gallery=returnTarget;searchSurface="gallery";
    if(context.kind==="uid")artistPage.prepareProfile(context.value,order,!browseOptions.automatic());
    else if(context.kind==="author")artistPage.showName(context.value,{loading:false,paused:true});
    else artistPage.clear();
    $("#tag").value=tag;syncSearchKind();$("#tagTitle").textContent=context.value;$("#count").textContent="选择排序后点击开始加载";
    render();$("#pagination").innerHTML="";scrollToResults();setGallerySort(order);queueNavigationRecord();
    if (galleryEntry.resume(context.kind, options.start || browseOptions.automatic())) await startGalleryLoad();
  }catch(error){if(revision===navigationRevision)announceToast(error.message);}
}
async function startGalleryLoad({restoring=false,refresh=false}={}){
  if(searchPending || searchLifecycle.sorting){
    const wanted = galleryEntry.order;
    galleryEntry.stop();
    artistPage.suspend();
    cancelGalleryPopularity();
    cancelActiveSearch();
    galleryEntry.setOrder(wanted);
    if (!searchPending) renderPagination();
    syncSearchSortControl();return;
  }
  if((contextNavigationLocked() && !restoring) || pageRefreshPending)return;
  if(selection.locked || workspaceSync.loading){
    if (galleryEntry.intent) {
      galleryEntry.waitForDownload();
      $("#count").textContent = "采集篮解锁后继续加载";
    } else {
      showTaskDock("暂时无法重新加载","请等待下载或采集篮同步完成。",3000);
    }
    return;
  }
  const revision = navigationRevision, order = galleryEntry.order;
  const {saved, target: intent, artistLoad, manualRefresh} = galleryEntry.start(activeSearchContext.kind, {
    tag: activeTagQuery, page: 1, filters: {...activeSearchFilters},
    returnTarget: contextReturns.gallery, preferenceKind: galleryEntry.preferenceKind,
  }, refresh);
  if (saved) {
    restoreSortedView(saved);
    syncSearchSortControl();
    queueNavigationRecord();
    return;
  }
  const committed=await search(intent.tag,manualRefresh?1:intent.page,intent.filters,null,
    {artistLoad,manualRefresh,returnTarget:intent.returnTarget,order,preferenceKind:intent.preferenceKind});
  if(revision!==navigationRevision)return;
  if (committed) galleryEntry.committed();
  syncSearchSortControl();queueNavigationRecord();
}
function openArtistPage(userId,options={}){
  const source=preparePageNavigation();
  if(source?.artist?.kind==="candidates" && !options.order)options={...options,order:galleryEntry.order};
  const parent = source?.view === "detail"
    ? pageHistory.find(page => page.key === source.contextReturns.detail?.key)
    : source;
  const canReturn = parent?.view === "account" || parent?.view === "discovery" ||
    (parent?.view === "gallery" && parent.artist?.kind !== "profile");
  const tag=userId?`uid:${userId}`:`author:${options.name}`;
  void openLinkedSearch(tag,canReturn ? {key:parent.key} : null,options);
}

document.addEventListener("click",event=>{
  const link=event.target.closest("[data-artist-id],[data-tag-name]");
  if(!link)return;
  event.preventDefault();
  if(contextNavigationLocked() || mokuHasSelectedText(link))return;
  if(link.dataset.artistId)openArtistPage(link.dataset.artistId);
  else{const parent=preparePageNavigation();void openLinkedSearch(link.dataset.tagName,parent?{key:parent.key}:null);}
});

const galleryInteraction = createGalleryInteraction({
  grid,
  allowed: () => !contextNavigationLocked(),
  openArtwork: index => { void select(index); openDownloadPage(); },
  openArtist: item => {
    if (!item.userId) return;
    openArtistPage(item.userId);
  },
  report: message => showTaskDock("预览加载失败", message, 4000),
});

async function requestAccount(url,options={}) {
  const {onPromote,...fetchOptions}=options;
  if(fetchOptions.method && fetchOptions.method!=="GET")return fetchJson(url,fetchOptions,60000);
  const id=nextSearchRequestId(),cancel=()=>notifySearchCancellation(id);
  const {signal}=fetchOptions;
  signal?.throwIfAborted();
  signal?.addEventListener("abort",cancel,{once:true});
  onPromote?.(()=>promotePixivRead(id,signal));
  try{
    const result=await fetchJson(`${url}${url.includes("?")?"&":"?"}requestId=${encodeURIComponent(id)}`,fetchOptions,url.startsWith("/api/popularity?")?90000:60000);
    if(typeof result.workspaceScope==="string" && typeof workspaceSync.scope==="string"
      && workspaceSync.scope!==result.workspaceScope)void syncAuthStatus();
    return result;
  }
  catch(error){
    if(error.timedOut && !signal?.aborted)void cancel();
    throw error;
  }
  finally{signal?.removeEventListener("abort",cancel);}
}
const downloadStatistics=createDownloadStatistics({root:$("#downloadStatistics"),request:fetchJson});
const accountView=createAccountPage({root:$("#accountPage"),request:requestAccount,escape:esc,statistics:downloadStatistics,
  readCacheRevision:cloudControls.readCacheRevision,
  allowed:()=>!contextNavigationLocked(),changed:queueNavigationRecord,
  selected:id=>selection.has(id),canChoose:()=>!selection.locked && !workspaceSync.loading,choose:(item,checked,origin)=>toggleArtworkSelection(item,checked,origin),
  openUpdates:scope=>openDiscovery({kind:"following",scope},true),
  openArtist:id=>{accountOrigin=true;openArtistPage(id);},
  openArtwork:(item,origin)=>{accountOrigin=true;void select(-1,item,origin.context);openDownloadPage();},
  installImages:installImageFallbacks,attachUgoira:attachUgoiraHoverTargets,
  report:message=>showTaskDock("账户",message,4000),mode:()=>readSearchFilters().mode,
  signedIn:()=>lastKnownLoggedIn===true,generation:()=>lastKnownAuthorizationGeneration,connectionChanged:syncAppConnection,
  settingsReady:()=>Promise.all([cloudControls.ready(),pixivDisplayView.load()]),
  autoPrepare:()=>cloudControls.getPreferences().autoSync,
  getWork:id=>[normalDetail.item,basketDetail.item,...items,...selection.snapshot()].find(item=>item?.id===id) || null,
  getAuthor:id=>{
    const profile=artistPage.snapshot().profile;
    if(profile?.userId===id)return {id,name:profile.name,avatar:profile.avatar,bio:profile.description,bioLoaded:true,isNew:false};
    const work=[normalDetail.item,basketDetail.item,...items,...selection.snapshot()].find(item=>item?.userId===id);
    return work?{id,name:work.artist,avatar:"",bio:"",bioLoaded:false,isNew:false}:null;
  },
});

discoveryView=createDiscoveryPage({root:$("#discoveryPage"),request:requestAccount,escape:esc,
  viewed:rows=>accountView.seenWorks(rows),
  beginFeedVisit:accountView.beginFeedVisit,
  allowed:()=>!contextNavigationLocked(),signedIn:()=>lastKnownLoggedIn===true,generation:()=>lastKnownAuthorizationGeneration,
  changed:()=>{queueNavigationRecord();void cloudControls.hydrate();},
  openArtwork:(item,origin)=>{accountOrigin=false;void select(-1,item,origin.context);openDownloadPage();},
  openArtist:id=>{accountOrigin=false;openArtistPage(id);},
  choose:toggleArtworkSelection,selected:id=>selection.has(id),canChoose:()=>!selection.locked && !workspaceSync.loading,
  installImages:installImageFallbacks,attachUgoira:attachUgoiraHoverTargets,
  report:message=>showTaskDock("发现",message,4000),browse:browseOptions,autoPrepare:()=>cloudControls.getPreferences().autoSync,
  backgroundAllowed:()=>cloudControls.canPrepareBackground()});

async function openDiscovery(options={},linked=false){
  const source=preparePageNavigation();
  const parent=linked?source:null,revision=navigationRevision;
  closeAllViewer();closeBasketPage();accountOrigin=false;contextReturns=parent?{discovery:{key:parent.key}}:{};
  setWorkspace("discovery");
  if(lastKnownLoggedIn===null){
    await syncAuthStatus();
    if(revision!==navigationRevision || activeWorkspace!=="discovery")return;
  }
  await Promise.all([discoveryView.open(options),syncAuthStatus()]);
  if(revision===navigationRevision && activeWorkspace==="discovery")queueNavigationRecord();
  return revision===navigationRevision && activeWorkspace==="discovery" && !discoveryView.snapshot().waiting;
}

async function openAccount(view) {
  preparePageNavigation();
  const revision=navigationRevision;
  closeAllViewer();closeBasketPage();accountOrigin=true;
  contextReturns={};
  setWorkspace("account");
  if(lastKnownLoggedIn===null){
    await syncAuthStatus();
    if(revision!==navigationRevision || activeWorkspace!=="account")return;
  }
  const loading=accountView.open(view?{view}:undefined);
  await Promise.all([loading,syncAuthStatus()]);
  if(revision===navigationRevision && activeWorkspace==="account")queueNavigationRecord();
}

const sourceSearchView=createSourceSearch({root:$("#reversePage"),settingsRoot:$("[data-source-settings]"),
  installImages:installImageFallbacks,
  request:fetchJson,escape:esc,changed:queueNavigationRecord,allowed:()=>!contextNavigationLocked(),report:announceToast,
  openArtwork:async id=>{
    if(contextNavigationLocked())return;
    const parent=preparePageNavigation();accountOrigin=false;closeAllViewer();
    await openLinkedSearch(`pid:${id}`,parent,{start:true});
  },
  openExternal:(url,event)=>{
    const api=window.pywebview?.api;if(!api?.open_source_link)return;
    event.preventDefault();
    void api.open_source_link(url).then(result=>{if(!result.ok)announceToast(result.error);}).catch(()=>announceToast("来源链接打开失败，可右键复制链接"));
  },
  preview:(row,thumb)=>imageViewer.open({item:{id:row.id,source:"saucenao",title:row.title || row.indexName || "来源预览",pages:1,width:0,height:0,thumb:row.thumb,
    pageImages:[{regular:row.thumb,original:"",width:0,height:0}]},preview:thumb,allowOriginal:false}),
});
$("#sourceSearchEntry").onclick=async()=>{
  if(contextNavigationLocked())return;
  const parent=preparePageNavigation();
  closeAllViewer();closeBasketPage();accountOrigin=false;contextReturns=parent?{reverse:{key:parent.key}}:{};
  workspaceReturn=null;setWorkspace("reverse");await sourceSearchView.open();queueNavigationRecord();
};

function render() {
  return preserveViewport(window,()=>{
  syncSearchSortControl();
  searchImageReveals.clear();
  galleryInteraction.reset({immediate:true});
  galleryPreviewCache.park(grid);
  gallery.classList.add("in");
  grid.className = "grid";
  updateSelectionBar();
  if(galleryEntry.intent && !resultSelectionEnabled && !items.length){
    renderedAuthorWorks=null;
    galleryInteraction.clear();grid.innerHTML='<p class="empty-state">选好排序后，点击开始加载。</p>';return;
  }
  if (!items.length) {
    renderedAuthorWorks=null;
    galleryInteraction.clear();
    grid.innerHTML = currentPageNeedsMoreResults()
      ? (searchOrderingPending
        ? '<p class="empty-state">已读取作品，正在确认日期排序；可点击“继续加载本页”继续确认有序结果。</p>'
        : '<p class="empty-state">本次尚未找到符合条件的作品，可点击“继续加载本页”再查一段。</p>')
      : '<p class="empty-state">当前页没有符合筛选条件的作品，请检查作品类型、AI、日期和内容范围。</p>';
    return;
  }

  recentlyRevealedPoster=null;searchMaskRevealedAt=-Infinity;
  grid.innerHTML = renderArtworkCards(items,{escape:esc,selected:id=>selection.has(id),maskSensitive:["search","both"].includes(sensitiveMaskScope)});
  galleryPreviewCache.mount(grid,JSON.stringify([activeTagQuery,activeSearchSnapshotId,currentPage,activeSearchFilters]));
  installImageFallbacks(grid);
  attachUgoiraHoverTargets(grid);

  galleryInteraction.mount(items);
  grid.querySelectorAll("[data-select]").forEach((box) => {
    box.onchange = () => {
      const accepted = toggleArtworkSelection(items[Number(box.dataset.select)], box.checked);
      if (!accepted) box.checked = selection.has(items[Number(box.dataset.select)].id);
    };
  });
  const author=activeSearchContext.kind==="uid"?activeSearchContext.value:null;
  if(!author || !resultSelectionEnabled)renderedAuthorWorks=null;
  else if(renderedAuthorWorks?.items!==items || renderedAuthorWorks.author!==author ||
      renderedAuthorWorks.generation!==lastKnownAuthorizationGeneration){
    renderedAuthorWorks={author,items,generation:lastKnownAuthorizationGeneration,acknowledged:false};
  }
  markAuthorWorksViewed();
  });
}

function markAuthorWorksViewed(){
  const shown=renderedAuthorWorks;
  if(!shown || shown.acknowledged || shown.items!==items || document.hidden ||
      searchSurface!=="gallery" || activeSearchContext.kind!=="uid" || activeSearchContext.value!==shown.author ||
      activeScrollSurface()!==window || !lastKnownLoggedIn || shown.generation!==lastKnownAuthorizationGeneration)return;
  shown.acknowledged=true;
  void accountView.seenWorks(shown.items.filter(work=>work.userId===shown.author)).catch(error=>{
    if(renderedAuthorWorks!==shown || shown.generation!==lastKnownAuthorizationGeneration)return;
    shown.acknowledged=false;
    console.warn("Unable to save the viewed artist works",error);
  });
}

function renderPagination() {
  const pagination = $("#pagination");
  const targetPage = searchLifecycle.paging?.page ?? currentPage;
  const canLoadNext = targetPage < preloadedThrough || (targetPage === currentPage && searchHasMore);
  const incomplete = targetPage === currentPage && currentPageNeedsMoreResults();
  const nextPage = incomplete ? currentPage : targetPage + 1;
  const nextLabel = incomplete ? "继续加载当前页" : (targetPage < preloadedThrough ? "下一页" : "继续加载下一页");
  // Cache residency is not a navigation boundary: evicted pages can be reloaded.
  const lastPage = Math.max(targetPage, currentPage, preloadedThrough, ...pageNumbers.filter(Number.isInteger));
  const visiblePages = new Set([1, currentPage, lastPage]);
  for (let number = Math.max(1, targetPage - 2); number <= Math.min(lastPage, targetPage + 2); number += 1) visiblePages.add(number);
  const navigationPages = [...visiblePages].sort((a, b) => a - b).flatMap((number, index, pages) => (
    index && number > pages[index - 1] + 1 ? [null, number] : [number]
  ));
  pagination.innerHTML = `<button ${targetPage <= 1 ? "disabled" : ""} data-page="${targetPage - 1}" aria-label="上一页">←</button>${navigationPages.map((number) => number === null ? '<span class="page-gap">…</span>' : `<button class="${number === currentPage ? "active" : ""}" ${incomplete && number > currentPage ? "disabled" : ""} data-page="${number}">${number}</button>`).join("")}<button ${canLoadNext ? "" : "disabled"} data-page="${nextPage}" aria-label="${nextLabel}">${incomplete ? "继续加载本页" : "→"}</button>`;
  pagination.querySelectorAll("button:not([disabled])").forEach((button) => {
    button.onclick = () => {
      navigateToPage(Number(button.dataset.page));
    };
  });
  updatePaginationDock();
  updateFloatingChrome();
}

function updatePaginationDock() {
  const dock = document.querySelector(".pagination-dock");
  const hasPagination = Boolean($("#pagination").children.length) || selection.size > 0;
  const overlayOpen = activeScrollSurface() !== window;
  const galleryRect = $("#gallery").getBoundingClientRect();
  const dockTop = window.innerHeight - (dock.offsetHeight || 0);
  const dockOverGallery = galleryRect.top < dockTop && galleryRect.bottom > dockTop;
  dock.classList.toggle("is-visible", hasPagination && !overlayOpen && dockOverGallery);
  const rail = document.querySelector('.page-rail');
  const railHidden = false;
  if (rail.hidden !== railHidden) rail.hidden = railHidden;
  const sections = ['home', 'gallery'];
  const marker = window.innerHeight * .4;
  const active = libraryWorkspaceOpen() ? activeWorkspace
    : basketPageOpen() ? "basket"
    : activeWorkspace === "download" ? (accountOrigin ? "account" : "detail")
    : searchSurface === "gallery" && activeSearchContext.kind === "uid" ? "gallery"
    : sections.reduce((current, id) => $(`#${id}`).getBoundingClientRect().top <= marker ? id : current, 'home');
  rail.querySelectorAll('a, button').forEach(link => {
    if (link.hash === `#${active}` || link.dataset.view === active) {
      if (link.getAttribute('aria-current') !== 'location') link.setAttribute('aria-current', 'location');
    } else if (link.hasAttribute('aria-current')) link.removeAttribute('aria-current');
  });
}

function activeScrollSurface() {
  if (!$("#allViewer").hidden) return $("#allViewer");
  if (libraryWorkspaceOpen()) return $(`#${activeWorkspace}Page`);
  if (basketPageOpen()) return $("#basketPage");
  if (activeWorkspace === "download") return $("#downloadPage");
  return window;
}

function updateFloatingChrome() {
  const surface = activeScrollSurface();
  const overlayOpen = surface !== window;
  const scrollOffset = surface === window ? window.scrollY : surface.scrollTop;
  const header = document.querySelector('.app-header');
  const compact = overlayOpen || (searchSurface === "gallery" && activeSearchContext.kind === "uid");
  document.documentElement.classList.toggle("compact-chrome", compact);
  header.hidden = compact && windowControls.hidden;
  const chromeHeight = header.offsetHeight;
  const chromeValue = `${chromeHeight}px`;
  if (document.documentElement.style.getPropertyValue("--chrome-height") !== chromeValue) {
    document.documentElement.style.setProperty("--chrome-height", chromeValue);
  }
  $("#backTop").classList.toggle("is-visible", scrollOffset > 600);
  const entry = $("#basketEntry");
  const count = selection.size;
  if (entry.classList.contains("is-visible")) entry.classList.remove("is-visible");
  const rail = document.querySelector('.page-rail');
  const railHidden = false;
  if (rail.hidden !== railHidden) rail.hidden = railHidden;
  if ($("main").inert !== overlayOpen) $("main").inert = overlayOpen;
  if ($("footer").inert !== overlayOpen) $("footer").inert = overlayOpen;
  for (const id of ["downloadPage", "basketPage", "historyPage", "accountPage", "discoveryPage", "reversePage"]) {
    const page = $(`#${id}`), inert = overlayOpen && page !== surface;
    if (page.inert !== inert) page.inert = inert;
  }
  const label = `采集篮 ${count} 作品 · ${selectedPageCount()} 张`;
  if (entry.textContent !== label) entry.textContent = label;
  const disabled = selection.locked || searchPending;
  if (entry.disabled !== disabled) entry.disabled = disabled;
  queueNavigationRecord(true);
}

// Keep page state intact while releasing media owned by inactive views.
function syncPreviewResources({releaseIdle = null} = {}) {
  mediaBudget.schedule();
  const surface = activeScrollSurface();
  markAuthorWorksViewed();
  const normalVisible = detailStageVisible(surface, false);
  const basketDetailVisible = detailStageVisible(surface, true);
  const basketVisible = !document.hidden && surface === $("#basketPage");
  normalDetailView.setVisible(normalVisible);
  basketDetailView.setVisible(basketDetailVisible);
  if (normalVisible && normalDetail.needsRender && normalDetail.item) refreshDetailControls(normalDetail.item, false, {sync:false});
  if (basketDetailVisible && basketDetail.needsRender && basketDetail.item) refreshDetailControls(basketDetail.item, true, {sync:false});
  if (!document.hidden && pendingViewerDetail && surface === $("#allViewer")) {
    const item = pendingViewerDetail;
    pendingViewerDetail = null;
    if (item === activeDetail().item) renderViewerWindow(item);
  }
  if (basketVisible && basketReturnMode === "picker") {
    if (!basketThumbnailObserver) loadBasketThumbnails();
  } else if (basketThumbnailObserver || basketThumbnailQueue.length || basketThumbnailControllers.size) {
    stopBasketThumbnails();
  }
  for (const [selector, visible] of [
    ["#deck, #collectionPages", normalVisible],
    ["#basketDetailDeck, #basketPages", basketDetailVisible],
  ]) {
    let needsRelease = false;
    document.querySelectorAll(selector).forEach(root => {
      if (visible) {
        const suspended = root.querySelectorAll("img[data-suspended-src]");
        if (suspended.length) installImageFallbacks(root);
        suspended.forEach(img => {
          const source = img.dataset.suspendedSrc;
          delete img.dataset.suspendedSrc;
          img.src = source;
        });
      } else {
        root.querySelectorAll("img[src], img[data-failed-preview-src]").forEach(img => {
          const source = img.getAttribute("src") || img.dataset.failedPreviewSrc;
          if (!source) return;
          if (releaseIdle === selector) {
            // Retire the old request owner so its queued errors cannot affect
            // the image restored on the next visit.
            const suspended = img.cloneNode(false);
            suspended.dataset.suspendedSrc = source;
            suspended.removeAttribute("src");
            delete suspended.dataset.fallbackReady;
            delete suspended.dataset.detailRefreshAttemptedUrl;
            delete suspended.dataset.failedPreviewSrc;
            img.replaceWith(suspended);
            img.removeAttribute("src");
          } else needsRelease = true;
        });
      }
    });
    if (needsRelease) {
      if (!detailImageIdleTimers.has(selector)) {
        detailImageIdleTimers.set(selector, setTimeout(() => syncPreviewResources({releaseIdle: selector}), 30000));
      }
    } else {
      clearTimeout(detailImageIdleTimers.get(selector));
      detailImageIdleTimers.delete(selector);
    }
  }
}

function schedulePaginationDockUpdate() {
  if (paginationDockFrame !== null) return;
  const run = () => {
    paginationDockFrame = null;
    updatePaginationDock();
    updateFloatingChrome();
  };
  paginationDockFrame = 1;
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(run);
  else setTimeout(run, 16);
}

window.addEventListener("scroll", schedulePaginationDockUpdate, { passive: true });
window.addEventListener("resize", schedulePaginationDockUpdate, { passive: true });
document.querySelectorAll('.page-rail a').forEach(link => link.addEventListener('click', event => {
  event.preventDefault();
  navigatePrimary(link.hash);
}));
document.querySelector('.brand').addEventListener('click', event => { event.preventDefault(); navigatePrimary('#home'); });
for (const id of ["basketPage", "allViewer", "downloadPage", "historyPage", "accountPage", "discoveryPage", "reversePage"]) {
  $(`#${id}`).addEventListener("scroll", schedulePaginationDockUpdate, { passive: true });
}

function contextNavigationLocked() {
  return Boolean(pageHistory?.status().restoring);
}

function syncNavigationAvailability() {
  document.querySelector('.page-rail').querySelectorAll('a, button').forEach(link => {
    if(!["pageBack","pageForward"].includes(link.id))link.setAttribute('aria-disabled', 'false');
  });
  syncPageHistoryControls();
}

function libraryWorkspaceOpen() {
  return ["history", "account", "discovery", "reverse"].includes(activeWorkspace);
}

function pruneNavigationCache(entries,cursor) {
  const focus=entries[cursor].source,retained=new Set(),now=Date.now();
  const order=entries.map((_,index)=>index).sort((a,b)=>Math.abs(a-cursor)-Math.abs(b-cursor));
  for(const index of order){
    const state=entries[index],source=state.source;
    if(source.items===null || (!source.ready && state.artist?.kind!=="candidates"))continue;
    const key=JSON.stringify([source.query,source.snapshot,source.page,source.filters]);
    const far=source.snapshot && source.snapshot===focus.snapshot && source.query===focus.query && Math.abs(source.page-focus.page)>SEARCH_KEEP_BEHIND;
    if(index!==cursor && (far || (!retained.has(key) && (now-state.cachedAt>30*60*1000 || retained.size>=8)))){
      // Keep navigation identity and position, release only the cached payload.
      source.items=null;state.artist=null;
      if(state.normal)state.normal={...state.normal,item:null};
    }else retained.add(key);
  }
  searchPageCache.prune(retained);
  galleryPreviewCache.prune(new Set([...retained,...searchPageCache.warmKeys()]));
}

function preparePageNavigation({record=true,keepNormalRead=false}={}) {
  const recordOutgoing=record && pageHistory?.canRecord();
  const load=searchLifecycle.load;
  if(load?.intent.direct && artistLoads.has(load.key))detachedSearchKey=load.key;
  cancelGalleryPopularity(true);
  navigationRevision++;
  $("#searchFailure").replaceChildren();
  pageHistory?.cancelRestore();
  pageRefreshController?.abort();pageRefreshController=null;pageRefreshPending=false;
  if(searchPending){
    if(!load?.intent.direct)galleryEntry.leave(load);
    const previous=searchLifecycle.reset({detach:true});
    searchPending=false;searchGeneration++;
    if(previous)restoreInterruptedSearch(previous);
    grid.setAttribute("aria-busy","false");
    searchButton.textContent="开始寻找";cancelSearchButton.hidden=true;
  }
  if(recordOutgoing)checkpointNavigation();
  invalidateDetailView({keepNormalRead});
  syncSearchScopedControls();
  return pageHistory?.current() || null;
}

function resumeUnlockedSearch() {
  if (selection.locked || workspaceSync.loading || contextNavigationLocked() || activeScrollSurface() !== window) return;
  if (detachedSearchKey && resumeDetachedSearch()) return;
  if (searchSurface === "gallery" && galleryEntry.intent?.waitingForDownload) void startGalleryLoad();
}

function resumeDetachedSearch(){
  const load=artistLoads.get(detachedSearchKey);
  if(!load){detachedSearchKey=null;return false;}
  if(selection.locked || workspaceSync.loading)return true;
  detachedSearchKey=null;
  const intent=load.intent;
  if(intent.sortOnly)void loadGalleryPopularity(intent.page,{artistLoad:load,refresh:intent.refresh});
  else void search(intent.tag,intent.page,intent.filters,intent.snapshotId,{...intent,artistLoad:load});
  return true;
}

function captureSearchState() {
  return {query:activeTagQuery,page:currentPage,filters:{...activeSearchFilters},context:{...activeSearchContext},snapshot:activeSearchSnapshotId,
      items:items.slice(),pages:pageNumbers.slice(),first:firstAvailablePage,through:preloadedThrough,hasMore:searchHasMore,
      ordering:searchOrderingPending,ready:resultSelectionEnabled,label:$("#tagTitle").textContent,count:$("#count").textContent,loadedAt:searchLoadedAt,sortMessage:$("#searchSortStatus")?.textContent || "",...galleryEntry.snapshot()};
}

function captureGalleryView() {
  return {
    source:captureSearchState(),
    artist:{...artistPage.snapshot(),...(galleryEntry.intent && searchPending?{paused:true}:{})},
  };
}

function capturePageIdentity() {
  const baseView = libraryWorkspaceOpen() ? activeWorkspace : basketPageOpen() ? "basket"
    : activeWorkspace === "download" ? (document.body.classList.contains("batch-mode") ? "batch" : "detail") : searchSurface;
  const view = $("#allViewer").hidden ? baseView : "viewer";
  const sourceKey=JSON.stringify([activeTagQuery,currentPage,activeSearchFilters]);
  const identity = view === "reverse" ? "reverse" : view === "discovery" ? JSON.stringify(discoveryView.snapshot()) : view === "account" ? "account" : view === "home" || view === "gallery" ? `${accountOrigin}:${sourceKey}`
    : view === "basket" ? `${basketReturnMode}:${basketDetail.item?.id || ""}`
    : view === "detail" || view === "viewer" ? `${accountOrigin}:${baseView}:${activeDetail().artworkId || ""}:${sourceKey}` : "";
  return {key:JSON.stringify([view,identity]),view,baseView};
}

function capturePageState() {
  const {key,view,baseView}=capturePageIdentity();
  const normal=normalDetail;
  const form=Object.fromEntries(["tag","safety","workType","datePreset","startDate","endDate"].map(id=>[id,$(`#${id}`).value]));
  form.chosenSearchKind=chosenSearchKind;
  form.includeAi=$("#includeAi").checked;form.fuzzySearch=$("#fuzzySearch").checked;
  return {
    key,view,baseView,cachedAt:Date.now(),authorization:lastKnownAuthorizationGeneration,detachedSearchKey,
    ...captureGalleryView(),
    form,searchSurface,account:accountView.snapshot(),discovery:discoveryView.snapshot(),reverse:sourceSearchView.snapshot(),accountOrigin,contextReturns:{...contextReturns},batch:document.body.classList.contains("batch-mode"),workspaceReturn,
    normal:deferredDetail || (normal.context ? {item:normal.item,context:normal.context,page:normalDetailView.state().page,offset:normal.pageOffset,loadedAt:normal.loadedAt} : null),
    normalId:deferredDetail?.id ?? normal.artworkId,
    history:baseView==="history" ? historyView.snapshot() : null,
    basket:basketPageOpen() ? {mode:basketReturnMode,id:basketDetail.item?.id || null,offset:basketDetail.pageOffset,artworkOffset:basketArtworkOffset,
      originWorkspace:basketDetail.originWorkspace,stagePage:basketDetailView.state().page} : null,
    quality:deferredDetail?.quality ?? $("#quality").value,format:deferredDetail?.format ?? $("#format").value,viewerOffset:viewerPageOffset,
    download:{batchDraftId,saveRoot:$("#saveRoot").value,createFolder:$("#createFolder").checked,groupArtworks:$("#groupArtworks").checked,skipExisting:$("#skipExisting").checked,namingPreset:$("#downloadNamingPreset").value},
    scroll:{window:{left:window.scrollX,top:window.scrollY},download:$("#downloadPage").scrollTop,basket:$("#basketPage").scrollTop,
      history:$("#historyPage").scrollTop,account:$("#accountPage").scrollTop,discovery:$("#discoveryPage").scrollTop,reverse:$("#reversePage").scrollTop,viewer:$("#allViewer").scrollTop},
  };
}

function checkpointNavigation() {
  if(pageHistory?.canRecord())pageHistory.record(capturePageState());
}
function queueNavigationRecord(deferred=false) {
  clearTimeout(navigationRecordTimer);navigationRecordTimer=null;
  if(!pageHistory?.canRecord())return;
  if(deferred){navigationRecordTimer=setTimeout(()=>{navigationRecordTimer=null;queueNavigationRecord();},160);return;}
  if(navigationRecordFrame!==null)return;
  navigationRecordFrame=requestAnimationFrame(()=>{
    navigationRecordFrame=null;
    if(!searchPending)checkpointNavigation();
  });
}
function syncPageHistoryControls() {
  const state=pageHistory?.status() || {back:false,forward:false,restoring:false};
  const locked=state.restoring;
  const finishedRestore=!locked && document.body.classList.contains("navigation-restoring");
  document.body.classList.toggle("navigation-restoring",state.restoring);
  if(finishedRestore)queueMicrotask(syncSearchScopedControls);
  for(const [id,available] of [["pageBack",state.back],["pageForward",state.forward]]){
    const button=$(`#${id}`);button.disabled=locked || !available;button.setAttribute("aria-disabled",String(button.disabled));
  }
  const currentKey=capturePageIdentity().key;
  document.querySelectorAll("[data-context-back]").forEach(button=>{
    const target=contextReturns[button.dataset.returnSurface],parent=target && target.key!==currentKey && pageHistory?.find(page=>page.key===target.key);
    button.hidden=!parent;
    if(!parent)return;
    button.textContent=`← 返回${target.label || navigationPageLabel(parent,{baseView:basketPageOpen()?"basket":activeWorkspace})}`;button.disabled=locked;
    button.setAttribute("aria-label",button.textContent);
  });
}

function navigationPageLabel(page,current) {
  if(page.view==="home")return "首页";
  if(page.view==="gallery")return page.artist?.kind==="profile"?"作者主页":page.artist?.kind==="candidates"?"作者选择":"搜索结果";
  if(page.view==="basket")return page.basket?.mode==="detail"?"采集篮详情":"采集篮";
  if(page.view==="account")return "我的账号";
  if(page.view==="discovery")return "发现";
  if(page.view==="reverse")return "以图找图";
  if(page.view==="history")return "下载历史";
  if(page.view==="viewer")return "图片浏览";
  if(page.baseView==="batch" || current.baseView==="basket")return "下载页";
  return "作品详情";
}
function assertNavigationAccount(state) {
  if(state.authorization!==null && state.authorization!==lastKnownAuthorizationGeneration)throw new Error("账号已变更，请重新打开页面");
}
function restoreInterruptedSearch(previous){
  const source = galleryEntry.linked ? {...previous.source, ...galleryEntry.snapshot()} : previous.source;
  artistPage.restore(previous.artist);
  contextReturns={...previous.contextReturns};
  restoreResultPage(source);
}
function restoreResultPage(source){
  cancelSearchPrefetch();
  const retainCards=source.ready && resultSelectionEnabled && items.length>0 && source.items!==null
    && source.query===activeTagQuery && source.snapshot===activeSearchSnapshotId && source.page===currentPage
    && JSON.stringify(source.filters)===JSON.stringify(activeSearchFilters)
    && source.items.length===items.length && source.items.every((item,index)=>item===items[index]);
  galleryEntry.restore(source);
  activeTagQuery=source.query;activeSearchContext={...source.context};activeSearchFilters={...source.filters};activeSearchSnapshotId=source.snapshot;
  items=source.items?.slice() || [];currentPage=source.page;pageNumbers=source.pages.slice();firstAvailablePage=source.first;preloadedThrough=source.through;
  searchHasMore=source.hasMore;searchOrderingPending=source.ordering;resultSelectionEnabled=source.ready && source.items!==null;searchLoadedAt=source.loadedAt;
  $("#tagTitle").textContent=source.label;$("#count").textContent=source.count;
  if(retainCards){updateSelectionBar();void cloudControls.hydrate();}else render();
  if(resultSelectionEnabled)renderPagination();
  else {
    $("#pagination").replaceChildren();
    updatePaginationDock();
  }
  syncSearchSortControl(source.sortMessage || "");
  scheduleSearchPrefetch(activeTagQuery,currentPage,activeSearchFilters,searchGeneration);
  if(!resultSelectionEnabled && !galleryEntry.intent)grid.innerHTML='<div class="empty-state"><b>准备就绪</b><p>输入标签后点击“开始寻找”。</p></div>';
}
async function restorePageState(state,scope) {
  scope.check();
  clearTimeout(navigationRecordTimer);navigationRecordTimer=null;
  cancelAnimationFrame(navigationRecordFrame);navigationRecordFrame=null;
  closeAllViewer();closeBasketPage();invalidateDetailView();clearDetail();
  setWorkspace(["account","discovery","history","reverse"].includes(state.baseView)?state.baseView:null);
  detachedSearchKey=state.detachedSearchKey;
  searchSurface=state.searchSurface;accountOrigin=Boolean(state.accountOrigin);
  const reattaching = artistLoads.has(detachedSearchKey);
  const saved = reattaching && state.source.items === null ? galleryViews.matchingPage(state.source) : null;
  artistPage.restore(saved?.artist ?? state.artist,{resumeReads:state.baseView==="gallery"});
  for(const id of ["tag","safety","workType","datePreset","startDate","endDate"])$(`#${id}`).value=state.form[id];
  $("#includeAi").checked=state.form.includeAi;$("#fuzzySearch").checked=state.form.fuzzySearch;
  syncSearchKind(state.form.chosenSearchKind);syncDateInputs();
  const source = saved ? {...state.source, items:saved.source.items} : state.source;
  // The old, evicted grid is only the fallback. Re-reading it would replace
  // the identity of the actual search we are about to reattach.
  const reloadGallery = source.items === null && state.baseView === "gallery" && !source.intent && !reattaching;
  if (reloadGallery) galleryEntry.restore(source);
  if(reloadGallery && source.filters.order==="popular" && ["tags","uid"].includes(source.context.kind)){
    activeTagQuery=source.query;activeSearchContext={...source.context};activeSearchFilters={...source.filters};
    if(!await scope.read(signal=>loadGalleryPopularity(source.page,{signal,restoring:true})))throw new Error("原排序页面读取失败，请重新准备人气排序");
  }else if(reloadGallery){
    if(!await scope.read(()=>search(source.query,source.page,source.filters,source.snapshot,{preferenceKind:source.preferenceKind,recordRecent:false})))throw new Error("原页面缓存已清理，读取失败，请重试");
  }else{
    restoreResultPage(source);
  }
  scope.check();
  searchSurface=state.searchSurface;
  const wantsDownload=state.baseView==="detail" || state.baseView==="batch" || state.workspaceReturn==="download" || state.basket?.originWorkspace==="download";
  if(state.normal && !wantsDownload){
    // A restored gallery still owns its download draft. Do not fetch or mount hidden images.
    deferredDetail={...state.normal,id:state.normalId,quality:state.quality,format:state.format};
  }else if(state.normal){
    const cached=availableDetail(state.normal.item);
    const item=cached || await scope.read(signal=>readArtworkDetail(state.normalId,{signal}));
    if(!cached)rememberArtworkDetail(item);
    renderDetail(item,state.normal.context,state.normal);
  }else if(state.baseView==="detail" && state.normalId){
    const index=items.findIndex(row=>String(row.id)===String(state.normalId));
    if(index<0)throw new Error("原作品不在可恢复列表中，请重新打开");
    await scope.read(()=>select(index,null,null,{restoring:true}));
  }
  if(state.batch){document.body.classList.add("batch-mode");renderBatchDownloadOptions(state.quality,state.format);updateBatchDetailSummary();}
  if(wantsDownload)openDownloadPage();
  if(state.basket){
    openSelectionBasket({restoring:true,artworkOffset:state.basket.artworkOffset});
    if(state.basket.mode==="detail" && state.basket.id && selection.has(state.basket.id)){
      await scope.read(()=>openBatchCollection(state.basket.id,{restoring:true}));basketDetail.pageOffset=state.basket.offset;
      basketDetailView.restorePage(state.basket.stagePage || 0);
      if(basketDetail.item)renderCollectionWindowInto(basketDetail.item,$("#basketPages"),$("#basketPageMore"),basketDetail);
    }
  }
  if(state.baseView==="history")await scope.read(()=>openLibrary("history",{restoring:true,history:state.history}));
  if(state.baseView==="account")await scope.read(()=>accountView.open({...state.account,scroll:state.scroll.account}));
  if(state.baseView==="discovery"){setWorkspace("discovery");await scope.read(()=>discoveryView.open({restore:state.discovery}));}
  if(state.baseView==="reverse")await scope.read(signal=>sourceSearchView.restore(state.reverse,{signal}));
  workspaceReturn=state.workspaceReturn;
  contextReturns={...state.contextReturns};
  if(state.basket?.mode==="detail" && basketReturnMode==="picker"){
    // The work was removed. The restored list must inherit its own parent.
    const list=pageHistory.find(page=>page.key===state.contextReturns.basket?.key);
    contextReturns.basket=list?.contextReturns.basket;
  }
  if(state.view==="viewer"){
    openAllViewer({restoring:true});viewerPageOffset=state.viewerOffset;
    if(activeDetail().item)renderViewerWindow(activeDetail().item);
  }
  restoreDownloadFormats(state);
  if(state.download){
    if(state.batch && state.download.batchDraftId!==batchDraftId){
      applyDownloadDefaults();
    }else{
      $("#saveRoot").value=state.download.saveRoot;
      $("#createFolder").checked=state.download.createFolder;
      downloadDefaultsTouched=true;
    }
    for(const id of ["groupArtworks","skipExisting"])$("#"+id).checked=state.download[id];
    if(state.download.namingPreset){
      $("#downloadNamingPreset").value=visibleNamingPresets.some(preset=>preset.id===state.download.namingPreset)
        ? state.download.namingPreset : namingPreferences.defaultId;
    }
  }
  updateFormatHint();syncSearchScopedControls();syncPreviewResources();
  const resumed = ["home","gallery"].includes(state.baseView) && resumeDetachedSearch();
  if (!resumed && state.baseView === "gallery") {
    const resume = galleryEntry.resume(activeSearchContext.kind, browseOptions.automatic());
    if (resume === "artist") void startGalleryLoad({restoring:true});
    else if (resume === "automatic") await scope.read(() => startGalleryLoad({restoring:true}));
  }
  await scope.afterPaint(()=>applyPageScroll(state));
}

function applyPageScroll(state) {
  const surface=activeScrollSurface();
  if(surface===window)window.scrollTo({left:state.scroll.window.left,top:state.scroll.window.top,behavior:"instant"});
  for(const [id,value] of [["downloadPage",state.scroll.download],["basketPage",state.scroll.basket],["historyPage",state.scroll.history],["accountPage",state.scroll.account || 0],["discoveryPage",state.scroll.discovery || 0],["reversePage",state.scroll.reverse || 0],["allViewer",state.scroll.viewer]])if(surface===$(`#${id}`))surface.scrollTop=value;
  updateFloatingChrome();updatePaginationDock();
}

function canRefreshCurrentPage() {
  if (contextNavigationLocked() || pageRefreshPending || normalDetail.controller || basketDetail.controller || selection.locked) return false;
  return activeScrollSurface() !== window || !(searchPending || searchLifecycle.sorting);
}

async function refreshCurrentPage() {
  if (!canRefreshCurrentPage()) return;
  checkpointNavigation();
  const state=capturePageState(),surface=activeScrollSurface();
  const previewScope=surface===window?document:surface;
  ugoiraPreview.invalidate([...previewScope.querySelectorAll("[data-ugoira-preview]")]
    .filter(host=>host.offsetParent!==null).map(host=>host.dataset.ugoiraPreview));
  if(surface===$("#discoveryPage")){await discoveryView.refresh();return;}
  if(surface===window && galleryEntry.intent){await startGalleryLoad();return;}
  if (surface === window && searchSurface === "gallery" && ["uid","tags"].includes(activeSearchContext.kind)
      && activeSearchFilters.order === "popular") {
    await loadGalleryPopularity(1, {refresh:true});
    return;
  }
  if(surface===$("#reversePage")){await sourceSearchView.refresh();return;}
  const revision=navigationRevision,controller=new AbortController();pageRefreshController=controller;
  const current=()=>{
    if(controller.signal.aborted || revision!==navigationRevision)throw Object.assign(new Error("页面读取已取消"),{name:"AbortError"});
    assertNavigationAccount(state);
  };
  pageRefreshPending=true;syncSearchScopedControls();
  try{
    if(surface===$("#accountPage"))await accountView.refresh();
    else if(surface===$("#historyPage"))await historyView.refresh();
    else if(surface===window && (resultSelectionEnabled || (state.artist && state.artist.kind!=="none"))){
      await search(activeTagQuery,currentPage,activeSearchFilters,null,{manualRefresh:true,preferenceKind:galleryEntry.preferenceKind});
    }else if(surface===$("#basketPage") || !normalDetail.item || document.body.classList.contains("batch-mode")){
      const failed=new Set([...$("#batchCollections").querySelectorAll("img.image-unavailable[data-basket-artwork]")].map(image=>image.dataset.basketArtwork));
      await workspaceSync.settled();current();await workspaceSync.restore();current();
      if(!workspaceSync.ready)throw new Error("本机记录未能同步，当前选择已保留");
      if(surface===$("#basketPage")){
        const rows=selection.snapshot();
        batchCandidateItems=rows.map(row=>failed.has(row.id)?{...row.item,thumb:""}:row.item);
        batchCandidateContextByArtwork.clear();batchCandidateResultPageByArtwork.clear();
        for(const row of rows){
          batchCandidateContextByArtwork.set(row.id,row.context);batchCandidateResultPageByArtwork.set(row.id,row.resultPage);
          if(failed.has(row.id)){staleBasketPreviewIds.add(row.id);selection.remember({...row.item,thumb:""});}
        }
        if(state.basket?.mode==="detail" && selection.has(state.basket.id)){
          const fresh=await readArtworkDetail(state.basket.id,{signal:controller.signal},true);
          current();rememberArtworkDetail(fresh,{supersedePreview:true});
          basketDetail.item=fresh;basketDetail.artworkId=fresh.id;basketDetail.pageOffset=state.basket.offset;
          if (!document.hidden) {
            renderBasketArtworkDetail(fresh);
            basketDetailView.restorePage(state.basket.stagePage || 0);
          }
        }else{basketArtworkOffset=state.basket?.artworkOffset || 0;openBasketArtworkPicker();}
      }else if(document.body.classList.contains("batch-mode"))updateBatchDetailSummary();
      else if(surface===window){await syncAuthStatus();renderRecentSearches();}
    }else{
      const item=normalDetail.item;
      const fresh=await readArtworkDetail(item.id,{signal:controller.signal},true);
      current();rememberArtworkDetail(fresh,{supersedePreview:true});normalDetail.item=fresh;
      refreshDetailControls(fresh,basketPageOpen());
      if(!document.hidden && !basketPageOpen())normalDetailView.restorePage(state.normal?.page || 0);
    }
    current();await waitForNavigationFrame(controller.signal);current();applyPageScroll(state);
  }catch(error){if(!controller.signal.aborted && revision===navigationRevision)showTaskDock("刷新失败",error.message || "请稍后重试",5000);}
  finally{if(pageRefreshController===controller){pageRefreshController=null;pageRefreshPending=false;syncSearchScopedControls();queueNavigationRecord();}}
}

createPageContextMenu({refresh:refreshCurrentPage,allowed:canRefreshCurrentPage});

function setWorkspace(view) {
  if(view!=="reverse")sourceSearchView.suspend();
  if(view!=="discovery")discoveryView?.suspend();
  galleryInteraction.reset({immediate:true});
  if(view!=="account")accountView.suspend();
  if (view !== "download") normalDetailView.suspend();
  if (activeWorkspace === "history" && view !== "history") historyView.close();
  activeWorkspace = view;
  if (view === "download" && !normalDetail.controller) {
    if (deferredDetail) {
      normalDetail.artworkId = deferredDetail.id;
      normalDetail.context = deferredDetail.context;
      void loadNormalDetail(availableDetail(deferredDetail.item));
    } else if (normalDetail.artworkId && !normalDetail.item) {
      // The outgoing navigation cancelled a read, but kept the user's target.
      void loadNormalDetail(null);
    }
  }
  if(view || searchSurface!=="gallery")artistPage.suspend();
  else if(!searchPending && !pageHistory?.status().restoring)artistPage.resume();
  for (const name of ["download", "history", "account", "discovery", "reverse"]) $(`#${name}Page`).hidden = name !== view;
  ugoiraPreview.stop();
  if (view) cancelSearchPrefetch();
  else scheduleSearchPrefetch(activeTagQuery, currentPage, activeSearchFilters, searchGeneration);
  updatePaginationDock();
  updateFloatingChrome();
  syncPreviewResources();
}

function openDownloadPage() {
  workspaceReturn = null;
  setWorkspace("download");
}

function navigatePrimary(hash) {
  const returnToDownload = hash === "#detail" && basketPageOpen() && activeWorkspace === "download";
  preparePageNavigation({keepNormalRead: hash === "#detail" && activeWorkspace === "download"});
  if (returnToDownload) {
    closeAllViewer();
    closeBasketPage();
    return;
  }
  contextReturns={};
  accountOrigin=false;
  if (hash === "#home" || hash === "#gallery") searchSurface = hash.slice(1);
  closeAllViewer();
  closeBasketPage();
  if (hash === "#detail") {
    openDownloadPage();
  } else {
    workspaceReturn = null;
    setWorkspace(null);
    if (hash === "#home") window.scrollTo({top: 0, behavior: "instant"});
    else $(hash).scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    if (!resumeDetachedSearch() && hash === "#gallery" && galleryEntry.resume(activeSearchContext.kind, browseOptions.automatic())) void startGalleryLoad();
  }
}

function openLibrary(view,{restoring=false,history}={}) {
  if(view==="favorites"){void openAccount("bookmarks");return;}
  const parent=restoring?null:preparePageNavigation();
  if(parent && parent.view!==view)contextReturns={history:{key:parent.key}};
  accountOrigin=false;
  if (!libraryWorkspaceOpen()) workspaceReturn = activeWorkspace;
  closeAllViewer();
  setWorkspace(view);
  if (view === "history") return historyView.open(history);
}

function closeLibrary({record=true}={}) {
  if(pageRefreshPending)return;
  if(record)checkpointNavigation();
  const target = workspaceReturn;
  workspaceReturn = null;
  setWorkspace(target);
  if (record && !target && !resumeDetachedSearch() && searchSurface === "gallery" && galleryEntry.resume(activeSearchContext.kind, false)) void startGalleryLoad();
}

$("#navHistory").onclick = () => openLibrary("history");
$("#navAccount").onclick=()=>openAccount();
$("#navDiscovery").onclick=()=>openDiscovery();
function openBasketFromNavigation() {
  if (!selection.size) {
    showTaskDock("采集篮为空", "先在预览页勾选作品，再来选择图片。", 3000);
    return;
  }
  openSelectionBasket({fromSidebar:true});
}
$("#navBasket").onclick = openBasketFromNavigation;
$("#basketEntry").onclick = openBasketFromNavigation;

function availableDetail(item) {
  if (!item || item.source !== "pixiv") return item;
  if (staleBasketPreviewIds.has(String(item.id)) || workspaceSync.pageCheck(item.id)) return null;
  const selected = selection.get(item.id)?.item;
  if (selected?.pageImages && item.pageImages) return selected;
  if (selected && selected.pages !== item.pages) return null;
  return item.pageImages ? item : null;
}

async function select(index,suppliedItem=null,suppliedContext=null,{restoring=false}={}) {
  const item = suppliedItem || items[index];
  if (!item) return;
  const parent=restoring?null:preparePageNavigation();
  contextReturns.detail={key:parent?.key ?? capturePageIdentity().key};
  clearDetail("正在加载作品详情…");
  closeAllViewer();
  invalidateDetailView();
  normalDetail.artworkId = item.id;
  normalDetail.context = { ...(suppliedContext || activeSearchContext) };
  normalDetail.pageOffset = 0;
  normalDetail.loadedAt = 0;
  return loadNormalDetail(availableDetail(item), restoring);
}

async function loadNormalDetail(item, restoring = false) {
  const controller = normalDetail.controller = new AbortController();
  announceToast("");
  $("#dTitle").textContent = "正在加载作品详情…";
  $("#deck").innerHTML = '<p class="loading-state">正在读取作品信息</p>';
  $("#download").disabled = true;

  try {
    if (!item) {
      item = await readArtworkDetail(normalDetail.artworkId,{ signal: controller.signal });
      if (controller.signal.aborted) return;
      rememberArtworkDetail(item);
    }
    renderDetail(item, normalDetail.context, deferredDetail);
  } catch (error) {
    if (restoring) throw error;
    if (controller.signal.aborted) return;
    $("#dTitle").textContent = "作品详情加载失败";
    $("#deck").innerHTML = "";
    announceToast(error.message || "作品详情加载失败");
  } finally {
    if (controller === normalDetail.controller) {
      normalDetail.controller = null;
      scheduleSearchPrefetch(activeTagQuery, currentPage, activeSearchFilters, searchGeneration);
    }
  }
}

function downloadButtonLabel(item) {
  const count = currentDownloadPages(item).length;
  if (!count) return "选择图片后下载";
  if (item?.workType === "ugoira") {
    const format = $("#format").value;
    return `下载动图 ${format === "gif" ? "GIF" : format === "mp4" ? "MP4" : "ZIP"} ↓`;
  }
  return item.pages === 1 ? "下载本图 ↓" : `下载已选 ${count} 张 ↓`;
}

function currentDownloadPages(item) {
  if (!item) return [];
  if (item.pages === 1) return [0];
  return [...(selection.get(item.id)?.pages || [])].filter(page => page >= 0 && page < item.pages).sort((a, b) => a - b);
}

const detailHdCache=createDetailImageCache({fetchBytes:(url,options)=>fetchBytes(url,{...options,cache:"no-store"},60000)});
const imageViewer=createImageViewer({dialog:$("#imageViewer"),cache:detailHdCache,showDialog:showAppDialog,report:announceToast,
  loadItem:(id,{refresh=false,...options}={})=>readArtworkDetail(id,options,refresh),
  sizeChanged:value=>cloudControls.savePreferences({previewSize:value})});
const appUpdates = createAppUpdates({
  root: $("[data-account-settings]"), request: fetchJson, report: announceToast,
  async openUpdates() {
    const category = $('[data-settings-category="updates"]');
    category.click();
    await openAccount("settings");
    if (activeWorkspace === "account") {
      $("#accountPage").scrollTop = 0;
      category.focus({preventScroll: true});
      queueNavigationRecord();
    }
  },
  beforeRestart: () => prepareDesktopExit({update: true}),
  cancelRestart: owner => cancelDesktopExit(owner),
});
const desktopExit = createDesktopExit({
  selection, downloads, isSearching: () => searchPending || artistLoads.busy,
  cancelSearch: () => { cancelActiveSearch(); artistLoads.clear(); },
  cloud: cloudControls, workspace: workspaceSync,
  settings: {
    浏览顺序: browseOptions, 界面主题: mokuTheme, 预览尺寸: imageViewer,
    "Pixiv 浏览设置": pixivDisplayView, 搜图设置: sourceSearchView, 请求模式: requestPolicy, 更新设置: appUpdates,
  },
  forms: [settingsView, sourceSearchView],
  showDialog: showAppDialog, report: message => showTaskDock("暂时无法退出", message, 5000),
});
const {prepare: prepareDesktopExit, cancel: cancelDesktopExit} = desktopExit;
globalThis.mokuPrepareDesktopClose = desktopExit.close;
globalThis.mokuDesktopCloseUnavailable = desktopExit.unavailable;

globalThis.openListPreview=(item,image)=>{
  if(!item || !image?.naturalWidth){announceToast("预览图尚未加载完成，请稍后再试");return;}
  imageViewer.open({item,preview:image.currentSrc || image.src});
};
function detailView(prefix, deck, position) {
  const names = ["Title", "WorkType", "Desc", "Artist", "Size", "Bookmarks", "Date", "Tags"];
  return createArtworkDetailView({
    detail: prefix === "d" ? normalDetail : basketDetail,
    noticeBefore:prefix==="d"?$("#toast"):null,
    isDownloaded: item => prefix === "d" && progressForArtwork(item)?.status === "success",
    fields: Object.fromEntries(names.map(name => [name, $(`#${prefix}${name}`)])),
    escape: esc,
    openOfficial:(id,event)=>{
      const api=window.pywebview?.api;
      if(!api?.pixiv_open_artwork)return;
      event.preventDefault();
      void api.pixiv_open_artwork(id).then(result=>{if(!result.ok)announceToast(result.error || "官网链接打开失败");})
        .catch(()=>announceToast("官网链接打开失败，可右键复制链接"));
    },
    stage: createImageStage({
      root: $(deck), hint: $(position), viewer:imageViewer,
      installImages: installImageFallbacks, report: announceToast,
      onViewChange: queueNavigationRecord,
    }),
  });
}
const normalDetailView = detailView("d", "#deck", "#deckHint");
const basketDetailView = detailView("basketDetail", "#basketDetailDeck", "#basketDetailDeckHint");

function restoreDownloadFormats({quality,format}) {
  for (const [id,value] of [["quality",quality],["format",format]]) {
    const select = $("#" + id);
    if ([...select.options].some(option => option.value === value && !option.disabled)) select.value = value;
  }
}

function renderSingleDownloadOptions(item, preserve = false) {
  if(!preserve)applyDownloadDefaults();
  const quality = preserve ? $("#quality").value : null;
  const format = preserve ? $("#format").value : null;
  const qualityOptions = item.qualities.map((option) => `<option value="${option.id}">${esc(downloadQualityLabel(option.id, item) || option.label)}${option.width > 0 && option.height > 0 ? ` · ${option.width} × ${option.height}` : ""}</option>`).join("");
  const formatOptions = downloadFormatOptions(item.formats);
  if ($("#quality").innerHTML !== qualityOptions) $("#quality").innerHTML = qualityOptions;
  if ($("#format").innerHTML !== formatOptions) $("#format").innerHTML = formatOptions;
  const defaultQuality = item.qualities.find(option => option.id === "original")?.id || item.qualities[0]?.id || "original";
  $("#quality").value = item.qualities.some(option => option.id === quality) ? quality : defaultQuality;
  const formats = item.formats.filter(option => option.id !== "mp4" || animationFormats.mp4 !== false);
  $("#format").value = formats.some(option => option.id === format) ? format : formats[0]?.id || "source";
}

function renderDetail(item, detailContext, resume = null) {
  deferredDetail = null;
  normalDetail.loadedAt = resume?.item ? resume.loadedAt : Date.now();
  normalDetailView.reset();
  normalDetail.artworkId = item.id;
  normalDetail.needsRender = false;
  normalDetail.item = item;
  normalDetail.context = { ...detailContext };
  normalDetail.pageOffset = resume?.offset ?? 0;
  const visible = normalDetailView.render(item);
  if (resume?.page) normalDetailView.restorePage(resume.page);
  renderCollectionPageWindow(item);
  $("#viewAll").hidden = item.pages <= visible;
  renderSingleDownloadOptions(item, Boolean(resume));
  if (resume?.quality) restoreDownloadFormats(resume);
  $("#download").textContent = downloadButtonLabel(item);
  syncSearchScopedControls();
  updateFormatHint();
  syncPreviewResources();
}

function syncBasketArtworkMeta() {
  if (!basketDetail.item) return;
  const selectedPages = selection.get(basketDetail.item.id)?.pages;
  $("#batchSummary").textContent = `已选 ${selectedPages?.size || 0}/${basketDetail.item.pages} 张`;
}

function detailSelectionOrigin(item) {
  const inBasket = basketPageOpen();
  return {
    context: (inBasket && (batchCandidateContextByArtwork.get(item.id) || basketDetail.context)) || normalDetail.context || activeSearchContext,
    resultPage: (inBasket && batchCandidateResultPageByArtwork.get(item.id)) || currentPage,
  };
}

function bindCollectionPageInputs(pagesRoot, item) {
  pagesRoot.querySelectorAll("[data-collection-page]").forEach((box) => {
    box.onchange = () => {
      const page = Number(box.dataset.collectionPage);
      const result = selection.setPage(item, page, box.checked, detailSelectionOrigin(item));
      if (!result.accepted) {
        box.checked = selection.isPageSelected(item.id, page);
        if (result.reason !== "locked") reportSelectionRejection(result);
        return;
      }
      updateSelectionBar();
      if (basketPageOpen()) {
        syncBasketHeader();
        syncBasketArtworkMeta();
      }
    };
  });
}

function renderCollectionWindowInto(item, pagesRoot, moreButton, detail = normalDetail) {
  const pages = (item.pageImages || []).slice(0, item.pages);
  const chosenPages = selection.get(item.id)?.pages;
  const lastStart = Math.max(0, Math.floor(Math.max(0, pages.length - 1) / DETAIL_PAGE_WINDOW) * DETAIL_PAGE_WINDOW);
  const start = Math.min(Math.max(0, detail.pageOffset), lastStart);
  detail.pageOffset = start;
  const end = Math.min(pages.length, start + DETAIL_PAGE_WINDOW);
  const ugoiraHover = item.workType === "ugoira" ? ` data-ugoira-preview="${esc(String(item.id))}"` : "";
  pagesRoot.innerHTML = pages.slice(start, end).map((page, localIndex) => {
    const pageNo = start + localIndex;
    return `<label class="page-select"${ugoiraHover}><input type="checkbox" data-collection-page="${pageNo}" ${chosenPages?.has(pageNo) ? "checked" : ""} ${selection.locked ? "disabled" : ""}><img src="${esc(page.regular || (pageNo===0?item.thumb:"") || "")}" data-detail-artwork="${esc(item.id)}" data-detail-page="${pageNo}" alt="${esc(item.title)} 第 ${pageNo + 1} 张" loading="lazy" decoding="async"><span>${pageNo + 1}</span></label>`;
  }).join("");
  installImageFallbacks(pagesRoot);
  attachUgoiraHoverTargets(pagesRoot);
  bindCollectionPageInputs(pagesRoot, item);
  moreButton.hidden = pages.length <= DETAIL_PAGE_WINDOW;
  const next = end === pages.length ? 0 : end;
  const nextEnd = Math.min(next + DETAIL_PAGE_WINDOW, pages.length);
  const range = nextEnd === next + 1 ? String(nextEnd) : `${next + 1}–${nextEnd}`;
  moreButton.textContent = `${start + 1}–${end} / ${pages.length} · ${next ? "显示" : "回到"}第 ${range} 张`;
}

function renderCollectionPageWindow(item = normalDetail.item) {
  if (!item) return;
  renderCollectionWindowInto(item, $("#collectionPages"), $("#collectionPageMore"));
}

function renderViewerWindow(item) {
  pendingViewerDetail = null;
  $("#viewerTitle").textContent = item?.title || "";
  $("#viewerArtist").textContent = item?.artist || "";
  const pages = Array.isArray(item?.pageImages) ? item.pageImages.slice(0, item.pages) : [];
  const lastStart = Math.max(0, Math.floor(Math.max(0, pages.length - 1) / VIEWER_PAGE_WINDOW) * VIEWER_PAGE_WINDOW);
  const start = Math.min(Math.max(0, viewerPageOffset), lastStart);
  const end = Math.min(pages.length, start + VIEWER_PAGE_WINDOW);
  viewerPageOffset = start;
  const navigation = pages.length > VIEWER_PAGE_WINDOW
    ? `<div class="pagination viewer-window-pagination" style="grid-column:1/-1" aria-label="连续查看分页"><button type="button" data-viewer-window="${Math.max(0, start - VIEWER_PAGE_WINDOW)}" ${start === 0 ? "disabled" : ""}>← 前 ${VIEWER_PAGE_WINDOW} 张</button><span>${start + 1}–${end} / ${pages.length}</span><button type="button" data-viewer-window="${Math.min(lastStart, start + VIEWER_PAGE_WINDOW)}" ${end >= pages.length ? "disabled" : ""}>后 ${VIEWER_PAGE_WINDOW} 张 →</button></div>`
    : "";
  $("#viewerGrid").innerHTML = `${navigation}${pages.slice(start, end).map((page, localIndex) => {
    const pageNo = start + localIndex;
    // Page dimensions come from normalized detail metadata; reserve space before lazy loading.
    const size = page.width > 0 && page.height > 0 ? page : item;
    const width = size.width > 0 && size.height > 0 ? size.width : 1;
    const height = size.width > 0 && size.height > 0 ? size.height : 1;
    return `<figure><img src="${esc(page.regular || (pageNo===0?item.thumb:"") || "")}" width="${esc(width)}" height="${esc(height)}" data-detail-artwork="${esc(item.id)}" data-detail-page="${pageNo}" alt="${esc(item.title)} 第 ${pageNo + 1} 张" loading="lazy" decoding="async"><span>${String(pageNo + 1).padStart(2, "0")} / ${String(pages.length).padStart(2, "0")}</span></figure>`;
  }).join("")}`;
  installImageFallbacks($("#viewerGrid"));
  $("#viewerGrid").querySelectorAll("[data-viewer-window]:not([disabled])").forEach((button) => {
    button.onclick = () => {
      viewerPageOffset = Number(button.dataset.viewerWindow) || 0;
      const latestItem = String(activeDetail().item?.id || "") === String(item.id)
        ? activeDetail().item
        : selection.get(item.id)?.item || items.find((row) => String(row.id) === String(item.id)) || item;
      renderViewerWindow(latestItem);
      $("#allViewer").scrollTop = 0;
    };
  });
  $("#viewerCount").textContent = pages.length > VIEWER_PAGE_WINDOW
    ? `${pages.length} 张 · 当前 ${start + 1}–${end}`
    : `${pages.length} 张 · 连续浏览`;
}

function openAllViewer({restoring=false}={}) {
  const parent=restoring?null:preparePageNavigation({keepNormalRead:basketPageOpen()});
  contextReturns.viewer={key:parent?.key ?? capturePageIdentity().key};
  const detail = activeDetail();
  const current = detail.item && String(detail.item.id) === String(detail.artworkId) ? detail.item : null;
  const item = current || selection.get(detail.artworkId)?.item || items.find(row => row.id === detail.artworkId);
  if (!item?.pageImages) return;
  viewerPageOffset = 0;
  renderViewerWindow(item);
  $("#allViewer").hidden = false;
  ugoiraPreview.stop();
  document.body.classList.add("viewer-open");
  $("#allViewer").scrollTop = 0;
  syncPreviewResources();
  schedulePaginationDockUpdate();
}

function closeAllViewer() {
  pendingViewerDetail = null;
  viewerPageOffset = 0;
  $("#allViewer").hidden = true;
  document.body.classList.remove("viewer-open");
  $("#viewerGrid").innerHTML = "";
  $("#viewerTitle").textContent = "";
  $("#viewerArtist").textContent = "";
  $("#viewerCount").textContent = "";
  syncPreviewResources();
  schedulePaginationDockUpdate();
}

$("#viewAll").onclick = openAllViewer;
function advanceCollectionWindow(item, rerender, detail = normalDetail) {
  const pageCount = (item?.pageImages || []).length;
  detail.pageOffset = detail.pageOffset + DETAIL_PAGE_WINDOW >= pageCount
    ? 0
    : detail.pageOffset + DETAIL_PAGE_WINDOW;
  rerender();
}

$("#collectionPageMore").onclick = () => advanceCollectionWindow(normalDetail.item, () => renderCollectionPageWindow());
$("#basketPageMore").onclick = () => {
  if (!basketDetail.item) return;
  advanceCollectionWindow(basketDetail.item, () => renderBasketArtworkDetail(basketDetail.item), basketDetail);
};
$("#basketViewAll").onclick = openAllViewer;
$("#backTop").onclick = () => activeScrollSurface().scrollTo({ top: 0, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? "auto" : "smooth" });
$("#downloadReturnBasket").onclick = () => selection.size ? openSelectionBasket() : navigatePrimary("#gallery");

function basketPageOpen() {
  return !$("#basketPage").hidden;
}

function openBasketPage() {
  cancelSearchPrefetch();
  if (!basketPageOpen()) basketDetail.originWorkspace = activeWorkspace;
  $("#basketPage").hidden = false;
  document.body.classList.add("basket-page-open");
  updatePaginationDock();
  updateFloatingChrome();
  syncSearchScopedControls();
  syncPreviewResources();
}

function updateBatchDetailSummary() {
  $("#batchArtworkCount").textContent=String(selection.size);
  $("#batchPageCount").textContent=String(selectedPageCount());
  renderDetailDownloadProgress();
}

function showBatchDetail() {
  const parent=preparePageNavigation();
  contextReturns.detail={key:parent?.key ?? capturePageIdentity().key};
  // Editing a batch opens the basket over its live form. Keep the entire draft.
  if (basketDetail.originWorkspace === "download" && document.body.classList.contains("batch-mode")) {
    closeBasketPage();
    updateBatchDetailSummary();
    return;
  }
  const quality = $("#quality").value;
  const format = $("#format").value;
  clearDetail();
  closeAllViewer();
  invalidateDetailView();
  document.body.classList.add("batch-mode");
  applyDownloadDefaults();
  renderBatchDownloadOptions(quality, format);
  updateBatchDetailSummary();
  syncSearchScopedControls();
  openDownloadPage();
}

function closeBasketPage() {
  const wasOpen = !$("#basketPage").hidden;
  $("#basketPage").hidden = true;
  document.body.classList.remove("basket-page-open");
  basketReturnMode = "summary";
  basketDetail.artworkId = null;
  basketDetail.context = null;
  basketDetail.pageOffset = 0;
  basketDetail.originWorkspace = null;
  basketDetail.item = null;
  basketDetailView.reset();
  ugoiraPreview.stop();
  stopBasketThumbnails();
  basketCardSizeObserver?.disconnect();
  basketPreviewCache.park($("#batchCollections"));
  // Restricted previews must not linger in the hidden basket DOM.
  $("#batchCollections").innerHTML = "";
  $("#basketArtworkDetail").hidden = true;
  $("#basketDetailDeck").innerHTML = "";
  $("#basketPages").innerHTML = "";
  $("#basketPageMore").hidden = true;
  $("#basketViewAll").hidden = true;
  if (!wasOpen) return;
  if (normalDetail.item && normalDetail.needsRender) refreshDetailControls(normalDetail.item, false);
  invalidateDetailView({keepNormalRead: activeWorkspace === "download"});
  syncSearchScopedControls();
  updateFloatingChrome();
  syncPreviewResources();
  scheduleSearchPrefetch(activeTagQuery, currentPage, activeSearchFilters, searchGeneration);
}

function showBasketPane(mode) {
  ugoiraPreview.stop();
  basketReturnMode = mode;
  $("#basketDownload").hidden=mode==="detail";
  $("#batchCollections").hidden = mode !== "picker";
  $("#basketArtworkDetail").hidden = mode !== "detail";
  syncPreviewResources();
}

function ensureDownloadOptionDefaults() {
  if (!$("#quality").options.length) {
    renderBatchQualityOptions();
  }
  if (!$("#format").options.length) {
    $("#format").innerHTML = '<option value="source">保留源格式</option>';
  }
}

function downloadQualityLabel(id, item = null) {
  if (id === "original") return "原图（原始分辨率）";
  if (id === "regular") return item?.workType === "ugoira" ? "标准（600px 帧包）" : "标准（Pixiv 缩小预览）";
  return "";
}

function renderBatchQualityOptions(quality = "original") {
  $("#quality").innerHTML = '<option value="original">原图（原始分辨率）</option><option value="regular">标准（缩小预览；动图 600px）</option>';
  $("#quality").value = quality === "regular" ? "regular" : "original";
}

function downloadFormatOptions(formats) {
  return formats.map(format => {
    const unavailable = format.id === "mp4" && animationFormats.mp4 === false;
    const label = unavailable ? "MP4 视频（未检测到 FFmpeg）" : format.label;
    return `<option value="${format.id}" ${unavailable ? "disabled" : ""}>${esc(label)}</option>`;
  }).join("");
}

function renderBatchDownloadOptions(quality = $("#quality").value, format = $("#format").value) {
  renderBatchQualityOptions(quality);
  $("#format").innerHTML = downloadFormatOptions([
    {id: "source", label: "保留源格式（动图为 ZIP + JSON）"},
    {id: "gif", label: "动图转 GIF，静态图保留源格式"},
    {id: "mp4", label: "动图转 MP4（需本机 FFmpeg）"},
  ]);
  $("#format").value = ["gif", "mp4"].includes(format) && (format !== "mp4" || animationFormats.mp4 !== false)
    ? format : "source";
  updateFormatHint();
}

function readDownloadOptions() {
  const namingRule=visibleNamingPresets.find(preset=>preset.id===$("#downloadNamingPreset").value)?.rule;
  return {
    quality: $("#quality").value || "original",
    ugoiraFormat: ["gif", "mp4"].includes($("#format").value) ? $("#format").value : "source",
    saveRoot: $("#saveRoot").value.trim(),
    createFolder: $("#createFolder").checked,
    groupArtworks: Boolean($("#groupArtworks")?.checked),
    skipExisting: $("#skipExisting")?.checked ?? true,
    ...(namingRule ? {namingRule} : {}),
  };
}

function syncBasketHeader() {
  const chosen = batchCandidateItems;
  if (!chosen.length) {
    $("#batchSummary").textContent = `${selectedPageCount()}/${MAX_SELECTED_PAGES} 张图片已选`;
    return;
  }
  const selectedCount = chosen.filter((item) => selection.has(item.id)).length;
  $("#batchSummary").textContent = `${selectedCount}/${chosen.length} 个作品已勾选 · ${selectedPageCount()}/${MAX_SELECTED_PAGES} 张`;
}

function openSelectionBasket({fromSidebar=false,restoring=false,artworkOffset=0}={}) {
  if (!restoring && contextNavigationLocked()) return;
  if (fromSidebar && !libraryWorkspaceOpen() && basketPageOpen() && basketReturnMode === "picker") return;
  const parent=restoring?null:preparePageNavigation({keepNormalRead: activeWorkspace === "download"});
  if(fromSidebar){
    if(libraryWorkspaceOpen()) closeLibrary({record:false});
    closeAllViewer();
  }
  const rows = selection.snapshot();
  if (!rows.length && !restoring) {
    $("#pageSelectionStatus").textContent = "请先勾选至少一个作品";
    return;
  }
  if (!restoring) contextReturns.basket = {key:parent?.key ?? capturePageIdentity().key};
  $("#basketToast").textContent = "";
  batchCandidateItems = rows.map(row => row.item);
  batchCandidateContextByArtwork.clear();
  batchCandidateResultPageByArtwork.clear();
  for (const row of rows) {
    batchCandidateContextByArtwork.set(row.id, row.context);
    batchCandidateResultPageByArtwork.set(row.id, row.resultPage);
  }
  basketArtworkOffset = artworkOffset;
  ensureDownloadOptionDefaults();
  openBasketArtworkPicker();
  openBasketPage();
  $("#basketPage").scrollTop = 0;
}

function applyBasketArtworkSelection(item, box) {
  const accepted = toggleArtworkSelection(item, box.checked, detailSelectionOrigin(item));
  if (!accepted) {
    box.checked = selection.has(item.id);
    return false;
  }
  const selectedPages = selection.pageCountFor(item.id);
  const selected = selectedPages > 0;
  box.checked = selected;
  const card = box.closest(".batch-collection");
  card?.classList.toggle("is-selected", selected);
  const label = card?.querySelector(".batch-card-select");
  label?.setAttribute("aria-label", `${selected ? "取消选择" : "选择"} ${item.title}`);
  const selectionLabel = card?.querySelector(".batch-card-copy small");
  if (selectionLabel) {
    selectionLabel.textContent = `${item.artist} · 已选 ${selectedPages}/${item.pages} 张`;
    selectionLabel.title = selectionLabel.textContent;
  }

  syncBasketHeader();
  return true;
}

function openBasketArtworkPicker() {
  const chosen = batchCandidateItems;
  basketPreviewCache.park($("#batchCollections"));
  basketCardSizeObserver?.disconnect();
  if (!chosen.length) {
    showBasketPane("picker");
    $("#basketTitle").textContent = "采集篮";
    syncBasketHeader();
    $("#batchCollections").innerHTML = '<p class="empty-state basket-empty">采集篮为空</p>';
    syncSearchScopedControls();
    return;
  }
  const lastStart = Math.max(0, Math.floor(Math.max(0, chosen.length - 1) / BASKET_ARTWORK_WINDOW) * BASKET_ARTWORK_WINDOW);
  const start = Math.min(Math.max(0, basketArtworkOffset), lastStart);
  const end = Math.min(chosen.length, start + BASKET_ARTWORK_WINDOW);
  basketArtworkOffset = start;
  ensureDownloadOptionDefaults();
  showBasketPane("picker");
  $("#basketTitle").textContent = "采集篮";
  syncBasketHeader();
  const navigation = chosen.length > BASKET_ARTWORK_WINDOW
    ? `<div class="pagination basket-window-pagination" style="grid-column:1/-1" aria-label="采集篮作品分页"><button type="button" data-basket-window="${Math.max(0, start - BASKET_ARTWORK_WINDOW)}" ${start === 0 ? "disabled" : ""}>← 前 ${BASKET_ARTWORK_WINDOW} 件</button><span>${start + 1}–${end} / ${chosen.length}</span><button type="button" data-basket-window="${Math.min(lastStart, start + BASKET_ARTWORK_WINDOW)}" ${end >= chosen.length ? "disabled" : ""}>后 ${BASKET_ARTWORK_WINDOW} 件 →</button></div>`
    : "";
  $("#batchCollections").innerHTML = `${navigation}${chosen.slice(start, end).map((item) => {
    const selectedPages = selection.pageCountFor(item.id);
    const selected = selectedPages > 0;
    const pending = workspaceSync.pageCheck(item.id)?.pages.length || 0;
    const selectedPagesLabel = `${selectedPages}/${item.pages} 张${pending ? ` · ${pending} 张待核实` : ""}`;
    const ugoiraHover = item.workType === "ugoira" ? ` data-ugoira-preview="${esc(String(item.id))}"` : "";
    return `<article class="batch-collection ${selected ? "is-selected" : ""}" data-batch-artwork="${esc(item.id)}"><label class="batch-card-select" aria-label="${selected ? "取消选择" : "选择"} ${esc(item.title)}"><input type="checkbox" data-batch-select="${esc(item.id)}" ${selected ? "checked" : ""}><span aria-hidden="true">✓</span></label><button class="batch-card-open" type="button" data-open-collection="${esc(item.id)}" aria-label="打开 ${esc(item.title)} 的作品详情并选择图片"><span class="batch-card-cover"${ugoiraHover}><img data-gallery-src="${esc(item.thumb || "")}" data-preview-artwork="${esc(item.id)}" ${item.thumb ? "" : `data-restore-artwork="${esc(item.id)}"`} data-basket-artwork="${esc(item.id)}" alt="${esc(item.title)}" loading="lazy" decoding="async"><span class="batch-page-count" aria-hidden="true">${item.pages}P</span></span><span class="batch-card-copy"><b title="${esc(item.title)}">${esc(item.title)}</b><small title="${esc(item.artist)} · 已选 ${selectedPagesLabel}">${esc(item.artist)} · 已选 ${selectedPagesLabel}</small></span></button></article>`;
  }).join("")}`;
  basketPreviewCache.mount($("#batchCollections"),"basket");
  // Derive height from width: measuring the stretched grid row's height would
  // feed the placeholder back into itself after a resize.
  basketCardSizeObserver ??= new ResizeObserver(([entry]) => {
    if (entry.contentRect.width <= 0) return;
    const holder = $("#batchCollections");
    const height = `calc(${entry.contentRect.width * 1.25}px + var(--basket-card-copy-height))`;
    if (holder.style.getPropertyValue("--basket-card-height") !== height) {
      holder.style.setProperty("--basket-card-height", height);
    }
  });
  basketCardSizeObserver.observe($("#batchCollections .batch-collection"));
  installImageFallbacks($("#batchCollections"));
  loadBasketThumbnails();
  attachUgoiraHoverTargets($("#batchCollections"));
  $("#batchCollections").querySelectorAll("[data-basket-window]:not([disabled])").forEach((button) => {
    button.onclick = () => {
      basketArtworkOffset = Number(button.dataset.basketWindow) || 0;
      openBasketArtworkPicker();
      $("#basketPage").scrollTop = 0;
    };
  });
  $("#batchCollections").querySelectorAll("[data-batch-select]").forEach((box) => {
    box.onchange = () => {
      const item = batchCandidateItems.find((candidate) => candidate.id === box.dataset.batchSelect);
      if (!item) return;
      applyBasketArtworkSelection(item, box);
    };
  });
  $("#batchCollections").querySelectorAll("[data-open-collection]").forEach((button) => {
    button.onclick = () => openBatchCollection(button.dataset.openCollection);
  });
}

function stopBasketThumbnails() {
  basketThumbnailWindow++;
  basketThumbnailObserver?.disconnect();
  basketThumbnailObserver = null;
  basketThumbnailQueue = [];
  basketThumbnailControllers.forEach(controller => controller.abort());
}

function pumpBasketThumbnails() {
  if (document.hidden || activeScrollSurface() !== $("#basketPage") || basketReturnMode !== "picker") return;
  const generation = basketThumbnailWindow;
  while (basketThumbnailControllers.size < 3 && basketThumbnailQueue.length) {
      const image = basketThumbnailQueue.shift();
      const id = image.dataset.restoreArtwork;
      const controller = new AbortController();
      basketThumbnailControllers.add(controller);
      readArtworkDetail(id,{signal: controller.signal}).then(fresh => {
        if (controller.signal.aborted || generation !== basketThumbnailWindow || activeScrollSurface() !== $("#basketPage") || basketReturnMode !== "picker" || !batchCandidateItems.some(item => String(item.id) === id) || String(fresh.id) !== id) return;
        rememberArtworkDetail(fresh);
        const preview=basketPreviewCache.assign("basket",image,fresh.thumb || "");
        preview.classList.remove("image-unavailable");
        preview.closest(".batch-collection")?.classList.remove("image-unavailable");
        delete preview.dataset.restoreArtwork;
        const card = preview.closest(".batch-collection");
        if (card) {
          const pages = selection.pageCountFor(id);
          card.classList.toggle("is-selected", pages > 0);
          card.querySelector("[data-batch-select]").checked = pages > 0;
          card.querySelector(".batch-card-select").setAttribute("aria-label", `${pages ? "取消选择" : "选择"} ${fresh.title}`);
          card.querySelector(".batch-card-open").setAttribute("aria-label", `打开 ${fresh.title} 的作品详情并选择图片`);
          card.querySelector(".batch-card-copy b").textContent = fresh.title;
          card.querySelector(".batch-card-copy small").textContent = `${fresh.artist} · 已选 ${pages}/${fresh.pages} 张`;
          card.querySelector(".batch-card-copy small").title = card.querySelector(".batch-card-copy small").textContent;
          card.querySelector(".batch-card-copy b").title = fresh.title;
          card.querySelector(".batch-page-count").textContent = `${fresh.pages}P`;
          preview.alt = fresh.title;
        }
        updateSelectionBar();
        syncBasketHeader();
      }).catch(() => {
        if (generation === basketThumbnailWindow) image.alt = "预览暂未加载，点击作品重试";
      }).finally(() => {
        basketThumbnailControllers.delete(controller);
        pumpBasketThumbnails();
      });
  }
}

function loadBasketThumbnails() {
  stopBasketThumbnails();
  if (document.hidden || activeScrollSurface() !== $("#basketPage") || basketReturnMode !== "picker") return;
  if (typeof IntersectionObserver !== "function") return;
  const generation = basketThumbnailWindow;
  basketThumbnailObserver = new IntersectionObserver(entries => {
    if (generation !== basketThumbnailWindow) return;
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      basketThumbnailObserver.unobserve(entry.target);
      basketThumbnailQueue.push(entry.target);
    }
    pumpBasketThumbnails();
  }, {root: $("#basketPage"), rootMargin: "100px"});
  $("#batchCollections").querySelectorAll("[data-restore-artwork]").forEach(image => basketThumbnailObserver.observe(image));
}

function selectedGroups() {
  return selection.snapshot().map(row => ({
    id: row.id, workType: row.item.workType,
    pages: [...row.pages].sort((a, b) => a - b),
    context: row.context,
  }));
}

function chooseDirectDownload(error) {
  const dialog = $("#taskCapacityDialog");
  $("#taskCapacityText").textContent = `未完成任务已满：当前账号 ${error.ownTaskCount} 项，其他账号 ${error.otherTaskCount} 项。可先移除旧任务，或只下载这一次；直接下载不会保留重启恢复记录。`;
  return new Promise(resolve => {
    const finish = direct => {
      dialog.oncancel = dialog.onclose = null;
      dialog.close();
      resolve(direct);
    };
    $("#taskCapacityDirect").onclick = () => finish(true);
    $("#taskCapacityCancel").onclick = () => finish(false);
    $("#taskCapacityManage").onclick = () => {
      finish(false);
      setTimeout(() => {
        navigatePrimary("#detail");
        $("#pendingDownloads").hidden=false;
        $("#pendingDownloads").open=true;
        $("#pendingDownloadSummary").focus({preventScroll:true});
        $("#pendingDownloadStatus").textContent = error.ownTaskCount
          ? "移除不再需要的未完成任务后，可重新下载。"
          : "当前账号没有可清理的任务。可切回原账号清理，或重新下载时选择本次直接下载。";
      }, 0);
    };
    dialog.oncancel = dialog.onclose = () => finish(false);
    showAppDialog(dialog);
  });
}

function downloadTotalPages(task) {
  return task.savedCount + task.remainingChunks.reduce((sum, chunk) => sum + chunk.pageCount, 0);
}

function downloadCompletionWarnings(task) {
  return `${task.skippedCount ? `；另有 ${task.skippedCount} 页已存在，已跳过` : ""}${task.cleanupPending ? "；临时文件清理未完成，请检查日志" : ""}${task.historyWarning ? "；下载历史记录失败，文件已保存" : ""}${task.catalogWarning ? "；目录记录失败，下次可能无法跳过这些图片" : ""}${task.stateWarning ? "；任务记录未更新，文件已保存" : ""}`;
}

function savedDownloadPages(task) {
  // savedCount is the persisted processed-page cursor, including skipped pages.
  return Math.max(0, task.savedCount - task.skippedCount);
}

function updateDetailDownloadProgress(task,status) {
  if (!downloads.owns(task)) return;
  const progress={taskId:task.id,status,done:task.savedCount,
    total:downloadTotalPages(task)};
  if(task.kind==="single"){
    const {id,pages,...options}=task.taskOptions.body;
    detailDownloadProgress={...progress,artworkId:id,pages,options};
  }
  else batchDownloadProgress={...progress,options:task.taskOptions,selectionKey:task.selectionKey || null,cleared:status==="success" && !selection.size};
  renderDetailDownloadProgress();
}

function matchesDownloadOutput(progress) {
  if (progress.status !== "success") return true;
  const saved = progress.options;
  const current = readDownloadOptions();
  return saved.quality === current.quality && saved.ugoiraFormat === current.ugoiraFormat &&
    saved.saveRoot === current.saveRoot && saved.createFolder === current.createFolder &&
    saved.groupArtworks === current.groupArtworks && namingKey(saved.namingRule) === namingKey(current.namingRule);
}

function progressForArtwork(item) {
  if (!item || String(detailDownloadProgress?.artworkId) !== String(item.id)) return null;
  const pages = currentDownloadPages(item);
  const progress = detailDownloadProgress;
  if (!matchesDownloadOutput(progress)) return null;
  return pages.length === progress.pages.length && pages.every((page,index) => page === progress.pages[index])
    ? progress : null;
}

function renderDetailDownloadProgress() {
  const batch=document.body.classList.contains("batch-mode");
  const matchingBatch=batch && batchDownloadProgress && (batchDownloadProgress.cleared
    ? !selection.size
    : matchesDownloadOutput(batchDownloadProgress) && batchDownloadProgress.selectionKey===downloads.selectionKey(selectedGroups()));
  const state=batch
    ? (matchingBatch ? batchDownloadProgress:{status:"idle",done:0,total:selectedPageCount()})
    : progressForArtwork(normalDetail.item) || {status:"idle",done:0,total:currentDownloadPages(normalDetail.item).length};
  $("#detailDownloadProgress").setAttribute("aria-label",batch?"采集篮下载进度":"本作品下载进度");
  $("#detailDownloadProgress").dataset.state=state.status;
  $("#downloadProgressResult").textContent=state.status==="success"?"✅":state.status==="error"?"❌":"";
  $("#downloadProgressTrack").setAttribute("aria-valuemax",String(state.total));
  $("#downloadProgressTrack").setAttribute("aria-valuenow",String(state.done));
  $("#downloadProgressTrack").setAttribute("aria-valuetext",`${state.done} / ${state.total}${state.status==="success"?" · 完成":state.status==="error"?" · 失败":state.status==="paused"?" · 已暂停":""}`);
  $("#downloadProgressFill").style.width=`${state.total?state.done/state.total*100:0}%`;
  $("#downloadProgressCount").textContent=`${state.done} / ${state.total}`;
  normalDetailView.refreshDownloadStatus();
  $("#batchDownloadPrompt").hidden=!batch || state.status!=="success";
  $("#downloadReturnBasket").textContent=selection.size?"返回采集篮":"返回画廊";
  $("#openBasketPicker").disabled=!selection.size;
}

function setDownloadButtonState(button, text, disabled) {
  button.disabled = disabled;
  button.textContent = text;
}

function setDownloadSelectionLocked(locked) {
  selection.setLocked(locked);
  // Only restore controls disabled by this lock. Pagination may be rebuilt
  // while a transfer is running, and its new disabled states are authoritative.
  for (const control of document.querySelectorAll("#searchForm input,#searchForm select,#pagination button")) {
    if (locked && !control.disabled) {
      control.dataset.downloadLock = "1";
      control.disabled = true;
    } else if (!locked && control.dataset.downloadLock) {
      delete control.dataset.downloadLock;
      control.disabled = false;
    }
  }
  updateFloatingChrome();
  syncSearchScopedControls();
  updatePaginationDock();
  if (!locked) {
    void restoreWorkspaceWhenUnlocked();
    resumeUnlockedSearch();
    scheduleSearchPrefetch(activeTagQuery, currentPage, activeSearchFilters, searchGeneration);
  }
}

function scrollToResults() {
  // A transfer locks the selection and new reads, not the destination of a link.
  closeAllViewer();
  closeBasketPage();
  setWorkspace(null);
  $("#gallery").scrollIntoView({ behavior: "auto" });
}

function openCapacityDialog(targetPage) {
  pendingNavigationPage = targetPage;
  const dialog = $("#capacityDialog");
  if (dialog?.showModal) showAppDialog(dialog);
}

function selectionWouldBeEvicted(targetPage) {
  const oldestRetainedPage = Math.max(1, targetPage - SEARCH_KEEP_BEHIND);
  return [...unarchivedSelectionIds()].some(
    (id) => (selection.get(id)?.resultPage || currentPage) < oldestRetainedPage,
  );
}

function navigateToPage(page) {
  if (selection.locked) return;
  const popular = activeSearchFilters.order === "popular";
  const incomplete = currentPageNeedsMoreResults();
  if (!popular && page > currentPage && incomplete) page = currentPage;
  const active = searchLifecycle.paging;
  if (active?.page != null && !active.signal.aborted) {
    if (active.page === page) return;
    if (page === currentPage && !incomplete) {
      if (popular) {
        cancelGalleryPopularity();
        renderPagination();
      } else {
        cancelActiveSearch();
      }
      return;
    }
  }
  if (popular) {
    checkpointNavigation();
    void loadGalleryPopularity(page);
    scrollToResults();
    return;
  }
  if (selectionWouldBeEvicted(page)) {
    openCapacityDialog(page);
    return;
  }
  search(activeTagQuery, page, { ...activeSearchFilters }, activeSearchSnapshotId, {continuePage:page===currentPage && currentPageNeedsMoreResults(),preferenceKind:galleryEntry.preferenceKind});
  scrollToResults();
}

function archiveAndContinue() {
  const page = pendingNavigationPage;
  pendingNavigationPage = null;
  const detached = detachSelection(unarchivedSelectionIds());
  $("#capacityDialog")?.close();
  if (page !== null) {
    announceToast(`已将当前 ${detached} 个作品放入采集篮；继续翻页不会下载原图`);
    navigateToPage(page);
  }
}

function clearAndContinue() {
  const page = pendingNavigationPage;
  pendingNavigationPage = null;
  clearSelection(unarchivedSelectionIds());
  $("#capacityDialog")?.close();
  if (page !== null) navigateToPage(page);
}

function cancelCapacityDecision() {
  pendingNavigationPage = null;
  $("#capacityDialog")?.close();
}

$("#archiveAndContinue").onclick = archiveAndContinue;
$("#clearAndContinue").onclick = clearAndContinue;
$("#cancelCapacity").onclick = cancelCapacityDecision;

function renderBasketArtworkDetail(item) {
  basketDetail.artworkId = item.id;
  basketDetail.item = item;
  basketDetail.needsRender = false;
  basketDetailView.reset();
  showBasketPane("detail");
  $("#basketTitle").textContent = "采集篮 · 作品详情";
  const visible = basketDetailView.render(item);
  renderCollectionWindowInto(item, $("#basketPages"), $("#basketPageMore"), basketDetail);
  $("#basketViewAll").hidden = item.pages <= visible;
  syncBasketHeader();
  syncBasketArtworkMeta();
  syncPreviewResources();
}

async function openBatchCollection(id,{restoring=false}={}) {
  const parent=restoring?null:preparePageNavigation({keepNormalRead: activeWorkspace === "download"});
  let item = selection.get(id)?.item || batchCandidateItems.find((candidate) => candidate.id === id);
  if (!item) return;
  const controller = basketDetail.controller = new AbortController();
  try {
    if (item.source === "pixiv" && (!item.pageImages || staleBasketPreviewIds.has(String(item.id)) || workspaceSync.pageCheck(item.id))) {
      $("#basketTitle").textContent = "正在加载合集详情…";
      item = await readArtworkDetail(item.id,{ signal: controller.signal });
      if (controller.signal.aborted) return;
      rememberArtworkDetail(item);
    }
    if (controller.signal.aborted) return;
    if (!restoring) contextReturns.basket={key:parent?.key ?? capturePageIdentity().key};
    basketDetail.artworkId = item.id;
    basketDetail.item = item;
    basketDetail.context = {
      ...(batchCandidateContextByArtwork.get(item.id)
        || selection.get(item.id)?.context
        || activeSearchContext),
    };
    basketDetail.pageOffset = 0;
    renderBasketArtworkDetail(item);
    queueNavigationRecord();
    $("#basketPage").scrollTop = 0;
  } catch (error) {
    if (restoring) throw error;
    if (controller.signal.aborted) return;
    $("#basketTitle").textContent = "采集篮";
    announceToast(error.message || "作品详情加载失败");
  } finally {
    if (controller === basketDetail.controller) basketDetail.controller = null;
  }
}

$("#openBasketPicker").onclick = openSelectionBasket;
$("#basketDownload").onclick = () => {
  if (contextNavigationLocked() || selectedPageCount() === 0) return;
  showBatchDetail();
};
$("#basketClear").onclick = () => {
  if (contextNavigationLocked() || selection.locked || !batchCandidateItems.length) return;
  showAppDialog($("#basketClearDialog"));
};
$("#basketClearCancel").onclick = () => $("#basketClearDialog").close();
$("#basketClearConfirm").onclick = () => {
  $("#basketClearDialog").close();
  if (contextNavigationLocked() || !basketPageOpen()) return;
  invalidateDetailView({keepNormalRead: activeWorkspace === "download"});
  if (!clearAllSelection()) return;
  basketDetail.item = null;
  basketDetailView.reset();
  $("#basketDetailDeck").innerHTML = "";
  $("#basketPages").innerHTML = "";
  $("#basketToast").textContent = "已清空采集篮";
  openBasketArtworkPicker();
  $("#basketPage").scrollTop = 0;
};
$("#selectAllPage").onclick = selectAllCurrentPage;
$("#clearPageSelection").onclick = clearAllCurrentPage;
$("#clearSelection").onclick = () => {
  if (selection.locked || searchPending) return;
  invalidateDetailView();
  clearAllSelection();
  clearDetail();
  render();
};
$("#openBatch").onclick = openSelectionBasket;

$("#batchDownload").onclick = async () => {
  if (selection.locked || searchPending) return;
  if (selectedPageCount() > MAX_SELECTED_PAGES) {
    announceToast(`采集篮已超过 ${MAX_SELECTED_PAGES} 张，请取消部分选择后下载`);
    return;
  }
  const groups = selectedGroups();
  if (!groups.length) {
    announceToast("请至少选择一张图片");
    return;
  }
  const options = readDownloadOptions();
  return submitDownload(downloads.batch(groups, options, requestPolicy.mode), options);
};

addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || event.defaultPrevented || event.repeat || event.isComposing) return;
  if (document.querySelector("dialog[open]") || contextNavigationLocked()) return;
  const surface = activeScrollSurface();
  if (surface === window && (searchSurface !== "gallery" || event.target.closest?.("#searchForm"))) return;
  const back = (surface === window ? gallery : surface).querySelector("[data-context-back]:not([hidden])");
  if (back) {
    back.click();
    return;
  }
  if (!$("#allViewer").hidden) {
    checkpointNavigation();
    closeAllViewer();
    return;
  }
  if (libraryWorkspaceOpen()) { closeLibrary(); return; }
  if (basketPageOpen()) closeBasketPage();
  else if (activeWorkspace === "download") navigatePrimary("#gallery");
});

function updateFormatHint() {
  updateDownloadNamingPreview();
  if (normalDetail.item?.workType === "ugoira" && !selection.locked) $("#download").textContent = downloadButtonLabel(normalDetail.item);
}

$("#format").onchange = updateFormatHint;
$("#searchForm").onsubmit = async (event) => {
  event.preventDefault();
  if (selection.locked || workspaceSync.loading) return;
  preparePageNavigation();accountOrigin=false;
  const revision=navigationRevision,tag=searchQueryFromForm(),filters=readSearchFilters(),kind=searchKind.value;
  scrollToResults();
  try{await browseOptions.ready();}
  catch(error){console.warn("Search will use the last available browsing preferences",error);}
  if(revision!==navigationRevision)return;
  try{
    galleryEntry.reset();
    await search(tag,1,filters,null,{returnTarget:null,order:browseOptions.order(kind),preferenceKind:kind});
  }catch(error){if(revision===navigationRevision)showSearchFailure("搜索未完成",error,()=>$("#searchForm").requestSubmit());}
};

cancelSearchButton.onclick = () => {
  if (!searchLifecycle.active) return;
  galleryEntry.stop();
  artistPage.suspend();
  cancelSearchButton.disabled = true;
  $("#count").textContent = "正在停止搜索…";
  cancelActiveSearch();
};

$("#browseFolder").onclick = async () => {
  const button = $("#browseFolder");
  button.disabled = true;
  button.textContent = "等待选择…";
  try {
    let data;
    if (window.pywebview?.api?.select_folder) {
      data = await window.pywebview.api.select_folder();
    } else {
      data = await chooseSaveFolder($("#saveRoot").value);
    }
    if (data.error) throw new Error(data.error);
    if (data.selected) {
      $("#saveRoot").value = data.selected;
      downloadDefaultsTouched=true;
      renderDetailDownloadProgress();
      announceToast(`保存位置：${data.selected}`);
    } else if (data.cancelled) {
      announceToast("已取消目录选择");
    }
  } catch (error) {
    announceToast(error.message || "目录选择失败");
  } finally {
    button.disabled = false;
    button.textContent = "浏览…";
  }
};

$("#download").onclick = async () => {
  const item = normalDetail.item && String(normalDetail.item.id) === String(normalDetail.artworkId)
    ? normalDetail.item
    : selection.get(normalDetail.artworkId)?.item || items.find((row) => row.id === normalDetail.artworkId);
  if (!item || selection.locked || searchPending) return;
  const pages = currentDownloadPages(item);
  if (!pages.length) {
    announceToast("请至少勾选一张图片");
    return;
  }
  const options = readDownloadOptions();
  return submitDownload(downloads.single(item, pages, normalDetail.context || activeSearchContext, options, requestPolicy.mode), options);
};

async function syncAuthStatus() {
  const generation = ++authStatusGeneration;
  const acceptPolicy = requestPolicy.beginStatusRead();
  try {
    const data = await fetchJson("/api/status", {}, 8000);
    if (generation !== authStatusGeneration) return;
    acceptPolicy?.(data.requestPolicy);
    const logged = Boolean(data.loggedIn);
    const authorizationLost = lastKnownLoggedIn === true && !logged;
    const accountGeneration = Number.isInteger(data.authorizationGeneration) ? data.authorizationGeneration : null;
    const accountChanged = lastKnownAuthorizationGeneration !== null
      && accountGeneration !== null && accountGeneration !== lastKnownAuthorizationGeneration;
    const browsingGeneration=Number.isInteger(data.browsingGeneration)?data.browsingGeneration:null;
    const browsingChanged=lastKnownBrowsingGeneration!==null && browsingGeneration!==null
      && browsingGeneration!==lastKnownBrowsingGeneration;
    const scopeChanged=typeof workspaceSync.scope==="string" && typeof data.workspaceScope==="string"
      && workspaceSync.scope!==data.workspaceScope;
    const scopeAdopted=scopeChanged && !accountChanged && logged===lastKnownLoggedIn
      && data.workspacePriorScope===workspaceSync.scope;
    const loginChanged = lastKnownLoggedIn !== null && lastKnownLoggedIn !== logged;
    const reloadWorkspace = workspaceSync.active && (accountChanged || scopeChanged || loginChanged);
    if (reloadWorkspace && !scopeAdopted) workspaceSync.reset();
    // Loss and account switches reset the whole page in handleAuthorizationLoss.
    if (!authorizationLost && !accountChanged && (scopeChanged || loginChanged)) {
      downloads.reset();
    }
    lastKnownLoggedIn = logged;
    lastKnownAuthState = data.authState || (logged ? "authorized" : "unauthenticated");
    lastKnownAuthorizationGeneration = accountGeneration;
    lastKnownBrowsingGeneration = browsingGeneration;
    lastKnownBrowsingPolicyStatus = data.browsingPolicyStatus || "ready";
    $("#mode").textContent = data.authMethod==="app"?(logged?"PIXIV · APP":"PIXIV · 待授权"):(logged?(lastKnownAuthState==="unconfirmed"?"PIXIV · 待确认":"PIXIV · WEB"):"PIXIV PUBLIC");
    loginMethod=data.authMethod || "app";
    webLoginConfirmationPending=false;
    authMethodConfirmation=null;
    authMethodNeedsRepair=data.authMethodNeedsRepair===true;
    if(authorizationLost || accountChanged)settingsView.reset();
    pixivDisplayView.setSession();
    cloudControls.setSession();
    syncAppConnection(appConnection);
    $("#safety").querySelectorAll('option[value="r18"],option[value="r18g"],option[value="all"]').forEach((option) => {
      option.disabled = !logged || data.r18Available === false;
    });
    if (authorizationLost) handleAuthorizationLoss();
    else if (accountChanged) handleAuthorizationLoss("Pixiv 账户状态已变更");
    else if (browsingChanged) invalidateBrowsingViews();
    if (reloadWorkspace) {
      syncSearchScopedControls();
      if (scopeAdopted) await workspaceSync.restore();
      else await restoreWorkspaceWhenUnlocked();
    }
    return true;
  } catch (error) {
    if (generation !== authStatusGeneration) return;
    $("#mode").textContent = "PIXIV OFFLINE";
    $("#authStateText").textContent = error.message || "暂时无法读取本机会话状态";
    return false;
  }
}

const helpDialog = $("#helpDialog");
$("#helpBtn").onclick = () => {
  showAppDialog(helpDialog);
  void requestPolicy.refresh();
};
const guideTabs = [...helpDialog.querySelectorAll("[data-guide-panel]")];
function selectGuidePanel(tab) {
  for (const button of guideTabs) {
    const selected = button === tab;
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
    $(`#${button.dataset.guidePanel}`).hidden = !selected;
  }
}
for (const tab of guideTabs) {
  tab.onclick = () => selectGuidePanel(tab);
  tab.onkeydown = event => {
    const index = guideTabs.indexOf(tab);
    const next = event.key === "ArrowRight" ? (index + 1) % guideTabs.length
      : event.key === "ArrowLeft" ? (index + guideTabs.length - 1) % guideTabs.length
      : event.key === "Home" ? 0 : event.key === "End" ? guideTabs.length - 1 : null;
    if (next === null) return;
    event.preventDefault();
    selectGuidePanel(guideTabs[next]);
    guideTabs[next].focus();
  };
}
helpDialog.addEventListener("close", () => {
  void fetchJson("/api/ui/guide", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({seen: true})})
    .catch(error => announceToast(error.message));
});
void requestPolicy.refresh(12000);
setInterval(() => {
  if (document.hidden) return;
  if (requestPolicy.waiting || helpDialog.open || (activeWorkspace === "account" && accountView.snapshot().view === "settings")) {
    void requestPolicy.refresh();
  }
}, 2000);
$("#networkCheck").onclick = async () => {
  const button = $("#networkCheck");
  button.disabled = true;
  button.textContent = "正在匿名检测…";
  $("#networkHeadline").textContent = "正在检查当前网络";
  $("#networkRoute").textContent = "当前路线：读取中";
  $("#networkGuidance").textContent = "正在分别测试 Pixiv 主站和图片线路，不会发送登录 Cookie。";
  $("#pixivCheck").textContent = "Pixiv 主站：检测中";
  $("#cdnCheck").textContent = "图片线路：检测中";
  try {
    const data = await fetchJson("/api/network/diagnose", {}, 20000);
    const summary = data.summary || {};
    $("#networkHeadline").textContent = summary.headline || "检测完成";
    $("#networkRoute").textContent = `当前路线：${summary.routeLabel || "未知"}`;
    $("#networkGuidance").textContent = summary.guidance || "请根据分项结果检查网络。";
    const checks = new Map((data.checks || []).map((row) => [row.name, row]));
    const errorLabels = {
      timeout: "连接超时",
      refused: "连接被拒绝",
      tls: "TLS 握手或连接中断",
      certificate: "证书校验失败",
      tls_protocol: "TLS 协议或代理端口异常",
      dns: "域名解析失败",
      reset: "连接被重置或传输中断",
      proxy: "代理隧道连接失败",
      http: "HTTP 响应异常",
      unavailable: "无法连接",
    };
    const formatCheck = (label, row) => {
      if (row?.ok) return `${label}：可用${Number.isFinite(row.ms) ? `（${row.ms} ms）` : ""}`;
      if (row?.errorKind === "waiting" || row?.errorKind === "paused") return `${label}：暂缓检测（${row.message}）`;
      return `${label}：不可用（${errorLabels[row?.errorKind] || "无法连接"}${row?.errorCode ? ` · ${row.errorCode}` : ""}）`;
    };
    $("#pixivCheck").textContent = formatCheck("Pixiv 主站", checks.get("pixiv"));
    $("#cdnCheck").textContent = formatCheck("图片线路", checks.get("cdn"));
  } catch (error) {
    $("#networkHeadline").textContent = "网络检测未完成";
    $("#networkRoute").textContent = "当前路线：未知";
    $("#networkGuidance").textContent = error.message || "MOKU 暂时无法完成匿名网络检测。";
    $("#pixivCheck").textContent = "Pixiv 主站：未完成";
    $("#cdnCheck").textContent = "图片线路：未完成";
  } finally {
    button.disabled = false;
    button.textContent = "重新检测网络";
  }
};

function syncAppConnection(value) {
  appConnection=value;
  const app=loginMethod==="app",waiting=app && Boolean(value?.authorization?.pending);
  const confirmingWebLogin=!app && webLoginConfirmationPending;
  const confirming=confirmingWebLogin || authMethodConfirmation!==null;
  $("#authMethod").value=authMethodConfirmation?.saved ? authMethodConfirmation.method : authMethodNeedsRepair ? "" : loginMethod;
  $("#authMethod").disabled=authActionBusy || appConnectionBusy || authMethodConfirmation!==null;
  $("#rememberLoginRow").hidden=app || confirmingWebLogin;
  $("#authStateTitle").textContent=waiting?"等待 Pixiv 授权":!app && lastKnownAuthState==="unconfirmed"?"网页登录待确认":lastKnownLoggedIn?"已登录 · "+(app?"App 授权":"网页登录"):"尚未登录";
  $("#authStateText").textContent=app && value?.authorization?.error || (waiting?"请在浏览器完成授权。":"");
  if (authMethodConfirmation) {
    $("#authStateTitle").textContent="登录方式待核对";
    $("#authStateText").textContent=authMethodConfirmation.saved
      ? "登录方式已保存，暂时无法读取账号状态。"
      : "暂时无法确认登录方式是否保存，请重新核对。";
  } else if (confirmingWebLogin) {
    $("#authStateTitle").textContent="登录状态待核对";
    $("#authStateText").textContent="暂时无法确认当前会话，请重新核对登录状态。";
  } else if (!app && lastKnownLoggedIn) {
    if (lastKnownBrowsingPolicyStatus === "unavailable") {
      $("#authStateText").textContent = "浏览设置暂时无法读取，刷新后可重试。";
    } else if (lastKnownBrowsingPolicyStatus === "pending") {
      $("#authStateText").textContent = "浏览设置正在核对，请稍后刷新。";
    }
  }
  if (authMethodNeedsRepair && !confirming) $("#authStateText").textContent="登录方式设置无法读取，请重新选择并保存。";
  $("#authAction").textContent=appConnectionBusy?"正在打开授权网页…":authActionBusy?"正在处理…":confirming?"重新核对登录状态":waiting?"重新打开授权网页":lastKnownLoggedIn?(app?"重新授权":"重新登录"):"登录 Pixiv";
  $("#authAction").disabled=authActionBusy || appConnectionBusy;
  $("#authDisconnect").hidden=!lastKnownLoggedIn || confirming;
  $("#authDisconnect").disabled=authActionBusy || appConnectionBusy;
}
async function beginAppLogin(){
  const revision=++appConnectionRevision;
  clearTimeout(appConnectionTimer);
  appConnectionBusy=true;syncAppConnection(appConnection);
  try{
    if(!window.pywebview?.api?.pixiv_account_login)throw Error("请在 MOKU 桌面程序中登录");
    const result=await window.pywebview.api.pixiv_account_login();
    if(revision!==appConnectionRevision)return;
    if(!result.ok)throw Error(result.error || "授权暂不可用");
    appConnectionBusy=false;
    syncAppConnection({...appConnection,authorization:{pending:true,error:""}});
    async function poll(){
      try{
        const value=await fetchJson("/api/account/authorization",{},8000);
        if(revision!==appConnectionRevision)return;
        syncAppConnection(value);
        if(value.authorization?.pending){appConnectionTimer=setTimeout(poll,2000);return;}
        await syncAuthStatus();
        if(revision!==appConnectionRevision)return;
        syncAppConnection(value);
        accountView.invalidateConnection();
        if(activeWorkspace==="account")await accountView.refresh();
      }catch(error){
        if(revision!==appConnectionRevision)return;
        appConnectionBusy=false;syncAppConnection(appConnection);
        $("#authStateText").textContent=error.message || "授权状态读取失败，可右键刷新重试";
      }
    }
    appConnectionTimer=setTimeout(poll,1000);
  }catch(error){
    if(revision!==appConnectionRevision)return;
    appConnectionBusy=false;syncAppConnection(appConnection);
    $("#authStateText").textContent=error.message || "授权暂不可用";
  }
}
$("#authAction").onclick = async () => {
  if(authActionBusy || appConnectionBusy)return;
  if(!authMethodConfirmation && loginMethod==="app"){await beginAppLogin();return;}
  const generation=lastKnownAuthorizationGeneration, logged=lastKnownLoggedIn;
  authActionBusy=true;syncAppConnection(appConnection);
  let actionError="", bridgeStarted=false;
  try {
    if (!webLoginConfirmationPending && !authMethodConfirmation) {
      if (!window.pywebview?.api?.pixiv_login)throw Error("请在 MOKU 桌面版中登录。");
      bridgeStarted=true;
      const result=await window.pywebview.api.pixiv_login(Boolean($("#rememberLogin").checked));
      webLoginConfirmationPending=result.ok===true || result.confirmationRequired===true;
      if (!result.ok)actionError=webLoginConfirmationPending?"暂未确认这次登录，请重试。":result.error || "登录失败";
    }
  } catch(error) {
    webLoginConfirmationPending=bridgeStarted;
    actionError=bridgeStarted?"暂未确认这次登录，请重试。":error.message || "登录失败";
  }
  try {
    if(await syncAuthStatus() && activeWorkspace==="account")await accountView.refresh();
  } finally {
    authActionBusy=false;
    syncAppConnection(appConnection);
    const sessionChanged=(generation!==null && generation!==lastKnownAuthorizationGeneration)
      || (logged!==lastKnownLoggedIn && (logged!==null || lastKnownLoggedIn));
    if(actionError && !webLoginConfirmationPending && loginMethod==="web" && !sessionChanged){
      $("#authStateText").textContent=actionError;
    }
  }
};
$("#authDisconnect").onclick=async()=>{
  if(authActionBusy || appConnectionBusy || !lastKnownLoggedIn)return;
  const generation=lastKnownAuthorizationGeneration;
  authActionBusy=true;syncAppConnection(appConnection);
  let error="",cleanupFailed=false;
  try{
    if(!window.pywebview?.api?.pixiv_logout)throw Error("请在 MOKU 桌面版中退出登录。");
    const result=await window.pywebview.api.pixiv_logout(generation);
    if(!result.ok){
      cleanupFailed=result.errorKind==="logout_cleanup_failed";
      throw Error(result.error || "退出失败");
    }
  }catch(problem){error=problem.message;}
  finally{
    try{
      await syncAuthStatus();
      if(activeWorkspace==="account")await accountView.refresh();
    }finally{
      authActionBusy=false;
      syncAppConnection(appConnection);
      if(error && (generation===lastKnownAuthorizationGeneration || (cleanupFailed && !lastKnownLoggedIn))){
        $("#authStateText").textContent=error;
      }
    }
  }
};
$("#authMethod").onchange=async event=>{
  const method=event.target.value;
  if(authActionBusy || appConnectionBusy || authMethodConfirmation){syncAppConnection(appConnection);return;}
  if(contextNavigationLocked() || selection.locked || downloads.busy){syncAppConnection(appConnection);showTaskDock("暂不能切换登录方式","请等待当前下载完成。",4000);return;}
  const generation=lastKnownAuthorizationGeneration;
  authActionBusy=true;syncAppConnection(appConnection);
  let failure="";
  try{
    if(generation===null) {
      authMethodConfirmation={method,saved:false};
    } else {
      try {
        const reply=await fetchJson("/api/auth/method",{method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({method,authorizationGeneration:generation})});
        authMethodConfirmation={method,saved:reply.ok===true && reply.authMethod===method};
      } catch(error) {
        if(error.status) failure=error.message || "登录方式未能切换";
        else authMethodConfirmation={method,saved:false};
      }
    }
    if(await syncAuthStatus() && activeWorkspace==="account")await accountView.refresh();
  } finally {
    authActionBusy=false;
    syncAppConnection(appConnection);
    if(failure && loginMethod!==method)$("#authStateText").textContent=failure;
  }
};
document.querySelectorAll(".dialog-close").forEach((button) => {
  button.onclick = () => button.closest("dialog")?.close();
});
document.addEventListener("close", event => {
  const index = openDialogs.indexOf(event.target);
  if (index === -1) return;
  openDialogs.splice(index, 1);
}, true);
document.querySelectorAll("dialog").forEach((modal) => {
  modal.onclick = (event) => {
    if (event.target !== modal) return;
    const bounds = modal.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right
      || event.clientY < bounds.top || event.clientY > bounds.bottom) modal.close();
  };
});

pageHistory=createNavigationHistory({capture:capturePageState,restore:restorePageState,validate:assertNavigationAccount,allowed:()=>true,
  // A gallery refresh owns a resumable read. Other refreshes can be halfway
  // through replacing page data and must keep the previous stable snapshot.
  canCapture:()=>!pageRefreshPending || Boolean(searchLifecycle.load?.intent.direct),
  beforeNavigate:()=>preparePageNavigation({record:false}),changed:syncPageHistoryControls,prune:pruneNavigationCache});
document.querySelectorAll("[data-context-back]").forEach(button=>{
  button.onclick=()=>{
    if(contextNavigationLocked())return;
    const target=contextReturns[button.dataset.returnSurface];
    if(target)void pageHistory.goTo(target.key).catch(error=>showTaskDock("返回失败",error.message,5000));
  };
});
function navigateHistory(direction) {
  if (contextNavigationLocked()) return;
  void pageHistory.go(direction).catch(error=>showTaskDock("页面跳转失败",error.message,4000));
}
$("#pageBack").onclick=()=>navigateHistory(-1);
$("#pageForward").onclick=()=>navigateHistory(1);
installHistoryInput({navigate:navigateHistory,canNavigate:()=>!contextNavigationLocked()});

clearDetail();
renderRecentSearches();
grid.innerHTML = '<p class="empty-state">尚未搜索</p>';
syncSearchScopedControls();

checkpointNavigation();
if ("requestIdleCallback" in window) {
  requestIdleCallback(async () => { await syncAuthStatus(); await restoreWorkspace(); }, { timeout: 2000 });
} else {
  setTimeout(async () => { await syncAuthStatus(); await restoreWorkspace(); }, 500);
}

bindWindowControls();
void sourceSearchView.loadSettings();
void fetchJson("/api/ui/guide").then(state => {
  if (!state.seen) showAppDialog(helpDialog);
}).catch(error => {
  showAppDialog(helpDialog);
  announceToast(error.message);
});
document.documentElement.dataset.mokuReady = "1";
