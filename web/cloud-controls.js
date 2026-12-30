"use strict";

// One relationship owner for every card/detail. It never touches download selection or images.
globalThis.createCloudControls = function ({request,session,login,report,changed,preferencesChanged,official,cachedTags=()=>null,captureAccountCounts=()=>null,cleared=()=>{},prepareAccount=()=>Promise.resolve(),clearStarted=()=>Promise.resolve(),checkUpdates=()=>Promise.resolve({})}) {
  const defaults = {
    bookmarkDefault: "ask", followDefault: "ask", bookmarkLast: "private", followLast: "private",
    autoSync: true, syncMinutes: "10", autoRanking: true, autoFollowing: true, autoRecommended: true,
    saveRoot: "", createFolder: true, clearBasketAfterDownload: true,
    mediaMemory: "normal", previewLayout: "adaptive", previewAction: "expand", previewSize: "large",
    sensitiveMask: "both", autoLoadPages: false,
    orderTags: "default", orderAuthor: "default", orderUid: "default", orderPid: "default",
    orderRecommended: "default", orderRanking: "default", showLoadButton: true, updateDots: true,
  };
  let prefs={...defaults},states={bookmark:new Map(),follow:new Map()},syncState={},owner=null;
  let epoch=0,sessionKey="",settingsPromise=null,prefsLoaded=false,hydration=null,timer=null,syncError="";
  let popup=null,anchor=null,popupVersion=0,checkingDefault=null,syncBusy=false,lastSyncAttempt=0,syncTurn=0;
  let autoNotBefore=0,syncRequest=null,syncJob=null,syncVersion=0;
  let cacheRevision;
  let clearing=false,clearJob=null,accountPrepared=false,auxiliaryBusy=false,auxiliaryCompleted=0,auxiliaryError="";
  let preferenceWrites=Promise.resolve(),saveBatch=null;
  let sessionEpoch=0,settingsRevision=-1,namingStamp;
  let initialSync=null,initialSyncReady=false,settingsRetryAt=0;
  let updatesBusy=false,lastUpdateCheck=0,updatesRemaining=false;
  const busy=new Set(),manual=new Set(),restart=new Set();
  const scanFailures=new Map();
  const pendingWrites=new Map();
  const painted=new WeakMap();
  const post=(path,data,timeout=90000)=>request(path,{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({...data,authorizationGeneration:session().generation})},timeout);
  const key=(kind,id)=>`${kind}:${id}`;
  const get=(kind,id)=>states[kind].get(id) || {known:false,active:null,privacy:null,tags:null,relationRevision:-1};
  const sameEpoch=(revision,generation)=>revision===epoch && generation===session().generation;
  const sameSession=(revision,generation)=>revision===sessionEpoch && generation===session().generation;
  const canPrepareBackground=()=>!clearing && Date.now()>=autoNotBefore;

  function paint(){
    const logged=session().logged;
    document.querySelectorAll("[data-cloud-kind][data-cloud-id]").forEach(button=>{
      const kind=button.dataset.cloudKind,id=button.dataset.cloudId,state=get(kind,id),pending=busy.has(key(kind,id));
      const self=kind==="follow" && id===owner;
      const signature=JSON.stringify([kind,id,self,pending,clearing,logged,state.known,state.active,state.privacy]);
      if(painted.get(button)===signature)return;
      button.hidden=self;
      button.disabled=clearing || pending;
      button.classList.toggle("is-active",state.active===true);
      button.classList.toggle("is-unknown",logged && !state.known);
      button.classList.toggle("is-pending",pending);
      button.setAttribute("aria-pressed",!state.known && logged?"mixed":state.active===true?"true":"false");
      button.setAttribute("aria-busy",String(pending));
      const name=kind==="bookmark"?"收藏":"关注",privacy=state.privacy==="private"?"私密":state.privacy==="public"?"公开":"";
      button.title=pending?"正在提交云端…":state.known?`${state.active?`已${privacy}${name}，点击管理`:`${name}（云端）`}`:`管理${name}（提交时核对）`;
      button.setAttribute("aria-label",button.title);
      const text=button.querySelector("[data-cloud-label]");
      if(text){const value=pending?"处理中…":state.active?`已${name}`:name;if(text.textContent!==value)text.textContent=value;}
      const mark=button.querySelector("[data-follow-mark]");
      if(mark && mark.textContent!==(state.active?"√":"＋"))mark.textContent=state.active?"√":"＋";
      painted.set(button,signature);
    });
  }
  function rememberState(kind,id,state){
    if(!Number.isSafeInteger(state.relationRevision) || state.relationRevision<0)throw new Error("关系状态版本无效，请刷新页面");
    const previous=get(kind,id);
    if(state.relationRevision<previous.relationRevision)return previous;
    states[kind].set(id,state);return state;
  }
  function apply(kind,id,state){const current=rememberState(kind,id,state);paint();return current;}
  function close(){popupVersion++;if(popup){popup.remove();popup=null;}anchor=null;}
  function position(){
    if(!popup || !anchor)return;
    if(!anchor.isConnected || !anchor.getClientRects().length){close();return;}
    const rect=anchor.getBoundingClientRect(),box=popup.getBoundingClientRect();
    popup.style.left=`${Math.max(8,Math.min(innerWidth-box.width-8,rect.right-box.width))}px`;
    popup.style.top=`${Math.max(8,Math.min(innerHeight-box.height-8,rect.bottom+8))}px`;
  }
  function notifySettings(){preferencesChanged({...prefs},{...structuredClone(syncState),error:syncError || [...scanFailures.values()][0]?.message,preparationNotice:auxiliaryError,manual:manual.size>0,preparing:auxiliaryBusy,prepared:auxiliaryCompleted,clearing,requesting:syncBusy},prefsLoaded,namingStamp);}
  async function prepareAccountData(options){
    const revision=epoch,generation=session().generation;
    if(auxiliaryBusy || clearing || !session().logged)return;
    auxiliaryBusy=true;notifySettings();
    try{
      await prepareAccount(options);
      if(!sameEpoch(revision,generation))return;
      accountPrepared=true;auxiliaryCompleted=Date.now()/1000;auxiliaryError="";
    }catch(error){if(sameEpoch(revision,generation)){
      console.warn("Account page preparation failed",error);
      accountPrepared=true;auxiliaryError="部分账号页面未能预加载，打开时会重新读取。";auxiliaryCompleted=Date.now()/1000;
    }}
    finally{if(sameEpoch(revision,generation)){auxiliaryBusy=false;notifySettings();}}
  }

  function adoptPreferences(data){
    if(!Number.isSafeInteger(data.settingsRevision) || data.settingsRevision<0)throw new Error("设置版本无效，请刷新页面");
    if(data.settingsRevision<settingsRevision)return;
    prefs=data.settings;settingsRevision=data.settingsRevision;namingStamp=data.namingStamp;prefsLoaded=true;
  }
  async function loadPreferences(requireFresh=false){
    const revision=sessionEpoch,generation=session().generation;
    let data;
    try{data=await request("/api/settings",{},20000);}
    catch(error){
      if(!sameSession(revision,generation) || !requireFresh && prefsLoaded)return false;
      throw error;
    }
    if(!sameSession(revision,generation) || data.authorizationGeneration!==generation)return false;
    adoptPreferences(data);notifySettings();
    return true;
  }
  function ready(){
    if(prefsLoaded)return Promise.resolve();
    if(!settingsPromise){let pending;pending=loadPreferences().finally(()=>{if(settingsPromise===pending)settingsPromise=null;});settingsPromise=pending;}
    return settingsPromise;
  }
  async function shouldClearBasket(){
    const revision=sessionEpoch,generation=session().generation;
    await preferenceWrites;
    if(!sameSession(revision,generation) || !await loadPreferences(true))return false;
    // A preference edit can be queued while the read is in flight.
    await preferenceWrites;
    return sameSession(revision,generation) && prefs.clearBasketAfterDownload === true;
  }
  // Settings writes are serialized, but a cache clear can finish independently.
  // Keep failures only for the overlapping operations, until their last write settles.
  function trackSave(promise,fields){
    const batch=saveBatch??={pending:new Set(),failures:new Map()};
    batch.pending.add(promise);
    const finish=error=>{
      for(const field of fields){
        if(error)batch.failures.set(field,error);
        else batch.failures.delete(field);
      }
      batch.pending.delete(promise);
      if(!batch.pending.size && saveBatch===batch)saveBatch=null;
    };
    return promise.then(()=>finish(),finish);
  }
  async function settled(){
    const batch=saveBatch;
    if(!batch)return;
    while(batch.pending.size)await Promise.allSettled(batch.pending);
    if(batch.failures.size)throw batch.failures.values().next().value;
  }
  function savePreferences(patch,expectedNamingStamp=namingStamp){
    const revision=sessionEpoch,generation=session().generation;
    const pending=preferenceWrites.then(async()=>{
      if(!sameSession(revision,generation))throw new Error("账号已改变，请重新打开设置");
      const payload={settings:patch};
      if(patch.downloadNaming)payload.expectedNamingStamp=expectedNamingStamp;
      let data;
      try{data=await post("/api/settings",payload,20000);}
      catch(error){
        if(error.errorKind==="naming_conflict" && sameSession(revision,generation)){
          adoptPreferences(error.cloudState);
          notifySettings();
        }
        throw error;
      }
      if(!sameSession(revision,generation))throw new Error("账号已改变，请重新打开设置");
      const wasAutomatic=prefs.autoSync;
      const detectedUpdates=prefs.autoFollowing;
      adoptPreferences(data);
      notifySettings();lastSyncAttempt=0;
      if(wasAutomatic && !prefs.autoSync)await clearStarted();
      if(!sameSession(revision,generation))throw new Error("账号已改变，请重新打开设置");
      if(!wasAutomatic && prefs.autoSync){accountPrepared=false;auxiliaryCompleted=0;void tick();}
      if(!detectedUpdates && prefs.autoFollowing){lastUpdateCheck=0;void tick();}
      // A newer read can supersede this receipt. Compare only the fields this save committed.
      if(data.settingsRevision<settingsRevision){
        if(patch.downloadNaming && data.namingStamp!==namingStamp){
          throw Object.assign(new Error("其他窗口已修改命名预设，请核对本窗口的改动。"),{errorKind:"naming_conflict"});
        }
        if(Object.keys(patch).some(key=>key!=="downloadNaming" && data.settings[key]!==prefs[key])){
          throw Object.assign(new Error("其他窗口已修改本次保存的设置，请核对后重试。"),{errorKind:"settings_conflict"});
        }
      }
      return {...prefs};
    });
    preferenceWrites=trackSave(pending,Object.keys(patch));
    return pending;
  }
  function visibleTargets(){
    const result={bookmark:new Set(),follow:new Set()};
    document.querySelectorAll("[data-cloud-kind][data-cloud-id]").forEach(button=>{
      const box=button.getBoundingClientRect();
      if(box.width===0 || box.height===0 || box.bottom < -500 || box.top > innerHeight+500)return;
      result[button.dataset.cloudKind].add(button.dataset.cloudId);
    });
    return {works:[...result.bookmark].slice(0,100),authors:[...result.follow].slice(0,100)};
  }
  async function hydrate(force = false) {
    if (clearing || !session().logged) return;
    const {works, authors} = visibleTargets();
    const path = "/api/cloud/state?" + new URLSearchParams({works: works.join(","), authors: authors.join(",")});
    if (hydration) {
      hydration.repeat ||= force || path !== hydration.path;
      return hydration.promise;
    }
    const job = {path, repeat: false};
    job.promise = readVisibleState(path).finally(() => {
      if (hydration !== job) return;
      hydration = null;
      if (job.repeat) return hydrate();
    });
    hydration = job;
    return job.promise;
  }

  async function readVisibleState(path) {
    const revision = epoch, generation = session().generation, syncAtStart = syncVersion;
    try {
      let data;
      try {
        data = await request(path, {}, 30000);
      } catch (error) {
        if (error.errorKind !== "cache_cleared" || !sameEpoch(revision, generation)) throw error;
        data = await request(path, {}, 30000);
      }
      if (!sameEpoch(revision, generation) || data.authorizationGeneration !== generation) return;
      if (typeof data.clearRevision === "string" && data.clearRevision !== cacheRevision) {
        const changed = cacheRevision !== undefined;
        cacheRevision = data.clearRevision;
        if (changed) {
          retireCacheReads();
          finishCacheClear();
        }
      }
      owner = data.owner;
      if (syncAtStart === syncVersion) syncState = data.sync;
      for (const kind of ["bookmark", "follow"]) {
        for (const [id, state] of Object.entries(data.states[kind])) rememberState(kind, id, state);
      }
      if (prefsLoaded) syncError = "";
      paint();
      notifySettings();
      return true;
    } catch (error) {
      if (sameEpoch(revision, generation)) {
        syncError = error.message;
        lastSyncAttempt = Date.now();
        notifySettings();
      }
      return false;
    }
  }

  function schedule(){clearTimeout(timer);timer=setTimeout(()=>{void hydrate();position();},100);}

  async function read(kind,id){
    const revision=epoch,generation=session().generation;
    const data=await post("/api/cloud/read",{kind,id});
    if(!sameEpoch(revision,generation))throw new Error("账号已改变，请重新操作");
    return apply(kind,id,data.state);
  }
  async function mutate(kind,id,state,active,privacy,tags,version){
    if(clearing)return;
    const revision=epoch,authorization=sessionEpoch,generation=session().generation,targetKey=key(kind,id);
    const labelTags=active && kind==="bookmark" && tags!==null?[...new Set(tags)].sort():null;
    const intentKey=JSON.stringify([generation,targetKey,active,active?privacy:null,labelTags]);
    const pending=pendingWrites.get(intentKey);
    const beforeCounts=pending?null:captureAccountCounts();
    const intent=pending || {kind,id,active,privacy,tags,expected:state.stamp || null,
      requestId:crypto.randomUUID().replaceAll("-","")};
    pendingWrites.set(intentKey,intent);
    busy.add(targetKey);paint();
    try{
      const data=await post("/api/cloud/write",intent,120000);
      if(!sameSession(authorization,generation))return;
      if(data.confirmed)pendingWrites.delete(intentKey);
      adoptPreferences(data.preferences);
      if(!sameEpoch(revision,generation)){notifySettings();void hydrate(true);return;}
      const current=apply(kind,id,data.state);
      changed(kind,id,current,state,data.confirmed && !data.replayed?beforeCounts:null);notifySettings();
      if(!data.confirmed)throw new Error("结果仍待确认，请刷新核对");
      if(version===popupVersion)close();
      report(active?`${kind==="bookmark"?"收藏":"关注"}已保存`:`已取消${kind==="bookmark"?"收藏":"关注"}`);
    }catch(error){
      if(!sameSession(authorization,generation))return;
      if(!pending && ["invalid_intent","conflict","tags_unknown","self","relation_busy"].includes(error.errorKind)){
        pendingWrites.delete(intentKey);
      }
      if(!sameEpoch(revision,generation))return;
      if(error.errorKind==="cache_cleared")void hydrate(true);
      if(error.cloudState){
        const current=apply(kind,id,error.cloudState);changed(kind,id,current,state,null);
        if(error.errorKind==="conflict" && popup && version===popupVersion){
          const button=anchor,privacyChoice=popup.querySelector('input[name="cloudPrivacy"]:checked')?.value;
          const tagsInput=popup.querySelector('[data-cloud-tags]'),editedTags=tagsInput?.dataset.edited==="true"?tagsInput.value:null;
          editor(button,kind,id,current);version=popupVersion;
          if(privacyChoice)popup.querySelector(`input[value="${privacyChoice}"]`).checked=true;
          if(editedTags!==null){const input=popup.querySelector('[data-cloud-tags]');input.value=editedTags;input.dataset.edited="true";}
        }
      }
      if(error.official && kind==="follow"){
        if(!popup && version===popupVersion){
          const target=[...document.querySelectorAll('[data-cloud-kind="follow"][data-cloud-id]')].find(button=>button.dataset.cloudId===id && button.getClientRects().length);
          if(target){editor(target,kind,id,get(kind,id));version=popupVersion;}
        }
        showOfficial(kind,id,version,error.message);
      }else if(popup && version===popupVersion){
        popup.querySelector("[data-cloud-error]").textContent=error.message;
      }else report(error.message);
    }finally{
      // Clearing the cache invalidates displayed state, not the outstanding write.
      if(sameSession(authorization,generation)){busy.delete(targetKey);paint();
        if(popup && version===popupVersion)popup.querySelectorAll("button,input").forEach(control=>control.disabled=false);}
    }
  }
  function shell(button,title){
    close();anchor=button;
    popup=document.createElement("div");popup.className="cloud-popover";popup.setAttribute("role","dialog");
    popup.setAttribute("aria-label",title);popup.tabIndex=-1;
    const parent=button.closest("dialog[open]") || document.body;parent.append(popup);
    return popupVersion;
  }
  function showOfficial(kind,id,version,message){
    if(!popup || version!==popupVersion){report(message);return;}
    popup.querySelector("[data-cloud-error]").textContent=message;
    if(popup.querySelector("[data-cloud-official]"))return;
    const button=document.createElement("button");button.type="button";button.dataset.cloudOfficial="";button.textContent="前往官网完成";
    button.onclick=async()=>{
      const revision=epoch;
      button.disabled=true;
      try{
        const result=await official(id);
        if(revision!==epoch)return;
        if(!result.ok)throw new Error(result.error || "官网窗口暂不可用");
        const state=await read(kind,id);changed(kind,id,state);
        if(version===popupVersion)close();
        refresh();report("官网状态已重新核对");
      }catch(error){
        if(revision===epoch){
          if(popup && version===popupVersion)popup.querySelector("[data-cloud-error]").textContent=error.message;
          else report(error.message);
        }
      }
      finally{button.disabled=false;}
    };
    popup.append(button);position();
  }
  function editor(button,kind,id,state){
    const name=kind==="bookmark"?"收藏":"关注",version=shell(button,`管理${name}`);
    const privacy=state.active?state.privacy:(prefs[kind+"Default"]==="ask"?prefs[kind+"Last"]:prefs[kind+"Default"]);
    const tags = kind === "bookmark" ? `
      <label class="cloud-tags-label">收藏标签
        <input data-cloud-tags placeholder="用分号分隔，可留空" autocomplete="off">
      </label>
      <div class="cloud-tag-suggestions" aria-label="已有收藏标签"></div>` : "";
    popup.innerHTML = `
      <strong>${state.active ? "管理" : "添加"}${name}</strong>
      <fieldset class="cloud-privacy">
        <legend>可见范围</legend>
        <label><input type="radio" name="cloudPrivacy" value="private" ${privacy === "private" ? "checked" : ""}>私密</label>
        <label><input type="radio" name="cloudPrivacy" value="public" ${privacy === "public" ? "checked" : ""}>公开</label>
      </fieldset>
      ${tags}
      <p class="cloud-error" data-cloud-error role="status"></p>
      <div class="cloud-popover-actions">
        <button type="button" data-cloud-save>${state.active ? "保存修改" : `确认${name}`}</button>
        ${state.active ? `<button type="button" data-cloud-remove>取消${name}</button>` : ""}
      </div>`;
    const input=popup.querySelector("[data-cloud-tags]");if(input){input.value=(state.tags || []).join("; ");input.oninput=()=>{input.dataset.edited="true";};}
    if(state.active && !state.privacy)popup.querySelector("[data-cloud-error]").textContent="隐私尚未确认，请选择本次希望使用的范围。";
    if(kind==="bookmark" && state.active && state.tags===null)popup.querySelector("[data-cloud-error]").textContent="标签尚未缓存，未编辑时会保留原标签；提交时核对。";
    if(!state.known)popup.querySelector("[data-cloud-error]").textContent="本地尚无完整状态，提交时核对。";
    const submit=async(active)=>{
      const selected=popup.querySelector('input[name="cloudPrivacy"]:checked');
      if(active && !selected){popup.querySelector("[data-cloud-error]").textContent="请选择公开或私密";return;}
      const tags=kind==="bookmark"?(state.active && state.tags===null && input.dataset.edited!=="true"?null:input.value.split(/[;；,，\n]/).map(t=>t.trim()).filter(Boolean)):[];
      popup.querySelectorAll("button,input").forEach(control=>control.disabled=true);
      await mutate(kind,id,state,active,selected?.value || "private",tags,version);
    };
    popup.querySelector("[data-cloud-save]").onclick=()=>submit(true);
    popup.querySelector("[data-cloud-remove]")?.addEventListener("click",()=>submit(false));
    position();popup.focus({preventScroll:true});
    if(kind==="bookmark"){
        const data=cachedTags() || {};
        const names=[...new Set([...(data.public || []),...(data.private || [])].map(t=>t.name))].slice(0,12);
        const area=popup.querySelector(".cloud-tag-suggestions");
        for(const name of names){const chip=document.createElement("button");chip.type="button";chip.textContent=name;
          chip.onclick=()=>{const tags=input.value.split(/[;；,，\n]/).map(t=>t.trim()).filter(Boolean);if(!tags.includes(name))input.value=[...tags,name].join("; ");input.dataset.edited="true";};area.append(chip);}
        position();
    }
  }
  async function open(button,force){
    const {cloudKind:kind,cloudId:id}=button.dataset,targetKey=key(kind,id);
    if(clearing || busy.has(targetKey))return;
    if(!session().logged){login();report("请先登录 Pixiv，再进行云端操作");return;}
    close();
    if(force || !prefsLoaded || get(kind,id).active){editor(button,kind,id,get(kind,id));return;}
    const version=popupVersion,revision=epoch,generation=session().generation;
    const current=()=>sameEpoch(revision,generation) && popupVersion===version;
    const unresolved=[...pendingWrites.values()].find(intent=>intent.kind===kind && intent.id===id &&
      intent.active && intent.tags?.length===0);
    if(unresolved){
      void mutate(kind,id,get(kind,id),true,unresolved.privacy,unresolved.tags,version);
      return;
    }
    // This click can submit without another dialog. Keep the exit guard active during the read.
    checkingDefault=version;
    try{
      if(!await loadPreferences(true))return;
    }catch(error){
      if(current())report(`默认范围读取失败：${error.message}`);
      return;
    }finally{
      if(checkingDefault===version)checkingDefault=null;
    }
    if(!current())return;
    const state=get(kind,id),privacy=prefs[kind+"Default"];
    if(!state.active && prefsLoaded && privacy!=="ask")void mutate(kind,id,state,true,privacy,[],version);
    else editor(button,kind,id,state);
  }

  async function tick(){
    if(clearing || !session().logged)return;
    if(!initialSyncReady){
      if(Date.now()<settingsRetryAt)return;
      const revision=epoch,generation=session().generation;
      await initializeSync();
      if(!sameEpoch(revision,generation) || !initialSyncReady || clearing || !session().logged)return;
    }
    const automatic=canPrepareBackground();
    if(prefs.autoFollowing && automatic && !updatesBusy && Date.now()-lastUpdateCheck>=(updatesRemaining?30000:Number(prefs.syncMinutes)*60000)){
      updatesBusy=true;lastUpdateCheck=Date.now();const revision=epoch,generation=session().generation;
      void checkUpdates({continuing:updatesRemaining}).then(result=>{if(sameEpoch(revision,generation))updatesRemaining=Boolean(result.hasMore);})
        .catch(error=>{if(sameEpoch(revision,generation))console.warn("Followed author update check failed",error);})
        .finally(()=>{if(sameEpoch(revision,generation))updatesBusy=false;});
    }
    if(syncBusy || !manual.size && Date.now()-lastSyncAttempt<1000)return;
    if(prefs.autoSync && automatic && (!accountPrepared || (Date.now()/1000-auxiliaryCompleted)/60>=Number(prefs.syncMinutes))){
      void prepareAccountData({network:true,refresh:accountPrepared});
    }
    const candidates=["bookmark","follow"],now=Date.now();
    const due=candidates.map((_,offset)=>candidates[(syncTurn+offset)%2]).find(candidate=>manual.has(candidate) || prefs.autoSync && automatic &&
      now>=(scanFailures.get(candidate)?.retryAt || 0) &&
      (syncState[candidate]?.running || !syncState[candidate]?.completed || (now-syncState[candidate].completed*1000)/60000>=Number(prefs.syncMinutes)));
    if(!due)return;
    syncBusy=true;lastSyncAttempt=now;syncTurn=due==="bookmark"?1:0;
    const revision=epoch,generation=session().generation,job={};syncJob=job;
    try{
      syncRequest=post("/api/cloud/sync",{kind:due,force:restart.has(due)});
      const data=await syncRequest;
      if(!sameEpoch(revision,generation))return;
      restart.delete(due);scanFailures.delete(due);syncState[due]=data.sync;syncVersion++;syncError="";
      const preparePage=prefs.autoSync || manual.has(due);
      if(!data.sync.running)manual.delete(due);
      if(preparePage && data.sync.page){
        try{await prepareAccount({page:data.sync.page,completed:data.sync.running?null:data.sync.pageOffsets});}
        catch(error){if(sameEpoch(revision,generation))console.warn("Account page cache could not adopt a synchronized page",error);}
      }
      if(!sameEpoch(revision,generation))return;
      await hydrate(true);notifySettings();
    }catch(error){
      if(sameEpoch(revision,generation)){
        scanFailures.set(due,{message:`${due==="bookmark"?"收藏":"关注"}：${error.message}`,retryAt:Date.now()+55000});
        manual.delete(due);restart.delete(due);notifySettings();
      }
    }finally{if(syncJob===job){syncBusy=false;syncRequest=null;syncJob=null;}if(sameEpoch(revision,generation)){notifySettings();setTimeout(()=>{void tick();},1100);}}
  }
  async function readCacheRevision(){
    if(cacheRevision===undefined)await hydrate();
    if(clearing || cacheRevision===undefined)throw new Error("暂时无法确认账号缓存状态，请重试");
    return cacheRevision;
  }
  async function clearCache(){
    if(!session().logged){login();throw new Error("请先登录后清除当前账号缓存");}
    if(clearing)throw new Error("正在清除当前账号缓存");
    const job={generation:session().generation};
    clearing=true;clearJob=job;
    const result=clearAccountCache(job);
    trackSave(result,["clearCache"]);
    return result;
  }
  // Local and peer clears invalidate reads and unsubmitted clicks. Already
  // submitted writes keep their session ownership until the server replies.
  function retireCacheReads(){
    epoch++;
    close();
    manual.clear();
    restart.clear();
    initialSync=null;
    if(updatesBusy)lastUpdateCheck=0;
    updatesBusy=false;
    auxiliaryBusy=false;
  }
  function finishCacheClear(){
    states={bookmark:new Map(),follow:new Map()};
    syncState={};syncError="";auxiliaryError="";scanFailures.clear();
    syncBusy=false;syncRequest=null;syncJob=null;
    lastUpdateCheck=0;updatesRemaining=false;
    accountPrepared=false;auxiliaryCompleted=0;
    autoNotBefore=Date.now()+Number(prefs.syncMinutes)*60000;
    cleared();
  }
  async function clearAccountCache(job){
    const {generation}=job;
    let completed=false;
    notifySettings();
    retireCacheReads();
    hydration=null;
    paint();
    async function readRevision(){
      const result=await request("/api/cloud/state?works=&authors=",{},30000);
      if(generation!==session().generation || result.authorizationGeneration!==generation)throw new Error("账号已改变，请重新操作");
      return result.clearRevision;
    }
    try{
      await clearStarted();
      if(syncRequest)await Promise.allSettled([syncRequest]);
      if(clearJob!==job || generation!==session().generation)throw new Error("账号已改变，请重新操作");
      let before=cacheRevision;
      try{before=await readRevision() ?? before;}
      catch(error){
        console.warn("Initial account cache revision could not be read",error);
      }
      if(clearJob!==job || generation!==session().generation)throw new Error("账号已改变，请重新操作");
      cacheRevision ??= before;
      try{
        const result=await post("/api/cloud/clear-cache",{},30000);
        if(clearJob===job && typeof result.clearRevision==="string")cacheRevision=result.clearRevision;
      }catch(error){
        if(clearJob!==job || generation!==session().generation || before===undefined)throw error;
        let after;
        try{after=await readRevision();}
        catch{throw error;}
        if(clearJob!==job || typeof after!=="string" || before===after)throw error;
        cacheRevision=after;
      }
      if(clearJob!==job || generation!==session().generation)throw new Error("账号已改变，请重新操作");
      finishCacheClear();
      paint();notifySettings();report("当前账号缓存已清除");
      completed=true;
    }finally{if(clearJob===job){
      clearing=false;clearJob=null;notifySettings();paint();
      if(!completed && generation===session().generation)void hydrate(true);
    }}
  }
  function refresh(){
    if(clearing || manual.size || syncBusy)return;
    if(!session().logged){login();report("请先登录 Pixiv，再同步云端状态");return;}
    for(const kind of ["bookmark","follow"]){manual.add(kind);if(!scanFailures.has(kind))restart.add(kind);}
    lastSyncAttempt=0;syncError="";notifySettings();
    if(initialSyncReady)void hydrate(true);
    void tick();
    void prepareAccountData({network:true,refresh:true});
  }
  function setSession(){
    const value=session(),next=JSON.stringify([value.logged,value.generation,value.method]);
    if(next===sessionKey)return;
    sessionKey=next;epoch++;sessionEpoch++;close();busy.clear();pendingWrites.clear();manual.clear();restart.clear();
    preferenceWrites=Promise.resolve();saveBatch=null;
    settingsRevision=-1;
    namingStamp=undefined;
    cacheRevision=undefined;
    hydration=null;syncBusy=false;syncRequest=null;syncJob=null;clearing=false;clearJob=null;
    updatesBusy=false;lastUpdateCheck=0;updatesRemaining=false;
    void clearStarted();
    auxiliaryBusy=false;accountPrepared=false;auxiliaryCompleted=0;auxiliaryError="";
    states={bookmark:new Map(),follow:new Map()};syncState={};owner=null;lastSyncAttempt=0;autoNotBefore=0;
    prefs={...defaults};prefsLoaded=false;syncError="";scanFailures.clear();syncTurn=0;
    settingsPromise=null;initialSync=null;initialSyncReady=false;settingsRetryAt=0;
    notifySettings();paint();
    void initializeSync().then(()=>tick());
  }
  function initializeSync(){
    if(initialSync)return initialSync;
    const revision=epoch,generation=session().generation;
    const task=ready().then(async()=>{
      if(!sameEpoch(revision,generation) || !prefsLoaded)return;
      if(!session().logged){initialSyncReady=true;return;}
      if(settingsRetryAt){settingsRetryAt=0;syncError="";}
      const hydrated=await hydrate(true);
      if(!sameEpoch(revision,generation))return;
      if(!hydrated){settingsRetryAt=Date.now()+5000;return;}
      await prepareAccountData({network:false});
      if(!sameEpoch(revision,generation))return;
      initialSyncReady=true;
      if(prefs.autoSync && canPrepareBackground())void prepareAccountData({network:true,refresh:true});
    }).catch(error=>{
      if(!sameEpoch(revision,generation))return;
      settingsRetryAt=Date.now()+5000;
      if(syncError!==error.message)report(error.message);
      syncError=error.message;notifySettings();
    }).finally(()=>{if(initialSync===task)initialSync=null;});
    initialSync=task;
    return task;
  }
  document.addEventListener("click",event=>{
    const button=event.target.closest("[data-cloud-kind][data-cloud-id]");
    if(button){button.dispatchEvent(new Event("moku-card-action",{bubbles:true}));event.preventDefault();event.stopImmediatePropagation();void open(button,false);}
    else if(popup && !popup.contains(event.target)){close();}
  },true);
  document.addEventListener("dblclick",event=>{if(event.target.closest("[data-cloud-kind]")){event.preventDefault();event.stopImmediatePropagation();}},true);
  document.addEventListener("contextmenu",event=>{
    const button=event.target.closest("[data-cloud-kind][data-cloud-id]");
    if(button){button.dispatchEvent(new Event("moku-card-action",{bubbles:true}));event.preventDefault();event.stopImmediatePropagation();void open(button,true);}
  },true);
  document.addEventListener("keydown",event=>{if(event.key==="Escape" && popup){event.preventDefault();event.stopPropagation();close();}});
  document.addEventListener("scroll",schedule,true);window.addEventListener("resize",schedule);
  window.addEventListener("focus",()=>{void hydrate();});
  new MutationObserver(records=>{
    const selector="[data-cloud-kind][data-cloud-id]";
    if(records.some(record=>[...record.addedNodes,...record.removedNodes].some(node=>
      node.nodeType===1 && (node.matches(selector) || node.querySelector(selector))))){paint();schedule();}
  }).observe(document.body,{subtree:true,childList:true});
  setInterval(()=>{void tick();},5000);
  return {get busy(){return busy.size>0 || checkingDefault===popupVersion;},canPrepareBackground,
    settled,readCacheRevision,shouldClearBasket,
    get preferencesLoaded(){return prefsLoaded;},
    setSession,hydrate,refresh,clearCache,savePreferences,ready,getPreferences:()=>({...prefs}),getSync:()=>structuredClone(syncState)};
};
