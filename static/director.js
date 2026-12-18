"use strict";
window.createDirector = function({$,state,source,seek,panel,refresh,ready,changed,player,
                                    getPlan,clipAt,showToast,scenes,updateGenerateReady}) {
  let pins=[], first, last, song, pendingTest=false;
  const mode=$("anchorMode"), start=$("rangeIn"), stop=$("rangeOut");
  const data=()=>state.images;
  const index=file=>data().indexOf(file);
  const time=()=>Math.round(player.currentTime*24)/24;
  const fmt=t=>Number(t.toFixed(4));
  const number=i=>String(i+1).padStart(2,"0");
  const named=i=>number(i)+" · "+data()[i].name;
  const active=()=>mode.value!=="auto";
  const checkboxes=["pinFrames","snapBeat","fadeEnd","useNvenc","reuseMedia"];
  function config(range=true,test=false){
    const manual=["loop","anchors","cuts"].includes(mode.value);
    return {
      sampling:$("sampling").value,steppe:$("steppe").checked, mode:mode.value, first:manual?Math.max(0,index(first)):0,
      last:manual && mode.value!=="cuts" && index(last)>=0 ? index(last):null,
      markers:manual?pins.map(p=>({time:p.time,image:index(p.file)})):[],
      beat:$("snapBeat").checked,pin:active() && $("pinFrames").checked,
      camera:$("cameraPlan").value,fade:$("fadeEnd").checked,
      warm:$("reuseMedia").checked,sync_vocals:$("syncVocals").checked,
      speech:state.speech||"",speech_language:state.speechLanguage||"English",
      transition:$("transition").value,transition_frames:+$("transitionFrames").value,
      nvenc:$("useNvenc").checked,refine:$("refineMode").value,
      start:test?time():range?Number(start.value):0,
      stop:range && !test && stop.value?Number(stop.value):null,test
    };
  }
  function select(el, value, optional=false){
    el.replaceChildren();
    if(optional)el.add(new Option("Free ending",""));
    data().forEach((_,i)=>el.add(new Option(named(i),i)));
    el.value=index(value)>=0?String(index(value)):optional?"":"0";
  }
  function sync(){
    const files=data(), seq=mode.value==="sequence", loop=mode.value==="loop";
    if(song!==state.audio){
      song=state.audio;
      pins=[];
      start.value="0";stop.value="";
    }
    if(!files.length)mode.value="auto";
    if(!files.includes(first))first=files[0];
    if(last && !files.includes(last))last=null;
    pins=pins.filter(p=>files.includes(p.file));
    $("framePanel").hidden=!active();
    $("markerEditor").hidden=seq;
    const a=seq?files[0]:first, b=seq?files.at(-1):loop?first:last;
    select($("firstFrame"),a);
    select($("lastFrame"),b,true);
    $("firstFrame").disabled=seq;
    $("lastFrame").disabled=seq||loop;
    $("lastFrame").parentElement.hidden=mode.value==="cuts";
    for(const [id,file] of [["firstThumb",a],["lastThumb",b]]){
      $(id).hidden=!file;
      if(file)$(id).src=source(file);
    }
    select($("pinImage"),files[Number($("pinImage").value)]||files[1]||a);
    $("frameHelp").textContent=mode.value==="cuts"?"Every marker starts a new shot. Add markers at the playhead or import detected cuts.":seq?"Scene images become evenly spaced anchors. Reorder them in Media.":
      loop?"H3 aims back at the first image. Insert stills for matching endpoints.":
      "Choose from Media. H3 aims for each target. The draft holds it for up to half a second.";
    const list=$("markerList");
    list.replaceChildren();
    pins.sort((a,b)=>a.time-b.time).forEach((p,i)=>{
      const row=document.createElement("div");
      const img=new Image();
      img.src=source(p.file);img.alt=named(index(p.file));
      const jump=document.createElement("button");
      jump.title="Jump to "+p.time+"s";
      jump.append(img);
      jump.onclick=()=>seek(p.time);
      const when=document.createElement("input");
      when.type="number";when.min="0";when.step="0.001";when.value=p.time;
      when.setAttribute("aria-label","Marker "+(i+1)+" seconds");
      when.onchange=()=>{p.time=fmt(Math.round(24*Number(when.value))/24);refresh();};
      const remove=document.createElement("button");
      remove.textContent="×";remove.title="Remove marker";
      remove.onclick=()=>{pins.splice(i,1);refresh();};
      row.append(jump,when,document.createTextNode("sec"),remove);
      list.append(row);
    });
    $("openDirector").classList.toggle("has-keys",active());
    $("openDirector").setAttribute("aria-pressed",!$("directorPane").hidden);
  }
  function reset(o={}){
    song=state.audio;
    state.speech=o.speech||"";
    state.speechLanguage=o.speech_language||"English";
    mode.value=o.mode||"auto";
    $("sampling").value=["ref2v_4step","pi_h3_4step"].includes(o.sampling)?o.sampling:"clean";
    $("steppe").checked=!!o.steppe;
    $("sampling").dispatchEvent(new Event("change"));
    first=data()[o.first||0];last=o.last==null?null:data()[o.last];
    pins=(o.markers||[]).map(m=>({time:m.time,file:data()[m.image]}));
    start.value=o.start||0;stop.value=o.stop||"";
    $("syncVocals").checked=!!o.sync_vocals;
    $("transition").value=o.transition||"cut";
    $("transitionFrames").value=o.transition_frames||8;
    $("cameraPlan").value=o.camera||"auto";
    $("refineMode").value=o.refine||"batch";
    checkboxes.forEach((id,i)=>$(id).checked=!![o.pin,o.beat,o.fade??true,o.nvenc,o.warm??true][i]);
  }
  function draw(){
    const layer=$("marks"), plan=getPlan();
    layer.replaceChildren();
    if(!plan)return;
    const ratio=t=>Math.max(0,Math.min(100,t/plan.duration*100))+"%";
    const marker=(t,cls,side="left")=>{
      const el=document.createElement("span");
      el.style[side]=ratio(t);
      el.className=cls;
      layer.append(el);
      return el;
    };
    if(active()){
      marker(0,"key");
      if(mode.value==="cuts")pins.forEach(p=>marker(p.time,"key"));
      else plan.clips.filter(c=>c.target!=null).forEach(c=>marker(c.end,"key"));
    }
    if(+start.value>0)marker(0,"shade").style.width=ratio(+start.value);
    if(stop.value)marker(0,"shade","right").style.width=ratio(plan.duration-Number(stop.value));
    stop.placeholder=fmt(plan.duration);
    update();
  }
  function update(){
    const plan=getPlan();
    const scope=!!(+start.value||stop.value);
    $("pinTime").textContent=fmt(time())+" s";
    const label=$("generateBtn").querySelector("span");
    if(!state.submitting && scope)label.textContent=$("planOnlyChk").checked?"Plan range":"Render range";
    $("testShot").disabled=state.submitting||!plan||!(data().length||state.charRefs.length);
    $("openDirector").setAttribute("aria-pressed",!$("directorPane").hidden);
  }
  function commitRange(){changed();ready();draw();}
  $("openDirector").onclick=()=>{panel($("directorPane").hidden?"directorPane":"mediaPane");sync();update();};
  $("closeDirector").onclick=()=>panel("mediaPane");
  mode.onchange=()=>{
    if(!data().length && active()){mode.value="auto";showToast("Add scene images in Media first.");}
    if(mode.value==="anchors" && !last && data().length>1)last=data().at(-1);
    if(active() && data().length>1)$("pinImage").value="1";
    refresh();
  };
  const choose=$("chooseAnchor");
  function pick(opening){
    choose.onchange=()=>{
      const file=choose.files[0];
      choose.value="";
      if(!file)return;
      data().push(file);
      if(opening || !first)first=file;
      if(!opening)last=file;
      mode.value="anchors";
      scenes();
      updateGenerateReady();
      if(!opening && data().length===1)showToast("Add the first frame to complete the pair.");
    };
    choose.click();
  }
  $("uploadOpening").onclick=()=>pick(true);
  $("uploadEnding").onclick=()=>pick(false);
  $("firstFrame").onchange=e=>{first=data()[e.target.value];refresh();};
  $("lastFrame").onchange=e=>{last=data()[e.target.value]||null;refresh();};
  $("showFirst").onclick=()=>{player.pause();seek(0);};
  $("showLast").onclick=()=>{player.pause();seek(Math.max(0,(getPlan()?.duration||0)-1/24));};
  $("addMarker").onclick=()=>{
    const t=fmt(time());
    if(!getPlan() || t<.08 || getPlan().duration-t<.08){
      showToast("Move the playhead inside the track first.");return;
    }
    const file=data()[$("pinImage").value];
    pins=pins.filter(p=>Math.abs(p.time-t)>.06);
    pins.push({time:t,file});
    refresh();
  };
  $("markIn").onclick=()=>{start.value=fmt(time());commitRange();};
  $("markOut").onclick=()=>{stop.value=fmt(time());commitRange();};
  $("clearRange").onclick=()=>{start.value=0;stop.value="";commitRange();};
  $("selectShot").onclick=()=>{
    const shot=clipAt(time());
    if(shot){start.value=shot.start;stop.value=shot.end;commitRange();}
  };
  start.onchange=stop.onchange=commitRange;
  $("testShot").onclick=()=>{
    pendingTest=true;
    try{$("generateBtn").click();}finally{pendingTest=false;}
  };
  for(const id of ["snapBeat","transition","transitionFrames","syncVocals"])$(id).onchange=refresh;
  function importCuts(points){
    mode.value="cuts";
    first=points[0].file;
    last=null;
    pins=points.slice(1);
    scenes();
    updateGenerateReady();
    panel("directorPane");
  }
  for(const id of [...checkboxes,"cameraPlan","refineMode","sampling","steppe"])$(id).addEventListener("input",changed);
  fetch("/api/director").then(r=>r.json()).then(d=>{
    $("encoderInfo").textContent=d.nvenc?"NVENC available":"CPU fallback";
  }).catch(()=>$("encoderInfo").textContent="Check on render");
  function valid(test=false){
    const opts=config(true,test), plan=getPlan();
    if(!plan)return false;
    const end=opts.stop??plan.duration;
    if(opts.start<0 || end>plan.duration+.025 || end-opts.start<.08){
      showToast("Set a valid range inside the song.","err");return false;
    }
    return true;
  }
  return {config,reset,sync,draw,update,valid,importCuts,test:()=>pendingTest,keepTiming:file=>{song=file;}};
};
