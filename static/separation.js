"use strict";
window.createSeparation=function({$,state,switchMainTab,applyTrack,useSample,changed,onBusy}){
  const dialog=$("stemStudio"),file=$("sepFile"),run=$("sepRun"),note=$("sepStatus");
  const voice=$("sepVoices"),music=$("sepBackground"),start=$("sepStart"),length=$("sepLength");
  let source,voices,background,working=false,occupied=false;
  const pause=()=>{voice.pause();music.pause();};
  const tell=(message,error=false)=>{note.textContent=message;note.dataset.error=String(error);};
  function refresh(otherBusy){
    occupied=otherBusy;
    run.disabled=working||occupied||!source;
    $("sepCurrent").disabled=working||!state.audio;
    for(const el of [$("sepChoose"),start,length,$("sepDevice")])el.disabled=working;
  }
  $("openSeparation").onclick=()=>{
    switchMainTab("tabVoice");
    dialog.open=true;
    dialog.scrollIntoView({block:"start"});
  };
  dialog.ontoggle=()=>{if(!dialog.open)pause();};
  function choose(f){
    if(!f||working)return;
    if(f.size>2*1024**3)return tell("Choose a video or audio file up to 2 GiB.",true);
    source=f;
    $("sepName").textContent=f.name;
    start.value=0;length.value="";
    tell("Ready to separate the first audio track. Leave length blank for the rest of the clip.");
    refresh(occupied);
  }
  $("sepChoose").onclick=()=>file.click();
  file.onchange=()=>{choose(file.files[0]);file.value="";};
  $("sepCurrent").onclick=()=>choose(state.audio);
  voice.onplay=()=>music.pause();
  music.onplay=()=>voice.pause();
  function attach(player,link,stem){
    if(player.src)URL.revokeObjectURL(player.src);
    player.src=link.href=URL.createObjectURL(stem);
    link.download=stem.name;
  }
  run.onclick=async()=>{
    if(!source||working||occupied)return;
    if(!start.reportValidity()||!length.reportValidity())return;
    const from=Number(start.value),seconds=Number(length.value);
    const body=new FormData();
    body.append("media",source);body.append("device",$("sepDevice").value);
    body.append("start",String(from));body.append("duration",String(seconds));
    working=true;onBusy();pause();
    const began=Date.now();
    let stage="Reading audio",checking=false;
    const tick=()=>tell(stage+" · "+Math.floor((Date.now()-began)/1000)+" s");
    tick();
    const timer=setInterval(async()=>{
      tick();
      if(checking)return;
      checking=true;
      try{
        const r=await fetch("/api/voice/status",{cache:"no-store"});
        const p=(await r.json()).progress;
        if(p)stage="Separating "+p.current+" of "+p.total+" · "+p.device;
      }catch{}finally{checking=false;}
    },1500);
    try{
      const r=await fetch("/api/voice/separate",{method:"POST",body});
      if(!r.ok){
        const d=await r.json().catch(()=>({}));
        throw Error(r.status===404?"Restart Studio to enable audio separation.":
          typeof d.detail==="string"?d.detail:"Check the file and selected time range.");
      }
      stage="Preparing WAV tracks";
      const bytes=Number(r.headers.get("X-Stem-Bytes")),blob=await r.blob();
      if(bytes<45||blob.size!==2*bytes)throw Error("Incomplete audio transfer. Try again.");
      const name=source.name.replace(/\.[^.]+$/,"");
      const wav=(offset,label)=>new File([blob.slice(offset,offset+bytes)],name+"-"+label+".wav",{type:"audio/wav"});
      voices=wav(0,"voices");background=wav(bytes,"background");
      attach(voice,$("sepSaveVoices"),voices);
      attach(music,$("sepSaveBackground"),background);
      $("sepResult").hidden=false;$("sepBed").disabled=false;
      $("sepSummary").textContent=source.name+" · From "+from+" s · "+((bytes-44)/176400).toFixed(2)+" s · "+r.headers.get("X-Voice-Device");
      tell("Both tracks are ready. Save the WAVs or apply a track before refreshing.");
      if($("vBed").value==="separated")changed();
    }catch(e){tell(e.message,true);}
    finally{clearInterval(timer);working=false;onBusy();}
  };
  $("sepUseVoices").onclick=()=>applyTrack(voices);
  $("sepUseBackground").onclick=()=>applyTrack(background);
  $("sepMix").onclick=()=>{
    pause();$("vBed").value="separated";changed();
    $("vBed").scrollIntoView({block:"center"});
    tell("Background selected in Mix for video. Add takes and preview the mix.");
  };
  $("sepSample").onclick=async()=>{
    const requested=$("sepSampleLength");
    if(!requested.value||!requested.reportValidity())return;
    pause();
    // The local worker always writes canonical 44-byte stereo PCM headers.
    const input=voices,at=Math.round(voice.currentTime*44100);
    const count=Math.min(Math.round(+requested.value*44100),(input.size-44)/4-at);
    if(count<3*44100)return tell("Move the voice playhead earlier to include at least three seconds.",true);
    const header=await input.slice(0,44).arrayBuffer();
    const view=new DataView(header);
    view.setUint32(4,36+4*count,true);view.setUint32(40,4*count,true);
    useSample(new File([header,input.slice(44+4*at,44+4*(at+count))],"voice-sample.wav",{type:"audio/wav"}));
  };
  return {pause,refresh,busy:()=>working,background:()=>background};
};
