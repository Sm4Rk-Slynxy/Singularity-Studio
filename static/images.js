"use strict";
window.createImageStudio=function({$,state,editor,showToast,updateGenerateReady,switchMainTab,stills,selectJob}){
  const engine=$("imEngine"), mode=$("imMode"), ratio=$("imRatio"), library=$("imLibrary");
  const jobs=$("imJobs"), status=$("imStatus"), takes=[];
  let master=null, masterUrl="", take=null, busy=false, ready=false, visited=false, profiles=[], checkId=0;
  let compact=true;
  const engineName=()=>({moss:"MOSS Image",realism:"MOSS Realism BF16",image:"H3 Image",clean:"H3 Clean"})[engine.value];
  const painter=window.createMaskPainter($,sync);
  const painted=()=>["recolor","precision"].includes(mode.value);
  const keep=()=>Array.from($("imKeep").querySelectorAll("input:checked:not(:disabled)"),el=>el.value);
  function direction(){
    return {engine:engine.value,framing:$("imLens").value,lighting:$("imLight").selectedOptions[0].text,
            keep:keep(),size:+$("imSize").value,notes:$("imNotes").value.trim(),
            strict:$("imStrict").checked,face_crop:$("imCrop").checked};
  }
  for(const opt of $("aspectRatio").options)if(opt.value!=="auto")ratio.add(new Option(opt.value.split(" ")[0],opt.value));
  ratio.value="3:4 (Portrait Standard)";
  function sync(){
    const clean=engine.value==="clean";
    const local=mode.value==="recolor",precision=mode.value==="precision";
    const unsupported=precision&&!["moss","realism"].includes(engine.value);
    $("imMaskTools").hidden=!painted();
    $("imPaint").disabled=!master||busy;
    $("imStrengthRow").hidden=!precision;
    $("imColorRow").hidden=!local;
    $("imMaskHint").textContent=local?"Select fabric and choose a color. Runs locally, preserves folds and keeps the original dimensions.":
      unsupported?"Choose MOSS Image or MOSS Realism above to edit a painted area.":"Paint only what may change. AI works at about 1 MP. The saved image keeps the original dimensions.";
    $("imGuide").textContent=painted()?"Unpainted pixels stay unchanged. Avoid selecting skin and hair.":
      "For a color change only, choose Outfit Recolor. For a small AI change, choose Precision Edit.";
    $("imPrompt").parentElement.hidden=local;
    for(const id of ["imLens","imLight","imRatio"])$(id).parentElement.hidden=painted();
    $("imKeep").hidden=painted();
    $("imCrop").parentElement.hidden=local;
    $("imHealth").parentElement.hidden=local;
    engine.disabled=$("imRefresh").disabled=local;
    $("imClean").hidden=clean||$("imSetup").hidden;
    $("imSize").disabled=clean;
    const max=engine.value==="realism"?1:engine.value==="moss"?2:compact?4:16;
    for(const o of $("imSize").options)o.disabled=+o.value>max;
    if(+$("imSize").value>max)$("imSize").value="1";
    $("imSize").parentElement.hidden=clean||painted();
    mode.options[0].disabled=clean;
    if(clean&&mode.value==="new")mode.value="edit";
    const reason=mode.value!=="new"&&!master?"Choose a master first":unsupported?"Select a MOSS engine":
      painted()&&!painter.file()?"Paint a selection first":!local&&!ready?"Check engine setup first":"";
    $("imGenerate").disabled=busy||!!reason;
    $("imGenerate").title=reason;
    $("imGenerate").textContent=busy?"Working…":local?"Recolor selection":precision?"Edit selection":
      mode.value==="edit"?"Generate from master":"Generate character";
    $("imSave").disabled=$("imUse").disabled=!master;
    $("imPromote").disabled=$("imScene").disabled=!take||($("imStrict").checked&&
      ["drift","manual","unavailable"].includes(take.review));
    $("imRemove").disabled=!library.value;
    $("imImport").disabled=!editor.leadFile()&&!state.images.length;
    if(state.activeJob?.status==="awaiting_approval")stills.render(state.activeJob);
  }
  async function check(){
    const id=++checkId;
    ready=false;
    $("imSetup").hidden=true;
    $("imHealth").textContent="Checking "+engineName()+" on the saved ComfyUI server…";
    sync();
    try{
      const res=await fetch("/api/images/status?engine="+engine.value,{cache:"no-store"}),data=await res.json();
      if(id!==checkId)return;
      if(!res.ok)throw Error(data.detail||"Cannot check ComfyUI.");
      ready=data.ready;
      compact=!!data.compact;
      const memory=data.vram?data.vram+" GiB · ":"";
      $("imHealth").textContent=ready?engineName()+" ready · "+data.url+" · "+memory+data.files.diffusion_models:
        engineName()+" needs setup on "+data.url+". Choose an installed engine or check the missing files.";
      $("imSetup").hidden=ready;
      const list=$("imMissing");
      list.replaceChildren();
      for(const name of data.missing){
        const item=document.createElement(name.endsWith(".safetensors")&&!name.includes("MOSS_Realism")?"a":"span");
        item.textContent=name;
        if(item.tagName==="A"){
          item.href="https://huggingface.co/Comfy-Org/"+(["moss","realism"].includes(engine.value)?"MOSS-Image":"MiniMax-H3-Image")+"/blob/main/"+name;
          item.target="_blank";item.rel="noopener noreferrer";
        }
        list.append(item);
      }
      list.append("Place these files under ComfyUI/models on the render machine, refresh ComfyUI, then check again.");
    }catch(e){if(id===checkId)$("imHealth").textContent=e.message;}
    if(id===checkId)sync();
  }
  async function store(action,record){
    const db=await new Promise((resolve,reject)=>{
      const req=indexedDB.open("mvs-character-library",1);
      req.onupgradeneeded=()=>req.result.createObjectStore("profiles",{keyPath:"id"});
      req.onsuccess=()=>resolve(req.result);
      req.onerror=()=>reject(req.error);
    });
    try{
      return await new Promise((resolve,reject)=>{
        const tx=db.transaction("profiles",action==="getAll"?"readonly":"readwrite");
        const req=tx.objectStore("profiles")[action](record);
        tx.oncomplete=()=>resolve(req.result);
        tx.onabort=()=>reject(tx.error);
      });
    }finally{db.close();}
  }
  async function profilesList(id=""){
    try{
      profiles=await store("getAll");
      library.replaceChildren(new Option("Choose a profile…",""));
      profiles.sort((a,b)=>a.name.localeCompare(b.name)).forEach(p=>library.add(new Option(p.name,p.id)));
      library.value=id;
      sync();
    }catch{showToast("Could not open the browser character library.","err");}
  }
  function setMaster(file,p={}){
    painter.reset();
    if(masterUrl)URL.revokeObjectURL(masterUrl);
    master=file;
    masterUrl=URL.createObjectURL(file);
    $("imMaster").src=masterUrl;
    $("imMaster").hidden=false;$("imEmpty").hidden=true;
    $("imName").value=p.name||file.name.replace(/\.[^.]+$/,"").slice(0,60);
    $("imIdentity").value=p.notes||"";
    library.value=p.id||"";
    if(p.aspect)ratio.value=p.aspect;
    if(p.keep)for(const box of $("imKeep").querySelectorAll("input:not(:disabled)"))box.checked=p.keep.includes(box.value);
    if(!painted())mode.value="edit";
    sync();
  }
  library.onchange=()=>{
    const profile=profiles.find(p=>p.id===library.value);
    if(profile)setMaster(profile.file,profile);
    else sync();
  };
  $("imSave").onclick=async()=>{
    const name=$("imName").value.trim();
    if(!master||!name)return showToast("Give this character a name.","err");
    const old=profiles.find(p=>p.name.toLowerCase()===name.toLowerCase());
    if(old&&!confirm("Update the saved profile for "+old.name+"?"))return;
    const id=old?.id||crypto.randomUUID();
    try{
      await store("put",{id,name,file:master,notes:$("imIdentity").value,keep:keep(),aspect:ratio.value});
      await profilesList(id);showToast("Profile saved in this browser.","ok");
    }catch{showToast("Could not save this profile. Check browser storage.","err");}
  };
  $("imRemove").onclick=async()=>{
    if(library.value&&confirm("Forget this saved profile? The current master and projects stay in place.")){
      try{await store("delete",library.value);await profilesList();}
      catch{showToast("Could not remove this profile.","err");}
    }
  };
  $("imDrop").onclick=$("imChoose").onclick=()=>$("imUpload").click();
  $("imUpload").onchange=async e=>{
    const file=e.target.files[0];e.target.value="";
    if(!file)return;
    const url=URL.createObjectURL(file);
    try{
      const img=new Image();img.src=url;await img.decode();
      if(Math.min(img.width,img.height)<64||img.width*img.height>4e7)throw Error();
      setMaster(file);
    }catch{showToast("Choose a readable portrait between 64 px per side and 40 MP.","err");}
    finally{URL.revokeObjectURL(url);}
  };
  $("imImport").onclick=()=>{
    const lead=editor.leadFile();
    const file=lead||state.images[0];
    if(file)setMaster(file,{notes:lead?$("identityNotes").value:""});
  };
  $("imUse").onclick=()=>{
    if(master&&editor.setMaster(master,$("imIdentity").value,ratio.value)){
      switchMainTab("tabCreate");showToast("Primary face set. Add a track and plan the storyboard.","ok");
    }
  };
  function preview(t){
    take=t;
    $("imPreview").src=t.url;$("imPreview").hidden=$("imDownload").hidden=false;
    $("imBlank").hidden=true;
    $("imDownload").href=t.url;$("imDownload").download=t.file.name;
    for(const item of takes)item.button.setAttribute("aria-pressed",item===t);
    status.textContent=t.label+" · "+t.prompt;
    const note=$("imFaceReview");
    note.textContent=window.faceReviewText(t.review);
    note.hidden=!note.textContent;
    note.dataset.flag=t.review||"";
    sync();
  }
  $("imPaint").onclick=async()=>{
    if(!master)return;
    try{await $("imMaster").decode();painter.open($("imMaster"));}
    catch{showToast("Could not open the master. Choose a readable image.","err");}
  };
  $("imStrength").oninput=()=>$("imStrengthValue").textContent=$("imStrength").value+"%";
  for(const [id,other] of [["imStrict","stillStrict"],["imCrop","stillCrop"]]){
    $(id).onchange=()=>{$(other).checked=$(id).checked;sync();};
    $(other).onchange=()=>{$(id).checked=$(other).checked;sync();};
  }
  $("imGenerate").onclick=async()=>{
    if(busy)return;
    const local=mode.value==="recolor",masked=painted();
    const prompt=local?"Recolor "+$("imColor").value:$("imPrompt").value.trim(),opts=direction(),aspect=ratio.value;
    if(!prompt)return $("imPrompt").focus();
    const edit=mode.value!=="new", notes=edit?$("imIdentity").value:"", model=engineName();
    if(edit&&!master)return;
    opts.notes=notes;
    const fd=new FormData();
    if(masked){
      if(!painter.file())return;
      opts.edit_mode=mode.value;
      opts.color=$("imColor").value;
      opts.strength=Number($("imStrength").value)/100;
      fd.append("mask",painter.file(),"selection.png");
    }
    fd.append("prompt",prompt);fd.append("aspect",aspect);fd.append("options",JSON.stringify(opts));
    if(edit)fd.append("reference",master);
    busy=true;sync();status.textContent=local?"Recoloring the selected fabric…":"Waiting for ComfyUI to finish this take…";
    $("imFaceReview").hidden=true;
    try{
      const res=await fetch("/api/images/generate",{method:"POST",body:fd});
      if(!res.ok){
        const detail=(await res.json()).detail;
        throw Error(typeof detail==="string"?detail:"Check the prompt and image settings.");
      }
      const seed=res.headers.get("X-Image-Seed");
      const file=new File([await res.blob()],local?"recolor-"+Date.now()+".png":opts.engine+"-"+seed+".png",{type:"image/png"});
      const url=URL.createObjectURL(file),button=document.createElement("button"),img=new Image();
      const label=local?"Outfit Recolor · original size":model+(masked?" · Precision Edit":"")+" · Seed "+seed+
        (res.headers.get("X-Face-Crop")==="yes"?" · Face close-up used":"");
      const item={file,url,button,prompt,label,aspect,notes,keep:opts.keep,review:res.headers.get("X-Face-Review")};
      img.src=url;img.alt=label;button.title=prompt;button.append(img);button.onclick=()=>preview(item);
      $("imTakes").prepend(button);takes.unshift(item);
      if(takes.length>12){const last=takes.pop();URL.revokeObjectURL(last.url);last.button.remove();}
      preview(item);
    }catch(e){
      status.textContent=e.message+(take?" Previous take still shown.":"");
      if(take)$("imFaceReview").hidden=!$("imFaceReview").textContent;
    }
    finally{busy=false;sync();}
  };
  $("imPromote").onclick=()=>{
    if(take&&(!master||confirm("Replace the working master with this take? Saved profiles and planned jobs stay unchanged.")))setMaster(take.file,take);
  };
  $("imScene").onclick=()=>{
    if(!take||state.images.includes(take.file))return showToast("This take is already in Create.");
    if(take.review==="drift"&&!confirm("This face may differ from the master. Add as a scene anyway?"))return;
    state.images.push(take.file);editor.scenes();updateGenerateReady();showToast("Added to Create as a scene.","ok");
  };
  function review(job){
    const active=job.status==="awaiting_approval"&&job.job_id===jobs.value;
    $("imReview").hidden=!active;
    if(!active)return;
    const grid=$("imShots");
    grid.replaceChildren();
    for(const c of job.timeline){
      const card=document.createElement("article"),img=new Image(),title=document.createElement("strong"),beat=document.createElement("p");
      card.className="clip-card";img.loading="lazy";
      const ref=job.character_refs?.[(c.reference_plan?.primary||1)-1]||job.input_images?.[c.image_index];
      if(ref)img.src="/api/jobs/"+job.job_id+"/files/inputs/"+encodeURIComponent(ref);
      img.alt="Original reference";
      title.textContent="Shot "+String(c.idx).padStart(2,"0")+"  ·  "+c.start_sec.toFixed(1)+"s";
      beat.textContent=c.story_beat||"Add an action in Production.";
      card.append(img,title,beat);
      stills.card(job,c,card,img);grid.append(card);
    }
  }
  async function loadPlans(){
    try{
      const res=await fetch("/api/jobs",{cache:"no-store"});
      if(!res.ok)throw Error();
      const plans=(await res.json()).filter(j=>j.status==="awaiting_approval");
      jobs.replaceChildren(new Option(plans.length?"Choose a storyboard…":"No storyboard waiting for review",""));
      plans.forEach(j=>jobs.add(new Option(j.title+" · "+j.total_clips+" shots",j.job_id)));
      jobs.value=plans.some(j=>j.job_id===state.activeJobId)?state.activeJobId:"";
      $("imReview").hidden=true;
      if(jobs.value&&state.activeJob?.job_id===jobs.value)stills.render(state.activeJob);
    }catch{showToast("Could not load storyboard plans.","err");}
  }
  jobs.onchange=()=>{$("imReview").hidden=true;if(jobs.value)selectJob(jobs.value);};
  $("imScope").onchange=()=>{$("stillScope").value=$("imScope").value;$("stillScope").onchange();};
  $("imBatch").onclick=()=>$("makeStills").click();
  $("imStop").onclick=()=>$("stopStills").click();
  $("imReload").onclick=loadPlans;
  $("imWrite").onclick=()=>{
    switchMainTab("tabCreate");$("planOnlyChk").checked=true;editor.ready();$("openBoard").click();
  };
  $("imProduction").onclick=()=>switchMainTab("tabProduction");
  $("openImages").onclick=()=>switchMainTab("tabImages");
  $("stillStudio").onclick=()=>{switchMainTab("tabImages");$("imBoard").scrollIntoView();};
  engine.onchange=check;
  mode.onchange=sync;
  $("imClean").onclick=()=>{engine.value="clean";engine.onchange();};
  for(const opt of $("stillEngine").options)$("imBoardEngine").add(new Option(opt.text,opt.value));
  $("stillEngine").onchange=()=>{$("imBoardEngine").value=$("stillEngine").value;};
  $("imBoardEngine").onchange=()=>{$("stillEngine").value=$("imBoardEngine").value;};
  $("imRefresh").onclick=check;
  function open(){
    if(!visited){
      if($("aspectRatio").value!=="auto")ratio.value=$("aspectRatio").value;
      profilesList();visited=true;
      if(editor.leadFile())setMaster(editor.leadFile(),{notes:$("identityNotes").value});
    }
    $("imScope").value=$("stillScope").value;
    check();loadPlans();
  }
  sync();
  function boardDirection(){
    const selected=$("stillEngine").value;
    const opts=direction();
    if(!visited){opts.framing="";opts.lighting="";}
    return {...opts,engine:selected,size:1};
  }
  return {open,review,direction:boardDirection};
};
