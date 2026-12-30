"use strict";

// A status response, a poll and a user change can all carry the same policy.
// Only a confirmed snapshot supersedes errors whose headers arrived earlier.
globalThis.createRequestPolicy = function ({request, cancelPrefetch, resumePrefetch}) {
  const modes = ["safe", "normal", "fast"];
  const labels = ["安全", "普通", "激进"];
  const slider = document.querySelector("#requestMode");
  const resume = document.querySelector("#requestResume");
  const status = document.querySelector("#requestPolicyStatus");
  let mode = "safe", editing = false, blockedKind = "", waiting = false, cooldownUntil = 0;
  let sequence = 0, confirmed = 0, reading = null, writing = null;

  function noteError({errorKind, retryAfterSeconds}, observedSequence) {
    if (observedSequence < confirmed) return;
    if (errorKind === "verification_required" || errorKind === "authentication_required") {
      blockedKind = errorKind;
    } else if (errorKind === "upstream_rate_limit") {
      cooldownUntil = Math.max(cooldownUntil, Date.now() + retryAfterSeconds * 1000);
    } else return;
    sequence++;
    waiting = true;
    cancelPrefetch();
  }

  function resetSlider() {
    const index = modes.indexOf(mode);
    slider.value = index;
    slider.setAttribute("aria-valuetext", labels[index]);
  }

  function apply(state) {
    confirmed = sequence;
    const wasPaused = mode === "safe" || waiting;
    mode = state.mode;
    blockedKind = state.blockedKind || "";
    waiting = Boolean(blockedKind || state.cooldownSeconds);
    cooldownUntil = Date.now() + state.cooldownSeconds * 1000;
    resume.hidden = !blockedKind;
    if (!editing) resetSlider();

    const limits = state.downloadLimits;
    if (limits) {
      const description = modes.map((key, i) => `${labels[i]} ${limits[key]} 路`).join("、");
      document.querySelector("#guideDownloadLimits").textContent = `静态图并发上限为${description}，按网络情况自动调整。`;
    }
    const label = labels[modes.indexOf(mode)];
    const limit = limits?.[mode];
    const profile = limit ? `${label} · 静态图最多 ${limit} 路，按网络情况自动调整` : label;
    status.textContent = blockedKind
      ? "请先登录 Pixiv 或完成验证，再点「验证完成，继续请求」。"
      : state.cooldownSeconds
      ? `请求过于频繁 · 剩余 ${state.cooldownSeconds} 秒`
      : profile + (state.queued ? ` · ${state.queued} 项排队` : "");
    if (mode === "safe" || waiting) cancelPrefetch();
    else if (wasPaused) resumePrefetch();
  }

  function beginStatusRead() {
    if (slider.disabled) return;
    const id = ++sequence;
    return state => {
      if (state && id === sequence) apply(state);
    };
  }

  function refresh(timeout = 5000) {
    if (writing) return;
    if (reading) return reading;
    const id = ++sequence;
    const pending = request("/api/network/policy", {}, timeout).then(state => {
      if (id === sequence) apply(state);
    }, error => {
      if (id === sequence) status.textContent = error.message;
    }).finally(() => {
      if (reading !== pending) return;
      reading = null;
      slider.disabled = false;
    });
    reading = pending;
    return pending;
  }

  async function change(update) {
    if (writing) return;
    const id = ++sequence;
    // A poll started before this change cannot unlock its controls or replace it.
    reading = null;
    slider.disabled = true;
    resume.disabled = true;
    try {
      writing = request("/api/network/policy", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(update),
      });
      const state = await writing;
      if (id === sequence) apply(state);
    } catch (error) {
      resetSlider();
      status.textContent = error.message;
    } finally {
      writing = null;
      slider.disabled = false;
      resume.disabled = false;
      if (id !== sequence) void refresh();
    }
  }

  resume.onclick = () => change({action: "resume"});
  slider.onpointerdown = () => { editing = true; };
  slider.onblur = slider.onpointercancel = () => { editing = false; };
  slider.oninput = () => {
    editing = true;
    slider.setAttribute("aria-valuetext", labels[Number(slider.value)]);
  };
  slider.onchange = () => {
    editing = false;
    return change({mode: modes[Number(slider.value)]});
  };

  return {
    get mode() { return mode; },
    get blockedKind() { return blockedKind; },
    get cooldownUntil() { return cooldownUntil; },
    get waiting() { return waiting; },
    currentPolicyRead: () => sequence,
    waitForSave: () => writing,
    noteError, beginStatusRead, refresh,
  };
};
