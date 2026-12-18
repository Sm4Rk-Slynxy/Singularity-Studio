"use strict";
window.setupBlenderFinish = function({$,state,showToast}){
  const create=$("blenderFinishPreset"), pick=$("reBlenderPreset");
  const beats=$("reBlenderBeats"), preview=$("previewFinish"), apply=$("reBlenderFinishBtn");
  const dialog=$("finishCompare"), split=$("finishSplit");
  // Both menus share the same groups, labels and descriptions.
  for(const group of create.querySelectorAll("optgroup"))pick.append(group.cloneNode(true));
  function update(select,tick,hint){
    const option=select.selectedOptions[0];
    const natural=!!option?.closest("[data-natural]");
    tick.disabled=natural||select.value==="none";
    tick.parentElement.hidden=tick.disabled;
    hint.textContent=natural ? option.dataset.hint+" No glow, lens distortion or beat effects." :
      select.value==="none" ? "" : "AgX color with glow and lens effects.";
    hint.hidden=!hint.textContent;
  }
  const updateCreate=()=>update(create,$("blenderBeatReactive"),$("finishHint"));
  const updatePick=()=>update(pick,beats,$("reFinishHint"));
  create.addEventListener("change",updateCreate);
  pick.onchange=updatePick;
  updateCreate();
  updatePick();
  let current=null, pending=false, running=false;
  function controls(){
    preview.disabled=apply.disabled=pending||running;
    preview.textContent=pending?"Rendering preview…":"Preview current frame";
    pick.disabled=pending;
    beats.disabled=pending||beats.parentElement.hidden;
  }
  function render(job,active){
    if(job.job_id!==current){
      dialog.close();
      current=job.job_id;
      const saved=job.settings?.blender_finish_preset;
      pick.value=saved&&saved!=="none"?saved:"natural_realism";
      if(!pick.value)pick.value="natural_realism";
      beats.checked=job.settings?.blender_beat_reactive??true;
      updatePick();
    }
    running=active;
    controls();
  }
  function fields(){
    const fd=new FormData();
    fd.append("blender_finish_preset",pick.value);
    fd.append("blender_beat_reactive",String(!beats.disabled&&beats.checked));
    return fd;
  }
  split.oninput=()=>$("finishPair").style.setProperty("--split",split.value+"%");
  $("closeFinish").onclick=()=>dialog.close();
  dialog.onclose=()=>{
    $("finishBefore").removeAttribute("src");
    $("finishAfter").removeAttribute("src");
  };
  preview.onclick=async()=>{
    const video=$("resultVideo"), id=state.activeJobId;
    if(!id||pending||running)return;
    video.pause();
    const fd=fields(), name=label(pick.value);
    fd.append("seconds",String(video.currentTime||0));
    pending=true;
    controls();
    try{
      const res=await fetch("/api/jobs/"+id+"/blender-preview",{method:"POST",body:fd});
      const data=await res.json();
      if(!res.ok)throw Error(data.detail||"Could not render the preview.");
      if(id!==state.activeJobId)return;
      $("finishBefore").src="data:image/png;base64,"+data.before;
      $("finishAfter").src="data:image/png;base64,"+data.after;
      $("finishTitle").textContent="Blender preview · Frame "+data.frame+
        (data.source==="assembled_24fps.mp4"?" · 24 fps master":" · Upscaled master");
      $("finishName").textContent=name;
      split.value=50;
      split.oninput();
      dialog.showModal();
    }catch(e){showToast(e.message,"err");}
    finally{pending=false;controls();}
  };
  function label(key){
    return Array.from(create.options).find(o=>o.value===key)?.text.split(" (")[0]||"Blender";
  }
  return {render,fields,label,updateCreate};
};
