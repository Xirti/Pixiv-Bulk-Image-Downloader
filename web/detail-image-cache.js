"use strict";
// Explicit original-image requests only. The shared viewer pins its visible entry.
globalThis.createDetailImageCache=function({fetchBytes,maxBytes=96*1024*1024,maxImages=6,ttl=300000}){
  const entries=new Map();let bytes=0,pinned=null;
  const key=(item,page)=>JSON.stringify([item.id,page,imageSourceKey(item.pageImages?.[page]?.original)]);
  function drop(entry){
    if(entries.get(entry.key)!==entry)return;
    entries.delete(entry.key);
    clearTimeout(entry.timer);entry.controller.abort();
    if(entry.url){URL.revokeObjectURL(entry.url);bytes-=entry.size;}
  }
  function trim(size){
    if(size>maxBytes)throw new Error("原图超出预览缓存容量，可通过下载保存查看");
    let ready=0;
    for(const entry of entries.values())if(entry.url)ready++;
    while(bytes+size>maxBytes || ready>=maxImages){
      let old;
      for(const entry of entries.values())if(entry.url && entry.key!==pinned){old=entry;break;}
      if(!old)throw new Error("原图缓存空间不足，请关闭预览后重试");
      drop(old);ready--;
    }
  }
  function peek(item,page){
    const entry=entries.get(key(item,page));
    if(entry?.url && performance.now()<entry.expires)return entry.url;
    return null;
  }
  function pin(item,page){
    const id=key(item,page);
    if(pinned===id)return;
    unpin();pinned=id;
  }
  function unpin(){
    const previous=entries.get(pinned);pinned=null;
    if(previous && (!previous.url || performance.now()>=previous.expires))drop(previous);
  }
  function get(item,page){
    const source=item.pageImages?.[page]?.original;
    if(!source)return Promise.reject(new Error("这张图片暂未提供原图"));
    const id=key(item,page);let entry=entries.get(id);
    if(entry?.url && performance.now()>=entry.expires){drop(entry);entry=null;}
    if(entry){entries.delete(id);entries.set(id,entry);return entry.promise;}
    entry={key:id,controller:new AbortController(),url:null,size:0,timer:null,expires:0};
    entries.set(id,entry);
    entry.promise=(async()=>{
      try{
        const data=await fetchBytes(source,{signal:entry.controller.signal});
        entry.controller.signal.throwIfAborted();trim(data.byteLength);
        entry.url=URL.createObjectURL(new Blob([data]));entry.size=data.byteLength;bytes+=entry.size;
        entry.expires=performance.now()+ttl;
        entry.timer=setTimeout(()=>{if(pinned!==id)drop(entry);},ttl);
        return entry.url;
      }catch(error){drop(entry);throw error;}
    })();
    return entry.promise;
  }
  function clear(){pinned=null;for(const entry of [...entries.values()])drop(entry);}
  window.addEventListener("pagehide",clear);
  return {get,peek,pin,unpin,clear,invalidate(item,page){const entry=entries.get(key(item,page));if(entry)drop(entry);}};
};

// A retry is shared by matching previews, but only until the view changes.
globalThis.createDetailPreviews = function ({read, display, report, settled, install, sync}) {
  const detailRefreshes = new Map(), detailRefreshAttempts = new Map();
  const detailImageIdleTimers = new Map();
  let viewGeneration = 0;

  async function refresh(rawArtworkId, detail) {
    const artworkId = String(rawArtworkId || "");
    if (!/^\d+$/.test(artworkId) || String(detail.artworkId || "") !== artworkId) return false;
    const existing = detailRefreshes.get(artworkId);
    if (existing) return existing.promise;
    const now = Date.now();
    const lastAttempt = detailRefreshAttempts.get(artworkId) || 0;
    if (now - lastAttempt < 30000) return false;
    detailRefreshAttempts.set(artworkId, now);
    const controller = new AbortController();
    const generation = viewGeneration;
    let task;
    task = (async () => {
      try {
        const fresh = await read(artworkId,{ signal: controller.signal });
        if (
          controller.signal.aborted
          || generation !== viewGeneration
          || String(detail.artworkId || "") !== artworkId
          || String(fresh?.id || "") !== artworkId
          || !Array.isArray(fresh.pageImages)
        ) return false;

        display(fresh, detail);
        return true;
      } catch (error) {
        if (!controller.signal.aborted && generation === viewGeneration) {
          report(error.message || "预览刷新失败");
        }
        return false;
      } finally {
        if (detailRefreshes.get(artworkId)?.promise === task) {
          detailRefreshes.delete(artworkId);
          settled();
        }
      }
    })();
    detailRefreshes.set(artworkId, { controller, promise: task });
    return task;
  }

  function update(normalVisible, basketDetailVisible, releaseIdle) {
    for (const [selector, visible] of [
      ["#deck, #collectionPages", normalVisible],
      ["#basketDetailDeck, #basketPages", basketDetailVisible],
    ]) {
      let needsRelease = false;
      document.querySelectorAll(selector).forEach(root => {
        if (visible) {
          const suspended = root.querySelectorAll("img[data-suspended-src]");
          if (suspended.length) install(root);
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
          detailImageIdleTimers.set(selector, setTimeout(() => sync({releaseIdle:selector}), 30000));
        }
      } else {
        clearTimeout(detailImageIdleTimers.get(selector));
        detailImageIdleTimers.delete(selector);
      }
    }
  }

  return {
    refresh, update,
    get busy() { return detailRefreshes.size > 0; },
    get generation() { return viewGeneration; },
    allowRetry(id) { detailRefreshAttempts.delete(String(id)); },
    supersede(id) { detailRefreshes.get(id)?.controller.abort(); },
    cancel() {
      viewGeneration++;
      for (const entry of detailRefreshes.values()) entry.controller.abort();
      detailRefreshes.clear();
      detailRefreshAttempts.clear();
    },
    releaseTimers() {
      for (const timer of detailImageIdleTimers.values()) clearTimeout(timer);
      detailImageIdleTimers.clear();
    },
  };
};
