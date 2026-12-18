"use strict";
// Render the mix locally so the backing track never needs to leave the editor.
window.voiceMix = async function({takes,bed,musicDb,dialogue}) {
  const rate=48000, decoder=new OfflineAudioContext(1,1,rate);
  const decode=async file=>decoder.decodeAudioData(await file.arrayBuffer());
  const backing=bed?await decode(bed):null;
  const rows=takes.filter(t=>t.use).sort((a,b)=>a.at-b.at);
  if(!rows.length)throw Error("Check at least one take.");
  let end=0;
  for(const t of rows){
    if(!Number.isFinite(t.at)||t.at<0)throw Error("Enter a valid start time.");
    if(dialogue && t.at<end-.001)throw Error("Dialogue overlaps. Move a line or arrange takes in order.");
    end=Math.max(end,t.at+t.audio.duration);
  }
  if(backing && end>backing.duration+.001)throw Error("The last line goes past the song. Move it earlier or choose Voice only.");
  if(end>1800 || backing?.duration>1800)throw Error("Mix up to 30 minutes at a time.");
  const length=backing?.length||Math.ceil((end+.25)*rate);
  const speech=new Float32Array(length);
  for(const t of rows){
    const src=t.audio.getChannelData(0), offset=Math.round(t.at*rate);
    // Match active speech across takes without flattening expression inside a line.
    let peak=0,energy=0,count=0;
    for(const x of src){
      peak=Math.max(peak,Math.abs(x));
      if(Math.abs(x)>.004){energy+=x*x;count++;}
    }
    const gain=count?Math.min(4,.93/peak,.11/Math.sqrt(energy/count)):1;
    for(let i=0;i<src.length && i+offset<length;i++)speech[i+offset]+=src[i]*gain;
  }
  function wav(name,channels){
    const bytes=length*channels.length*2;
    const data=new DataView(new ArrayBuffer(44+bytes));
    const chars=(offset,s)=>{for(let i=0;i<s.length;i++)data.setUint8(offset+i,s.charCodeAt(i));};
    const u32=(offset,x)=>data.setUint32(offset,x,true), u16=(offset,x)=>data.setUint16(offset,x,true);
    chars(0,"RIFF");u32(4,36+bytes);chars(8,"WAVEfmt ");u32(16,16);u16(20,1);
    u16(22,channels.length);u32(24,rate);u32(28,rate*channels.length*2);
    u16(32,channels.length*2);u16(34,16);chars(36,"data");u32(40,bytes);
    let peak=.98;
    for(const ch of channels)for(let i=0;i<length;i++)peak=Math.max(peak,Math.abs(ch[i]));
    const gain=32000/peak;
    for(let i=0,k=44;i<length;i++){
      for(let j=0;j<channels.length;j++,k+=2)data.setInt16(k,Math.round(channels[j][i]*gain),true);
    }
    return new File([data.buffer],name,{type:"audio/wav"});
  }
  const guide=wav("speech-guide.wav",[speech]);
  const channels=[];
  if(backing){
    const vol=10**(musicDb/20);
    for(let c=0;c<Math.min(backing.numberOfChannels,2);c++){
      const ch=backing.getChannelData(c);
      for(let i=0;i<length;i++)ch[i]=speech[i]+vol*ch[i];
      channels.push(ch);
    }
  }else channels.push(speech);
  const stamp=seconds=>new Date(Math.round(seconds*1000)).toISOString().slice(11,23).replace(".",",");
  // Keep section boundaries from the actual recording when a take moves on the timeline.
  const cues=rows.flatMap(t=>{
    const chars=Array.from(t.text);
    let start=0,offset=0;
    return (t.sections||[[chars.length,t.audio.duration]]).map(([end,seconds])=>{
      let line=chars.slice(offset,end).join("");
      if(t.role)line=line.replace(/\[[^\]]*\]/g," ");
      line=line.replace(/\s+/g," ").trim();
      const cue=stamp(t.at+start)+" --> "+stamp(t.at+seconds)+"\n"+line;
      offset=end;start=seconds;
      return line?cue:null;
    }).filter(Boolean);
  }).map((cue,i)=>(i+1)+"\n"+cue).join("\n\n");
  const languages=new Set(rows.map(t=>t.language));
  return {audio:wav(bed?"voice-mix.wav":"dialogue.wav",channels),stem:dialogue?guide:null,
          speech:dialogue?"dialogue":"narration",language:languages.size===1?rows[0].language:"Auto",
          cues,duration:length/rate,bed};
};

window.createVoiceStudio = function({$,state,editor,showToast,updateGenerateReady,switchMainTab}){
  const takes=[],message=$("vMessage"),info=$("vMixInfo");
  const text=$("vText"), speaker=$("vSpeaker"), profiles=$("vProfiles"), generate=$("vGenerate");
  const sample=$("vSample"), player=$("vMix"), delivery=$("vDelivery");
  const device=$("vDevice"),audition=$("vAudition");
  const engine=$("vEngine"),isRole=()=>engine.value==="roleplay";
  let lastLanguage="English";
  let clone=false,ref=null,recorder=null,health=null,busy=false,mix=null,backup=null,base=null;
  let endpoint="/api/voice";
  let generation=0,serial=0,limit=10000;
  const separator=window.createSeparation({$,state,switchMainTab,
    applyTrack(file){
      useSoundtrack({audio:file,stem:null,speech:"",language:"English",cues:"",sync:false});
    },
    useSample(file){
      mode(true);profiles.value="";reference(file,"Isolated voice");
      say("Listen to the sample, enter its exact words and confirm permission before cloning.");
      $("vReference").scrollIntoView({block:"center"});
    },
    changed(){invalidate();track();},
    onBusy(){ready();}
  });
  function say(s){message.textContent=s;}
  function warn(e){say(e.message);showToast(e.message,"err");}
  async function status(){
    try{
      endpoint="/api/voice";
      let r=await fetch(endpoint+"/status",{cache:"no-store"});
      if(!r.ok)throw Error("Restart Studio to enable voice generation.");
      health=await r.json();
      limit=health.script_limit||10000;
      if(!$("vLang").options.length){
        for(const lang of health.languages)$("vLang").add(new Option(lang,lang));
      }
      configure();
      return true;
    }catch(e){$("voiceHealth").textContent=e.message;return false;}
  }
  function ready(){
    const enabled=health?.runtime && (isRole()?health.roleplay&&(clone||health.cast?.length):clone?health.clone:health.presets);
    generate.disabled=busy||separator.busy()||!enabled||!!recorder||!text.validity.valid;
    audition.disabled=busy||separator.busy()||!enabled||!!recorder;
    separator.refresh(busy||!!recorder);
    const title=isRole()?"Lure-TTS":"Qwen3-TTS";
    $("voiceHealth").textContent=title+(busy?" · Generating…":!health?" · Checking…":
      enabled?" · Local · 0.6B":" · Model or runtime unavailable");
  }
  function menu(id,label,values){
    const el=$(id);
    el.replaceChildren(new Option(label,""),...values.map(v=>new Option("["+v+"]",v)));
    el.onchange=()=>{
      if(!el.value)return;
      const pos=text.selectionStart;
      const space=pos&&!/\s/.test(text.value[pos-1])?" ":"";
      text.setRangeText(space+"["+el.value+"] ",pos,pos,"end");
      el.value="";text.focus();updateScript();
    };
  }
  function configure(){
    const role=isRole(),lang=$("vLang");
    if(role&&!lang.disabled)lastLanguage=lang.value;
    if(role)lang.value="English";
    else if(lang.disabled)lang.value=lastLanguage;
    lang.disabled=role;
    $("vActing").hidden=!role;
    $("vCast").hidden=clone;
    $("vExample").textContent=clone?"[panicked] Wait! [gasp] Where is it? [relieved] Oh. [laugh] Here it is.":
      "[Ryan] [panicked] Wait! [gasp] Where is it? [Serena] [gentle] In your hand.";
    $("vRefHelp").textContent=role?"Use 3–12 seconds of clean English speech. Match the room and delivery you want in the scene.":
      "Use 3–30 seconds of one person speaking clearly, without music or reverb.";
    $("vTranscriptHint").textContent=role?"Required · exact words":"Optional · improves likeness";
    if(health){
      const choices=(role?health.cast:health.speakers)||[],old=speaker.value;
      speaker.replaceChildren(...choices.map(v=>new Option(v.replace("_"," "),v)));
      if(choices.includes(old))speaker.value=old;
      menu("vMood","+ Emotion",health.moods||[]);
      menu("vSound","+ Sound",health.sounds||[]);
      menu("vCast","+ Character",health.cast||[]);
    }
    device.onchange();updateScript();
  }
  engine.onchange=configure;
  function mode(on){
    clone=on;
    $("vClone").setAttribute("aria-pressed",on);
    $("vPresets").setAttribute("aria-pressed",!on);
    $("vSpeakerRow").hidden=on;
    $("vReference").hidden=!on;
    configure();
  }
  $("vClone").onclick=()=>mode(true);
  $("vPresets").onclick=()=>mode(false);
  device.onchange=()=>{
    $("vDeviceHelp").textContent={
      auto:"Auto uses the local GPU with at least 4 GiB free and can fall back to CPU.",
      gpu:"Uses the Studio computer’s NVIDIA GPU. If CUDA fails, the take stops.",
      cpu:"Leaves the GPU free. Long scripts can take much longer on CPU."
    }[device.value];
  };
  function updateScript(){
    const length=Array.from(text.value).length,over=length>limit;
    const fmt=n=>n.toLocaleString("en-US");
    $("vCount").textContent=fmt(length)+" / "+fmt(limit)+(over?" · Split into takes":"");
    $("vCount").classList.toggle("over",over);
    text.setCustomValidity(over?"Shorten this take to "+fmt(limit)+" characters.":"");
    const tagged=/\[[^\]\n]{1,100}\]/.test(text.value);
    $("vTagHint").hidden=isRole()||!tagged;
    $("vTagHint").textContent="Choose Roleplay for English emotion and sound tags. Standard Qwen may read them aloud or skip them.";
    ready();
  }
  text.oninput=updateScript;
  function reference(f,name="",transcript=""){
    if(sample.src)URL.revokeObjectURL(sample.src);
    sample.removeAttribute("src");sample.hidden=!f;
    ref=f;
    if(f)sample.src=URL.createObjectURL(f);
    $("vName").value=name;
    $("vTranscript").value=transcript;
    $("vAllowed").checked=false;
    $("vForget").disabled=!profiles.value;
  }
  async function library(method,arg){
    const db=await new Promise((resolve,reject)=>{
      const r=indexedDB.open("mvs-voices",1);
      r.onupgradeneeded=()=>r.result.createObjectStore("voices",{keyPath:"id"});
      r.onerror=()=>reject(r.error);r.onsuccess=()=>resolve(r.result);
    });
    try{
      return await new Promise((resolve,reject)=>{
        const tx=db.transaction("voices",method.startsWith("get")?"readonly":"readwrite");
        const r=tx.objectStore("voices")[method](arg);
        tx.oncomplete=()=>resolve(r.result);tx.onabort=()=>reject(tx.error);
      });
    }finally{db.close();}
  }
  async function list(id=""){
    const all=await library("getAll");
    profiles.replaceChildren(new Option("New recording",""));
    for(const v of all)profiles.add(new Option(v.name,v.id));
    profiles.value=id;
    $("vForget").disabled=!id;
  }
  profiles.onchange=async()=>{
    try{
      const v=profiles.value?await library("get",profiles.value):null;
      reference(v?.file||null,v?.name,v?.transcript);
    }catch(e){warn(e);}
  };
  $("vSave").onclick=async()=>{
    const name=$("vName").value.trim();
    if(!ref||!name||!$("vAllowed").checked)return say("Choose a sample, name it and confirm permission first.");
    try{
      const id=profiles.value||crypto.randomUUID();
      await library("put",{id,name,file:ref,transcript:$("vTranscript").value});
      await list(id);say("Voice saved in this browser.");
    }catch(e){warn(e);}
  };
  $("vForget").onclick=async()=>{
    if(!profiles.value||!confirm("Delete this saved voice from this browser?"))return;
    try{await library("delete",profiles.value);await list();reference(null);say("Saved voice removed.");}
    catch(e){warn(e);}
  };
  $("vChoose").onclick=()=>$("vFile").click();
  $("vFile").onchange=e=>{
    const f=e.target.files[0];if(!f)return;
    profiles.value="";reference(f,f.name.replace(/\.[^.]+$/,""));e.target.value="";
  };
  function stop(){if(recorder?.state==="recording")recorder.stop();}
  $("vRecord").onclick=async()=>{
    if(recorder)return stop();
    let stream;
    try{
      if(!navigator.mediaDevices?.getUserMedia||!window.MediaRecorder)throw Error("Recording unavailable here. Upload a sample instead.");
      $("vRecord").disabled=true;
      stream=await navigator.mediaDevices.getUserMedia({audio:true});
      if(state.mainTab!=="tabVoice"){stream.getTracks().forEach(t=>t.stop());return;}
      const chunks=[],r=new MediaRecorder(stream);
      r.ondataavailable=e=>chunks.push(e.data);
      const seconds=isRole()?11:29;
      const timer=setTimeout(()=>{if(r.state==="recording")r.stop();},seconds*1000);
      r.onstop=()=>{
        clearTimeout(timer);stream.getTracks().forEach(t=>t.stop());
        recorder=null;$("vRecord").textContent="Record mic";ready();
        profiles.value="";reference(new File(chunks,"recording.webm",{type:r.mimeType}));
        say("Listen to your sample and enter the words you recorded.");
      };
      sample.pause();player.pause();takes.forEach(t=>t.player.pause());
      r.start();recorder=r;ready();$("vRecord").textContent="Stop recording";
      say("Recording microphone · stops automatically after "+seconds+" seconds.");
    }catch(e){stream?.getTracks().forEach(t=>t.stop());warn(e);}
    finally{$("vRecord").disabled=false;}
  };
  window.addEventListener("pagehide",stop);
  window.addEventListener("beforeunload",e=>{
    if(busy||separator.busy()){e.preventDefault();e.returnValue=true;}
  });
  document.addEventListener("visibilitychange",()=>{if(document.hidden)stop();});
  function invalidate(){
    generation++;
    if(player.src)URL.revokeObjectURL(player.src);
    player.pause();player.removeAttribute("src");player.hidden=true;
    mix=null;info.textContent="";
    $("vDownload").hidden=$("vApply").disabled=true;
    $("vPreview").disabled=!takes.some(t=>t.use);
  }
  const gap=()=>Math.min(30,Math.max(0,+$("vGap").value||0));
  function next(){
    const used=takes.filter(t=>t.use);
    return used.length?Math.max(...used.map(t=>t.at+t.audio.duration))+gap():0;
  }
  function draw(){
    $("vEmpty").hidden=!!takes.length;
    $("vTakes").replaceChildren();
    for(const t of takes){
      const card=document.createElement("article");
      card.className="voiceTake";
      card.innerHTML='<div class="takeTop"><label><input type="checkbox"><b></b></label><a>Save WAV</a><button>Remove</button></div>'+
        '<p></p><div class="vRow"><label>Start (s) <input type="number" min="0" step="0.001"></label><button class="btn-sec">At playhead</button><small></small></div>';
      const tick=card.querySelector("input"),at=card.querySelector("input[type=number]"),link=card.querySelector("a");
      card.querySelector("b").textContent=t.name;
      card.querySelector("p").textContent=t.text;
      card.querySelector("small").textContent=t.audio.duration.toFixed(2)+" s · "+t.device;
      tick.checked=t.use;tick.onchange=()=>{t.use=tick.checked;invalidate();};
      at.value=t.at.toFixed(3);at.oninput=()=>{t.at=at.valueAsNumber;invalidate();};
      card.querySelector(".vRow button").onclick=()=>{at.value=$("audioPlayer").currentTime.toFixed(3);at.oninput();};
      link.href=t.player.src;link.download="take-"+t.id+".wav";
      card.querySelector(".takeTop button").onclick=()=>{
        t.player.pause();URL.revokeObjectURL(t.player.src);takes.splice(takes.indexOf(t),1);draw();
      };
      card.append(t.player);$("vTakes").append(card);
    }
    invalidate();
  }
  function selection(){
    const part=text.value.slice(text.selectionStart,text.selectionEnd).trim();
    if(!part||!isRole())return part;
    // Carry the scene's current speaker and mood into an isolated line reading.
    let who="",mood="";
    const cast=health.cast.map(s=>s.toLowerCase());
    for(const m of text.value.slice(0,text.selectionStart).matchAll(/\[([^\]\n]+)\]/g)){
      const tag=m[1].trim().toLowerCase();
      if(!clone&&cast.includes(tag)){who=m[0];mood="";}
      if(health.moods.includes(tag))mood=m[0];
    }
    return [who,mood,part].filter(Boolean).join(" ");
  }
  generate.onclick=()=>record(false);
  audition.onclick=()=>record(true);
  async function record(trial){
    const script=trial?selection():text.value.trim(),language=$("vLang").value,role=isRole();
    if(!script)return say(trial?"Highlight the line you want to audition in Script first.":"Write a line for this take.");
    if(clone&&(!ref||!$("vAllowed").checked))return say("Choose a reference and confirm permission.");
    if(role&&clone&&!$("vTranscript").value.trim())return say("Type the exact words in your reference recording.");
    const name=clone?$("vName").value.trim()||"Reference":speaker.value;
    const start=$("vAt").value==="time"?$("audioPlayer").currentTime:next();
    const data=new FormData();
    data.append("engine",engine.value);
    if(role)data.append("direction",$("vDirection").value);
    data.append("text",script);data.append("speaker",speaker.value);
    data.append("language",language);data.append("device",device.value);
    if(clone){data.append("reference",ref);data.append("permitted","true");data.append("transcript",$("vTranscript").value);}
    busy=true;engine.disabled=device.disabled=true;ready();
    let section=null,poll;
    const begin=Date.now(),progress=()=>{
      const stage=section?"Section "+section.current+" of "+section.total+" · "+section.device:"Loading voice";
      say(name+" · "+stage+" · "+Math.floor((Date.now()-begin)/1000)+" s");
    };
    progress();const timer=setInterval(progress,1000);
    try{
      if(!await status())throw Error("Voice service unavailable. Try again in a moment.");
      if(Array.from(script).length>limit)throw Error("Split your script into shorter takes.");
      if(!health.script_limit)throw Error("Restart Studio to enable long scripts and GPU only.");
      poll=setInterval(async()=>{
        try{
          const r=await fetch(endpoint+"/status",{cache:"no-store"});
          if(r.ok)section=(await r.json()).progress;
        }catch{} // A missed progress update should not interrupt the recording.
      },3000);
      const res=await fetch(endpoint+"/generate",{method:"POST",body:data});
      if(!res.ok){const d=await res.json();throw Error(typeof d.detail==="string"?d.detail:"Check the script and voice settings.");}
      const file=await res.blob();
      const audio=await new OfflineAudioContext(1,1,48000).decodeAudioData(await file.arrayBuffer());
      const el=new Audio(URL.createObjectURL(file));el.controls=true;
      const id=++serial;
      const sections=JSON.parse(res.headers.get("X-Voice-Sections")||"null");
      const label=trial?"Audition":role&&health.cast.some(v=>script.toLowerCase().includes("["+v.toLowerCase()+"]"))?"Roleplay scene":name;
      takes.push({id,name:id+" · "+label,role,language,text:script,sections,at:start,use:!trial,audio,player:el,device:res.headers.get("X-Voice-Device")});
      draw();$("vTakes").scrollTop=$("vTakes").scrollHeight;
      say(trial?"Audition "+id+" ready. Listen under Arrange takes. Check it to include it in the mix.":
        "Take "+id+" ready. Save the WAV or include it in a mix before refreshing.");
    }catch(e){warn(e);}
    finally{clearInterval(timer);clearInterval(poll);busy=false;engine.disabled=device.disabled=false;ready();}
  }
  $("vSequence").onclick=()=>{
    let at=0;for(const t of takes)if(t.use){t.at=at;at+=t.audio.duration+gap();}
    draw();
  };
  function track(){
    const bed=$("vBed").value!=="solo";
    $("vTrack").textContent=bed?(backing()?.name||"Add music in Create first."):"The mix ends after your last line.";
    $("vMusicRow").hidden=!bed;
    $("vDeliveryInfo").textContent=delivery.value==="dialogue"?
      "Adds a synchronized speech stem and timed dialogue. Segmented lip-sync can change shot lengths.":
      "Keeps speech off camera. The narration is included in your final soundtrack.";
  }
  $("vBed").onchange=delivery.onchange=()=>{invalidate();track();};
  function backing(){
    return $("vBed").value==="separated"?separator.background():$("vBed").value==="mix"?base:null;
  }
  $("vMusic").oninput=()=>{$("vLevel").textContent=$("vMusic").value+" dB";invalidate();};
  $("vPreview").onclick=async()=>{
    const bed=backing();
    if(!bed&&$("vBed").value!=="solo")return info.textContent="Choose a backing track or select Voice only.";
    invalidate();const id=generation;
    info.textContent="Mixing at 48 kHz…";$("vPreview").disabled=true;
    try{
      const result=await window.voiceMix({takes,bed,musicDb:Number($("vMusic").value),dialogue:delivery.value==="dialogue"});
      if(id!==generation)return;
      mix=result;player.src=URL.createObjectURL(mix.audio);player.hidden=false;
      $("vDownload").href=player.src;$("vDownload").download=mix.audio.name;
      $("vDownload").hidden=$("vApply").disabled=false;
      info.textContent=mix.duration.toFixed(2)+" s · Replaces the active soundtrack and lyrics in Create. You can restore them here."+
        (endpoint.startsWith("http")?" Save your project and wait for the active render to finish before submitting a voice video.":"");
    }catch(e){info.textContent=e.message;}
    finally{if(id===generation)$("vPreview").disabled=false;}
  };
  function apply(data,preserve){
    state.audio=data.audio;state.vocalStem=data.stem;state.speech=data.speech;state.speechLanguage=data.language;
    if(preserve)editor.director.keepTiming(data.audio);
    $("lyricsNotes").value=data.cues;
    $("syncVocals").checked=data.sync??!!data.stem;
    editor.cuts.showStem();updateGenerateReady();
    switchMainTab("tabCreate");
  }
  function useSoundtrack(result){
    backup??={audio:state.audio,stem:state.vocalStem,speech:state.speech,language:state.speechLanguage,
      cues:$("lyricsNotes").value,sync:$("syncVocals").checked,direction:editor.director.config()};
    backup.applied=result.audio;
    $("vUndo").hidden=false;
    const preserve=!!result.bed&&result.bed===backup.audio;
    if(preserve)editor.director.reset(backup.direction);
    apply(result,preserve);
    showToast("Soundtrack applied. Save the project to keep your mix.","ok");
  }
  $("vApply").onclick=()=>{if(mix)useSoundtrack(mix);};
  $("vUndo").onclick=()=>{
    if(!backup||backup.applied!==state.audio)return;
    const old=backup;backup=null;$("vUndo").hidden=true;
    editor.director.reset(old.direction);
    apply(old,true);
  };
  function open(){
    if(backup && backup.applied!==state.audio){backup=null;$("vUndo").hidden=true;}
    const original=backup?backup.audio:state.audio;
    if(base!==original){base=original;invalidate();}
    separator.refresh(busy||!!recorder);device.onchange();track();status();
  }
  function leave(){stop();separator.pause();sample.pause();player.pause();takes.forEach(t=>t.player.pause());}
  list().catch(warn);
  return {open,leave};
};
