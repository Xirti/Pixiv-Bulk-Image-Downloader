"use strict";

// Both account-page and settings actions display the same synchronization state.
globalThis.accountSyncPresentation = function (value,progress,loaded,clearing=false) {
  const rows=[progress.bookmark,progress.follow].filter(Boolean);
  const busy=Boolean(progress.manual || progress.preparing || progress.requesting || !progress.error && value.autoSync && rows.some(row=>row.running));
  const complete=rows.length===2 && rows.every(row=>row.completed);
  const status=busy?"正在同步…":progress.error?`同步失败：${progress.error}`:progress.preparationNotice || (complete?
    `最近同步：${new Date(Math.min(...rows.map(row=>row.completed))*1000).toLocaleString()}`:
    value.autoSync?"等待首次同步":"自动同步已关闭");
  return {busy,disabled:!loaded || clearing || Boolean(progress.clearing) || busy,status};
};

globalThis.createPixivDisplaySettings = function ({root,request,session,reconcile,login}) {
  const fields=[...root.querySelectorAll('[data-pixiv-setting]')];
  const message=root.querySelector('[data-pixiv-display-status]');
  const refresh=root.querySelector('[data-pixiv-display-refresh]');
  const loginButton=root.querySelector('[data-pixiv-display-login]');
  const ageHint=root.querySelector('[data-pixiv-age-hint]');
  let sessionKey='',state=null,operation=null,error='',notice='';
  let browsingGeneration=null,needsReadback=false;
  const readable=()=>session().logged && session().method==='web';
  function paint(){
    const connected=readable(),busy=Boolean(operation);
    for(const field of fields){
      const key=field.dataset.pixivSetting;
      field.disabled=!connected || !state || busy || key==='ageRestriction' && !state.canChangeAge;
      if(field.type==='checkbox')field.checked=Boolean(state?.[key]);
      else field.value=state?String(state[key]):'';
    }
    refresh.hidden=!connected;refresh.disabled=busy;
    loginButton.hidden=connected;
    ageHint.hidden=!connected || !state || state.canChangeAge;
    message.textContent=!connected?'此项需网页登录，请在登录管理中选择网页登录。':
      busy?notice:error || notice || (state?'修改后自动保存到 Pixiv。':'正在读取…');
  }
  function run(change=null,refreshState=false){
    if(!readable()){paint();return Promise.resolve();}
    if(operation)return operation.promise;
    const auth=session().generation;
    const active={writing:Boolean(change)};
    operation=active;
    error='';notice=change?'正在保存…':'正在读取…';
    paint();
    active.promise=(async()=>{
      let writeError='';
      // A lost write reply or an obsolete snapshot gets one readback. Only
      // the first request may write, even when the user reopens the form.
      for(let attempt=0;attempt<2;attempt++){
        const writing=change && attempt===0;
        const refresh=refreshState || needsReadback || attempt>0;
        let result;
        try{
          result=await request('/api/settings/pixiv'+(!writing && refresh?'?refresh=1':''),writing?{
            method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({...change,authorizationGeneration:auth})
          }:{});
        }catch(problem){
          if(operation!==active)return;
          error=problem.message;notice='';
          if(writing){
            writeError=error;state=null;needsReadback=true;
            notice='正在核对官网设置…';paint();
          }
          await reconcile(null);
          if(!writing || operation!==active)return;
          continue;
        }
        if(operation!==active)return;
        await reconcile(result);
        if(operation!==active)return;
        const current=session();
        if(current.generation!==result.authorizationGeneration || current.browsingGeneration!==result.browsingGeneration){
          state=null;needsReadback=true;
          error='浏览设置已变化，请重新读取。';notice='正在核对官网设置…';paint();
          continue;
        }
        state=result.settings;needsReadback=false;browsingGeneration=current.browsingGeneration;
        error='';notice='';
        if(change){
          if(state[change.key]!==change.value)error=writeError || '官网当前值与所选设置不同。';
          else notice=writing?'已保存到 Pixiv。':'已核对官网设置。';
        }
        return;
      }
    })().catch(problem=>{
      if(operation===active){state=null;needsReadback=true;error=problem.message;notice='';}
    }).finally(()=>{
      if(operation===active){operation=null;paint();}
    });
    return active.promise;
  }
  fields.forEach(field=>field.addEventListener('change',()=>{
    const value=field.type==='checkbox'?field.checked:Number(field.value);
    void run({key:field.dataset.pixivSetting,value});
  }));
  refresh.onclick=()=>run(null,true);
  loginButton.onclick=login;
  return {
    async waitForSave(){
      const active=operation;
      if(!active?.writing)return;
      await active.promise;
      if(error)throw new Error(error);
    },
    load:()=>state && !operation?Promise.resolve():run(null,needsReadback),
    setSession(){
      const current=session(),next=`${current.method}:${current.logged}:${current.generation}`;
      if(next===sessionKey && current.browsingGeneration===browsingGeneration)return;
      if(next!==sessionKey){operation=null;needsReadback=false;sessionKey=next;}
      browsingGeneration=current.browsingGeneration;
      state=null;
      if(!operation){error='';notice='';}
      paint();
      if(readable() && !operation)void run(null,needsReadback);
    }
  };
};

globalThis.createAccountSettings = function ({root,save,browse,report,syncNow,clearCache}) {
  const fields=[...root.querySelectorAll("[data-setting]")],dirty=new Map();
  const namingField=fields.find(field=>field.dataset.setting==="downloadNaming");
  let namingStamp, displayedNamingStamp;
  const naming=namingField && downloadNaming.editor(namingField,()=>edited(namingField),()=>{
    if(!dirty.has("downloadNaming"))showSavedNaming();
  });
  function showSavedNaming(){
    naming.update(saved.downloadNaming);
    displayedNamingStamp=namingStamp;
  }
  const status=root.querySelector("[data-settings-status]"),sync=root.querySelector("[data-sync-status]");
  const button=root.querySelector("[data-settings-save]");
  const jump=root.querySelector("[data-settings-jump]");
  const syncButton=root.querySelector("[data-settings-sync]");
  const clearButton=root.querySelector("[data-settings-clear-cache]");
  const browseButton=root.querySelector("[data-settings-browse]");
  const saveRoot=root.querySelector('[data-setting="saveRoot"]');
  let folderChoice=null;
  let saving=null,clearing=false,lastProgress={},saved=null,preferencesLoaded=false;
  let revision=0;
  const search=root.querySelector('[data-settings-search]'),heading=root.querySelector('[data-settings-heading]');
  const categories=[...root.querySelectorAll('[data-settings-category]')],panels=[...root.querySelectorAll('[data-settings-panel]')];
  let category=root.dataset.settingsCategory || 'general';
  function showCategory(){
    const query=search.value.trim().toLocaleLowerCase();let found=false;
    for(const panel of panels){
      let matches=false;
      for(const group of panel.querySelectorAll('.settings-group')){
        let visible=false;
        const support=[...group.querySelectorAll('[data-settings-support]')];
        const supportMatches=Boolean(query) && support.some(row=>row.textContent.toLocaleLowerCase().includes(query));
        for(const row of group.querySelectorAll('.settings-item:not([data-settings-support])')){row.hidden=Boolean(query) && !supportMatches && !row.textContent.toLocaleLowerCase().includes(query);visible ||= !row.hidden;}
        support.forEach(row=>row.hidden=!visible);
        group.hidden=!visible;matches ||= visible;
      }
      panel.hidden=query?!matches:panel.dataset.settingsPanel!==category;
      found ||= !panel.hidden && matches;
    }
    categories.forEach(button=>button.setAttribute('aria-current',!query && button.dataset.settingsCategory===category?'page':'false'));
    heading.textContent=query?'搜索结果':categories.find(button=>button.dataset.settingsCategory===category).textContent;
    root.querySelector('[data-settings-empty]').hidden=found;
  }
  categories.forEach(button=>button.onclick=()=>{
    category=button.dataset.settingsCategory;root.dataset.settingsCategory=category;search.value='';showCategory();
    const page=root.closest('.workspace-page');page.scrollTop=Math.min(page.scrollTop,root.offsetTop);
  });
  search.addEventListener('input',showCategory);showCategory();
  function syncDependencies(){
    const automatic=root.querySelector('[data-setting="autoLoadPages"]'),visible=root.querySelector('[data-setting="showLoadButton"]');
    visible.disabled=automatic.disabled || !automatic.checked;
    browseButton.disabled=!preferencesLoaded || Boolean(saving || folderChoice);
  }
  const valueOf=field=>field===namingField?naming.value():field.type==="checkbox"?field.checked:field.value.trim();
  const sameValue=(field,a,b)=>field===namingField?JSON.stringify(a)===JSON.stringify(b):a===b;
  function edited(field){
    const key=field.dataset.setting,value=valueOf(field),submitted=saving?.get(key);
    if(saved && sameValue(field,value,saved[key]) && (!submitted || sameValue(field,submitted.value,value))){
      dirty.delete(key);
      if(field===namingField && !naming.editing)displayedNamingStamp=namingStamp;
    }
    else if(field===namingField)dirty.set(key,{value,stamp:displayedNamingStamp});
    else dirty.set(key,{value});
    status.textContent=dirty.size?"有未保存的设置":"";jump.hidden=dirty.size===0;
  }
  jump.onclick=()=>{
    const page=root.closest(".workspace-page"),footer=button.closest(".settings-footer");
    const bottom=footer.getBoundingClientRect().bottom-page.getBoundingClientRect().bottom;
    page.scrollTo({top:page.scrollTop+bottom+88,behavior:matchMedia("(prefers-reduced-motion: reduce)").matches?"instant":"smooth"});
    button.focus({preventScroll:true});
  };
  syncButton.onclick=()=>syncNow();
  clearButton.onclick=async()=>{
    if(clearing)return;
    const current=revision;
    clearing=true;clearButton.disabled=true;status.textContent="正在清除账号缓存…";
    try{
      await clearCache();
      if(current===revision)status.textContent="账号缓存已清除";
    }catch(error){
      if(current===revision)status.textContent=error.message;
    }
    finally{
      if(current===revision){
        clearing=false;
        update(saved || {},null,preferencesLoaded);
      }
    }
  };
  fields.filter(field=>field!==namingField).forEach(field=>field.addEventListener("input",()=>{
    if(field===saveRoot && folderChoice)folderChoice.edited=true;
    if(field.dataset.setting==='autoLoadPages' && !field.checked){
      const visible=root.querySelector('[data-setting="showLoadButton"]');visible.checked=true;edited(visible);
    }
    edited(field);syncDependencies();
  }));
  browseButton.onclick=async()=>{
    if(folderChoice || !preferencesLoaded || saving)return;
    const choice={edited:false};
    folderChoice=choice;
    browseButton.disabled=true;
    try{
      const data=await browse(saveRoot.value);
      if(folderChoice!==choice || choice.edited || data.cancelled)return;
      saveRoot.value=data.selected;
      edited(saveRoot);
    }catch(error){
      if(folderChoice===choice && !choice.edited)status.textContent=error.message;
    }finally{
      if(folderChoice===choice){
        folderChoice=null;
        syncDependencies();
      }
    }
  };
  async function saveChanges(){
    if(saving)return false;
    if(naming?.editing){status.textContent="请先应用或取消正在编辑的命名预设。";return false;}
    const submitted=new Map(dirty);
    const changes=Object.fromEntries([...submitted].map(([key,edit])=>[key,edit.value]));
    if(!Object.keys(changes).length){status.textContent="设置已保存";return true;}
    if(changes.syncMinutes!==undefined && (!/^[0-9]+$/.test(changes.syncMinutes) || BigInt(changes.syncMinutes)<3n)){
      status.textContent="同步间隔至少为 3 分钟，请输入整数。";root.querySelector('[data-setting="syncMinutes"]').focus();return false;
    }
    const current=revision;
    // Protect unsent typing. Once submitted, a later picker result is a new
    // draft, even if it selects the directory from before this save.
    if(folderChoice && submitted.has("saveRoot"))folderChoice.edited=false;
    saving=submitted;button.disabled=true;jump.disabled=true;fields.forEach(field=>field.disabled=true);
    syncDependencies();
    try{
      const value=await save(changes,submitted.get("downloadNaming")?.stamp);
      if(current!==revision)return false;
      for(const [key,edit] of submitted)if(dirty.get(key)===edit)dirty.delete(key);
      saving=null;
      update(value);
      status.textContent=dirty.size?"本次设置已保存，另有未保存的改动":"设置已保存";
      return dirty.size===0;
    }catch(error){
      if(current===revision){
        status.textContent=error.message;
        if(error.errorKind==="naming_conflict"){
          const reload=document.createElement("button");
          reload.type="button";
          reload.textContent="放弃本窗口的命名改动，载入最新预设";
          reload.onclick=()=>{
            dirty.delete("downloadNaming");
            naming.reset();
            showSavedNaming();
            jump.hidden=dirty.size===0;
            status.textContent=dirty.size?"有未保存的设置":"已载入最新命名预设";
          };
          status.append(reload);
        }
        report(error.message);
      }
      return false;
    }finally{
      if(current===revision){
        saving=null;
        button.disabled=!preferencesLoaded;
        jump.disabled=!preferencesLoaded;
        fields.forEach(field=>field.disabled=!preferencesLoaded);
        syncDependencies();
      }
    }
  }
  button.onclick=saveChanges;
  function update(value,progress=null,loaded=true,stamp=namingStamp){
    preferencesLoaded=loaded;
    if(progress!==null)lastProgress=progress;
    progress=lastProgress;
    button.disabled=!loaded || Boolean(saving);
    jump.disabled=!loaded || Boolean(saving);
    clearButton.disabled=!loaded || clearing;
    fields.forEach(field=>field.disabled=!loaded || Boolean(saving));
    if(loaded){
      namingStamp=stamp;
      saved={themeMode:globalThis.mokuTheme?.mode,...(naming && {downloadNaming:downloadNaming.defaults}),...value};
      for(const field of fields){
        const key=field.dataset.setting,next=saved[key];
        // Until Apply, the draft belongs to the visible preset list and its original stamp.
        if(field===namingField && naming.editing)continue;
        // Keep drafts through intermediate preference notifications while a save is pending.
        if(dirty.has(key)){if(!saving && sameValue(field,valueOf(field),next))dirty.delete(key);else continue;}
        if(field===namingField)showSavedNaming();
        else if(field.type==="checkbox")field.checked=next;
        else if(field.value!==String(next))field.value=next;
      }
    }
    jump.hidden=dirty.size===0;
    syncDependencies();
    const action=accountSyncPresentation(value,progress,loaded,clearing);
    syncButton.disabled=action.disabled;
    if(sync.textContent!==action.status)sync.textContent=action.status;
  }
  return {
    update,
    get choosingFolder(){return Boolean(folderChoice);},
    get dirty(){return dirty.size>0 || Boolean(saving) || Boolean(naming?.dirty);},
    saveForExit(){
      if(naming?.dirty && !naming.applyDraft())return false;
      naming?.reset();
      return saveChanges();
    },
    reset:()=>{
      revision++;
      dirty.clear();
      naming?.reset();
      saving=null;
      folderChoice=null;
      clearing=false;
      saved=null;
      lastProgress={};
      preferencesLoaded=false;
      status.textContent="";
      jump.hidden=true;
      button.disabled=true;
      jump.disabled=true;
      clearButton.disabled=true;
      browseButton.disabled=true;
      fields.forEach(field=>field.disabled=true);
      syncDependencies();
    },
  };
};
