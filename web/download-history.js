/* Download history is loaded on entry, never during application startup. */
function createDownloadHistoryView({ fetchJson, showDialog }) {
  const get = (id) => document.querySelector(`#${id}`);
  const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
  const selected = new Set();
  let page = 1, query = "", generation = 0;
  let controller = null, pendingDelete = null;
  let loading = false, deleting = false;
  let rows = [], latestId = null;

  function syncControls() {
    const busy = loading || deleting;
    get("historyClear").hidden = Boolean(query);
    get("historyClear").disabled = busy || !latestId;
    get("historyDeleteSelected").disabled = busy || !rows.length || !selected.size;
    get("historySelectedCount").textContent = rows.length && selected.size ? `已选 ${selected.size} 条` : "";
    const all = get("historySelectAll");
    const count = rows.filter(row => selected.has(row.id)).length;
    all.disabled = busy || !rows.length;
    all.checked = rows.length > 0 && count === rows.length;
    all.indeterminate = count > 0 && count < rows.length;
    get("historyRefresh").disabled = deleting;
    get("historyPagination").inert = busy;
    get("historyList").querySelectorAll("input, button").forEach(control => { control.disabled = busy; });
  }

  function cancelDelete() {
    pendingDelete = null;
    get("historyClearDialog").close();
  }

  function refresh() {
    if (get("historyPage").hidden) return;
    if (!pendingDelete) return load(page, {refresh: true});
    // Several batches can finish while the same confirmation is open.
    get("historyClearDialog").addEventListener("close", refresh, {once: true});
  }

  async function load(target = page, {refresh = false, notice = ""} = {}) {
    if (deleting) return;
    if (pendingDelete) cancelDelete();
    controller?.abort();
    controller = new AbortController();
    const current = ++generation;
    loading = true;
    // Keep the current page mounted during refresh so the scroll range never collapses.
    if (!refresh || !rows.length) {
      rows = [];
      latestId = null;
      get("historyStatus").textContent = "正在读取本机记录…";
      get("historyList").replaceChildren();
      get("historyPagination").replaceChildren();
    }
    syncControls();
    try {
      const params = new URLSearchParams({ page: target, query });
      if (selected.size) params.set("includeIds", "1");
      const data = await fetchJson(`/api/library/history?${params}`, { signal: controller.signal });
      if (current !== generation) return;
      page = data.page;
      rows = data.items;
      latestId = data.latestId;
      if (selected.size) {
        const remaining = new Set(data.matchingIds ?? rows.map(row => row.id));
        for (const id of selected) if (!remaining.has(id)) selected.delete(id);
      }
      get("historyStatus").textContent = notice || `${data.total} 条${query ? "匹配" : ""}记录`;
      get("historyList").innerHTML = rows.map((row, index) => {
        const time = new Date(row.completedAt).toLocaleString(undefined, {year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false});
        const format = row.format === "source" ? (row.workType === "ugoira" ? "帧 ZIP + JSON" : "源格式") : row.format.toUpperCase();
        const work = `${row.title || "未命名作品"} · ${row.artist || "未知画师"} · ID ${row.artworkId}`;
        const info = `${time} · ${row.quality === "original" ? "原图" : "标准预览"} · ${format} · ${row.files.length} 个文件`;
        return `<article class="history-record"><input type="checkbox" data-select-history="${row.id}" ${selected.has(row.id) ? "checked" : ""} aria-label="选择 ${escape(row.title || "未命名作品")}">
          <h3 title="${escape(work)}">${escape(work)}</h3><p class="history-info">${escape(info)}</p>
          <span class="history-paths" title="${escape(row.files[0] || "")}">${escape(row.files[0] || "")}${row.files.length > 1 ? ` · +${row.files.length - 1}` : ""}</span>
          <div class="history-record-actions"><button type="button" data-open-history="${row.id}" title="打开保存文件夹">位置</button><button type="button" data-copy-history="${index}" title="复制全部保存路径">复制</button><button type="button" data-delete-history="${row.id}" title="只删除这条记录，不删除文件">删除</button></div></article>`;
      }).join("") || `<p class="empty-state">${query ? "没有匹配记录" : "暂无下载记录"}</p>`;
      get("historyList").querySelectorAll("[data-select-history]").forEach(box => {
        box.onchange = () => {
          if (loading || deleting) return;
          const id = Number(box.dataset.selectHistory);
          box.checked ? selected.add(id) : selected.delete(id);
          syncControls();
        };
      });
      get("historyList").querySelectorAll("[data-delete-history]").forEach(button => {
        button.onclick = () => confirmDelete({ids: [Number(button.dataset.deleteHistory)]});
      });
      get("historyList").querySelectorAll("[data-open-history]").forEach(button => {
        button.onclick = async () => {
          try {
            await fetchJson("/api/library/history/open", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id: Number(button.dataset.openHistory)})});
          } catch (error) {
            if (current === generation) get("historyStatus").textContent = error.message || "无法打开保存位置";
          }
        };
      });
      get("historyList").querySelectorAll("[data-copy-history]").forEach(button => {
        button.onclick = async () => {
          try {
            const text = data.items[Number(button.dataset.copyHistory)].files.join("\n");
            const api = globalThis.pywebview?.api;
            if (typeof api?.write_clipboard === "function") {
              const result = await api.write_clipboard(text);
              if (result?.ok !== true) throw new Error("clipboard unavailable");
            } else {
              await navigator.clipboard.writeText(text);
            }
            if (current === generation) get("historyStatus").textContent = "路径已复制";
          } catch {
            if (current === generation) get("historyStatus").textContent = "复制失败，请重试。";
          }
        };
      });
      get("historyPagination").replaceChildren();
      if (data.pages > 1) {
        get("historyPagination").innerHTML = `<button type="button" data-history-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>上一页</button><span>${page} / ${data.pages}</span><button type="button" data-history-page="${page + 1}" ${page >= data.pages ? "disabled" : ""}>下一页</button>`;
        get("historyPagination").querySelectorAll("[data-history-page]").forEach(button => {
          button.onclick = () => { load(Number(button.dataset.historyPage)); get("historyPage").scrollTop = 0; };
        });
      }
    } catch (error) {
      if (current !== generation) return;
      rows = [];
      latestId = null;
      get("historyPagination").replaceChildren();
      get("historyStatus").textContent = error.message || "无法读取下载历史";
      get("historyList").innerHTML = '<p class="error-state">读取失败，可点击刷新重试。</p>';
    } finally {
      if (current === generation) { loading = false; syncControls(); }
    }
  }

  function confirmDelete(target) {
    if (loading || deleting || !rows.length) return;
    const {ids, throughId} = target;
    if (!ids?.length && !throughId) return;
    pendingDelete = target;
    get("historyDeleteTitle").textContent = ids ? `删除 ${ids.length} 条记录？` : "清空全部下载历史？";
    get("historyDeleteText").textContent = "只删除记录，不会删除已下载的文件。删除后无法恢复。";
    get("historyClearConfirm").textContent = ids ? "删除记录" : "清空全部历史";
    showDialog(get("historyClearDialog"));
    get("historyClearCancel").focus();
  }

  get("historySelectAll").onchange = () => {
    if (loading || deleting) return;
    const checked = get("historySelectAll").checked;
    rows.forEach(row => { checked ? selected.add(row.id) : selected.delete(row.id); });
    get("historyList").querySelectorAll("[data-select-history]").forEach(box => { box.checked = checked; });
    syncControls();
  };
  get("historySearch").onsubmit = (event) => {
    event.preventDefault();
    if (deleting) return;
    const next = get("historyQuery").value.trim();
    if (next !== query) selected.clear();
    query = next;
    load(1);
  };
  get("historyRefresh").onclick = refresh;
  get("historyClear").onclick = () => confirmDelete({throughId: latestId});
  get("historyDeleteSelected").onclick = () => confirmDelete({ids: [...selected]});
  get("historyClearCancel").onclick = cancelDelete;
  get("historyClearDialog").addEventListener("cancel", () => { pendingDelete = null; });
  get("historyClearConfirm").onclick = async () => {
    if (deleting || !pendingDelete) return;
    const target = pendingDelete;
    const {ids} = target;
    pendingDelete = null;
    deleting = true;
    get("historyClearDialog").close();
    controller?.abort();
    const current = ++generation;
    loading = false;
    syncControls();
    try {
      const result = await fetchJson(`/api/library/history/${ids ? "delete" : "clear"}`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({confirm: true, ...target}),
      });
      dispatchEvent(new Event("moku-download-history-changed"));
      if (ids) ids.forEach(id => selected.delete(id));
      else selected.clear();
      deleting = false;
      if (!get("historyPage").hidden) {
        const skipped = ids && ids.length - result.deleted;
        await load(ids ? page : 1, {notice: skipped ? `有 ${skipped} 条记录已更新或移除，已跳过。` : ""});
      }
    } catch (error) {
      // Re-entry while a mutation is pending skips load(). Refresh its old DOM
      // on failure too, so cleared selections and the error remain consistent.
      if (current !== generation && !get("historyPage").hidden) {
        deleting = false;
        await load();
      }
      if (!get("historyPage").hidden) get("historyStatus").textContent = error.message || "删除失败，请重试";
    } finally {
      deleting = false;
      syncControls();
    }
  };
  return {
    snapshot: () => ({page, query}),
    open(snapshot) {
      if (snapshot) {
        if (query !== snapshot.query) selected.clear();
        query = snapshot.query;
        page = snapshot.page;
        get("historyQuery").value = query;
      }
      return load();
    },
    close() {
      if (pendingDelete) cancelDelete();
      generation += 1;
      controller?.abort();
      controller = null;
      selected.clear();
      loading = false;
    },
    refresh,
  };
}
