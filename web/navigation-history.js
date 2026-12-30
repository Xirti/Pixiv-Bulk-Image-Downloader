"use strict";

globalThis.waitForNavigationFrame = function (signal) {
  signal.throwIfAborted();
  return new Promise((resolve,reject)=>{
    const clean=()=>{
      cancelAnimationFrame(frame);
      clearTimeout(timer);
      signal.removeEventListener("abort",abort);
    };
    const finish=()=>{clean();resolve();};
    const abort=()=>{clean();reject(signal.reason);};
    // Layout reads can complete even when the renderer stops producing frames.
    const frame=requestAnimationFrame(finish);
    const timer=setTimeout(finish,100);
    signal.addEventListener("abort",abort,{once:true});
  });
};

// Page navigation owns a bounded timeline, not selection or download state.
globalThis.createNavigationHistory = function ({capture,restore,changed,allowed,canCapture=()=>true,beforeNavigate=()=>{},validate=()=>{},prune=()=>{},maxEntries=30}) {
  let entries=[],cursor=-1,restoring=false,revision=0,activeRestore=null;
  function status(){return {back:cursor>0,forward:cursor>=0 && cursor<entries.length-1,restoring};}
  const canRecord=()=>!restoring && activeRestore===null && canCapture();
  const cancelled=()=>Object.assign(new Error("页面读取已取消"),{name:"AbortError"});
  async function restoreEntry(state,generation){
    const controller=new AbortController(),entry={controller};
    activeRestore=entry;
    const scope={
      signal:controller.signal,
      check(){
        if(controller.signal.aborted || generation!==revision || activeRestore!==entry)throw cancelled();
        validate(state);
      },
      async read(run){
        scope.check();
        const value=await run(scope.signal);
        scope.check();
        return value;
      },
      async afterPaint(paint){
        scope.check();
        await waitForNavigationFrame(scope.signal);
        scope.check();
        return paint();
      },
    };
    try{scope.check();await restore(state,scope);scope.check();}
    finally{
      controller.abort();
      if(activeRestore===entry)activeRestore=null;
    }
  }
  function record(state){
    if(!canRecord())return;
    if(cursor>=0 && entries[cursor].key===state.key)entries[cursor]=state;
    else{
      entries.splice(cursor+1);entries.push(state);
      if(entries.length>maxEntries)entries.shift();
      cursor=entries.length-1;
    }
    prune(entries,cursor);changed(status());
  }
  async function go(direction){
    const target=cursor+direction;
    if(restoring || !allowed() || target<0 || target>=entries.length)return false;
    const captureOutgoing=canRecord();
    cancelRestore();
    beforeNavigate();
    const generation=revision;
    const previous=captureOutgoing?capture():entries[cursor];entries[cursor]=previous;
    prune(entries,cursor);
    const state=entries[target];restoring=true;changed(status());
    try{
      await restoreEntry(state,generation);
      if(generation!==revision)return false;
      const restored=capture();cursor=target;entries[cursor]=restored;prune(entries,cursor);return true;
    }catch(error){
      if(generation!==revision)return false;
      // Restore the outgoing page if the target failed after clearing the UI.
      try{
        await restoreEntry(previous,generation);
        if(generation===revision)entries[cursor]=capture();
      }catch(recoveryError){
        if(generation!==revision)return false;
        throw new AggregateError([error,recoveryError],`${error.message}；原页面恢复失败：${recoveryError.message}`);
      }
      throw error;
    }finally{
      if (generation === revision) finishRestore();
    }
  }
  function finishRestore() {
    const wasRestoring = restoring;
    restoring = false;
    changed(status(), wasRestoring);
  }
  function cancelRestore(clearEntries = false) {
    if (!clearEntries && !restoring && !activeRestore) return;
    revision++;
    activeRestore?.controller.abort();
    activeRestore = null;
    if (clearEntries) {
      entries = [];
      cursor = -1;
    }
    finishRestore();
  }
  function restoreSnapshot(state){cancelRestore();return restoreEntry(state,revision);}
  function find(predicate){for(let index=cursor;index>=0;index--)if(predicate(entries[index]))return entries[index];return null;}
  function invalidateCachedViews(invalidate){
    entries.forEach(invalidate);
    if(cursor>=0)prune(entries,cursor);
  }
  function goTo(key){for(let index=cursor-1;index>=0;index--)if(entries[index].key===key)return go(index-cursor);return Promise.resolve(false);}
  return {record,canRecord,go,goTo,find,clear:()=>cancelRestore(true),invalidateCachedViews,cancelRestore,restore:restoreSnapshot,status,current:()=>entries[cursor] || null,previous:()=>cursor>0?entries[cursor-1]:null};
};

// A destination owns its return link, never the rest of the parent's snapshot.
globalThis.createPageRoutes = function (history) {
  let parents = {};
  function find(link) {
    return link && history()?.find(page => page.key === link.key);
  }
  function link(surface, parent) {
    parents = {...parents, [surface]: parent && {key: parent.key}};
  }
  function reset(surface, parent) {
    parents = {};
    if (parent) link(surface, parent);
  }
  function restore(state, basketMode) {
    parents = state.contextReturns;
    // After removal, the picker takes the place of the missing basket detail.
    if (state.basket?.mode === "detail" && basketMode === "picker") {
      link("basket", find(parents.basket)?.contextReturns.basket ?? null);
    }
  }
  function artistParent(source) {
    const parent = source?.view === "detail" ? find(source.contextReturns.detail) : source;
    if (parent?.view === "account" || parent?.view === "discovery" ||
        (parent?.view === "gallery" && parent.artist?.kind !== "profile")) return {key: parent.key};
    return null;
  }
  function target(surface, currentKey) {
    const ref = parents[surface];
    return ref?.key === currentKey ? null : find(ref);
  }
  return {link, reset, restore, artistParent, target, get parents() { return parents; }};
};

globalThis.pageIdentity = function ({baseView, viewer, account, query, page, filters, artwork, basket, discovery}) {
  const view = viewer ? "viewer" : baseView;
  let identity = "";
  switch (view) {
    case "reverse":
    case "account": identity = view; break;
    case "discovery": identity = JSON.stringify(discovery()); break;
    case "basket": identity = basket; break;
    case "home":
    case "gallery": identity = account + ":" + JSON.stringify([query, page, filters]); break;
    case "detail":
    case "viewer": identity = [account, baseView, artwork || "", JSON.stringify([query, page, filters])].join(":"); break;
  }
  return {key: JSON.stringify([view, identity]), view, baseView};
};

globalThis.navigationPageLabel = function (page, inBasket) {
  if(page.view==="home")return "首页";
  if(page.view==="gallery")return page.artist?.kind==="profile"?"作者主页":page.artist?.kind==="candidates"?"作者选择":"搜索结果";
  if(page.view==="basket")return page.basket?.mode==="detail"?"采集篮详情":"采集篮";
  if(page.view==="account")return "我的账号";
  if(page.view==="discovery")return "发现";
  if(page.view==="reverse")return "以图找图";
  if(page.view==="history")return "下载历史";
  if(page.view==="viewer")return "图片浏览";
  if(page.baseView==="batch" || inBasket)return "下载页";
  return "作品详情";
};

// Library pages keep their own pagination and filters while the rail changes.
globalThis.createLibraryPages = function ({history, account, discovery, reverse, openHistory, showDiscovery}) {
  const pages = {
    history: state => openHistory(state.history),
    account: state => account.open({...state.account, scroll:state.scroll.account}),
    discovery: state => {
      showDiscovery();
      return discovery.open({restore:state.discovery});
    },
    reverse: (state, signal) => reverse.restore(state.reverse, {signal}),
  };
  return {
    includes: name => Object.hasOwn(pages, name),
    snapshot(view) {
      return {account:account.snapshot(), discovery:discovery.snapshot(), reverse:reverse.snapshot(),
        history:view === "history" ? history.snapshot() : null};
    },
    suspendExcept(view, previous) {
      if (view !== "reverse") reverse.suspend();
      if (view !== "discovery") discovery.suspend();
      if (view !== "account") account.suspend();
      if (previous === "history" && view !== "history") history.close();
    },
    async restore(state, scope) {
      const open = pages[state.baseView];
      if (open) await scope.read(signal => open(state, signal));
    },
  };
};
