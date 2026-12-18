"use strict";
window.createCutEditor=function({$,state,player,getPlan,source,sources,changed,refresh,showToast,seek,director}){
  const dialog=$("boardDialog"), rows=$("boardRows"), info=$("boardInfo");
  const frame=c=>Math.round(c.start*24);
  const clock=t=>Math.floor(t/60)+":"+String(Math.floor(t%60)).padStart(2,"0")+"."+Math.floor(t*10)%10;
  const clean=s=>s.trim().replace(/\s+/g," ");
  let saved=[], cards=[], undo=null, busy=false, session=0, scan=null, scanId=0;
  const find=c=>saved.find(s=>s.at===frame(c));
  function sceneAt(i,editing=false){
    const clips=getPlan().clips;
    for(;i>=0;i--){
      const c=clips[i],file=editing?cards[i]?.file:find(c)?.file;
      if(file&&state.images.includes(file))return file;
      if(!c.chained)return sources()[c.image];
    }
  }
  function config(){
    return saved.map(({file,...s})=>({...s,scene:file?state.images.indexOf(file):null}));
  }
  function mismatch(){
    const clips=getPlan()?.clips||[];
    return saved.some(s=>!clips.some(c=>frame(c)===s.at && (!s.lengthFrames || c.frames===s.lengthFrames) && (!c.pinned||!s.file||state.images[c.image]===s.file)) || (s.file&&!state.images.includes(s.file)));
  }
  function valid(){
    if(mismatch()){
      showToast("The cuts or images changed. Open Storyboard to review and apply the new timing.","err");
      return false;
    }
    return true;
  }
  function showStem(){
    $("clearStem").hidden=!state.vocalStem;
    $("stemStatus").textContent=state.vocalStem?.name||"Optional · use an isolated vocal track aligned from 0:00.";
    $("syncVocals").disabled=!!state.vocalStem;
    if(state.vocalStem)$("syncVocals").checked=true;
  }
  function reset(p){
    saved=(p.board||[]).map(({scene,...s})=>({...s,file:scene==null?null:state.images[scene]}));
    state.vocalStem=p.vocalStem||null;
    showStem();
    session++;
    scanId++;scan=null;
    $("scanFrames").replaceChildren();
    $("scanStatus").textContent="";
    $("scanActions").hidden=true;
  }
  function el(tag,text){
    const e=document.createElement(tag);
    if(text!=null)e.textContent=text;
    return e;
  }
  function setBusy(on){
    busy=on;
    for(const id of ["aiBoard","lineBoard","lockBoard","applyBoard","boardStory","boardVision","boardNsfw"])$(id).disabled=on;
    $("undoBoard").disabled=on||!undo;
    rows.inert=on;
  }
  function snapshot(){return cards.map(c=>({...c}));}
  function draw(){
    const clips=getPlan().clips;
    rows.replaceChildren();
    const previews=[];
    for(const [i,c] of clips.entries()){
      const s=cards[i], row=el("article"), side=el("div"), edit=el("div"), top=el("div");
      const jump=el("button"), photo=el("img"), action=el("textarea"), lock=el("button");
      const choice=el("select"),camera=el("select");
      row.className="boardShot";
      jump.title="Go to shot "+(i+1);
      jump.onclick=()=>{player.pause();seek(c.start);};
      photo.alt="Shot "+(i+1);
      const preview=()=>{
        const file=sceneAt(i,true);
        photo.hidden=!file;
        if(file)photo.src=source(file);
      };
      previews.push(preview);
      preview();
      jump.append(photo,el("span",clock(c.start)));
      const hear=el("button","Play shot");
      hear.onclick=()=>{
        stopPlayback();
        seek(c.start);
        playUntil=c.end;
        player.play().catch(()=>{playUntil=null;});
      };
      side.append(jump,hear);
      top.className="shotBar";
      choice.setAttribute("aria-label","Shot "+(i+1)+" scene");
      choice.add(new Option(c.chained?"Continue":"Planned start",""));
      state.images.forEach((f,j)=>choice.add(new Option("Scene "+(j+1),String(j))));
      choice.value=s.file?String(state.images.indexOf(s.file)):"";
      choice.onchange=()=>{s.file=choice.value===""?null:state.images[+choice.value];previews.slice(i).forEach(update=>update());};
      camera.setAttribute("aria-label","Shot "+(i+1)+" camera");
      for(const [v,t] of Object.entries({inherit:"Project camera",still:"Tripod",orbit:"Orbit",push:"Push in",pull:"Pull back",music:"Follow music"}))
        camera.add(new Option(t,v));
      camera.value=s.camera;
      camera.onchange=()=>s.camera=camera.value;
      top.append(el("b",String(i+1).padStart(2,"0")),choice,camera,lock);
      action.value=s.action;
      action.maxLength=1400;
      action.rows=2;
      action.placeholder="What happens in these "+(c.frames/24).toFixed(1)+" seconds?";
      action.setAttribute("aria-label","Shot "+(i+1)+" action");
      action.oninput=()=>s.action=action.value;
      const bottom=el("div"),label=el("label"),cutaway=el("input");
      bottom.className="shotNotes";
      cutaway.type="checkbox";
      cutaway.checked=s.cutaway;
      cutaway.onchange=()=>s.cutaway=cutaway.checked;
      label.append(cutaway,"Cutaway · no singing");
      bottom.append(label,el("small",(c.frames/24).toFixed(1)+" s"));
      if(c.lyrics)bottom.append(el("small","♪ "+c.lyrics));
      const paint=()=>{
        row.classList.toggle("approved",s.locked);
        lock.textContent=s.locked?"Locked":"Lock";
        lock.setAttribute("aria-pressed",s.locked);
        cutaway.disabled=camera.disabled=action.readOnly=s.locked;
        choice.disabled=s.locked||c.pinned;
        if(c.pinned)choice.title="The first frame is pinned in Director.";
      };
      lock.onclick=()=>{
        if(!s.action.trim()){info.textContent="Write an action before locking this shot.";action.focus();return;}
        s.locked=!s.locked;
        paint();
        $("lockBoard").textContent=cards.every(c=>c.locked)?"Unlock all":"Lock all";
      };
      paint();
      edit.append(top,action,bottom);
      row.append(side,edit);
      rows.append(row);
    }
    $("lockBoard").textContent=cards.every(c=>c.locked)?"Unlock all":"Lock all";
    setBusy(false);
  }
  let playUntil=null;
  function stopPlayback(){player.pause();playUntil=null;}
  player.addEventListener("timeupdate",()=>{if(playUntil!==null&&player.currentTime>=playUntil)stopPlayback();});
  // Static files can update while the old server is finishing its queue.
  async function requireAdultWriter(){
    const res=await fetch("/api/storyboard/capabilities",{cache:"no-store"});
    if(!res.ok||!(await res.json()).nsfw_mode)
      throw Error("Save your project. NSFW mode will be available after Studio restarts when the queue is clear.");
  }
  function modeHint(){
    const adult=$("boardNsfw").checked;
    $("aiBoard").textContent=adult?"Fill blanks with AI":"Plan with AI";
    return adult?"For consenting adults. AI keeps the mature tone. Clear an action to rewrite it. Actions lock during planning.":
      "AI uses your brief, shot times and available lyrics. Lock actions to keep them through rewrites.";
  }
  $("nsfwMode").onchange=()=>{
    if($("nsfwMode").checked)$("planOnlyChk").checked=true;
    refresh();
  };
  $("boardNsfw").onchange=()=>{
    if($("boardNsfw").checked)$("reviewBoard").checked=true;
    info.textContent=modeHint();
  };
  function open(){
    const plan=getPlan();
    if(!plan)return showToast("Add a track and wait for the timeline.");
    stopPlayback();
    undo=null;
    $("boardStory").value=$("storyPrompt").value;
    $("boardStory").scrollTop=0;
    $("reviewBoard").checked=!saved.length||$("planOnlyChk").checked;
    $("boardNsfw").checked=$("nsfwMode").checked;
    const hint=modeHint();
    const remap=mismatch();
    cards=plan.clips.map((c,i)=>{
      const old=remap?saved.find(s=>s.index===i):find(c);
      const file=c.pinned?null:old?.file;
      return {at:frame(c),index:i,lengthFrames:c.frames,action:old?.action||"",locked:remap?false:!!old?.locked,
              camera:old?.camera||"inherit",cutaway:!!old?.cutaway,file:file&&state.images.includes(file)?file:null};
    });
    info.textContent=remap?"Timing or scene images changed. Review the unlocked shots by position. Applying replaces the old board.":hint;
    $("boardVision").checked=false;
    $("boardVision").parentElement.hidden=!state.images.length;
    dialog.showModal();
    draw();
  }
  $("openBoard").onclick=$("writeBoard").onclick=open;
  $("closeBoard").onclick=()=>dialog.close();
  dialog.onclose=()=>{session++;stopPlayback();};
  $("lockBoard").onclick=()=>{
    const lock=!cards.every(s=>s.locked);
    if(lock&&cards.some(s=>!s.action.trim())){info.textContent="Fill every action before locking all shots.";return;}
    cards.forEach(s=>s.locked=lock);
    draw();
  };
  $("undoBoard").onclick=()=>{cards=undo;undo=null;draw();info.textContent="Previous plan restored.";};
  $("lineBoard").onclick=()=>{
    const lines=$("boardStory").value.split(/\r?\n/).map(clean).filter(Boolean);
    if(lines.length>cards.length){info.textContent="There are more lines than shots. Shorten the shot length or combine lines.";return;}
    undo=snapshot();
    cards.forEach((s,i)=>{if(!s.locked && lines[i])s.action=lines[i];});
    draw();
    info.textContent="Lines applied by shot number. Locked actions are unchanged.";
  };
  async function sceneSheets(clips,id){
    const sheets=[];
    for(let start=0;start<clips.length;start+=10){
      const count=Math.min(10,clips.length-start);
      const canvas=el("canvas"),ctx=canvas.getContext("2d");
      const cols=Math.min(count,3);
      canvas.width=cols*320;
      canvas.height=Math.ceil(count/cols)*232;
      ctx.fillStyle="#08161f";
      ctx.fillRect(0,0,canvas.width,canvas.height);
      ctx.font="bold 18px sans-serif";
      ctx.fillStyle="white";
      for(let j=0;j<count;j++){
        const i=start+j, c=clips[i],x=j%cols*320,y=Math.floor(j/cols)*232;
        const file=sceneAt(i,true);
        const img=new Image();
        img.src=source(file);
        await img.decode();
        if(id!==session)throw Error("Closed");
        const scale=Math.min(316/img.width,200/img.height),w=img.width*scale,h=img.height*scale;
        ctx.drawImage(img,x+(320-w)/2,y+(200-h)/2,w,h);
        ctx.fillText("Shot "+(i+1),x+12,y+221);
      }
      sheets.push(canvas.toDataURL("image/jpeg",.8).split(",")[1]);
    }
    return sheets;
  }
  $("aiBoard").onclick=async()=>{
    if(cards.every(s=>s.locked)){info.textContent="Unlock a shot to generate a new action.";return;}
    const adult=$("boardNsfw").checked;
    if(adult&&cards.every(s=>s.action.trim())){
      info.textContent="Every shot has an action. Clear a shot to let AI rewrite just that one.";return;
    }
    const story=$("boardStory").value;
    if(!story.trim()&&!cards.some(s=>s.action.trim())&&!$("boardVision").checked&&!getPlan().clips.some(c=>c.lyrics)){
      info.textContent="Write a story, add lyrics or send scene thumbnails to get started.";return;
    }
    const id=session;
    const clips=getPlan().clips;
    const shots=clips.map((c,i)=>{
      const {file,index,...s}=cards[i];
      const scene=file?state.images.indexOf(file):c.image;
      return {...s,scene,source:c.chained&&!file?"Continue previous shot":state.images.length?"Scene "+(scene+1):"Character reference",
              energy:c.energy,frames:c.frames,lyrics:(c.lyrics||"").slice(0,500)};
    });
    setBusy(true);
    info.textContent=adult?"Filling blank shots…":"Planning unlocked shots…";
    try{
      if(adult)await requireAdultWriter();
      if(session!==id)return;
      const sheets=$("boardVision").checked?await sceneSheets(getPlan().clips,id):[];
      const res=await fetch("/api/storyboard/write",{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({story,sheets,nsfw_mode:adult,style:$("vibePrompt").value,cast:$("identityNotes").value,shots})});
      const result=await res.json();
      if(session!==id)return;
      if(!res.ok)throw Error(typeof result.detail==="string"?result.detail:"Check the saved AI model or use one line per shot.");
      undo=snapshot();
      cards.forEach((s,i)=>{if(!s.locked&&(!adult||!s.action.trim()))s.action=result.actions[i];});
      draw();
      info.textContent=adult?"Blank shots filled. Review the actions before applying.":"AI draft ready. Review and lock the actions you want to keep.";
    }catch(e){if(session===id)info.textContent=e.message;}
    finally{if(session===id)setBusy(false);}
  };
  $("applyBoard").onclick=()=>{
    if(busy)return;
    saved=snapshot().filter(s=>s.action.trim()||s.file||s.cutaway||s.camera!=="inherit");
    $("storyPrompt").value=$("boardStory").value;
    $("nsfwMode").checked=$("boardNsfw").checked;
    $("planOnlyChk").checked=$("reviewBoard").checked;
    dialog.close();
    refresh();
    showToast($("nsfwMode").checked?"NSFW storyboard applied · actions lock during planning":
      "Storyboard applied · "+saved.filter(s=>s.locked).length+" locked","ok");
  };

  $("loadLyrics").onclick=()=>$("lyricsFile").click();
  $("lyricsFile").onchange=async e=>{
    const f=e.target.files[0];if(!f)return;
    $("lyricsNotes").value=await f.text();e.target.value="";refresh();
  };
  $("lyricsNotes").addEventListener("change",refresh);
  $("tapLyric").onclick=()=>{
    const lines=$("lyricsNotes").value.split("\n");
    const next=lines.findIndex(t=>t.trim()&&!t.trim().startsWith("["));
    if(next<0 || lines.some(t=>t.includes("-->")))return showToast("Start with one untimed lyric per line.");
    const t=Math.round(player.currentTime*100);
    const earlier=lines.slice(0,next).join("\n").matchAll(/\[(\d+):(\d+(?:\.\d+)?)\]/g);
    if(Array.from(earlier).some(m=>t<=Math.round((+m[1]*60+Number(m[2]))*100)))
      return showToast("Play past the previous line before tapping again.");
    lines[next]="["+String(Math.floor(t/6000)).padStart(2,"0")+":"+(t%6000/100).toFixed(2).padStart(5,"0")+"] "+lines[next];
    $("lyricsNotes").value=lines.join("\n");
    changed();
    if(!lines.some(t=>t.trim()&&!t.trim().startsWith("[")))refresh();
    else showToast("Timed line "+(next+1)+". Tap for the next line.");
  };
  $("chooseStem").onclick=()=>$("stemInput").click();
  $("stemInput").onchange=e=>{
    if(e.target.files[0]){state.vocalStem=e.target.files[0];e.target.value="";showStem();refresh();}
  };
  $("clearStem").onclick=()=>{state.vocalStem=null;showStem();refresh();};
  $("scanVideo").onclick=()=>$("scanFile").click();
  $("scanFile").onchange=async e=>{
    const file=e.target.files[0];if(!file)return;
    e.target.value="";
    const id=++scanId, status=$("scanStatus"), box=$("scanFrames");
    $("scanVideo").disabled=true;
    status.textContent="Looking for scene changes…";
    box.replaceChildren();
    $("scanActions").hidden=true;
    const form=new FormData();
    form.append("video",file);
    form.append("sensitivity",$("sensitivity").value);
    try{
      const res=await fetch("/api/storyboard/scenes",{method:"POST",body:form});
      const data=await res.json();
      if(id!==scanId)return;
      if(!res.ok)throw Error(data.detail||"Cannot read video");
      scan=data;
      for(const s of data.scenes){
        const label=el("label"), img=el("img"), tick=el("input");
        img.src="data:image/jpeg;base64,"+s.jpeg;
        tick.type="checkbox";tick.checked=true;
        label.append(img,tick,clock(s.frame/24));box.append(label);
      }
      status.textContent=data.scenes.length+" scenes · "+clock(data.frames/24)+(data.limited?" · strongest 60 cuts":"");
      $("scanActions").hidden=false;
    }catch(e){status.textContent=e.message;}
    finally{$("scanVideo").disabled=false;}
  };
  $("importCuts").onclick=()=>{
    const plan=getPlan();
    if(!plan||!scan)return showToast("Add a soundtrack first.");
    const checked=$("scanFrames").querySelectorAll("input");
    const points=[];
    const total=Math.round(plan.duration*24);
    for(const [i,item] of scan.scenes.entries()){
      if(!checked[i].checked)continue;
      const at=points.length?Math.round(item.frame*($("fitCuts").checked?total/scan.frames:1)):0;
      if(at>=total-1 || (points.length&&at-points.at(-1).at<2))continue;
      const bytes=Uint8Array.from(atob(item.jpeg),c=>c.charCodeAt(0));
      points.push({file:new File([bytes],"cut-"+(i+1)+".jpg",{type:"image/jpeg"}),time:at/24,at});
    }
    if(!points.length)return showToast("Select at least one scene.");
    if(director.config().mode!=="auto"&&!confirm("Replace current frame markers with these scene cuts? Your images will stay in Media."))return;
    state.images.push(...points.map(p=>p.file));
    director.importCuts(points);
    showToast(points.length+" scene starts added.","ok");
  };
  return {reset,config,valid,find,showStem,sceneAt,requireAdultWriter};
};
