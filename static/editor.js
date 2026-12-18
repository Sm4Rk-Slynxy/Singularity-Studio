"use strict";
// Local media, preview transport and storyboard editing.
window.createEditor = function ({ state, $, showToast, updateGenerateReady, urlToFile,
  photorealizeFile, setMotionRefFile, setControlVideoFile }) {

  const paths = {
    clap:"M3 10h18v10H3zM3 10 2 5l18-4 1 5zM7 4l4 4m3-5 3 4",
    film:"M3 4h18v16H3zM7 4v16M17 4v16M3 9h4m10 0h4M3 15h4m10 0h4M7 12h10",
    image:"M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2ZM3 17l5-5 4 4 5-6 4 4M9 8a1 1 0 1 1-2 0 1 1 0 0 1 2 0",
    cube:"M12 2 3 7v10l9 5 9-5V7zM3 7l9 5 9-5m-9 5v10",
    cpu:"M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3",
    folder:"M3 19V5h6l2 3h10v11zM3 11h18", save:"M4 3h13l4 4v14H3V3zM8 3v6h8V3m0 18v-7H8v7",
    pen:"M4 16 17 3q1-1 2 0l2 2q1 1 0 2L8 20l-5 1zM15 5l4 4",
    plus:"M5 12h14m-7-7v14",minus:"M5 12h14",x:"M6 6l12 12M6 18 18 6",
    download:"M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
    spark:"M10 4q.8 8 8 9-7.2 1-8 9-1-8-8-9 7-1 8-9ZM19 2v6m-3-3h6",
    prev:"M18 5 8 12l10 7zM5 5v14",next:"M6 5l10 7-10 7zM19 5v14",
    play:"M7 4v16l13-8z",pause:"M6 5h4v14H6zm8 0h4v14h-4z",
    repeat:"m15 2 4 4-4 4m4-4H6Q3 6 3 9v3m6 10-4-4 4-4m-4 4h13q3 0 3-3v-3",
    sound:"M2 9h4l5-4v14l-5-4H2zM15 8q4 4 0 8m3-11q7 7 0 14",
    mute:"M2 9h4l5-4v14l-5-4H2zM16 9l6 6m0-6-6 6",expand:"M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5",
    timeline:"M3 5h12v5H3zM9 14h12v5H9zM6 3v18",
    timer:"M12 6a8 8 0 1 0 .01 0M10 2h4m-2 12 3-4m3-2 2-2",
    layers:"M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",
    sliders:"M3 6h5m4 0h9M3 17h11m4 0h3M8 3h4v6H8zM14 14h4v6h-4z",
    swap:"M3 8h17l-4-4m5 12H4l4 4",music:"M9 18V5l11-2v13M9 18a3 3 0 1 1-3-3h3m11 1a3 3 0 1 1-3-3h3",
    wave:"M2 10v4m4-8v12m4-15v18m4-14v10m4-13v16m4-10v4",
    upload:"M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5",grip:"M9 6h.1M15 6h.1M9 12h.1M15 12h.1M9 18h.1M15 18h.1",
    person:"M14 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M3 20q0-5 5-5h4q5 0 5 5m2-13v6m-3-3h6",
    motion:"M2 5h13v14H2zM15 10l7-4v12l-7-4",down:"m6 9 6 6 6-6",
    arrow:"M5 19 19 5M8 5h11v11",left:"m14 6-6 6 6 6",right:"m10 6 6 6-6 6"
  };
  function icon(el, name) {
    const fill = ["play","pause","prev","next"].includes(name) ? "currentColor" : "none";
    el.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true" stroke="currentColor" fill="${fill}" stroke-width="${name==="grip"?3:1.8}" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]}"/></svg>`;
    if (el.title) el.setAttribute("aria-label",el.title);
  }
  document.querySelectorAll("[data-icon]").forEach(el=>icon(el,el.dataset.icon));
  const player = $("audioPlayer"), screen = $("screen"), strip = $("thumbStrip");
  const tracks = $("tracks"), scroller = $("track-scroll"), monitor = $("monitor");
  const pad = n => String(Math.floor(n)).padStart(2,"0");
  const clock = t => pad(t/60)+":"+pad(t%60);
  const urls = new Map();
  const source = file => {
    if (!urls.has(file)) urls.set(file,URL.createObjectURL(file));
    return urls.get(file);
  };
  const leadFile=()=>state.charRefs[$("useRefMap").checked ? primary() : 0];
  const sources = () => state.images.length ? state.images : [leadFile()].filter(Boolean);
  let song, plan, request, lastSettings, exporting=false, loading=true, selected=0;
  let dirty=false, projectId, demo=false, revision=0;
  const changed = () => {
    if (loading) return;
    revision++;
    dirty=true;
    $("saveProject").classList.add("unsaved");
  };
  function tool(parent, name, title, action) {
    const btn=document.createElement("button");
    btn.title=title;
    icon(btn,name);
    btn.onclick=e=>{e.stopPropagation();action(btn);};
    parent.append(btn);
    return btn;
  }
  function toolRow(div){
    const row = document.createElement("div");
    row.className="tile-tools";
    div.append(row);
    return row;
  }
  function tile(parent, file, index) {
    const div=document.createElement("div");
    div.className="tile";
    const img=new Image();
    img.src=source(file);
    img.alt=file.name;
    div.append(img);
    div.dataset.number=pad(index+1);
    parent.append(div);
    return div;
  }
  const roles=new WeakMap();
  const labels={lead:"Primary face",view:"Same person · angle",second:"Second person",environment:"Setting only",style:"Style only"};
  const primary=()=>state.charRefs.findIndex(f=>roles.get(f)==="lead");
  function setMaster(file, notes, aspect) {
    if(demo && confirm("Start a new project with this master? Cancel keeps the demo scenes and track.")){
      if(!leave())return false;
      load({});
    }
    const prior=primary();
    if(prior>=0 && state.charRefs[prior]!==file && !confirm("Replace the project's primary face? Check alternate views for the same person."))return false;
    if(!state.charRefs.includes(file)){
      if(prior>=0)state.charRefs[prior]=file;
      else if(state.charRefs.length<4)state.charRefs.push(file);
      else {showToast("Remove a reference in Create before adding a master.","err");return false;}
    }else if(prior>=0 && state.charRefs[prior]!==file)roles.set(state.charRefs[prior],"view");
    roles.set(file,"lead");
    $("identityNotes").value=notes;
    $("useRefMap").checked=$("planOnlyChk").checked=true;
    if($("aspectRatio").value==="auto"&&!state.images.length)$("aspectRatio").value=aspect;
    references();
    updateGenerateReady();
    return true;
  }
  function referenceOptions(){
    if(!state.charRefs.length || !$("useRefMap").checked)return {};
    return {reference_roles:state.charRefs.map(f=>roles.get(f)),identity_notes:$("identityNotes").value.trim()};
  }
  function references() {
    const refs=$("charRefStrip"), rows=$("pictureRoles"), enabled=$("useRefMap").checked;
    refs.replaceChildren();
    rows.replaceChildren();
    $("referenceDirector").hidden=!state.charRefs.length;
    $("roleControls").hidden=!enabled;
    const firstView=state.charRefs.find(f=>!roles.has(f)||roles.get(f)==="view");
    if(primary()<0 && firstView)roles.set(firstView,"lead");
    state.charRefs.forEach((file,i)=>{
      if(!roles.has(file))roles.set(file,"view");
      const card=tile(refs,file,i);
      card.classList.toggle("primary",enabled && roles.get(file)==="lead");
      tool(toolRow(card),"x","Remove reference",()=>{
        state.charRefs.splice(i,1);
        if(!state.charRefs.length)$("identityNotes").value="";
        references();
        updateGenerateReady();
      });
      const label=document.createElement("label"), select=document.createElement("select");
      label.append("P"+(i+1),select);
      select.setAttribute("aria-label","Picture "+(i+1)+" role");
      for(const [key,text] of Object.entries(labels))select.add(new Option(text,key));
      select.value=roles.get(file);
      select.onchange=()=>{
        const old=primary();
        if(select.value==="lead" && old>=0)roles.set(state.charRefs[old],roles.get(file));
        if(select.value==="view" && old===i){
          const alternate=state.charRefs.find(f=>roles.get(f)==="view");
          if(alternate)roles.set(alternate,"lead");
        }
        roles.set(file,select.value);
        references();
        refresh();
        $("pictureRoles").querySelectorAll("select")[i].focus();
      };
      rows.append(label);
    });
    const lead=primary();
    $("referenceStatus").textContent=lead<0?"Choose a primary face to render.":
      "P"+(lead+1)+" guides the lead in every shot. Roles also apply to re-rolls.";
  }
  $("useRefMap").addEventListener("change",()=>{references();refresh();});
  function move(a,b){
    if(a===b || a<0 || b<0 || Math.max(a,b)>=state.images.length)return;
    state.images.splice(b,0,...state.images.splice(a,1));
    scenes();
    updateGenerateReady();
  }
  let dragging;
  function scenes(){
    strip.replaceChildren();
    $("imageCount").textContent=state.images.length;
    $("dragHint").hidden=state.images.length<2;
    $("imgDrop").hidden=!!state.images.length;
    state.images.forEach((file,i)=>{
      const card=tile(strip,file,i);
      card.draggable=true;
      card.tabIndex=0;
      card.setAttribute("role","button");
      card.title="Preview "+file.name;
      card.ondragstart=e=>{
        dragging=i;
        e.dataTransfer.setData("text/plain",String(i));
        e.dataTransfer.effectAllowed="move";
      };
      card.ondragend=()=>{dragging=undefined;};
      card.ondragover=e=>{e.preventDefault();card.classList.add("over");};
      card.ondragleave=()=>card.classList.remove("over");
      card.ondrop=e=>{
        card.classList.remove("over");
        if(dragging!==undefined){
          e.preventDefault();
          move(dragging,i);
          dragging=undefined;
        }
      };
      card.onclick=()=>{
        const match=plan?.clips.find(c=>c.image===i);
        player.pause();
        const ending=plan?.clips.find(c=>c.target===i);
        if (match) seek(match.start);
        else if(ending)seek(ending.end-1/24);
        else {
          showScene(i);
          if(plan) showToast("This image has no cut. Try shorter clips or change the image strategy in AI Engine.");
        }
      };
      card.onkeydown=e=>{if(e.target===card && e.key==="Enter")card.click();};
      const row=toolRow(card);
      if(i>0)tool(row,"left","Move left",()=>move(i,i-1));
      tool(row,"spark","Photorealize with ComfyUI",async btn=>{
        btn.disabled=true;
        showToast("Photorealizing "+file.name);
        try{
          const result=await photorealizeFile(file,btn,$("readyHint"));
          const index=state.images.indexOf(file);
          if(index<0)return;
          state.images[index]=result;
          scenes();
          updateGenerateReady();
          showToast("Scene updated","ok");
        } catch(e){ showToast(e.message,"err"); }
        finally {btn.disabled=false;}
      });
      if(i<state.images.length-1)tool(row,"right","Move right",()=>move(i,i+1));
      tool(row,"x","Remove scene",()=>{
        state.images.splice(i,1);
        scenes();
        updateGenerateReady();
      });
    });
  }
  function addDrop(target){
    target.ondragover=e=>{
      if(!e.dataTransfer.types.includes("Files")) return;
      e.preventDefault();
      target.classList.add("dragover");
    };
    target.ondragleave=()=>target.classList.remove("dragover");
    target.ondrop=e=>{
      target.classList.remove("dragover");
      e.preventDefault();
      if (e.dataTransfer.files.length) $("imgDrop").ondrop(e);
    };
  }
  addDrop(monitor);
  addDrop(strip);
  $("emptyScreen").onclick=$("addScene").onclick=()=>$("imgInput").click();
  $("replaceSong").onclick=()=>$("audioInput").click();
  const ratios=["1:1","2:3","3:2","3:4","4:3","9:16","16:9"];
  const value = ratio => {const [w,h]=ratio.split(":");return w/h;};
  const probe=new Image();
  probe.onload=frame;
  function frame(){
    const aspect=$("aspectRatio").value;
    const native=probe.naturalWidth/probe.naturalHeight || 16/9;
    const ratio=aspect!=="auto" ? aspect.split(" ")[0] : !state.images.length && state.charRefs.length ? "1:1"
      : ratios.reduce((a,b)=>Math.abs(value(a)-native)<=Math.abs(value(b)-native)?a:b);
    $("screenRatio").textContent=ratio;
    const width=Math.min(monitor.clientWidth,monitor.clientHeight*value(ratio));
    screen.style.width=width+"px";
    screen.style.height=width/value(ratio)+"px";
  }
  function showScene(i){
    selected=i;
    const file=sources()[i];
    screen.hidden=!file;
    $("emptyScreen").hidden=!!file;
    if(file && screen.src!==source(file))screen.src=source(file);
    Array.from(strip.children).forEach((el,j)=>el.classList.toggle("current",i===j));
  }
  function body(withPictures){
    const form=new FormData();
    form.append("audio",state.audio);
    const opts=director.config(withPictures);
    if(withPictures)opts.board=cuts.config();
    form.append("direction",JSON.stringify(opts));
    form.append("lyrics_notes",$("lyricsNotes").value);
    form.append("chain_frames",$("chainFrames").value);
    form.append("scenes",state.images.length);
    form.append("clip_seconds",$("clipSeconds").value);
    form.append("image_mode",$("imageMode").value);
    form.append("aspect_ratio",$("aspectRatio").value);
    if(withPictures)sources().forEach(f=>form.append("images",f));
    return form;
  }
  async function callPreview(exporting, signal){
    const res=await fetch("/api/storyboard/preview",{method:"POST",body:body(exporting),signal});
    if(!res.ok){
      const reason=(await res.json().catch(()=>({}))).detail;
      throw Error(typeof reason==="string" ? reason : "Check your track and clip length.");
    }
    return exporting?res.blob():res.json();
  }
  function message(text){
    $("timelineMessage").hidden=!text;
    $("timelineMessage").textContent=text;
  }
  function ready(){
    $("draftBtn").disabled=exporting || !plan || !sources().length;
    $("generateBtn").disabled=!!state.submitting || !plan || !sources().length;
    if(!state.submitting)$("generateBtn").querySelector("span").textContent=$("planOnlyChk").checked?"Plan storyboard":"Generate video";
    $("play").disabled=!state.audio;
    $("prevShot").disabled=$("nextShot").disabled=!plan;
    director.update();
  }
  async function refresh(){
    if(loading)return;
    changed();
    director.sync();
    const media=sources();
    const newSong=song!==state.audio;
    if(newSong){
      player.pause();
      song=state.audio;
      if(song)player.src=source(song);
      else {player.removeAttribute("src");player.load();}
      $("audioPreview").hidden=!song;
      $("audioEmpty").hidden=!!song;
      $("replaceSong").hidden=!song;
      $("audioName").textContent=song?.name||"";
      $("songInfo").textContent="";
      if(song && $("projectTitle").textContent==="Untitled project")
        $("projectTitle").textContent=song.name.replace(/\.[^.]+$/,"").slice(0,100);
    }
    const used=new Set([...state.images,...state.charRefs,song]);
    for(const [key,url] of urls)if(!used.has(key)){URL.revokeObjectURL(url);urls.delete(key);}
    if(media[0])probe.src=source(media[director.config().first]||media[0]);
    else probe.removeAttribute("src");
    frame();
    syncPace();
    const settings=[state.images.length,$("clipSeconds").value,$("imageMode").value,$("chainFrames").value,$("lyricsNotes").value,JSON.stringify(director.config(false))].join("/");
    if(newSong||settings!==lastSettings){
      lastSettings=settings;
      request?.abort();
      plan=null;
      message(song?"Reading audio…":"Add a track to build the timeline");
      ready();
      draw();
      if(song){
        request=new AbortController();
        const current=request;
        try{
          const result=await callPreview(false,current.signal);
          if(current!==request)return;
          plan=result;
          $("songInfo").textContent=clock(plan.duration)+"  ·  "+song.name.split(".").pop().toUpperCase()+"  ·  "+(song.size/1048576).toFixed(1)+" MB";
          message("");
        } catch(e){
          if(e.name==="AbortError")return;
          lastSettings=null;
          message(e.message);
        }
      }
    }
    ready();
    draw();
  }
  // Timeline is a view of pipeline.plan_timeline, including audio energy cuts.
  const zoom=$("zoom");
  function draw(){
    director.draw();
    const film=$("film"), ticks=$("ticks"), canvas=$("peaks");
    film.replaceChildren();
    ticks.replaceChildren();
    tracks.style.width=Number(zoom.value)*100+"%";
    const w=tracks.clientWidth;
    const scale=Math.min(2,window.devicePixelRatio,16000/Math.max(w,1));
    canvas.width=Math.floor(w*scale);
    canvas.height=Math.floor(canvas.clientHeight*scale);
    $("clipCount").textContent=plan?plan.clips.length+(plan.clips.length===1?" clip":" clips"):"";
    $("runtime").textContent=clock(plan?.duration||0);
    $("needle").hidden=!plan;
    tracks.setAttribute("aria-valuemax",plan?.duration||0);
    if(!plan||!w){
      showScene(0);
      $("elapsed").textContent="00:00";
      return;
    }
    const {duration,peaks,clips}=plan;
    const files=sources();
    const interval=[.25,.5,1,2,3,4,5,6,8,10,12,15,20,30,45,60,90,120,180,300,600].find(n=>w*n/duration>=85)||duration;
    for(let i=0;i<duration;i+=interval/4){
      const label=document.createElement("span");
      label.style.left=i/duration*100+"%";
      if(Math.abs(i/interval-Math.round(i/interval))<.001 && (duration-i)*w/duration>36)
        label.textContent=interval<1?i.toFixed(2):clock(i);
      ticks.append(label);
    }
    clips.forEach((c,i)=>{
      const end=clips[i+1]?.start||duration;
      const block=document.createElement("div");
      block.style.width=(end-c.start)/duration*100+"%";
      const entry=cuts.find(c);
      const file=cuts.sceneAt(i);
      block.classList.toggle("locked-shot",!!entry?.locked);
      if(c.transition&&c.transition!=="cut")block.dataset.transition=c.transition;
      if(file)block.style.backgroundImage="url("+source(file)+")";
      if(c.target!=null && files[c.target]){
        const destination=new Image();
        destination.src=source(files[c.target]);
        destination.alt="End frame "+(c.target+1);
        block.append(destination);
      }
      block.title="Clip "+(i+1)+" · "+clock(c.start)+(c.chained?" · Continues previous shot":"");
      if(entry?.action)block.title+=" · "+entry.action;
      if(c.lyrics)block.title+=" · ♪ "+c.lyrics;
      block.insertAdjacentHTML("afterbegin","<span>"+pad(i+1)+(entry?.locked?" ✓":"")+"</span>");
      film.append(block);
    });
    const ctx=canvas.getContext("2d");
    ctx.scale(scale,scale);
    ctx.fillStyle=getComputedStyle(canvas).getPropertyValue("--accent").trim();
    const h=canvas.clientHeight, bars=Math.ceil(w/3);
    for(let i=0;i<bars;i++){
      const start=Math.floor(i*peaks.length/bars);
      const end=Math.max(start+1,Math.floor((i+1)*peaks.length/bars));
      let total=0;
      for(let j=start;j<end;j++)total+=peaks[j];
      const amplitude=Math.min(1,total/(end-start)/175);
      const v=Math.max(2,Math.round((h-5)*amplitude));
      ctx.fillRect(i*3,Math.floor((h-v)/2),1.8,v);
    }
    showScene(clipAt(player.currentTime)?.image||0);
    updatePosition();
  }
  const clipAt=t=>plan?.clips.findLast(c=>c.start<=t+.0005);
  function updatePosition(){
    if(!plan)return;
    const t=Math.min(plan.duration,player.currentTime);
    const c=clipAt(t);
    const override=c&&state.images.length&&cuts.sceneAt(plan.clips.indexOf(c));
    const shown=c?.target!=null && c.end-t<=Math.min(12,Math.floor(c.frames/2))/24?c.target:override?state.images.indexOf(override):c?.image;
    if(c && shown!==selected)showScene(shown);
    $("pinTime").textContent=Number(t.toFixed(3))+" s";
    const fraction=t/plan.duration;
    $("needle").style.left="clamp(0px, "+fraction*100+"%, calc(100% - 2px))";
    if($("elapsed").textContent!==clock(t))$("elapsed").textContent=clock(t);
    tracks.setAttribute("aria-valuenow",t.toFixed(2));
    tracks.setAttribute("aria-valuetext",clock(t));
    const x=fraction*tracks.clientWidth;
    if(!player.paused && (x<scroller.scrollLeft || x>scroller.scrollLeft+scroller.clientWidth))
      scroller.scrollLeft=Math.max(0,x-24);
  }
  function seek(t){
    if(!plan)return;
    player.currentTime=Math.min(plan.duration,Math.max(0,t));
    updatePosition();
  }
  function skip(forward){
    if(!plan)return;
    const t=player.currentTime;
    const clip=forward?plan.clips.find(c=>c.start>t+.03):plan.clips.findLast(c=>c.start<t-.03);
    seek(clip?.start??(forward?plan.duration:0));
    scroller.scrollLeft=tracks.clientWidth*player.currentTime/plan.duration-scroller.clientWidth*.25;
  }
  function scrub(e){
    const rect=tracks.getBoundingClientRect();
    seek(plan.duration*(e.clientX-rect.left)/rect.width);
  }
  tracks.onpointerdown=e=>{
    if(!plan || e.button!==0)return;
    tracks.setPointerCapture(e.pointerId);
    scrub(e);
  };
  tracks.onpointermove=e=>{if(plan && tracks.hasPointerCapture(e.pointerId))scrub(e);};
  zoom.oninput=()=>{
    draw();
    if(plan)scroller.scrollLeft=tracks.clientWidth*player.currentTime/plan.duration-scroller.clientWidth*.25;
  };
  $("zoomIn").onclick=()=>{ zoom.stepUp(2);zoom.oninput(); };
  $("zoomOut").onclick=()=>{ zoom.stepDown(2);zoom.oninput(); };
  function syncPace(){
    const pace=$("pace"), v=$("clipSeconds").value;
    if(v && !Array.from(pace.options).some(o=>o.value===v))pace.add(new Option(v+"s clips",v));
    pace.value=v;
  }
  $("pace").onchange=()=>{$("clipSeconds").value=$("pace").value;refresh();};
  ["clipSeconds","imageMode","aspectRatio","planOnlyChk","chainFrames"].forEach(id=>$(id).addEventListener("change",refresh));
  new ResizeObserver(()=>{frame();draw();}).observe(scroller);
  new ResizeObserver(frame).observe(monitor);
  $("prevShot").onclick=()=>skip(false);
  $("nextShot").onclick=()=>skip(true);
  function playback(){
    if(!song)return;
    if(player.paused)player.play().catch(()=>showToast("Browser playback failed. Try WAV or MP3.","err"));
    else player.pause();
  }
  screen.onclick=$("play").onclick=playback;
  player.ontimeupdate=updatePosition;
  let frameId;
  function tick(){
    updatePosition();
    if(!player.paused) frameId=requestAnimationFrame(tick);
  }
  player.onplay=()=>{
    icon($("play"),"pause");
    cancelAnimationFrame(frameId);
    tick();
  };
  player.onpause=()=>{
    cancelAnimationFrame(frameId);
    icon($("play"),"play");
  };
  $("repeat").onclick=()=>{
    player.loop=!player.loop;
    $("repeat").setAttribute("aria-pressed",player.loop);
  };
  $("volume").onclick=()=>{
    player.muted=!player.muted;
    icon($("volume"),player.muted?"mute":"sound");
  };
  $("expand").onclick=async()=>{
    if(document.fullscreenElement)await document.exitFullscreen();
    else await monitor.requestFullscreen();
  };
  document.addEventListener("keydown",e=>{
    if(state.mainTab!=="tabCreate" || $("projectDialog").open || $("boardDialog").open || e.altKey)return;
    if(e.ctrlKey || e.metaKey){
      if(e.key.toLowerCase()==="s"){e.preventDefault();save();}
      return;
    }
    if(e.target.matches("textarea,input,select,[contenteditable]"))return;
    if(e.key===" " && e.target.matches("button,[role=button]") && e.target.matches(":focus-visible"))return;
    const action={" ":playback,ArrowLeft:()=>skip(false),ArrowRight:()=>skip(true),
      m:()=>$("volume").click(),f:()=>$("expand").click()}[e.key];
    if(action){e.preventDefault();action();}
  });
  $("draftBtn").onclick=async()=>{
    if(!plan || exporting || !director.valid() || !cuts.valid())return;
    const label=$("draftBtn").querySelector("span");
    const title=$("projectTitle").textContent;
    label.textContent="Exporting…";
    exporting=true;
    ready();
    try{
      const blob=await callPreview(true);
      const link=document.createElement("a");
      link.href=URL.createObjectURL(blob);
      link.download=title+" - Storyboard.mp4";
      link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),60000);
      showToast("Storyboard MP4 exported","ok");
    }catch(e){showToast(e.message,"err");}
    finally {exporting=false;label.textContent="Export draft";ready();}
  };
  const director=window.createDirector({$,state,source,seek,panel,refresh,ready,changed,player,
                                       getPlan:()=>plan,clipAt,showToast,scenes,updateGenerateReady});
  const cuts=window.createCutEditor({$,state,player,getPlan:()=>plan,source,sources,changed,refresh,showToast,seek,director});
  function panel(id){
    $("directorPane").hidden=id!=="directorPane";
    $("openDirector").setAttribute("aria-pressed",id==="directorPane");
    for(const btn of document.querySelectorAll("[data-show]")){
      const active=btn.dataset.show===id;
      btn.setAttribute("aria-pressed",active);
      $(btn.dataset.show).hidden=!active;
    }
  }
  document.querySelectorAll("[data-show]").forEach(btn=>btn.onclick=()=>panel(btn.dataset.show));
  document.querySelectorAll("[data-look]").forEach(btn=>btn.onclick=()=>{
    const text=$("vibePrompt");
    if(!text.value.includes(btn.dataset.look)){
      text.value=[text.value.trim(),btn.dataset.look].filter(Boolean).join("\n");
      changed();
    }
    text.focus();
  });
  // Browser-local projects contain the source files and creative controls only.
  const fields=["storyPrompt","nsfwMode","lyricsNotes","vibePrompt","clipSeconds","imageMode","aspectRatio","upscaleMode",
    "chainFrames","relayvsrChunkLen","useRefMap","identityNotes","refBindingStrength","refImageSize",
    "blenderFinishPreset","blenderBeatReactive","planOnlyChk","preserveNsfw","autoLyrics","funControlPatch","funControlStrength"];
  const values=()=>Object.fromEntries(fields.map(id=>[id,$(id).type==="checkbox"?$(id).checked:$(id).value]));
  const defaults=values();
  fields.forEach(id=>$(id).addEventListener("input",changed));
  function database(){
    return new Promise((resolve,reject)=>{
      const open=indexedDB.open("mvs-projects",1);
      open.onupgradeneeded=()=>open.result.createObjectStore("projects",{keyPath:"id"});
      open.onsuccess=()=>resolve(open.result);
      open.onerror=()=>reject(open.error);
    });
  }
  async function access(action,arg){
    const db=await database();
    try{
      return await new Promise((resolve,reject)=>{
        const tx=db.transaction("projects",["get","getAll"].includes(action)?"readonly":"readwrite");
        const req=tx.objectStore("projects")[action](arg);
        tx.oncomplete=()=>resolve(req.result);
        tx.onabort=()=>reject(tx.error);
      });
    }finally{db.close();}
  }
  async function save(){
    if(loading)return;
    const rev=revision;
    const title=$("projectTitle").textContent;
    try {
      projectId ||= crypto.randomUUID();
      await access("put",{id:projectId,title,demo,updated:Date.now(),values:values(),direction:director.config(),images:state.images,
        board:cuts.config(),vocalStem:state.vocalStem,
        charRefs:state.charRefs,pictureRoles:state.charRefs.map(f=>roles.get(f)),audio:song,motion:state.motionRefVideo,control:state.controlVideo});
      if(rev===revision){
        dirty=false;
        $("saveProject").classList.remove("unsaved");
      }
      showToast("Saved "+title+" in this browser","ok");
    } catch {showToast("Could not save. Check available browser storage.","err");}
  }
  const leave=()=>!dirty || confirm("Discard unsaved edits to this project?");
  function load(p){
    loading=true;
    player.pause();
    projectId=p.id;
    revision++;
    demo=!!p.demo;
    $("demoFlag").hidden=!demo;
    $("projectTitle").textContent=p.title||"Untitled project";
    const saved={...defaults,...p.values};
    fields.forEach(id=>{
      const v=saved[id];
      const el=$(id);
      if(el.type==="checkbox")el.checked=v;
      else el.value=v;
    });
    state.images=p.images||[];
    state.charRefs=p.charRefs||[];
    state.charRefs.forEach((file,i)=>roles.set(file,p.pictureRoles?.[i] || (i?"view":"lead")));
    state.audio=p.audio||null;
    director.reset(p.direction);
    cuts.reset(p);
    $("blenderFinishPreset").dispatchEvent(new Event("change"));
    $("chainFrames").dispatchEvent(new Event("change"));
    setMotionRefFile(p.motion||null);
    setControlVideoFile(p.control||null);
    zoom.value=1;
    scroller.scrollLeft=0;
    $("guides").open=!!(p.motion||p.control);
    scenes();
    references();
    panel("mediaPane");
    loading=false;
    updateGenerateReady();
    dirty=false;
    $("saveProject").classList.remove("unsaved");
  }
  async function start(useDemo=true){
    if(!useDemo){load({});return;}
    const version=revision;
    try {
      const files=await Promise.all(["01.jpg","02.jpg","03.jpg","04.jpg","Horizon.mp3"].map(name=>
        urlToFile("/static/horizon/"+name,name,name.endsWith("jpg")?"image/jpeg":"audio/mpeg")));
      if(version!==revision)return;
      load({title:"Event Horizon",demo:true,audio:files.pop(),images:files,
        values:{aspectRatio:"16:9 (Widescreen)",clipSeconds:12,imageMode:"sections",
          storyPrompt:"A traveler watches an eclipse above the mountain lake.\nMove closer as the wind lifts the traveler\u2019s coat.\nFollow the light across the water toward the far peaks.\nPull back as the eclipse sinks behind the mountains.",
          vibePrompt:"Midnight blues, turquoise rim light, a dark silhouette against a luminous sky.",
          autoLyrics:false}});
    }catch{
      if(version===revision){load({});showToast("Could not load demo media.","err");}
    }
  }
  $("saveProject").onclick=save;
  $("rename").onclick=()=>{
    const title=prompt("Project name",$("projectTitle").textContent)?.trim();
    if(title){$("projectTitle").textContent=title.slice(0,100);changed();}
  };
  $("newProject").onclick=()=>{if(leave())load({});};
  const dialog=$("projectDialog");
  $("horizonDemo").onclick=()=>{if(leave()){dialog.close();start();}};
  $("projects").onclick=async()=>{
    const list=$("projectList");
    list.textContent="Loading…";
    dialog.showModal();
    try{
      const entries=await access("getAll");
      list.textContent=entries.length?"":"No saved projects yet. Use Ctrl+S to save.";
      for(const p of entries.sort((a,b)=>b.updated-a.updated)){
        const row=document.createElement("div");
        const open=document.createElement("button");
        open.textContent=p.title;
        open.title=new Date(p.updated).toLocaleString();
        open.onclick=()=>{if(leave()){dialog.close();load(p);}};
        row.append(open);
        tool(row,"x","Delete saved copy",async()=>{
          if(!confirm("Delete the saved copy of "+p.title+"?"))return;
          await access("delete",p.id);
          if(projectId===p.id){projectId=null;changed();}
          row.remove();
        });
        list.append(row);
      }
    }catch{list.textContent="Browser storage is unavailable.";}
  };
  function canGenerate(){
    if(state.charRefs.length && $("useRefMap").checked && primary()<0){
      panel("mediaPane");
      $("referenceDirector").scrollIntoView({block:"nearest"});
      showToast("Choose a primary face in H3 Director.","err");
      return false;
    }
    if(!plan || !sources().length || !director.valid(director.test()) || !cuts.valid())return false;
    return !demo || confirm("Submit this demo and current settings to the configured production pipeline?");
  }
  return {start,refresh,scenes,references,referenceOptions,leadFile,setMaster,canGenerate,ready,director,cuts};
};
