"use strict";

// History restores editable fields. It must never rewind a download or its receipt.
globalThis.createDownloadForm = function ({preferences, artwork, pagesFor}) {
  const field = id => document.getElementById(id);
  const root = field("saveRoot"), folder = field("createFolder"), naming = field("downloadNamingPreset");
  let touched = false, initialized = false, batchDraftId = 0;
  let config, presets = [];
  let batch = false;
  let singleResult = null, batchResult = null;
  const activeRule = () => presets.find(p => p.id === naming.value)?.rule;

  for (const input of [root, folder]) input.addEventListener("input", () => { touched = true; });
  naming.onchange = () => preview();

  function defaults() {
    const prefs = preferences();
    root.value = prefs.saveRoot;
    folder.checked = prefs.createFolder;
    touched = false;
  }

  function setBatch(value) {
    batch = value;
    document.body.classList.toggle("batch-mode", batch);
  }

  function configure(next = downloadNaming.defaults) {
    if (JSON.stringify(config) === JSON.stringify(next)) return;
    const keep = config?.defaultId === next.defaultId && next.visible.includes(naming.value);
    const selected = keep ? naming.value : next.defaultId;
    const all = downloadNaming.presets(next);
    presets = next.visible.map(id => all.find(p => p.id === id));
    naming.replaceChildren(...presets.map(p => new Option(p.label, p.id)));
    naming.value = selected;
    config = next;
    preview();
  }

  function preview(pages) {
    const item = batch ? undefined : artwork() || undefined;
    const firstPage = item ? (pages ?? pagesFor(item))[0] : undefined;
    field("downloadNamingPreview").textContent = downloadNaming.preview(
      activeRule(), item, firstPage ?? 0, field("format").value || "source");
  }

  function captureDraft() {
    return {batchDraftId, saveRoot:root.value, createFolder:folder.checked, namingPreset:naming.value,
      groupArtworks:field("groupArtworks").checked, skipExisting:field("skipExisting").checked};
  }

  function restoreFormats({quality, format}) {
    for (const [id, value] of [["quality", quality], ["format", format]]) {
      const input = field(id);
      if ([...input.options].some(o => o.value === value && !o.disabled)) input.value = value;
    }
  }

  function restore(state) {
    restoreFormats(state);
    const draft = state.download;
    if (!draft) return;
    if (state.batch && draft.batchDraftId !== batchDraftId) defaults();
    else {
      root.value = draft.saveRoot;
      folder.checked = draft.createFolder;
      touched = true;
    }
    field("groupArtworks").checked = draft.groupArtworks;
    field("skipExisting").checked = draft.skipExisting;
    if (draft.namingPreset) naming.value = presets.some(p => p.id === draft.namingPreset)
      ? draft.namingPreset : config.defaultId;
  }

  function options() {
    const rule = activeRule();
    const format = field("format").value;
    return {
      quality:field("quality").value || "original", ugoiraFormat:["gif","mp4"].includes(format) ? format : "source",
      saveRoot:root.value.trim(), createFolder:folder.checked,
      groupArtworks:field("groupArtworks").checked, skipExisting:field("skipExisting").checked,
      ...(rule ? {namingRule:rule} : {}),
    };
  }

  function record(task, status, empty) {
    const progress = {taskId:task.id, status, done:task.savedCount, total:downloadTotalPages(task)};
    if (task.kind === "single") singleResult = {...progress, options:task.taskOptions.body};
    else batchResult = {...progress, options:task.taskOptions, selectionKey:task.selectionKey,
      cleared:status === "success" && empty};
  }

  // Output identity includes naming. The retry decision separately considers
  // skipExisting and asks before continuing with an earlier naming rule.
  function matchesOutput(progress) {
    if (progress.status !== "success") return true;
    const saved = progress.options, current = options();
    return saved.quality === current.quality && saved.ugoiraFormat === current.ugoiraFormat &&
      saved.saveRoot === current.saveRoot && saved.createFolder === current.createFolder &&
      saved.groupArtworks === current.groupArtworks && downloadNaming.same(saved.namingRule, current.namingRule);
  }

  function forArtwork(item, pages) {
    if (!item || !singleResult || String(item.id) !== String(singleResult.options.id)) return null;
    const current = pages ?? pagesFor(item), saved = singleResult.options.pages;
    return current.length === saved.length && current.every((page,i) => page === saved[i]) &&
      matchesOutput(singleResult) ? singleResult : null;
  }

  function forBatch(empty, selectedKey) {
    if (!batchResult) return null;
    if (batchResult.cleared) return empty ? batchResult : null;
    return matchesOutput(batchResult) && batchResult.selectionKey === selectedKey() ? batchResult : null;
  }

  return {
    get batch() { return batch; },
    setBatch, configure, preview, defaults, restore, restoreFormats, options, record, forArtwork, forBatch,
    snapshot(deferred) {
      return {batch, download:captureDraft(),
        quality:deferred?.quality ?? field("quality").value,
        format:deferred?.format ?? field("format").value};
    },
    initialize() {
      if (!initialized && !touched) defaults();
      initialized = true;
    },
    chooseFolder(path) { root.value = path; touched = true; },
    useRule(rule) {
      const preset = presets.find(p => downloadNaming.same(p.rule, rule));
      if (preset) { naming.value = preset.id; preview(); }
    },
    selectionChanged(size) {
      if (!size || !batchResult?.cleared) return;
      batchResult = null;
      batchDraftId++;
      if (batch) defaults();
    },
    reset() { singleResult = batchResult = null; },
  };
};
