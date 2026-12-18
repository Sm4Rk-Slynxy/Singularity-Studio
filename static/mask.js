"use strict";
// The visible paint layer has the same coordinate system as the source preview.
window.createMaskPainter=function($,changed){
  const dlg=$("imMaskDialog"),surface=$("imMaskSurface"),view=$("imMaskViewport");
  const base=$("imMaskBase"),canvas=$("imMaskCanvas"),zoom=$("imZoom");
  const photo=base.getContext("2d",{willReadFrequently:true});
  const ctx=canvas.getContext("2d",{willReadFrequently:true});
  const history=[];
  let brush="paint",pointer=null,previous=null,saved=null,blob=null;
  function reset(){
    saved=blob=null;
    history.length=0;
    base.width=canvas.width=1;
    $("imMaskStatus").textContent="No area selected";
    $("imPaint").textContent="Paint selection";
  }
  function fit(){
    if(!dlg.open)return;
    const scale=Math.min(view.clientWidth/canvas.width,view.clientHeight/canvas.height)*Number(zoom.value);
    surface.style.width=Math.floor(canvas.width*scale)+"px";
    surface.style.height=Math.floor(canvas.height*scale)+"px";
  }
  function open(img){
    const scale=Math.min(1,2048/Math.max(img.naturalWidth,img.naturalHeight));
    base.width=canvas.width=Math.round(img.naturalWidth*scale);
    base.height=canvas.height=Math.round(img.naturalHeight*scale);
    photo.drawImage(img,0,0,base.width,base.height);
    if(saved)ctx.putImageData(saved,0,0);
    history.length=0;
    $("imUndoMask").disabled=true;
    $("imMaskApply").disabled=false;
    $("imPaintHint").textContent="Only the turquoise area will change. Zoom and scroll to refine edges.";
    zoom.value="1";
    dlg.showModal();
    fit();
    view.scrollTop=view.scrollLeft=0;
  }
  function snapshot(){
    if(history.length>=6)history.shift();
    history.push(ctx.getImageData(0,0,canvas.width,canvas.height));
    $("imUndoMask").disabled=false;
  }
  function point(e){
    const rect=canvas.getBoundingClientRect();
    return [(e.clientX-rect.left)*canvas.width/rect.width,(e.clientY-rect.top)*canvas.height/rect.height];
  }
  function draw(p){
    ctx.globalCompositeOperation=brush==="erase"?"destination-out":"source-over";
    ctx.lineWidth=Math.min(canvas.width,canvas.height)*Number($("imBrush").value)/1000;
    ctx.strokeStyle=ctx.fillStyle="#19f0de";
    ctx.lineCap="round";
    ctx.beginPath();
    if(previous){
      ctx.moveTo(...previous);ctx.lineTo(...p);ctx.stroke();
    }else{
      ctx.arc(...p,ctx.lineWidth/2,0,Math.PI*2);ctx.fill();
    }
    previous=p;
  }
  function flood([x,y]){
    const w=base.width,h=base.height,n=w*h;
    const rgb=photo.getImageData(0,0,w,h).data,paint=ctx.getImageData(0,0,w,h);
    const queue=new Int32Array(n),seen=new Uint8Array(n);
    const first=Math.floor(y)*w+Math.floor(x),origin=first*4;
    const tol=Number($("imTolerance").value);
    let head=0,tail=0;
    function add(i){
      if(seen[i])return;
      seen[i]=1;
      for(let k=0;k<3;k++)if(Math.abs(rgb[4*i+k]-rgb[origin+k])>tol)return;
      queue[tail++]=i;
    }
    add(first);
    while(head<tail){
      const i=queue[head++],j=i*4;
      paint.data[j]=25;paint.data[j+1]=240;paint.data[j+2]=222;paint.data[j+3]=255;
      if(i%w)add(i-1);
      if(i%w!==w-1)add(i+1);
      if(i>=w)add(i-w);
      if(i+w<n)add(i+w);
    }
    ctx.putImageData(paint,0,0);
  }
  canvas.onpointerdown=e=>{
    if(pointer!==null||e.button!==0)return;
    snapshot();
    if(brush==="wand"){flood(point(e));return;}
    pointer=e.pointerId;canvas.setPointerCapture(pointer);previous=null;draw(point(e));
  };
  canvas.onpointermove=e=>{if(pointer===e.pointerId)draw(point(e));};
  canvas.onlostpointercapture=()=>{pointer=null;previous=null;};
  const buttons=dlg.querySelectorAll("[data-brush]");
  for(const b of buttons)b.onclick=()=>{
    brush=b.dataset.brush;
    for(const t of buttons)t.setAttribute("aria-pressed",t===b);
    $("imBrushRow").hidden=brush==="wand";$("imToleranceRow").hidden=brush!=="wand";
    $("imPaintHint").textContent=brush==="wand"?"Click to select connected pixels of similar color. Undo and lower tolerance if the selection spreads.":
      brush==="erase"?"Erase turquoise paint to protect details.":"Drag to add to the turquoise selection.";
  };
  $("imUndoMask").onclick=()=>{
    if(history.length)ctx.putImageData(history.pop(),0,0);
    $("imUndoMask").disabled=!history.length;
  };
  $("imClearMask").onclick=()=>{snapshot();ctx.clearRect(0,0,canvas.width,canvas.height);};
  $("imMaskCancel").onclick=()=>dlg.close();
  $("imMaskApply").onclick=async()=>{
    const image=ctx.getImageData(0,0,canvas.width,canvas.height);
    const out=document.createElement("canvas");
    out.width=canvas.width;out.height=canvas.height;
    const dest=out.getContext("2d"),pixels=dest.createImageData(out.width,out.height);
    let count=0;
    for(let i=0;i<pixels.data.length;i+=4){
      const a=image.data[i+3];
      pixels.data[i]=pixels.data[i+1]=pixels.data[i+2]=a;
      pixels.data[i+3]=255;
      if(a)count++;
    }
    if(!count||count===out.width*out.height){
      $("imPaintHint").textContent=count?"Leave some area unpainted.":"Paint an area first.";return;
    }
    dest.putImageData(pixels,0,0);
    $("imMaskApply").disabled=true;
    const png=await new Promise(resolve=>out.toBlob(resolve,"image/png"));
    if(!dlg.open)return;
    $("imMaskApply").disabled=false;
    if(!png){$("imPaintHint").textContent="Could not save the mask. Try a smaller source.";return;}
    blob=png;saved=image;
    $("imMaskStatus").textContent=(100*count/(out.width*out.height)).toFixed(1)+"% selected";
    $("imPaint").textContent="Refine selection";
    dlg.close();changed();
  };
  dlg.onclose=()=>{history.length=0;pointer=null;};
  zoom.onchange=fit;
  window.addEventListener("resize",fit);
  reset();
  return {open,reset,file:()=>blob};
};
