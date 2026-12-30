"use strict";

// Each window shares one handshake. Cancelling a reader only detaches that reader.
globalThis.createRequestClient = function ({onReady, onError, currentPolicyRead, startArtworkRead} = {}) {
  let token = null;
  let handshake = null;

  async function fetchLocal(url, options) {
    try {
      return await fetch(url, options);
    } catch (error) {
      if (options.signal.aborted || error.name !== "TypeError") throw error;
      throw new Error("无法连接到 MOKU 本机服务，请重新启动 MOKU。", {cause:error});
    }
  }

  async function authorize() {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 5000);
    try {
      const response = await fetchLocal("/api/health", {
        cache: "no-store",
        headers: {"Sec-Fetch-Site": "same-origin"},
        signal: controller.signal,
      });
      if (!response.ok) throw new Error("本机服务未准备好");
      const data = await response.json().catch(() => {
        controller.signal.throwIfAborted();
        throw new Error("无法读取本机服务的版本信息，请重启 MOKU。");
      });
      controller.signal.throwIfAborted();
      if (data?.protocolVersion !== 5 || data.applicationId !== "MOKU.PixivTagGallery") {
        throw new Error("MOKU 窗口与本机服务版本不一致，请关闭所有窗口后重启 MOKU。");
      }
      if (!data.requestToken) throw new Error("本机请求授权未初始化，请重启 MOKU");
      onReady?.({version: data.version, animationFormats: data.animationFormats});
      token = data.requestToken;
    } catch (error) {
      if (controller.signal.aborted) throw new Error("本机服务连接超时或已取消");
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  function waitForPromiseOrAbort(promise, signal) {
    if (!signal) return Promise.resolve(promise);
    return new Promise((resolve, reject) => {
      const abort = () => reject(signal.reason || new Error("请求已取消"));
      if (signal.aborted) abort();
      else signal.addEventListener("abort", abort, {once: true});
      const finish = callback => value => {
        signal.removeEventListener("abort", abort);
        callback(value);
      };
      Promise.resolve(promise).then(finish(resolve), finish(reject));
    });
  }

  async function notifySearchCancellation(requestId, endpoint = "/api/pixiv/search/cancel") {
    if (!requestId || !token) return;
    try {
      await fetch(endpoint, {
        method: "POST", cache: "no-store", keepalive: true,
        headers: {"Content-Type": "application/json", "X-MOKU-Request-Token": token},
        body: JSON.stringify({requestId}),
      });
    } catch {
      // Local cancellation has already taken effect, even if the service closed.
    }
  }

  function responseError(payload, status, observedSequence) {
    const data = payload !== null && typeof payload === "object" && !Array.isArray(payload) ? payload : {};
    const error = new Error(data.error || `请求失败（HTTP ${status}）`);
    error.status = status;
    error.basketConflict = data.basketConflict === true;
    error.errorKind = data.errorKind;
    if (data.errorKind === "filtered") error.batch = data.batch;
    error.retryAfterSeconds = data.retryAfterSeconds;
    error.requestIdConflict = Boolean(data.requestIdConflict);
    error.basketCapacity = Boolean(data.basketCapacity);
    error.taskCapacity = Boolean(data.taskCapacity);
    error.taskConflict = Boolean(data.taskConflict);
    error.conversionFailure = data.conversionFailure || null;
    error.cloudState = data.state || null;
    error.official = Boolean(data.official);
    error.ownTaskCount = Number(data.ownTaskCount) || 0;
    error.otherTaskCount = Number(data.otherTaskCount) || 0;
    onError?.(error, observedSequence);
    return error;
  }

  async function request(url, options, timeoutMs, binary) {
    const upstream = options.signal;
    upstream?.throwIfAborted();
    const controller = new AbortController();
    const {signal} = controller;
    if (!binary && /^\/api\/pixiv\/artwork\/\d+(?:\?|$)/.test(url)) {
      // Detail reads share the server cancellation registry with searches.
      const id = startArtworkRead();
      url += (url.includes("?") ? "&" : "?") + "requestId=" + encodeURIComponent(id);
      signal.addEventListener("abort", () => { void notifySearchCancellation(id); }, {once: true});
    }
    const abort = () => controller.abort(upstream.reason);
    if (upstream?.aborted) abort();
    else upstream?.addEventListener("abort", abort, {once: true});
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
    try {
      const headers = new Headers(options.headers || {});
      if (!token) {
        handshake ??= authorize().finally(() => { handshake = null; });
        await waitForPromiseOrAbort(handshake, signal);
      }
      signal.throwIfAborted();
      headers.set("X-MOKU-Request-Token", token);
      const response = await fetchLocal(url, {...options, headers, signal});
      signal.throwIfAborted();
      const observedSequence = response.ok ? undefined : currentPolicyRead?.();
      let data;
      if (binary) {
        if (response.ok) {
          const bytes = await response.arrayBuffer();
          signal.throwIfAborted();
          return bytes;
        }
        try { data = await response.json(); }
        catch { /* Non-JSON image errors retain the HTTP status. */ }
        signal.throwIfAborted();
      } else {
        const text = await response.text();
        signal.throwIfAborted();
        try { data = text ? JSON.parse(text) : {}; }
        catch { throw new Error("服务返回了无法解析的数据"); }
      }
      if (!response.ok) throw responseError(data, response.status, observedSequence);
      return data;
    } catch (error) {
      if (!timedOut) throw error;
      if (binary) throw new Error("图片加载超时，请检查网络后重试");
      const local = /^\/api\/(?:workspace|settings(?:[?/#]|$)|health(?:[?/#]|$))/.test(url)
        && !url.startsWith("/api/settings/pixiv");
      const timeout = new Error(local ? "MOKU 本机服务响应超时" : "请求超时，请稍后重试");
      timeout.timedOut = true;
      throw timeout;
    } finally {
      clearTimeout(timer);
      upstream?.removeEventListener("abort", abort);
    }
  }

  return {
    fetchJson: (url, options = {}, timeoutMs = 12000) => request(url, options, timeoutMs, false),
    fetchBytes: (url, {signal, cache} = {}, timeoutMs = 30000) => request(url, {signal, cache}, timeoutMs, true),
    notifySearchCancellation,
    waitForPromiseOrAbort,
  };
};
