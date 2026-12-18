"use strict";
window.faceReviewText=flag=>({
  drift:"Possible face drift. Compare with the master and try a smaller change.",
  similar:"Face looks similar. Check hair, expression and wardrobe.",
  manual:"Check manually. A single clear face was not visible in both images.",
  unavailable:"Face check unavailable. Compare with the master manually."
})[flag]||"";
// Stills belong to a saved plan. A draft never becomes an incoming guide by itself.
window.createStillReview = function({$,state,showToast,pollActiveJob,direction,onReview}) {
  const dialog=$("stillCompare"), scope=$("stillScope");
  const entry=(job,c)=>job.board_stills?.[c.idx]||{};
  const url=(job,file)=>"/api/jobs/"+job.job_id+"/files/inputs/"+encodeURIComponent(file);
  const eligible=c=>!c.pin_start && !!c.story_beat?.trim();
  let busy=null, stop=false, status="";

  function missing(job) {
    let last=-Infinity;
    return job.timeline.filter(c=>{
      const saved=entry(job,c);
      const start=c.start_source!=="prev_lastframe";
      const target=start || scope.value==="all" || (scope.value==="anchors" && c.idx-last>=3);
      if(start || saved.approved || saved.draft || (target && eligible(c)))last=c.idx;
      return target && eligible(c) && !saved.approved && !saved.draft;
    });
  }
  function render(job) {
    const here=busy===job.job_id;
    if(busy && !here)stop=true;
    $("stillTools").hidden=job.status!=="awaiting_approval";
    $("startRenderBtn").disabled=here;
    $("imJobs").disabled=!!busy;
    $("imBoardEngine").disabled=!!busy;
    for(const id of ["imStrict","imCrop","stillStrict","stillCrop"])$(id).disabled=!!busy;
    onReview(job);
    if($("stillTools").hidden)return;
    const count=missing(job).length;
    $("stillEngine").value=direction()?.engine||"clean";
    $("stillEngine").disabled=!!busy;
    const selected=job.timeline.filter(c=>entry(job,c).approved).length;
    $("stillHint").textContent=(job.character_refs?.length?
      "Each still uses the original character references. ":
      "Using scene photos only. For a consistent face, add a primary reference in Create before planning. ")+
      "Use Timed guides to place up to three images inside a shot. These leave the planned start and end intact.";
    const guides=job.timeline.reduce((n,c)=>n+(entry(job,c).guides?.length||0),0);
    $("stillStatus").textContent=here?status:selected+" starts · "+guides+" timed guides · "+
      job.timeline.filter(c=>entry(job,c).draft).length+" drafts · Unselected shots keep their planned starts.";
    $("makeStills").textContent="Make "+count+(count===1?" still":" stills");
    $("makeStills").disabled=!!busy||!count;
    scope.disabled=!!busy;
    $("stopStills").hidden=!here||stop;
    $("imBatch").textContent=$("makeStills").textContent;
    $("imBatch").disabled=$("makeStills").disabled;
    $("imProgress").textContent=$("stillStatus").textContent;
    $("imStop").hidden=$("stopStills").hidden;
    $("imScope").disabled=!!busy;
    document.querySelectorAll("#clipGrid .stillActions button, #stillChoices button").forEach(b=>b.disabled=!!busy);
  }
  scope.onchange=()=>render(state.activeJob);
  $("makeStills").onclick=()=>make(state.activeJob,missing(state.activeJob));
  $("stopStills").onclick=()=>{
    stop=true;
    status="Stopping after the current still…";
    render(state.activeJob);
  };
  $("closeStill").onclick=()=>dialog.close();

  async function request(job,c,selection,options) {
    const endpoint="/api/jobs/"+job.job_id+"/clips/"+c.idx+"/still";
    const res=await fetch(endpoint+(selection?"/selection":""),{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(selection||options||null)
    });
    const data=await res.json();
    if(!res.ok)throw Error(res.status===404?"Restart Studio to load storyboard stills.":data.detail||"Could not save still.");
  }
  async function make(job,shots) {
    if(busy||!shots.length)return;
    if(shots.length>1 && !confirm("Generate "+shots.length+" stills sequentially on ComfyUI? You can stop after any still. Video rendering stays paused."))return;
    busy=job.job_id;
    const options=direction();
    const rejected=[];
    stop=false;
    try{
      for(const [i,c] of shots.entries()){
        if(stop || state.activeJobId!==job.job_id)break;
        status="Making shot "+c.idx+" · "+(i+1)+" of "+shots.length+" · Review each draft before using it.";
        render(state.activeJob);
        try{await request(job,c,null,options);}
        catch(e){
          if(shots.length===1||!e.message.startsWith("Strict identity rejected"))throw e;
          rejected.push(c.idx);continue;
        }
        if(state.activeJobId===job.job_id)await pollActiveJob();
      }
    }catch(e){showToast(e.message,"err");}
    finally{
      busy=null;
      if(state.activeJob)render(state.activeJob);
      if(rejected.length){
        const msg="Strict identity rejected shots "+rejected.join(", ")+". Prior selections kept.";
        $("imProgress").textContent=$("stillStatus").textContent=msg;
        showToast(msg,"err");
      }
    }
  }
  async function select(job,c,action,file,bridge=false){
    if(busy)return;
    const drift=action==="use"&&entry(job,c).draft?.face_review==="drift";
    if(action==="use"&&$("stillStrict").checked&&job.character_refs?.length&&!c.cutaway&&entry(job,c).draft?.face_review!=="similar"){
      $("stillFaceReview").hidden=false;
      $("stillFaceReview").textContent="Strict identity requires a verified face. Try another take or review with strict mode off.";
      return;
    }
    if(drift&&!confirm("The face may have changed. Approve this keyframe anyway?"))return;
    busy=job.job_id;
    stop=true;
    status="Saving your choice…";
    dialog.close();
    render(job);
    try{
      await request(job,c,{action,file,bridge,accept_drift:drift,strict:$("stillStrict").checked});
    }catch(e){showToast(e.message,"err");}
    finally{
      busy=null;
      await pollActiveJob();
      if(state.activeJob)render(state.activeJob);
    }
  }
  function button(parent,text,click,primary=false){
    const b=document.createElement("button");
    b.type="button";
    b.className="btn-sec"+(primary?" chooseStill":"");
    b.textContent=text;
    b.onclick=click;
    b.disabled=!!busy;
    parent.append(b);
  }
  const guideDialog=$("guideEditor"),source=$("guideSource"),time=$("guideTime");
  $("closeGuides").onclick=()=>guideDialog.close();
  function editGuides(job,c){
    const {draft,guides=[]}=entry(job,c);
    const list=$("guideList"),msg=$("guideMessage");
    $("guideTitle").textContent="Shot "+c.idx+" · Timed guides ("+guides.length+"/3)";
    $("guideHelp").textContent="This shot lasts "+(c.visible_frames/24).toFixed(2)+" s. Times start at the visible cut and snap to 24 fps. H3 approximates each pose.";
    list.replaceChildren();
    async function save(action,file,frame){
      if(busy||state.activeJobId!==job.job_id)return;
      const drift=action==="guide"&&draft?.file===file&&draft.face_review==="drift";
      if(drift&&!confirm("The face may have changed. Use this image anyway?"))return;
      busy=job.job_id;
      msg.textContent="Saving guide…";
      render(job);
      try{
        await request(job,c,{action,file,frame,strict:$("stillStrict").checked,accept_drift:drift});
        await pollActiveJob();
        guideDialog.close();
      }catch(e){msg.textContent=e.message;}
      finally{busy=null;if(state.activeJob)render(state.activeJob);}
    }
    for(const g of guides){
      const row=document.createElement("div"),img=document.createElement("img"),label=document.createElement("span");
      img.src=url(job,g.file);img.alt="Guide at frame "+g.frame;
      label.textContent=(g.frame/24).toFixed(3)+" s · Frame "+g.frame;
      row.append(img,label);
      button(row,"Remove",()=>save("remove_guide",g.file,g.frame));
      list.append(row);
    }
    source.replaceChildren();
    if(draft)source.add(new Option("Reviewed draft",draft.file));
    (job.input_images||[]).forEach((file,i)=>source.add(new Option("Scene "+(i+1),file)));
    $("guideForm").hidden=!source.length||guides.length>=3||c.visible_frames<3;
    const update=()=>{
      const chosen=draft&&source.value===draft.file;
      if(source.value)$("guidePreview").src=url(job,source.value);
      msg.textContent=guides.length>=3?"Remove a guide to change its image or time.":
        c.visible_frames<3?"This shot is too short for an interior guide.":
        !source.length?"Make a storyboard still first, then return to this shot.":
        chosen?(window.faceReviewText(draft.face_review)||"Compare the draft with the original before using it.") :
        "This scene comes from Create. Strict identity checks the face against your primary reference.";
    };
    source.onchange=update;update();
    const end=c.visible_frames-1;
    const marks=[0,...guides.map(g=>g.frame),end];
    let best=0,frame=1;
    for(let i=1;i<marks.length;i++){
      const width=marks[i]-marks[i-1];
      if(width>best){best=width;frame=marks[i-1]+Math.floor(width/2);}
    }
    time.max=((end-1)/24).toFixed(3);
    time.value=(frame/24).toFixed(3);
    $("addGuide").onclick=()=>{
      const at=Math.round(time.valueAsNumber*24);
      if(!Number.isInteger(at)||at<=0||at>=end||guides.some(g=>g.frame===at)){
        msg.textContent="Choose an unused time between the first and last frames.";return;
      }
      save("guide",source.value,at);
    };
    guideDialog.showModal();
  }
  function compare(job,c){
    const {draft,approved}=entry(job,c);
    const face=job.character_refs?.[(c.reference_plan?.primary||1)-1];
    const still=draft||approved;
    $("stillTitle").textContent="Shot "+c.idx+" · Check face, outfit and framing";
    $("stillFace").src=url(job,face||job.input_images[c.image_index]);
    $("stillSource").textContent=face?"Original character reference":"Original scene";
    $("stillPreview").src=url(job,still.file);
    $("stillCaption").textContent=(draft?"New draft":"Selected start")+" · "+
      (({image:"H3 Image",moss:"MOSS Image",realism:"MOSS Realism BF16"})[still.engine] || "H3 Clean")+
      (still.face_crop?" · Face close-up used":"");
    $("stillAction").textContent=c.story_beat;
    const note=$("stillFaceReview");
    note.textContent=window.faceReviewText(still.face_review);
    note.hidden=!note.textContent;
    note.dataset.flag=still.face_review||"";
    const choices=$("stillChoices");
    choices.replaceChildren();
    const link=document.createElement("a");
    link.href=url(job,still.file);
    link.download=still.file;
    link.textContent="Save PNG";
    choices.append(link);
    if(draft){
      if((entry(job,c).guides?.length||0)<3)
        button(choices,"Use inside shot",()=>{dialog.close();editGuides(job,c);});
      const prev=job.timeline.find(x=>x.idx===c.idx-1);
      if(prev&&!prev.pin_end&&prev.end_image==null)
        button(choices,"Use as start + previous end",()=>select(job,c,"use",draft.file,true));
      button(choices,approved?"Keep prior selection":"Discard draft",()=>select(job,c,"discard",draft.file));
      button(choices,c.start_source==="prev_lastframe"?"Use still · break chain":"Use as start",
             ()=>select(job,c,"use",draft.file),true);
    }else{
      button(choices,"Restore planned start",()=>select(job,c,"restore",approved.file));
    }
    dialog.showModal();
  }
  function card(job,c,card,img){
    const {draft,approved,guides=[]}=entry(job,c);
    const actions=document.createElement("div");
    actions.className="stillActions";
    button(actions,"Timed guides · "+guides.length+"/3",()=>editGuides(job,c));
    const label=document.createElement("div");
    label.className="stillLabel";
    if(!eligible(c)){
      label.textContent=c.pin_start?"Start pinned":"Add a shot action to make a still";
      card.append(label,actions);
      return;
    }
    if(draft||approved){
      img.src=url(job,(draft||approved).file);
      img.alt=img.title="Compare shot "+c.idx+" with the original reference";
      img.style.cursor="zoom-in";
      img.onclick=()=>compare(job,c);
      card.classList.toggle("stillApproved",!!approved);
      label.textContent=draft?(approved?"New draft · previous selection kept":"Draft · awaiting review"):
        (approved.bridge?"✓ Start + previous end":"✓ Selected start");
      if((draft||approved).face_review==="drift"){
        label.textContent+=" · Check face";
        label.dataset.flag="drift";
      }
      card.append(label);
      button(actions,draft?"Review draft":"Review start",img.onclick,true);
    }
    button(actions,draft||approved?"Try again":"Make still",()=>make(job,[c]));
    card.append(actions);
  }
  return {render,card};
};
