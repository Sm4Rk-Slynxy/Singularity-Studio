(() => {
  "use strict";

  let editor, voiceStudio, imageStudio;
  const state = {
    mainTab: "tabCreate",
    galTab: "galVideosPane",
    galStatusFilter: "all",
    galImgFilter: "all",
    galCompact: false,
    images: [],
    charRefs: [],
    motionRefVideo: null,
    controlVideo: null,
    audio: null,
    activeJobId: null,
    activeJob: null,
    editingClipIdx: null,
    pollTimer: null,
    jobsList: [],
    galleryAssets: { previs: [], images: [] },
    filteredGalleryJobs: [],
    lightboxIndex: -1,
    lightboxShowingSheet: false,
    loras: [],
    availableLoras: [],
    availableModels: [],
    availablePatches: [],
    stageImages: [],
    blenderChars: [],
    mustardPoses: [],
    selectedCharId: "",
    charSheetResult: null,
    previsResult: null,
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(msg, kind = "info", timeoutMs = 4200) {
    const stack = $("toastStack");
    if (!stack) return;
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s";
      setTimeout(() => el.remove(), 260);
    }, timeoutMs);
  }

  function formatEta(sec) {
    if (sec == null) return "";
    const s = Math.max(0, Math.round(sec));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return m > 0 ? `ETA ~${m}m ${r}s` : `ETA ~${r}s`;
  }

  function formatDuration(sec) {
    if (sec == null || !Number.isFinite(Number(sec))) return "--";
    const s = Math.round(Number(sec));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${m}:${String(r).padStart(2, "0")}`;
  }

  async function urlToFile(url, filename, fallbackMime) {
    const resp = await fetch(url);
    if (!resp.ok) throw Error("Could not load " + filename);
    const blob = await resp.blob();
    return new File([blob], filename, { type: blob.type || fallbackMime });
  }

  // ==================== NAVIGATION TABS ====================
  function switchMainTab(tabId) {
    if (!$(tabId)) return;
    if (state.mainTab === "tabVoice" && tabId !== "tabVoice") voiceStudio?.leave();
    if (tabId === "tabVoice" && state.mainTab !== tabId) voiceStudio?.open();
    if (tabId === "tabImages" && state.mainTab !== tabId) imageStudio?.open();
    if (state.mainTab !== tabId) window.scrollTo(0, 0);
    if (tabId !== "tabCreate") $("audioPlayer").pause();
    state.mainTab = tabId;
    document.querySelectorAll(".main-tab-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mainTab === tabId);
    });
    document.querySelectorAll(".main-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === tabId);
    });
    window.location.hash = tabId.replace("tab", "").toLowerCase();
    if (tabId === "tabGallery") {
      refreshGalleryVault();
    } else if (tabId === "tabProduction") {
      loadJobsList(false);
    }
  }

  document.querySelectorAll(".main-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchMainTab(btn.dataset.mainTab));
  });

  $("brandHomeBtn").onclick = () => switchMainTab("tabCreate");
  $("jumpTo3dStudioBtn").onclick = () => switchMainTab("tabStudio3d");
  $("quickPrevisLinkBtn").onclick = () => {
    switchMainTab("tabStudio3d");
    $("tabPrevis").click();
  };
  $("openEngineFromCreateBtn").onclick = () => switchMainTab("tabEngine");
  $("blenderStatusPill").onclick = () => switchMainTab("tabStudio3d");
  $("comfyStatusPill").onclick = () => switchMainTab("tabEngine");
  $("activeJobPill").onclick = () => switchMainTab("tabProduction");
  $("prodGoCreateBtn").onclick = () => switchMainTab("tabCreate");
  $("prodGoGalleryBtn").onclick = () => switchMainTab("tabGallery");
  $("studio3dToCreateBtn").onclick = () => switchMainTab("tabCreate");

  function switchGalleryTab(paneId) {
    state.galTab = paneId;
    document.querySelectorAll("[data-gal-tab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.galTab === paneId);
    });
    document.querySelectorAll(".gal-pane").forEach((pane) => {
      pane.style.display = pane.id === paneId ? "block" : "none";
    });
  }
  document.querySelectorAll("[data-gal-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchGalleryTab(btn.dataset.galTab));
  });

  // ==================== ENGINE SUMMARY & STATUS ====================
  const ref2vAdapter = "minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors";
  const baseH3 = "minimax_h3_ref2va_pruned_int8_convrot.safetensors";
  const turboSelected = () => $("sampling").value === "ref2v_4step";
  const piSelected = () => $("sampling").value === "pi_h3_4step";
  let cinemaStatus;
  async function readCinema(url){
    const r=await fetch("/api/comfy/cinema?url="+encodeURIComponent(url),{cache:"no-store"});
    if(!r.ok)throw Error("Check the Studio server and restart it if necessary.");
    return r.json();
  }
  function missingCinema(c,options,guides=false){
    return [...(options.sampling==="pi_h3_4step"?c.pi:[]),...(options.steppe?c.steppe:[]),
      ...(guides&&!c.guides?["MiniMaxH3AddGuide"]:[])];
  }
  async function cinemaReady(url,options,guides=false){
    if(options.sampling!=="pi_h3_4step"&&!options.steppe&&!guides)return true;
    try{
      const missing=missingCinema(await readCinema(url),options,guides);
      if(!missing.length)return true;
      showToast("ComfyUI needs "+missing.join(", ")+". Check the H3 transfer folder.","err");
    }catch(e){showToast(e.message,"err");}
    return false;
  }
  const stepAdapter = name => /[48][_-]?step/i.test(name);
  function renderCheckpoint() {
    if(piSelected())return "minimax_h3_fl2va_pruned_int8_convrot.safetensors";
    const model = $("unetModel").value;
    return turboSelected() && (!model || stepAdapter(model)) ? baseH3 : model;
  }
  $("sampling").onchange = updateEngineSummaryChips;
  $("steppe").onchange = updateEngineSummaryChips;
  $("engineSampling").onchange = () => {
    $("sampling").value = $("engineSampling").value;
    $("sampling").dispatchEvent(new Event("input"));
    updateEngineSummaryChips();
  };
  function updateEngineSummaryChips() {
    const unet = renderCheckpoint() || "H3";
    const turbo = turboSelected();
    const pi=piSelected(),steppe=$("steppe").checked;
    $("engineSampling").value = $("sampling").value;
    $("upscaleMode").parentElement.hidden=steppe;
    $("steppeHint").hidden=!steppe;
    $("samplingInfo").textContent=(pi&&!steppe?"DWD":"Standard FP16")+" · 0.44 MP"+(steppe?" → 2×":"");
    $("cinemaStatus").hidden=!pi&&!steppe;
    const cap=cinemaStatus?.url===$("comfyUrl").value.trim()?cinemaStatus:null;
    const missing=cap?missingCinema(cap,{sampling:$("sampling").value,steppe}):[];
    $("cinemaStatus").textContent=!cap?"Check availability in AI Engine.":missing.length?
      "Missing on ComfyUI · "+missing.join(", "):"Ready on ComfyUI";
    $("samplingNote").textContent = pi
      ? "Uses FL2VA with its own adapter. Reference shots are experimental. A grid failure triggers one Clean retry."
      : turbo
      ? "Ref2V v0.1 loads automatically at 1.0. A grid failure triggers one Clean 8-step retry." +
        (unet !== $("unetModel").value ? " This project uses " + unet.replace(/\.safetensors$/i,"") + " for Turbo." : "")
      : "Every frame is checked for grid artifacts. Two failed checks stop the render.";
    $("stepAdapterNote").hidden = !turbo&&!pi;
    $("stepAdapterNote").textContent = pi?"pi-H3 uses FL2VA and its 1.5 adapter. Other LoRAs are skipped for this project.":"Automatic · " + ref2vAdapter + " at 1.0. Using " + unet +
      ". Checked creative LoRAs stay active. The template and other step adapters are skipped.";
    $("summaryPerfChip").textContent = (pi?"pi-H3 1.5 · 4 steps":turbo ? "Ref2V Turbo · FP16 · 4 steps" : "Clean · FP16 · 8 steps")+(steppe?" · Steppe 2×":"");
    const shortUnet = unet.replace(/\.safetensors$/i, "");
    $("summaryUnetChip").textContent = `UNET: ${shortUnet}`;
    const cf = $("chainFrames")?.value === "1" ? "1f Chain" : "5f Momentum";
    const bind = $("refBindingStrength")?.value || "1.25";
    $("summaryChainChip").textContent = `${cf} · TARA ${bind} when available`;
    Array.from($("loraList").children).forEach((row,i) => {
      const skipped = pi||(turbo && stepAdapter(state.loras[i]?.lora));
      row.style.opacity = skipped ? ".5" : "";
      row.title = skipped ? "Managed by the four-step preset" : "";
    });
    const activeLoras = pi?1:state.loras.filter(x => x.on && x.lora && !(turbo && stepAdapter(x.lora))).length + Number(turbo);
    $("loraCountText").textContent = activeLoras + " active · " + (state.availableLoras.length || "?") + " available on ComfyUI";
    $("summaryLorasChip").textContent = `${activeLoras} LoRA(s)`;
    const mode = $("promptAiMode")?.value || "comfy_vlm";
    $("summaryAiChip").textContent = mode === "openai_vlm" ? "Local Network AI" : mode === "off" ? "Template Prompt" : "Comfy Qwen3-VL";
  }

  function updateBlenderLibSummary() {
    const el = $("blenderLibSummary");
    if (!el) return;
    const cCount = state.blenderChars.length;
    const pCount = state.mustardPoses.length;
    const stagedParts = [];
    if (state.charRefs.length) stagedParts.push(`${state.charRefs.length} Char Ref(s)`);
    if (state.images.length) stagedParts.push(`${state.images.length} Picture(s)`);
    if (state.motionRefVideo) stagedParts.push(`Motion Ref ✓`);
    if (state.controlVideo) stagedParts.push(`Control Pass ✓`);
    const stagedStr = stagedParts.length ? stagedParts.join(" · ") : "Nothing staged yet";
    el.textContent = `${stagedStr}  |  Library: ${cCount} 3D Characters · ${pCount} Poses`;
  }

  async function refreshComfyStatus() {
    const url = $("comfyUrl").value.trim();
    try {
      const res = await fetch(`/api/comfy/status?url=${encodeURIComponent(url)}`);
      const d = await res.json();
      if (!d.online) throw Error("Offline");
      $("comfyDot").className = "dot ok";
      const queue = d.queue_running + " running · " + d.queue_pending + " waiting";
      $("comfyStatusPill").title = url + " · " + queue + " · Open AI Engine";
      $("queueStatus").textContent = "ComfyUI queue · " + queue;
      const gpu = (d.gpu || "GPU").replace("cuda:0 ", "").replace(" : native", "");
      const shortGpu = gpu.replace(/^NVIDIA\s+GeForce\s+/i, "");
      const gpuLabel = document.createElement("span");
      gpuLabel.className = "gpuName";
      gpuLabel.textContent = shortGpu + " · ";
      const memory = [d.vram_free_gb, d.vram_total_gb].join("/") + " GB";
      $("comfyText").replaceChildren(gpuLabel, memory);
      $("comfyStatusPill").title = shortGpu + " · " + memory + " free · " + queue + " · " + url;
      $("engineGpuKpi").textContent = `${gpu} (${d.vram_free_gb}/${d.vram_total_gb} GB Free)`;
    } catch {
      $("comfyStatusPill").title = url + " · Open AI Engine";
      $("queueStatus").textContent = "Offline · Draft export still available";
      $("comfyDot").className = "dot err";
      $("comfyText").textContent = "ComfyUI offline";
      $("engineGpuKpi").textContent = "Unreachable";
    }
  }

  async function refreshBlenderStatus() {
    try {
      const res = await fetch("/api/blender/status");
      const d = await res.json();
      if (d.available) {
        $("blenderDot").className = "dot ok";
        $("blenderText").textContent = d.version || "Blender Ready";
      } else {
        $("blenderDot").className = "dot err";
        $("blenderText").textContent = "Blender Missing";
      }
    } catch {
      $("blenderDot").className = "dot err";
      $("blenderText").textContent = "Blender Error";
    }
  }

  // ==================== CREATE TAB: INPUTS & DROPZONES ====================
  function updateGenerateReady() {
    const ok = (state.images.length > 0 || state.charRefs.length > 0) && state.audio !== null;
    $("generateBtn").disabled = !ok || !!state.submitting;
    editor?.refresh();
    if (!ok) {
      $("readyHint").textContent = "Drop at least 1 picture (or character ref) + 1 song to start.";
    } else {
      const parts = [];
      if (state.charRefs.length) parts.push(`${state.charRefs.length} char ref(s)`);
      if (state.images.length) parts.push(`${state.images.length} picture(s)`);
      if (state.motionRefVideo) parts.push("Motion Ref");
      if (state.controlVideo && $("funControlPatch").value) parts.push("ControlNet");
      $("readyHint").textContent = `Ready: ${parts.join(" + ")} + ${state.audio.name}`;
    }
    updateBlenderLibSummary();
  }

  function renderCharRefThumbs() {
    editor?.references();
  }

  function renderThumbs() {
    editor?.scenes();
  }

  function setAudioFile(file) {
    if (state.speech && state.audio!==file) {
      state.speech="";
      state.speechLanguage="English";
      $("lyricsNotes").value="";
      $("syncVocals").checked=false;
    }
    if(state.vocalStem && state.audio!==file){
      state.vocalStem=null;
      editor.cuts.showStem();
      showToast("Track changed. Add the matching vocal stem in Direction.");
    }
    state.audio = file;
    updateGenerateReady();
  }

  function setupDrop(zoneId, inputId, onFiles) {
    const zone = $(zoneId);
    const inp = $(inputId);
    zone.onclick = () => inp.click();
    zone.onkeydown = e => {
      if (e.target === zone && ["Enter", " "].includes(e.key)) {
        e.preventDefault();
        inp.click();
      }
    };
    inp.onchange = () => { onFiles(Array.from(inp.files)); inp.value = ""; };
    zone.ondragover = (e) => { e.preventDefault(); zone.classList.add("dragover"); };
    zone.ondragleave = () => zone.classList.remove("dragover");
    zone.ondrop = (e) => {
      e.preventDefault();
      zone.classList.remove("dragover");
      onFiles(Array.from(e.dataTransfer.files));
    };
  }

  setupDrop("charRefDrop", "charRefInput", (files) => {
    const imgs = files.filter((f) => f.type.startsWith("image/") || /\.(png|jpe?g|webp|bmp)$/i.test(f.name));
    if (state.charRefs.length + imgs.length > 4) showToast("Up to four references fit in a project.");
    for (const f of imgs) {
      if (state.charRefs.length < 4) state.charRefs.push(f);
    }
    renderCharRefThumbs();
    updateGenerateReady();
  });

  setupDrop("imgDrop", "imgInput", (files) => {
    const imgs = files.filter((f) => f.type.startsWith("image/") || /\.(png|jpe?g|webp|bmp)$/i.test(f.name));
    state.images.push(...imgs);
    renderThumbs();
    updateGenerateReady();
  });

  setupDrop("audioDrop", "audioInput", (files) => {
    const aud = files.find((f) => f.type.startsWith("audio/") || /\.(mp3|wav|flac|m4a|ogg|aac)$/i.test(f.name));
    if (aud) setAudioFile(aud);
    else showToast("Choose an audio file.", "err");
  });

  $("clearAudioBtn").onclick = e => {
    e.stopPropagation();
    setAudioFile(null);
  };

  function setMotionRefFile(file) {
    state.motionRefVideo = file;
    $("motionRefLabel").textContent = file
      ? `${file.name} (${(file.size / 1048576).toFixed(2)} MB) ✓`
      : "None (AI camera moves — or create/attach a 3D Pre-Vis MP4 in 3D Studio)";
    $("motionRefLabel").style.color = file ? "#70ece4" : "";
    $("clearMotionRefBtn").style.display = file ? "inline-flex" : "none";
    updateGenerateReady();
  }
  $("chooseMotionRefBtn").onclick = () => $("motionRefInput").click();
  $("motionRefInput").onchange = () => {
    if ($("motionRefInput").files?.[0]) setMotionRefFile($("motionRefInput").files[0]);
  };
  $("clearMotionRefBtn").onclick = () => {
    $("motionRefInput").value = "";
    setMotionRefFile(null);
  };

  function setControlVideoFile(file) {
    state.controlVideo = file;
    $("controlVideoLabel").textContent = file
      ? `${file.name} (${(file.size / 1048576).toFixed(2)} MB) ✓`
      : "None (attach Z-Depth / Normal pass from 3D Pre-Vis when using a ControlNet patch)";
    $("controlVideoLabel").style.color = file ? "#a4f2e8" : "";
    $("clearControlVideoBtn").style.display = file ? "inline-flex" : "none";
    updateGenerateReady();
  }
  $("chooseControlVideoBtn").onclick = () => $("controlVideoInput").click();
  $("controlVideoInput").onchange = () => {
    if ($("controlVideoInput").files?.[0]) setControlVideoFile($("controlVideoInput").files[0]);
  };
  $("clearControlVideoBtn").onclick = () => {
    $("controlVideoInput").value = "";
    setControlVideoFile(null);
  };

  async function photorealizeFile(file, triggerBtn, statusEl) {
    if (triggerBtn) triggerBtn.disabled = true;
    if (statusEl) {
      statusEl.style.color = "";
      statusEl.textContent = `Photorealizing '${file.name}' into 35mm cinema still via ComfyUI H3 (~8-15s)...`;
    }
    const fd = new FormData();
    fd.append("image", file);
    const lead = editor?.leadFile();
    if (lead) fd.append("character_ref", lead);
    fd.append("comfy_url", $("comfyUrl").value.trim());
    fd.append("aspect_ratio", $("aspectRatio").value);
    fd.append("vibe_prompt", $("vibePrompt").value);
    fd.append("preserve_nsfw", $("preserveNsfw").checked ? "true" : "false");
    fd.append("unet_model", $("unetModel").value);
    fd.append("relayvsr_chunk_len", $("relayvsrChunkLen").value);
    fd.append("custom_loras", JSON.stringify(state.loras));
    try {
      const res = await fetch("/api/comfy/photorealize", { method: "POST", body: fd });
      const d = await res.json();
      if (!res.ok || !d.ok) throw new Error(d.detail || "Photorealize failed");
      const stem = (file.name || "frame").replace(/\.[^.]+$/, "");
      return await urlToFile(d.url, `photoreal_${stem}.png`, "image/png");
    } finally {
      if (triggerBtn) triggerBtn.disabled = false;
    }
  }

  async function addStageUrlToPictures(imgUrl, filename) {
    const file = await urlToFile(imgUrl, filename || "blender_stage.png", "image/png");
    state.images.push(file);
    renderThumbs();
    updateGenerateReady();
  }

  async function checkRenderTarget(form) {
    const render = form.get("plan_only") !== "true";
    const whisper = form.get("auto_lyrics") === "true" && !form.get("lyrics_notes").trim();
    if (!render && !whisper && form.get("prompt_ai_mode") !== "comfy_vlm") return true;
    const server = form.get("comfy_url");
    if(render&&!await cinemaReady(server,JSON.parse(form.get("direction"))))return false;
    const read = path => fetch("/api/comfy/" + path + "?url=" + encodeURIComponent(server))
      .then(res => res.json()).catch(() => null);
    const [status, catalog, available] = await Promise.all([read("status"), render && read("models"),
      render && turboSelected() && read("loras")]);
    if (available?.ok && !available.loras?.includes(ref2vAdapter)) {
      showToast("Ref2V v0.1 is missing on this server. Choose Clean or install the 4-step LoRA.","err");
      return false;
    }
    let issue;
    if (!status?.online) issue = "ComfyUI did not respond at " + server + ".";
    else if (render && !catalog?.ok) issue = "Could not verify the ComfyUI model list.";
    else if (render && !catalog.models.includes(form.get("unet_model")))
      issue = "ComfyUI does not list the selected model " + form.get("unet_model") + ".";
    return !issue || confirm(issue + "\n\nQueue anyway? Cancel to review AI Engine settings or export a local draft.");
  }

  $("generateBtn").onclick = async () => {
    if ((!state.images.length && !state.charRefs.length) || !state.audio) return;
    if (!editor?.canGenerate() || state.submitting) return;
    state.submitting = true;
    $("generateBtn").disabled = true;
    const fd = new FormData();
    const test = editor.director.test();
    fd.append("direction",JSON.stringify({...editor.director.config(true,test),...editor.referenceOptions(),
      nsfw_mode:$("nsfwMode").checked,board:editor.cuts.config()}));
    if(state.vocalStem)fd.append("vocal_stem",state.vocalStem);
    fd.append("project_title", $("projectTitle").textContent);
    state.images.forEach((f) => fd.append("images", f));
    state.charRefs.forEach((f) => fd.append("character_refs", f));
    if (state.motionRefVideo) fd.append("motion_ref_video", state.motionRefVideo);
    if (state.controlVideo) fd.append("control_video", state.controlVideo);
    fd.append("audio", state.audio);
    fd.append("comfy_url", $("comfyUrl").value.trim());
    fd.append("upscale_mode", test||$("steppe").checked?"none":$("upscaleMode").value);
    fd.append("blender_finish_preset", test?"none":$("blenderFinishPreset").value);
    fd.append("blender_beat_reactive", String(!$("blenderBeatReactive").disabled && $("blenderBeatReactive").checked));
    fd.append("ref_image_size", $("refImageSize").value);
    fd.append("chain_frames", $("chainFrames").value);
    fd.append("ref_binding_strength", $("refBindingStrength").value);
    fd.append("fun_controlnet_patch", $("funControlPatch").value);
    fd.append("fun_controlnet_strength", $("funControlStrength").value);
    fd.append("plan_only", !test && $("planOnlyChk").checked ? "true" : "false");
    fd.append("aspect_ratio", $("aspectRatio").value);
    fd.append("clip_seconds", $("clipSeconds").value);
    fd.append("image_mode", $("imageMode").value);
    fd.append("story_prompt", $("storyPrompt").value);
    fd.append("vibe_prompt", $("vibePrompt").value);
    fd.append("lyrics_notes", $("lyricsNotes").value);
    fd.append("unet_model", renderCheckpoint());
    fd.append("relayvsr_chunk_len", $("relayvsrChunkLen").value);
    fd.append("custom_loras", JSON.stringify(state.loras));
    fd.append("prompt_ai_mode", $("promptAiMode").value);
    fd.append("preserve_nsfw", $("preserveNsfw").checked ? "true" : "false");
    fd.append("auto_lyrics", $("autoLyrics").checked ? "true" : "false");
    fd.append("llm_base_url", $("llmBaseUrl").value.trim());
    fd.append("llm_model", $("llmModel").value.trim());

    try {
      const label = $("generateBtn").querySelector("span");
      label.textContent = "Checking…";
      if($("nsfwMode").checked)await editor.cuts.requireAdultWriter();
      if(state.speech && !(await fetch("/api/voice/status",{cache:"no-store"})).ok){
        throw Error("Save this project. Voice video rendering will be available after Studio restarts when the current job finishes.");
      }
      if (!await checkRenderTarget(fd)) return;
      label.textContent = "Uploading…";
      const res = await fetch("/api/jobs", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to start job");
      showToast(test?"Test render queued":$("planOnlyChk").checked ? "Job created — planning storyboard..." : "Music video queued!", "ok");
      selectJob(data.job_id);
      await loadJobsList(false);
      switchMainTab("tabProduction");
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      state.submitting = false;
      editor.ready();
    }
  };

  // ==================== PRODUCTION & STORYBOARD TAB ====================
  function updateNavbarJobPill(jobs) {
    const active = (jobs || []).find((j) => ["running", "queued", "awaiting_approval"].includes(j.status));
    const pill = $("activeJobPill");
    const prodBadge = $("navProdBadge");
    const totalCount = (jobs || []).length;
    if (prodBadge) {
      prodBadge.textContent = totalCount;
      prodBadge.style.display = totalCount ? "inline-block" : "none";
    }
    if (!active) {
      pill.style.display = "none";
      return;
    }
    pill.style.display = "inline-flex";
    if (active.status === "awaiting_approval") {
      pill.className = "status-pill job-review";
      $("activeJobDot").className = "dot";
      $("activeJobPillText").textContent = `Review Storyboard: ${(active.title || active.job_id).slice(0, 18)}`;
    } else {
      pill.className = "status-pill job-live";
      $("activeJobDot").className = "dot pulse";
      const cDone = active.completed_count ?? active.current_clip ?? 0;
      $("activeJobPillText").textContent = `${active.phase || active.status} ${cDone}/${active.total_clips || "?"}`;
    }
  }

  function populateProjectDropdown(jobs) {
    const sel = $("jobSelectDropdown");
    if (!sel) return;
    sel.innerHTML = "";
    if (!jobs.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "No jobs created yet";
      sel.appendChild(opt);
      return;
    }
    jobs.forEach((j) => {
      const opt = document.createElement("option");
      opt.value = j.job_id;
      opt.textContent = `${j.favorite ? "★ " : ""}${j.title || j.job_id} — [${j.status}] (${j.aspect_ratio || "?"}, ${j.audio_duration || "?"}s)`;
      sel.appendChild(opt);
    });
    if (state.activeJobId && jobs.some((x) => x.job_id === state.activeJobId)) {
      sel.value = state.activeJobId;
    }
  }

  $("jobSelectDropdown").onchange = () => {
    const id = $("jobSelectDropdown").value;
    if (id) selectJob(id);
  };
  $("refreshProdJobsBtn").onclick = () => loadJobsList(false);

  const finishes = window.setupBlenderFinish({$,state,showToast});
  const stills = window.createStillReview({$, state, showToast, pollActiveJob,
    direction:()=>imageStudio?.direction(),onReview:job=>imageStudio?.review(job)});
  function renderJob(job) {
    state.activeJob = job;
    $("prodEmptyState").style.display = "none";
    $("jobCard").style.display = "block";
    if ($("jobSelectDropdown") && $("jobSelectDropdown").value !== job.job_id) {
      $("jobSelectDropdown").value = job.job_id;
    }
    $("jobTitle").textContent = `${job.title || job.job_id} (${job.aspect_ratio}, ${job.audio_duration}s)`;
    const badge = $("jobBadge");
    badge.textContent = job.status;
    badge.className = `badge ${job.status}`;

    const order = ["analyzing", "rendering", "assembling", "upscaling", "finishing", "completed"];
    const normPhase = (job.phase === "slicing" || job.phase === "storyboard") ? "analyzing" : job.phase;
    const curIdx = order.indexOf(normPhase);
    document.querySelectorAll("#stepper .step-pill").forEach((el) => {
      const sIdx = order.indexOf(el.dataset.step);
      el.classList.remove("active", "done");
      if (job.status === "completed" || (curIdx >= 0 && sIdx < curIdx)) {
        el.classList.add("done");
      } else if (curIdx === sIdx && job.status === "running") {
        el.classList.add("active");
      }
    });

    const errEl = $("jobError");
    if (job.error) {
      errEl.style.display = "block";
      errEl.textContent = job.error;
    } else {
      errEl.style.display = "none";
    }

    const total = Math.max(1, job.total_clips || 1);
    const checked = Object.fromEntries(Object.entries(job.completed_clips || {}).filter(([,clip])=>clip.clean_check));
    const doneCount = Object.keys(checked).length;
    const samplingLabel = (job.director?.sampling==="pi_h3_4step"?"pi-H3 1.5":job.director?.sampling === "ref2v_4step" ? "Ref2V Turbo" : "Clean")+(job.director?.steppe?" + Steppe 2×":"");
    let pct = 5;
    if (job.status === "awaiting_approval") pct = 12;
    else if (job.phase === "rendering") pct = 10 + (doneCount / total) * 65;
    else if (job.phase === "assembling") pct = 78;
    else if (job.phase === "upscaling") pct = 86;
    else if (job.phase === "finishing") pct = 94;
    else if (job.status === "completed") pct = 100;
    $("progressBar").style.width = `${Math.round(pct)}%`;

    const bfLabel = job.blender_finished_file ? " + Blender ("+finishes.label(job.settings?.blender_finish_preset)+")" : "";
    $("progressText").textContent =
      job.status === "completed"
        ? "Complete! "+total+" clips stitched · "+samplingLabel+(job.settings?.upscale_mode==="none"?"":" · "+(job.settings?.upscale_mode||"relayvsr_2x"))+bfLabel
        : job.status === "awaiting_approval"
        ? `Storyboard ready (${total} clips planned) — click Edit on any clip below or Approve Storyboard & Start Rendering`
        : job.status === "queued"
        ? "Queued — waiting for currently running job to finish"
        : `Phase: ${job.phase} · Clips: ${doneCount}/${total}`;
    $("etaText").textContent = [job.director?.nsfw_mode?"NSFW · 18+":"",job.generation_fps?job.generation_fps+" rendered fps":"",
      job.status==="running"?formatEta(job.eta_sec):""].filter(Boolean).join(" · ");

    // Waveform
    const wfEl = $("waveform");
    wfEl.innerHTML = "";
    (job.waveform || []).forEach((v) => {
      const b = document.createElement("div");
      b.className = "wave-bar";
      b.style.height = `${Math.max(8, Math.round(v * 100))}%`;
      wfEl.appendChild(b);
    });

    // AI Character Lock, Story & Lyrics Preview
    const charRefs = job.character_refs || [];
    const charDescs = (job.character_descriptions || []).filter(Boolean);
    const descs = (job.image_descriptions || []).filter(Boolean);
    const segCount = (job.transcript_segments || []).length;
    const storyPromptText = (job.settings?.story_prompt || "").trim();
    const hasMotionRef = Boolean(job.motion_ref_video);
    const aiLockBox = $("aiLockPreview");
    if (charRefs.length || charDescs.length || descs.length || segCount > 0 || storyPromptText || hasMotionRef) {
      aiLockBox.style.display = "block";
      const parts = [];
      if (charRefs.length || charDescs.length) {
        const thumbs = charRefs
          .map((fn, idx) => `<img src="/api/jobs/${job.job_id}/files/inputs/${escapeHtml(fn)}" style="width:42px;height:42px;object-fit:cover;border-radius:6px;border:1px solid rgba(49, 226, 224,0.5);vertical-align:middle;" title="Char Ref #${idx + 1}" />`)
          .join(" ");
        const mapping=job.timeline?.[0]?.reference_plan;
        const cd = mapping ? "H3 Director · "+mapping.summary : charDescs[0] ? charDescs[0].slice(0, 260) + (charDescs[0].length > 260 ? "..." : "") : `${charRefs.length} character sheet/reference image(s) locked`;
        parts.push(`<div style="display:flex;gap:10px;align-items:center;margin-bottom:5px;">${thumbs}<div><strong>Character Ref Lock:</strong> ${escapeHtml(cd)}</div></div>`);
      }
      if (hasMotionRef) {
        parts.push(`<div style="margin-bottom:4px;color:#70ece4;"><strong>Motion Ref (&lt;Video 1&gt;):</strong> ${escapeHtml(job.motion_ref_video)}</div>`);
      }
      if (descs.length) {
        const shortDesc = descs[0].slice(0, 240) + (descs[0].length > 240 ? "..." : "");
        parts.push(`<div><strong>Scene Lock:</strong> ${escapeHtml(shortDesc)}</div>`);
      }
      if (storyPromptText) {
        const shortStory = storyPromptText.slice(0, 220) + (storyPromptText.length > 220 ? "..." : "");
        parts.push(`<div style="margin-top:4px;color:#e2e8f0;"><strong>Story Direction:</strong> ${escapeHtml(shortStory)}</div>`);
      }
      if (segCount > 0) {
        parts.push(`<div style="margin-top:4px;color:var(--muted);"><strong>Whisper Lip-Sync:</strong> ${segCount} timed lyric segments.</div>`);
      }
      $("aiLockBody").innerHTML = parts.join("");
    } else {
      aiLockBox.style.display = "none";
    }

    const running = job.status === "running" || job.status === "queued";
    finishes.render(job,running);
    $("startRenderBtn").style.display = job.status === "awaiting_approval" ? "inline-flex" : "none";
    $("cancelBtn").style.display = running ? "inline-flex" : "none";
    const oldRender = job.status === "completed" && doneCount < total;
    const resumable = oldRender || ["failed", "interrupted", "cancelled"].includes(job.status);
    $("resumeBtn").style.display = resumable ? "inline-flex" : "none";
    if (resumable && job.plan_only) {
      $("resumeBtn").textContent = "Resume storyboard planning";
    } else if (resumable) {
      const nextClip = Math.min(total, doneCount + 1);
      $("resumeBtn").textContent = oldRender ? "Rebuild in " + samplingLabel : doneCount >= total
        ? "▶ Resume Assembly / Upscale"
        : `▶ Resume in ${samplingLabel} (from Clip ${nextClip}/${total})`;
    }

    // Result Player
    const resSec = $("resultSection");
    const finalFile = job.final_file;
    const assembledFile = job.assembled_file;
    if (finalFile || assembledFile) {
      resSec.style.display = "block";
      const playFile = finalFile || assembledFile;
      const vidUrl = jobPlayableUrl(job);
      const vidEl = $("resultVideo");
      if (!vidEl.dataset.srcLoaded || vidEl.dataset.srcLoaded !== vidUrl) {
        vidEl.src = vidUrl;
        vidEl.dataset.srcLoaded = vidUrl;
      }
      $("downloadFinalBtn").href = vidUrl;
      $("downloadFinalBtn").download = `${job.title || job.job_id}_${playFile}`;
      if (assembledFile && finalFile && assembledFile !== finalFile) {
        $("downloadRawBtn").style.display = "inline-flex";
        $("downloadRawBtn").href = `/api/jobs/${job.job_id}/files/${assembledFile}`;
        $("downloadRawBtn").download = `${job.title || job.job_id}_24fps.mp4`;
      } else {
        $("downloadRawBtn").style.display = "none";
      }
      if (job.contact_sheet_file) {
        $("contactSheetBtn").style.display = "inline-flex";
        $("contactSheetBtn").href = `/api/jobs/${job.job_id}/files/${job.contact_sheet_file}`;
      } else {
        $("contactSheetBtn").style.display = "none";
      }
    } else {
      resSec.style.display = "none";
    }

    // Clip Storyboard Grid
    const grid = $("clipGrid");
    const reviewing = job.status === "awaiting_approval";
    stills.render(job);
    grid.classList.toggle("reviewing", reviewing);
    grid.innerHTML = "";
    (job.timeline || []).forEach((c) => {
      const done = checked[String(c.idx)];
      const prevDone = checked[String(c.idx - 1)];
      const isActive = !done && job.status === "running" && job.phase === "rendering" && c.idx === doneCount + 1;
      const card = document.createElement("div");
      card.className = `clip-card ${done ? "done" : isActive ? "active" : ""}`;
      const img = document.createElement("img");
      if (done && done.thumb) {
        img.src = `/api/jobs/${job.job_id}/files/clips/${done.thumb}`;
      } else if (done && done.lastframe) {
        img.src = `/api/jobs/${job.job_id}/files/clips/${done.lastframe}`;
      } else if (c.start_source === "prev_lastframe" && prevDone && prevDone.lastframe) {
        img.src = `/api/jobs/${job.job_id}/files/clips/${prevDone.lastframe}`;
      } else if (c.start_source === "ref_only" && job.character_refs?.[(c.reference_plan?.primary || 1)-1]) {
        img.src = `/api/jobs/${job.job_id}/files/inputs/${job.character_refs[(c.reference_plan?.primary || 1)-1]}`;
      } else if (reviewing && c.start_source === "prev_lastframe" && job.input_images?.[c.image_index]) {
        img.src = "/api/jobs/" + job.job_id + "/files/inputs/" + job.input_images[c.image_index];
        img.alt = img.title = "Scene reference · this shot will continue the previous clip";
      } else if (c.start_source === "image" && job.input_images?.[c.image_index]) {
        img.src = `/api/jobs/${job.job_id}/files/inputs/${job.input_images[c.image_index]}`;
      }
      if (done && done.clip_file) {
        img.style.cursor = "pointer";
        img.title = `Open Clip #${c.idx}`;
        img.onclick = () => window.open(`/api/jobs/${job.job_id}/files/clips/${done.clip_file}`, "_blank");
      }
      const meta = document.createElement("div");
      meta.className = "clip-meta";
      let rightLabel = c.start_source === "ref_only" ? "ref-sheet" : c.start_source === "image" ? "anchor" : "chain";
      if (done && done.lastframe) {
        rightLabel = `<a href="/api/jobs/${job.job_id}/files/clips/${done.lastframe}" target="_blank" style="color:#86efac;text-decoration:none;" title="View captured last frame">lastframe ✓</a>`;
      } else if (done) {
        rightLabel = "✓";
      } else if (isActive) {
        rightLabel = "rendering";
      }
      meta.innerHTML = `<span>#${c.idx} (${c.dur_sec}s)</span><span>${rightLabel}</span>`;
      card.append(img, meta);
      if (c.end_image!=null || done?.elapsed_sec) {
        const stats=document.createElement("div");
        stats.className="clip-beat";
        stats.textContent=[c.end_image!=null?"→ Scene "+(c.end_image+1):"",
          done?.elapsed_sec?Math.round(done.elapsed_sec)+"s render":"",done?.clean_check?(done.steps===4?"Ref2V · 4 steps":done.steps?"Clean · "+done.steps+" steps":"Clean")+" · grid checked":""].filter(Boolean).join(" · ");
        card.append(stats);
      }
      if(done?.lastframe){
        const reuse=document.createElement("button");
        reuse.className="mini-btn";
        reuse.textContent="Add last frame to Media";
        reuse.onclick=async()=>{
          await addStageUrlToPictures("/api/jobs/"+job.job_id+"/files/clips/"+done.lastframe,done.lastframe);
          showToast("Last frame added to Create","ok");
        };
        card.append(reuse);
      }
      if (c.board_locked || c.transition_frames || c.lyrics || c.cutaway) {
        const note=document.createElement("div");
        note.className="clip-beat";
        note.textContent=[c.board_locked?(c.board_verified?"✓ Locked prompt":"Locked action"):"",
          c.transition_frames?c.transition+" · "+c.transition_frames+"f":"", c.cutaway?"Cutaway":c.lyrics?"♪ "+c.lyrics:""].filter(Boolean).join(" · ");
        card.append(note);
      }
      if (c.story_beat) {
        card.title = `Clip #${c.idx}: ${c.story_beat}`;
        const beatEl = document.createElement("div");
        beatEl.className = "clip-beat";
        beatEl.textContent = c.story_beat;
        card.appendChild(beatEl);
      }
      // Batch refinement inserts a camera and action paragraph before the stock prompt.
      // Read it from the approved draft so an edited prompt never shows stale directions.
      if (reviewing) {
        const direction = c.prompt?.match(/^detailed_description:\s+(.+?)\s+Cinematic music video photography preserving the exact identity/m)?.[1];
        if (direction) {
          const detail = document.createElement("p");
          detail.className = "shot-direction";
          detail.textContent = direction;
          card.appendChild(detail);
        }
      }
      if (!running) {
        const editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "mini-btn";
        editBtn.style.cssText = "width:100%;padding:5px 6px;border-top:1px solid var(--border);color:#a4f2e8;font-size:11px;font-weight:600;border-radius:0;";
        editBtn.textContent = done ? "Edit / Re-roll" : "Edit Storyboard";
        editBtn.onclick = () => openClipEditor(c);
        card.appendChild(editBtn);
      }
      if (reviewing) stills.card(job, c, card, img);
      grid.appendChild(card);
    });

    const logBox = $("logBox");
    logBox.textContent = (job.logs || []).join("\n");
    logBox.scrollTop = logBox.scrollHeight;
  }

  $("captureStill").onclick = () => {
    const video=$("resultVideo");
    if(video.readyState<2)return showToast("Wait for the video to load.");
    video.pause();
    const canvas=document.createElement("canvas");
    canvas.width=video.videoWidth;
    canvas.height=video.videoHeight;
    canvas.getContext("2d").drawImage(video,0,0);
    const name="frame-"+Math.round(video.currentTime*1000)+"ms.png";
    canvas.toBlob(blob=>{
      if(!blob)return showToast("Could not capture this frame.","err");
      state.images.push(new File([blob],name,{type:"image/png"}));
      renderThumbs();
      updateGenerateReady();
      showToast("Frame added to Create. Choose it in Director mode.","ok");
    });
  };

  $("openResultTheaterBtn").onclick = () => {
    if (!state.activeJobId) return;
    openJobInLightbox(state.activeJobId);
  };

  async function pollActiveJob() {
    if (!state.activeJobId) return;
    try {
      const res = await fetch(`/api/jobs/${state.activeJobId}`);
      if (!res.ok) return;
      const job = await res.json();
      if (state.activeJobId !== job.job_id) return;
      renderJob(job);
      if (["completed", "failed", "cancelled", "interrupted", "awaiting_approval"].includes(job.status)) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        loadJobsList(false);
      }
    } catch {}
  }

  function selectJob(jobId) {
    state.activeJobId = jobId;
    if ($("jobSelectDropdown")) $("jobSelectDropdown").value = jobId;
    if (state.pollTimer) clearInterval(state.pollTimer);
    pollActiveJob();
    state.pollTimer = setInterval(pollActiveJob, 3000);
  }

  $("cancelBtn").onclick = async () => {
    if (!state.activeJobId) return;
    await fetch(`/api/jobs/${state.activeJobId}/cancel`, { method: "POST" });
    showToast("Cancellation requested", "info");
    pollActiveJob();
  };

  $("resumeBtn").onclick = async () => {
    if (!state.activeJobId) return;
    if ($("resumeBtn").textContent.startsWith("Rebuild in ") &&
        !confirm("Rebuild this job with its saved sampling mode? This replaces the previous render.")) return;
    const res=await fetch(`/api/jobs/${state.activeJobId}/resume`, { method: "POST" });
    if(!res.ok){showToast("Could not resume this job.","err");return;}
    showToast("Resuming job...", "ok");
    selectJob(state.activeJobId);
  };

  $("startRenderBtn").onclick = async () => {
    if (!state.activeJobId) return;
    const job=state.activeJob;
    if(!job||!await cinemaReady(job.settings.comfy_url,job.director||{},Object.values(job.board_stills||{}).some(e=>e.guides?.length))||job.job_id!==state.activeJobId)return;
    const res = await fetch(`/api/jobs/${state.activeJobId}/start-render`, { method: "POST" });
    if (!res.ok) {
      const d = await res.json();
      showToast(d.detail || "Could not start rendering", "err");
      return;
    }
    $("clipEditorPanel").style.display = "none";
    showToast("Storyboard approved — rendering clips!", "ok");
    selectJob(state.activeJobId);
  };

  function openClipEditor(clip) {
    state.editingClipIdx = clip.idx;
    $("clipEditorPanel").style.display = "block";
    $("clipEditorTitle").textContent = `Edit Clip #${clip.idx} (${clip.start_sec}s–${clip.end_sec}s)`;
    $("clipEditorMeta").textContent = `${clip.start_source} · seed+${clip.seed_offset || 0}`+
      (clip.nsfw_mode?" · NSFW · Saving locks the revised action.":"");
    const names=state.activeJob.input_images||[];
    $("shotTargets").hidden=!names.length;
    for(const id of ["editFirst","editLast"]){
      const sel=$(id);
      sel.replaceChildren(new Option(id==="editFirst"?"Original start":"Free ending",""));
      names.forEach((n,i)=>sel.add(new Option("Scene "+(i+1),i)));
    }
    $("editLast").value=clip.end_image??"";
    $("checkShotPanel").hidden=!clip.story_beat||!state.activeJob.completed_clips?.[clip.idx]?.clean_check;
    $("compareVerdict").textContent="";
    $("compareStrip").hidden=true;
    $("unlockRow").hidden=!clip.board_locked;
    $("unlockShot").checked=false;
    $("unlockShot").onchange=()=>{
      for(const id of ["editClipStoryBeat","editClipLyrics","editClipPrompt","editFirst","editLast"])
        $(id).disabled=!$("unlockRow").hidden && !$("unlockShot").checked;
    };
    $("unlockShot").onchange();
    $("editClipStoryBeat").value = clip.story_beat || "";
    $("editClipLyrics").value = clip.lyrics || "";
    $("clipReferenceNotice").hidden=!clip.reference_plan;
    $("clipReferenceNotice").textContent=clip.reference_plan ?
      "H3 Director · "+clip.reference_plan.summary+". Subject and retention sections are restored on save." : "";
    $("editClipPrompt").value = clip.prompt || "";
    $("editClipPrompt").dataset.origPrompt = clip.prompt || "";
    $("rerollClipBtn").style.display = (state.activeJob && !state.activeJob.plan_only && state.activeJob.status !== "awaiting_approval") ? "inline-flex" : "none";
    $("clipEditorPanel").scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  $("compareAction").onclick=async()=>{
    const id=state.activeJobId, idx=state.editingClipIdx;
    const button=$("compareAction"), text=$("compareVerdict");
    if(!id||!idx)return;
    button.disabled=true;
    text.textContent="Comparing the saved beat with the rendered clip…";
    try{
      const response=await fetch("/api/jobs/"+id+"/clips/"+idx+"/compare",{method:"POST"});
      const result=await response.json();
      if(id!==state.activeJobId||idx!==state.editingClipIdx)return;
      if(!response.ok)throw Error(result.detail);
      $("compareStrip").src=result.sample;
      $("compareStrip").hidden=false;
      text.textContent="AI review · "+result.verdict+" — "+result.reason;
    }catch(e){text.textContent=e.message;}
    finally{button.disabled=false;}
  };
  $("closeClipEditorBtn").onclick = () => {
    $("clipEditorPanel").style.display = "none";
    state.editingClipIdx = null;
  };

  $("saveClipEditsBtn").onclick = async () => {
    if (!state.activeJobId || state.editingClipIdx == null) return;
    const upd = {
      idx: state.editingClipIdx,
      unlock: $("unlockShot").checked,
      first_override: $("editFirst").value,
      end_image: $("editLast").value===""?null:Number($("editLast").value),
      story_beat: $("editClipStoryBeat").value,
      lyrics: $("editClipLyrics").value,
    };
    const curPrompt = $("editClipPrompt").value.trim();
    const origPrompt = ($("editClipPrompt").dataset.origPrompt || "").trim();
    if (curPrompt && curPrompt !== origPrompt) upd.prompt = curPrompt;
    const res = await fetch(`/api/jobs/${state.activeJobId}/timeline`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ clips: [upd] }),
    });
    if (!res.ok) {
      const d = await res.json();
      showToast(d.detail || "Failed to save clip edits", "err");
      return;
    }
    const updated=(await res.json()).timeline?.find(shot=>shot.idx===state.editingClipIdx);
    if(updated){
      $("editClipPrompt").value=$("editClipPrompt").dataset.origPrompt=updated.prompt;
      if(updated.nsfw_mode){
        $("unlockRow").hidden=!updated.board_locked;
        $("unlockShot").checked=false;
        $("unlockShot").onchange();
      }
    }
    showToast(`Saved Clip #${state.editingClipIdx} edits ✓`, "ok");
    pollActiveJob();
  };

  $("rerollClipBtn").onclick = async () => {
    if (!state.activeJobId || state.editingClipIdx == null) return;
    const payload = {
      unlock: $("unlockShot").checked,
      first_override: $("editFirst").value,
      end_image: $("editLast").value===""?null:Number($("editLast").value),
      story_beat: $("editClipStoryBeat").value,
      lyrics: $("editClipLyrics").value,
      rechain_following: $("rechainFollowingChk").checked,
    };
    const curPrompt = $("editClipPrompt").value.trim();
    const origPrompt = ($("editClipPrompt").dataset.origPrompt || "").trim();
    if (curPrompt && curPrompt !== origPrompt) payload.prompt = curPrompt;
    const res = await fetch(`/api/jobs/${state.activeJobId}/clips/${state.editingClipIdx}/reroll`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const d = await res.json();
      showToast(d.detail || "Failed to re-roll clip", "err");
      return;
    }
    $("clipEditorPanel").style.display = "none";
    showToast(`Re-rolling Clip #${state.editingClipIdx} & re-stitching...`, "ok");
    selectJob(state.activeJobId);
  };

  $("reupscaleBtn").onclick = async () => {
    if (!state.activeJobId) return;
    const fd = new FormData();
    fd.append("upscale_mode", $("reupscaleSelect").value);
    const res = await fetch(`/api/jobs/${state.activeJobId}/upscale`, { method: "POST", body: fd });
    if (!res.ok) {
      const d = await res.json();
      showToast(d.detail || "Could not start upscale", "err");
      return;
    }
    showToast("Re-upscale queued!", "ok");
    selectJob(state.activeJobId);
  };

  $("reBlenderFinishBtn").onclick = async () => {
    if (!state.activeJobId) return;
    const fd = finishes.fields();
    const res = await fetch(`/api/jobs/${state.activeJobId}/blender-finish`, { method: "POST", body: fd });
    if (!res.ok) {
      const d = await res.json();
      showToast(d.detail || "Could not start Blender finish", "err");
      return;
    }
    showToast("Blender finishing pass queued!", "ok");
    selectJob(state.activeJobId);
  };

  // ==================== CINEMA GALLERY & VAULT ====================
  function jobPosterUrl(j) {
    if (j.first_clip_thumb) return `/api/jobs/${j.job_id}/files/clips/${j.first_clip_thumb}`;
    if (j.thumb_image) return `/api/jobs/${j.job_id}/files/inputs/${j.thumb_image}`;
    return "";
  }

  function jobPlayableUrl(j) {
    const f = j.final_file || j.assembled_file;
    const version = j.final_file && j.finished_at ? "?v="+encodeURIComponent(j.finished_at) : "";
    return f ? `/api/jobs/${j.job_id}/files/${f}`+version : "";
  }

  function updateGalleryKpis() {
    const jobs = state.jobsList || [];
    const playable = jobs.filter((j) => j.final_file || j.assembled_file).length;
    const favs = jobs.filter((j) => j.favorite).length;
    const pv = (state.galleryAssets.previs || []).length;
    const imgs = (state.galleryAssets.images || []).length;
    $("galKpiVideos").textContent = String(playable);
    $("galKpiFavs").textContent = String(favs);
    $("galKpiPrevis").textContent = String(pv);
    $("galKpiStills").textContent = String(imgs);
    $("galTabCountVideos").textContent = String(jobs.length);
    $("galTabCountPrevis").textContent = String(pv);
    $("galTabCountImages").textContent = String(imgs);
    $("navGalleryCount").textContent = String(playable);
  }

  function getFilteredGalleryJobs() {
    const q = ($("gallerySearch")?.value || "").trim().toLowerCase();
    const statusF = state.galStatusFilter;
    const arF = $("galleryAspectFilter")?.value || "all";
    const sortBy = $("gallerySort")?.value || "newest";

    const list = (state.jobsList || []).filter((j) => {
      if (statusF === "favorites" && !j.favorite) return false;
      if (statusF === "completed" && j.status !== "completed") return false;
      if (statusF === "active" && !["running", "queued", "awaiting_approval"].includes(j.status)) return false;
      if (statusF === "resumable" && !["failed", "interrupted", "cancelled"].includes(j.status)) return false;
      if (arF !== "all" && !(j.aspect_ratio || "").includes(arF)) return false;
      if (q) {
        const hay = `${j.title || ""} ${j.job_id} ${j.unet_model || ""} ${j.story_prompt || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    list.sort((a, b) => {
      if (sortBy === "oldest") return (a.created_at || "").localeCompare(b.created_at || "");
      if (sortBy === "duration_desc") return (Number(b.audio_duration) || 0) - (Number(a.audio_duration) || 0);
      if (sortBy === "title_asc") return (a.title || a.job_id).localeCompare(b.title || b.job_id);
      return (b.created_at || "").localeCompare(a.created_at || "");
    });
    return list;
  }

  function renderGalleryVideos() {
    const grid = $("galleryVideoGrid");
    if (!grid) return;
    grid.className = state.galCompact ? "gallery-grid compact" : "gallery-grid";
    const list = getFilteredGalleryJobs();
    state.filteredGalleryJobs = list;
    grid.innerHTML = "";

    if (!list.length) {
      grid.innerHTML = `<div class="card" style="grid-column:1/-1;text-align:center;padding:34px;"><strong>No matching music videos</strong><p class="muted" style="margin:6px 0 0;">Try clearing your search or status filter, or create a new video in the Create tab.</p></div>`;
      return;
    }

    list.forEach((j, idx) => {
      const card = document.createElement("div");
      card.className = "gallery-card";
      const posterUrl = jobPosterUrl(j);
      const vidUrl = jobPlayableUrl(j);
      const canResume = ["failed", "interrupted", "cancelled"].includes(j.status);
      const canDelete = !["running", "queued"].includes(j.status);

      const poster = document.createElement("div");
      poster.className = "media-poster";
      if (posterUrl) {
        const im = document.createElement("img");
        im.src = posterUrl;
        im.loading = "lazy";
        im.alt = j.title || j.job_id;
        poster.appendChild(im);
      } else {
        const fb = document.createElement("div");
        fb.className = "poster-fallback";
        fb.textContent = "🎬";
        poster.appendChild(fb);
      }

      if (vidUrl) {
        const vid = document.createElement("video");
        vid.muted = true;
        vid.loop = true;
        vid.playsInline = true;
        vid.preload = "none";
        poster.appendChild(vid);
        card.addEventListener("mouseenter", () => {
          if (!vid.src) vid.src = vidUrl;
          vid.classList.add("preview-ready");
          vid.play().catch(() => {});
        });
        card.addEventListener("mouseleave", () => {
          vid.pause();
          vid.classList.remove("preview-ready");
        });
      }

      const topBar = document.createElement("div");
      topBar.className = "poster-top-bar";
      const badge = document.createElement("span");
      badge.className = `badge ${j.status}`;
      badge.textContent = j.status;
      const favBtn = document.createElement("button");
      favBtn.type = "button";
      favBtn.className = `fav-btn ${j.favorite ? "is-fav" : ""}`;
      favBtn.innerHTML = "&#9733;";
      favBtn.title = j.favorite ? "Remove from Favorites" : "Add to Favorites";
      favBtn.onclick = async (e) => {
        e.stopPropagation();
        await toggleJobFavorite(j.job_id, !j.favorite);
      };
      topBar.append(badge, favBtn);

      const botBar = document.createElement("div");
      botBar.className = "poster-bottom-bar";
      const arShort = (j.aspect_ratio || "").split(" ")[0] || "auto";
      botBar.innerHTML = `<span>${escapeHtml(arShort)} · ${formatDuration(j.audio_duration)}</span><span>${j.completed_count ?? j.current_clip ?? 0}/${j.total_clips || 0} clips</span>`;

      poster.append(topBar, botBar);
      poster.onclick = () => {
        if (vidUrl) {
          openLightboxAt(idx);
        } else {
          selectJob(j.job_id);
          switchMainTab("tabProduction");
        }
      };

      const body = document.createElement("div");
      body.className = "gallery-body";
      const titleEl = document.createElement("div");
      titleEl.className = "gallery-title";
      titleEl.textContent = j.title || j.job_id;
      titleEl.title = j.title || j.job_id;

      const subEl = document.createElement("div");
      subEl.className = "gallery-sub";
      const shortUnet = (j.unet_model || "").replace(/\.safetensors$/i, "").slice(0, 22);
      const chips = [j.upscale_mode || "raw"];
      if (j.blender_finished_file) chips.push(finishes.label(j.blender_finish_preset));
      if (shortUnet) chips.push(shortUnet);
      subEl.textContent = chips.join(" · ");

      const act = document.createElement("div");
      act.className = "gallery-actions";

      if (vidUrl) {
        const watchBtn = document.createElement("button");
        watchBtn.type = "button";
        watchBtn.className = "btn-sec";
        watchBtn.style.cssText = "padding:5px 9px;font-size:11px;";
        watchBtn.textContent = "Watch";
        watchBtn.onclick = () => openLightboxAt(idx);
        act.appendChild(watchBtn);

        const dl = document.createElement("a");
        dl.className = "btn-sec";
        dl.style.cssText = "padding:5px 9px;font-size:11px;";
        dl.href = vidUrl;
        dl.download = `${j.title || j.job_id}_final.mp4`;
        dl.textContent = "Download";
        act.appendChild(dl);
      }

      if (canResume) {
        const resBtn = document.createElement("button");
        resBtn.type = "button";
        resBtn.className = "btn-resume";
        resBtn.style.cssText = "padding:5px 9px;font-size:11px;";
        resBtn.textContent = j.plan_only ? "Resume planning" : "Resume";
        resBtn.onclick = async () => {
          await fetch(`/api/jobs/${j.job_id}/resume`, { method: "POST" });
          showToast(`Resumed '${j.title || j.job_id}'`, "ok");
          selectJob(j.job_id);
          switchMainTab("tabProduction");
        };
        act.appendChild(resBtn);
      }

      const prodBtn = document.createElement("button");
      prodBtn.type = "button";
      prodBtn.className = "btn-sec";
      prodBtn.style.cssText = "padding:5px 9px;font-size:11px;";
      prodBtn.textContent = j.status === "awaiting_approval" ? "Edit Storyboard" : "Inspect";
      prodBtn.onclick = () => {
        selectJob(j.job_id);
        switchMainTab("tabProduction");
      };
      act.appendChild(prodBtn);

      if (canDelete) {
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "mini-btn";
        delBtn.style.cssText = "margin-left:auto;color:#fca5a5;";
        delBtn.title = "Delete project";
        delBtn.textContent = "Delete";
        delBtn.onclick = () => deleteJobById(j.job_id, j.title || j.job_id);
        act.appendChild(delBtn);
      }

      body.append(titleEl, subEl, act);
      card.append(poster, body);
      grid.appendChild(card);
    });
  }

  function renderGalleryPrevis() {
    const grid = $("galleryPrevisGrid");
    if (!grid) return;
    const list = state.galleryAssets.previs || [];
    grid.innerHTML = "";
    if (!list.length) {
      grid.innerHTML = `<div class="card" style="grid-column:1/-1;text-align:center;padding:34px;"><strong>No 3D Pre-Vis Clips Yet</strong><p class="muted" style="margin:6px 0 0;">Render animated 3D camera + depth/normal passes in the 3D Studio tab.</p></div>`;
      return;
    }
    list.forEach((pv) => {
      const card = document.createElement("div");
      card.className = "gallery-card";

      const poster = document.createElement("div");
      poster.className = "media-poster";
      if (pv.first_frame_url) {
        const im = document.createElement("img");
        im.src = pv.first_frame_url;
        im.loading = "lazy";
        poster.appendChild(im);
      }
      const vid = document.createElement("video");
      vid.muted = true;
      vid.loop = true;
      vid.playsInline = true;
      vid.preload = "none";
      poster.appendChild(vid);
      card.addEventListener("mouseenter", () => {
        if (!vid.src) vid.src = pv.video_url;
        vid.classList.add("preview-ready");
        vid.play().catch(() => {});
      });
      card.addEventListener("mouseleave", () => {
        vid.pause();
        vid.classList.remove("preview-ready");
      });

      const topBar = document.createElement("div");
      topBar.className = "poster-top-bar";
      topBar.innerHTML = `<span class="chip cyan">${escapeHtml(pv.camera_move)}</span><span class="chip">${pv.frames}f</span>`;
      poster.appendChild(topBar);
      poster.onclick = () => window.open(pv.video_url, "_blank");

      const body = document.createElement("div");
      body.className = "gallery-body";
      body.innerHTML = `
        <div class="gallery-title">${escapeHtml(pv.preset.replace(/_/g, " "))} · ${escapeHtml(pv.camera_move)}</div>
        <div class="gallery-sub">${escapeHtml(pv.created_at || "")}${pv.depth_video_url ? " · Z-Depth ✓" : ""}${pv.normal_video_url ? " · Normal ✓" : ""}</div>
      `;
      const act = document.createElement("div");
      act.className = "gallery-actions";

      const useMotionBtn = document.createElement("button");
      useMotionBtn.type = "button";
      useMotionBtn.className = "btn-sec";
      useMotionBtn.style.cssText = "padding:5px 9px;font-size:11px;";
      useMotionBtn.textContent = "+ Motion Ref";
      useMotionBtn.onclick = async () => {
        const f = await urlToFile(pv.video_url, pv.video_file || "previs_motion.mp4", "video/mp4");
        setMotionRefFile(f);
        showToast("Loaded Pre-Vis as Motion Ref (<Video 1>) ✓", "ok");
      };
      act.appendChild(useMotionBtn);

      if (pv.depth_video_url) {
        const useDepth = document.createElement("button");
        useDepth.type = "button";
        useDepth.className = "btn-sec";
        useDepth.style.cssText = "padding:5px 9px;font-size:11px;";
        useDepth.textContent = "+ Z-Depth";
        useDepth.onclick = async () => {
          const f = await urlToFile(pv.depth_video_url, "previs_depth.mp4", "video/mp4");
          setControlVideoFile(f);
          showToast("Loaded Z-Depth pass as FunControlNet guide ✓", "ok");
        };
        act.appendChild(useDepth);
      }

      if (pv.normal_video_url) {
        const useNorm = document.createElement("button");
        useNorm.type = "button";
        useNorm.className = "btn-sec";
        useNorm.style.cssText = "padding:5px 9px;font-size:11px;";
        useNorm.textContent = "+ Normal";
        useNorm.onclick = async () => {
          const f = await urlToFile(pv.normal_video_url, "previs_normal.mp4", "video/mp4");
          setControlVideoFile(f);
          showToast("Loaded Normal pass as FunControlNet guide ✓", "ok");
        };
        act.appendChild(useNorm);
      }

      if (pv.first_frame_url) {
        const photoBtn = document.createElement("button");
        photoBtn.type = "button";
        photoBtn.className = "btn-sec";
        photoBtn.style.cssText = "padding:5px 9px;font-size:11px;";
        photoBtn.textContent = "✨ Photoreal 1st";
        photoBtn.onclick = async () => {
          try {
            showToast("Photorealizing 1st frame via ComfyUI H3...", "info");
            const raw = await urlToFile(pv.first_frame_url, "previs_first_frame.png", "image/png");
            const pf = await photorealizeFile(raw, photoBtn, null);
            state.images.push(pf);
            renderThumbs();
            updateGenerateReady();
            showToast("Added photorealized frame to Create Pictures ✓", "ok");
            refreshGalleryAssetsOnly();
          } catch (err) {
            showToast(`Photorealize failed: ${err.message}`, "err");
          }
        };
        act.appendChild(photoBtn);
      }

      body.appendChild(act);
      card.append(poster, body);
      grid.appendChild(card);
    });
  }

  function renderGalleryImages() {
    const grid = $("galleryImagesGrid");
    if (!grid) return;
    const kindF = state.galImgFilter;
    const list = (state.galleryAssets.images || []).filter((x) => kindF === "all" || x.kind === kindF);
    grid.innerHTML = "";
    if (!list.length) {
      grid.innerHTML = `<div class="card" style="grid-column:1/-1;text-align:center;padding:34px;"><strong>No Staged Images or Character Sheets Yet</strong><p class="muted" style="margin:6px 0 0;">Render turnaround sheets or 3D stage camera angles inside the 3D Studio tab.</p></div>`;
      return;
    }
    list.forEach((item) => {
      const card = document.createElement("div");
      card.className = "gallery-card";

      const poster = document.createElement("div");
      poster.className = "media-poster";
      poster.style.aspectRatio = "4 / 3";
      const im = document.createElement("img");
      im.src = item.url;
      im.loading = "lazy";
      poster.appendChild(im);
      const topBar = document.createElement("div");
      topBar.className = "poster-top-bar";
      const chipCls = item.kind === "photoreal" ? "gold" : item.kind === "character_sheet" ? "cyan" : "violet";
      topBar.innerHTML = `<span class="chip ${chipCls}">${escapeHtml(item.kind.replace(/_/g, " "))}</span>`;
      poster.appendChild(topBar);
      poster.onclick = () => window.open(item.url, "_blank");

      const body = document.createElement("div");
      body.className = "gallery-body";
      body.innerHTML = `
        <div class="gallery-title">${escapeHtml(item.label || item.filename)}</div>
        <div class="gallery-sub">${escapeHtml(item.preset)} · ${escapeHtml(item.created_at || "")}</div>
      `;

      const act = document.createElement("div");
      act.className = "gallery-actions";

      const addPicBtn = document.createElement("button");
      addPicBtn.type = "button";
      addPicBtn.className = "btn-sec";
      addPicBtn.style.cssText = "padding:4px 8px;font-size:11px;";
      addPicBtn.textContent = "+ Scene Pic";
      addPicBtn.onclick = async () => {
        await addStageUrlToPictures(item.url, item.filename);
        showToast(`Added '${item.filename}' to Create Pictures ✓`, "ok");
      };
      act.appendChild(addPicBtn);

      const lockCharBtn = document.createElement("button");
      lockCharBtn.type = "button";
      lockCharBtn.className = "btn-sec";
      lockCharBtn.style.cssText = "padding:4px 8px;font-size:11px;";
      lockCharBtn.textContent = "+ Char Ref";
      lockCharBtn.onclick = async () => {
        if (state.charRefs.length >= 4) {
          showToast("Max 4 character refs already attached", "err");
          return;
        }
        const f = await urlToFile(item.url, item.filename, "image/png");
        state.charRefs.push(f);
        renderCharRefThumbs();
        updateGenerateReady();
        showToast(`Locked '${item.filename}' into Character Refs ✓`, "ok");
      };
      act.appendChild(lockCharBtn);

      body.appendChild(act);
      card.append(poster, body);
      grid.appendChild(card);
    });
  }

  async function toggleJobFavorite(jobId, fav) {
    try {
      const res = await fetch(`/api/jobs/${jobId}/favorite`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ favorite: Boolean(fav) }),
      });
      if (!res.ok) return;
      const target = state.jobsList.find((x) => x.job_id === jobId);
      if (target) target.favorite = Boolean(fav);
      updateGalleryKpis();
      renderGalleryVideos();
      if ($("galleryLightbox").classList.contains("open") && state.filteredGalleryJobs[state.lightboxIndex]?.job_id === jobId) {
        updateLightboxUi(state.filteredGalleryJobs[state.lightboxIndex]);
      }
      showToast(fav ? "Added to Favorites ★" : "Removed from Favorites", "info");
    } catch {}
  }

  async function renameJobPrompt(jobId, currentTitle) {
    const next = window.prompt("Rename project title:", currentTitle || jobId);
    if (!next || !next.trim() || next.trim() === currentTitle) return;
    try {
      const res = await fetch(`/api/jobs/${jobId}/rename`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: next.trim() }),
      });
      const d = await res.json();
      if (!res.ok) throw new Error(d.detail || "Rename failed");
      const target = state.jobsList.find((x) => x.job_id === jobId);
      if (target) target.title = d.title;
      populateProjectDropdown(state.jobsList);
      renderGalleryVideos();
      if ($("galleryLightbox").classList.contains("open") && state.filteredGalleryJobs[state.lightboxIndex]?.job_id === jobId) {
        updateLightboxUi(state.filteredGalleryJobs[state.lightboxIndex]);
      }
      showToast(`Renamed to '${d.title}' ✓`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  async function deleteJobById(jobId, label) {
    if (!window.confirm(`Delete project '${label}' and its generated files from disk?`)) return;
    try {
      const res = await fetch(`/api/jobs/${jobId}`, { method: "DELETE" });
      const d = await res.json();
      if (!res.ok) throw new Error(d.detail || "Delete failed");
      state.jobsList = state.jobsList.filter((x) => x.job_id !== jobId);
      if (state.activeJobId === jobId) {
        state.activeJobId = state.jobsList[0]?.job_id || null;
        if (state.activeJobId) selectJob(state.activeJobId);
        else {
          $("jobCard").style.display = "none";
          $("prodEmptyState").style.display = "block";
        }
      }
      populateProjectDropdown(state.jobsList);
      updateGalleryKpis();
      renderGalleryVideos();
      showToast(`Deleted '${label}'`, "info");
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  // ==================== CINEMA LIGHTBOX MODAL ====================
  function updateLightboxUi(j) {
    if (!j) return;
    const vidUrl = jobPlayableUrl(j);
    const title = j.title || j.job_id;
    $("lightboxTitle").textContent = title;
    $("lightboxStatusBadge").textContent = j.status;
    $("lightboxStatusBadge").className = `badge ${j.status}`;
    $("lightboxFavBtn").className = `fav-btn ${j.favorite ? "is-fav" : ""}`;
    $("lightboxCreatedText").textContent = j.created_at || "";
    $("lightboxStoryText").textContent = j.story_prompt ? `Story: ${j.story_prompt}` : "";

    const chips = [];
    if (j.aspect_ratio) chips.push(j.aspect_ratio);
    if (j.audio_duration) chips.push(`${formatDuration(j.audio_duration)}`);
    if (j.upscale_mode) chips.push(j.upscale_mode);
    if (j.blender_finished_file) chips.push("Blender · "+finishes.label(j.blender_finish_preset));
    if (j.unet_model) chips.push(j.unet_model.replace(/\.safetensors$/i, ""));
    $("lightboxMetaChips").innerHTML = chips.map((c) => `<span class="chip">${escapeHtml(c)}</span>`).join("");

    const vEl = $("lightboxVideo");
    const sEl = $("lightboxSheetImg");
    state.lightboxShowingSheet = false;
    vEl.style.display = "block";
    sEl.style.display = "none";
    if (vidUrl) {
      if (vEl.dataset.src !== vidUrl) {
        vEl.src = vidUrl;
        vEl.dataset.src = vidUrl;
      }
      vEl.play().catch(() => {});
    }
    $("lightboxDownloadFinalBtn").href = vidUrl || "#";
    $("lightboxDownloadFinalBtn").download = `${title}_final.mp4`;
    if (j.assembled_file && j.final_file && j.assembled_file !== j.final_file) {
      $("lightboxDownloadRawBtn").style.display = "inline-flex";
      $("lightboxDownloadRawBtn").href = `/api/jobs/${j.job_id}/files/${j.assembled_file}`;
    } else {
      $("lightboxDownloadRawBtn").style.display = "none";
    }
    if (j.contact_sheet_file) {
      $("lightboxToggleSheetBtn").style.display = "inline-flex";
      $("lightboxToggleSheetBtn").textContent = "View Contact Sheet";
      sEl.src = `/api/jobs/${j.job_id}/files/${j.contact_sheet_file}`;
    } else {
      $("lightboxToggleSheetBtn").style.display = "none";
    }
  }

  function openLightboxAt(idx) {
    const list = state.filteredGalleryJobs;
    if (!list.length || idx < 0 || idx >= list.length) return;
    state.lightboxIndex = idx;
    $("galleryLightbox").classList.add("open");
    updateLightboxUi(list[idx]);
  }

  function openJobInLightbox(jobId) {
    state.filteredGalleryJobs = getFilteredGalleryJobs();
    let idx = state.filteredGalleryJobs.findIndex((x) => x.job_id === jobId);
    if (idx < 0) {
      state.filteredGalleryJobs = [...state.jobsList];
      idx = state.filteredGalleryJobs.findIndex((x) => x.job_id === jobId);
    }
    if (idx >= 0) openLightboxAt(idx);
  }

  function closeLightbox() {
    $("galleryLightbox").classList.remove("open");
    $("lightboxVideo").pause();
  }

  $("lightboxCloseBtn").onclick = closeLightbox;
  $("galleryLightbox").onclick = (e) => {
    if (e.target === $("galleryLightbox")) closeLightbox();
  };
  $("lightboxPrevBtn").onclick = () => {
    const len = state.filteredGalleryJobs.length;
    if (!len) return;
    openLightboxAt((state.lightboxIndex - 1 + len) % len);
  };
  $("lightboxNextBtn").onclick = () => {
    const len = state.filteredGalleryJobs.length;
    if (!len) return;
    openLightboxAt((state.lightboxIndex + 1) % len);
  };
  $("lightboxFavBtn").onclick = () => {
    const j = state.filteredGalleryJobs[state.lightboxIndex];
    if (j) toggleJobFavorite(j.job_id, !j.favorite);
  };
  $("lightboxRenameBtn").onclick = () => {
    const j = state.filteredGalleryJobs[state.lightboxIndex];
    if (j) renameJobPrompt(j.job_id, j.title || j.job_id);
  };
  $("lightboxOpenProdBtn").onclick = () => {
    const j = state.filteredGalleryJobs[state.lightboxIndex];
    closeLightbox();
    if (j) {
      selectJob(j.job_id);
      switchMainTab("tabProduction");
    }
  };
  $("lightboxToggleSheetBtn").onclick = () => {
    state.lightboxShowingSheet = !state.lightboxShowingSheet;
    $("lightboxVideo").style.display = state.lightboxShowingSheet ? "none" : "block";
    $("lightboxSheetImg").style.display = state.lightboxShowingSheet ? "block" : "none";
    $("lightboxToggleSheetBtn").textContent = state.lightboxShowingSheet ? "Back to Video" : "View Contact Sheet";
    if (state.lightboxShowingSheet) $("lightboxVideo").pause();
  };

  document.addEventListener("keydown", (e) => {
    if (!$("galleryLightbox").classList.contains("open")) return;
    if (e.key === "Escape") closeLightbox();
    else if (e.key === "ArrowLeft") $("lightboxPrevBtn").click();
    else if (e.key === "ArrowRight") $("lightboxNextBtn").click();
  });

  // Gallery Filter Listeners
  document.querySelectorAll("#galleryStatusFilters .filter-pill").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll("#galleryStatusFilters .filter-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.galStatusFilter = btn.dataset.statusFilter;
      renderGalleryVideos();
    };
  });
  document.querySelectorAll("#galleryImgKindFilters .filter-pill").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll("#galleryImgKindFilters .filter-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.galImgFilter = btn.dataset.imgFilter;
      renderGalleryImages();
    };
  });
  $("gallerySearch").oninput = renderGalleryVideos;
  $("galleryAspectFilter").onchange = renderGalleryVideos;
  $("gallerySort").onchange = renderGalleryVideos;
  $("galleryDensityBtn").onclick = () => {
    state.galCompact = !state.galCompact;
    $("galleryDensityBtn").textContent = state.galCompact ? "Comfort" : "Compact";
    renderGalleryVideos();
  };
  $("refreshGalleryBtn").onclick = refreshGalleryVault;

  async function refreshGalleryAssetsOnly() {
    try {
      const res = await fetch("/api/gallery/assets");
      const d = await res.json();
      if (d.ok) {
        state.galleryAssets = { previs: d.previs || [], images: d.images || [] };
        updateGalleryKpis();
        renderGalleryPrevis();
        renderGalleryImages();
      }
    } catch {}
  }

  async function refreshGalleryVault() {
    await Promise.all([loadJobsList(false), refreshGalleryAssetsOnly()]);
  }

  async function loadJobsList(autoSelectFirst = false) {
    try {
      const res = await fetch("/api/jobs");
      const jobs = await res.json();
      state.jobsList = Array.isArray(jobs) ? jobs : [];
      populateProjectDropdown(state.jobsList);
      updateNavbarJobPill(state.jobsList);
      updateGalleryKpis();
      renderGalleryVideos();
      if (autoSelectFirst && state.jobsList.length && !state.activeJobId) {
        selectJob(state.jobsList[0].job_id);
      }
    } catch {}
  }

  // ==================== 3D BLENDER & DAZ STUDIO ====================
  document.querySelectorAll(".studio-tab").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".studio-tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".studio-pane").forEach((p) => { p.style.display = "none"; });
      btn.classList.add("active");
      const pane = $(btn.dataset.pane);
      if (pane) pane.style.display = "block";
    };
  });

  function getSelectedCharCollections() {
    const checks = Array.from(document.querySelectorAll("#charCollectionsBox input[type=checkbox]"));
    return checks.filter((c) => c.checked).map((c) => c.value);
  }

  function selectBlenderCharacter(charId) {
    state.selectedCharId = charId;
    const c = state.blenderChars.find((x) => x.id === charId);
    $("selectedCharName").textContent = c ? `${c.name} (${c.rig_family}${c.mustard_pose_compatible ? " · Mustard Poses OK" : ""})` : "None";
    $("renderCharSheetBtn").disabled = !c;
    const box = $("charCollectionsBox");
    box.innerHTML = "";
    if (!c) {
      box.textContent = "Pick a character card above";
      return;
    }
    const defaults = new Set(c.default_collections || []);
    (c.collections || []).slice(0, 12).forEach((colName) => {
      const lbl = document.createElement("label");
      lbl.style.cssText = "display:inline-flex;align-items:center;gap:4px;cursor:pointer;background:#07131c;padding:2px 7px;border-radius:6px;border:1px solid var(--border);";
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.value = colName;
      chk.checked = defaults.has(colName);
      lbl.append(chk, document.createTextNode(colName));
      box.appendChild(lbl);
    });
    if ($("previsCharacterSelect")) $("previsCharacterSelect").value = charId;
    renderBlenderCharacterCards();
  }

  function renderBlenderCharacterCards() {
    const q = ($("charSearchInput").value || "").trim().toLowerCase();
    const catF = $("charCategoryFilter")?.value || "all";
    const grid = $("charLibGrid");
    grid.innerHTML = "";
    const filtered = state.blenderChars.filter((c) => {
      const cat = (c.category || "").toLowerCase();
      if (catF === "characters" && !cat.startsWith("character_")) return false;
      else if (catF === "environments" && cat !== "gifdoozer_environment" && cat !== "gifdoozer_scene") return false;
      else if (catF !== "all" && catF !== "characters" && catF !== "environments" && cat !== catF) return false;
      return !q || c.name.toLowerCase().includes(q) || c.id.toLowerCase().includes(q) || (c.rig_family || "").toLowerCase().includes(q);
    });
    if (!filtered.length) {
      grid.innerHTML = `<div class="muted">No matching assets loaded for this category/filter.</div>`;
      return;
    }
    filtered.forEach((c) => {
      const card = document.createElement("div");
      card.className = `lib-card ${state.selectedCharId === c.id ? "selected" : ""}`;
      card.onclick = () => selectBlenderCharacter(c.id);
      const im = document.createElement("img");
      if (c.has_preview) im.src = `/api/blender/library/preview/${encodeURIComponent(c.id)}`;
      const body = document.createElement("div");
      body.className = "lib-card-body";
      body.innerHTML = `
        <div class="lib-card-title" title="${escapeHtml(c.name)}">${escapeHtml(c.name)}</div>
        <div class="lib-card-sub">${escapeHtml(c.texture_status)} · ${c.mustard_pose_compatible ? "Poses ✓" : escapeHtml((c.rig_family || "").slice(0, 14))}</div>
      `;
      card.append(im, body);
      grid.appendChild(card);
    });
  }

  async function loadBlenderCharacterLibrary() {
    const inc = $("includeBrokenChars").checked;
    try {
      const res = await fetch(`/api/blender/library/characters?include_broken=${inc ? "true" : "false"}`);
      const d = await res.json();
      if (d.ok) {
        state.blenderChars = d.characters || [];
        $("studio3dKpiChars").textContent = String(state.blenderChars.length);
        if ($("studio3dKpiPoses") && d.pose_count !== undefined) {
          $("studio3dKpiPoses").textContent = String(d.pose_count);
        }
        const pSel = $("previsCharacterSelect");
        pSel.innerHTML = `<option value="">3D Silhouette (Blocking)</option>`;
        state.blenderChars.forEach((c) => {
          const opt = document.createElement("option");
          opt.value = c.id;
          opt.textContent = `${c.name} (3D)`;
          pSel.appendChild(opt);
        });
        updateBlenderLibSummary();
        renderBlenderCharacterCards();
      }
    } catch {}
  }

  async function loadMustardPoses(q = "") {
    try {
      const res = await fetch(`/api/blender/library/poses?q=${encodeURIComponent(q)}&limit=100`);
      const d = await res.json();
      if (d.ok) {
        state.mustardPoses = d.poses || [];
        const sel = $("charPoseSelect");
        const cur = sel.value;
        const endSel = $("previsEndPoseSelect");
        const endCur = endSel ? endSel.value : "";
        sel.innerHTML = `<option value="">Default Rest / Scene Pose</option>`;
        if (endSel) endSel.innerHTML = `<option value="">Same as Start Pose</option>`;
        state.mustardPoses.forEach((p) => {
          const opt = document.createElement("option");
          opt.value = p.name;
          opt.textContent = `${p.name} (${p.catalog})`;
          sel.appendChild(opt);
          if (endSel) endSel.appendChild(opt.cloneNode(true));
        });
        if (cur) sel.value = cur;
        if (endSel && endCur) endSel.value = endCur;
        updateBlenderLibSummary();
      }
    } catch {}
  }

  $("charSearchInput").oninput = renderBlenderCharacterCards;
  if ($("charCategoryFilter")) $("charCategoryFilter").onchange = renderBlenderCharacterCards;
  $("includeBrokenChars").onchange = loadBlenderCharacterLibrary;
  $("refreshCharLibBtn").onclick = loadBlenderCharacterLibrary;
  $("poseFilterInput").onchange = () => loadMustardPoses($("poseFilterInput").value);

  async function pollRescanUntilDone() {
    const st = $("rescanStatusText");
    const btn = $("rescanInventoryBtn");
    for (let i = 0; i < 120; i++) {
      await new Promise((r) => setTimeout(r, 1200));
      try {
        const res = await fetch("/api/library/rescan/status");
        const d = await res.json();
        if (st) st.textContent = d.message || "Scanning...";
        if (!d.running) {
          if (btn) btn.disabled = false;
          if (d.last_ok) {
            if (st) st.style.color = "#86efac";
            showToast("Blender & DAZ asset inventories updated ✓", "ok");
            await Promise.all([loadBlenderCharacterLibrary(), loadMustardPoses(), searchDazLibrary()]);
          } else {
            if (st) st.style.color = "#fca5a5";
          }
          break;
        }
      } catch {
        break;
      }
    }
    if (btn) btn.disabled = false;
  }

  if ($("rescanInventoryBtn")) {
    $("rescanInventoryBtn").onclick = async () => {
      const btn = $("rescanInventoryBtn");
      const st = $("rescanStatusText");
      btn.disabled = true;
      if (st) {
        st.style.color = "";
        st.textContent = "Rescanning DAZ archives and Blender 5.2 assets (incremental cache)...";
      }
      try {
        await fetch("/api/library/rescan?scope=all", { method: "POST" });
        pollRescanUntilDone();
      } catch (err) {
        btn.disabled = false;
        showToast(`Rescan error: ${err.message}`, "err");
      }
    };
  }

  $("renderCharSheetBtn").onclick = async () => {
    if (!state.selectedCharId) return;
    const btn = $("renderCharSheetBtn");
    const st = $("charSheetStatus");
    btn.disabled = true;
    st.style.color = "";
    st.textContent = `Rendering 4 turnaround views + 2x2 sheet for '${state.selectedCharId}' in Blender 5.2 (~20-45s)...`;
    const fd = new FormData();
    fd.append("character_id", state.selectedCharId);
    fd.append("collections", JSON.stringify(getSelectedCharCollections()));
    fd.append("pose_name", $("charPoseSelect").value);
    try {
      const res = await fetch("/api/blender/character-sheet", { method: "POST", body: fd });
      const d = await res.json();
      if (!res.ok || !d.ok) throw new Error(d.detail || "Turnaround render failed");
      state.charSheetResult = d;
      st.style.color = "#86efac";
      st.textContent = `Turnaround sheet ready (${d.width}x${d.height}) ✓`;
      $("charSheetImg").src = d.sheet_url;
      $("charSheetResult").style.display = "block";
      if (d.blend_url) {
        $("downloadCharBlendLink").href = d.blend_url;
        $("downloadCharBlendLink").style.display = "inline-flex";
      }
      const strip = $("charViewsStrip");
      strip.innerHTML = "";
      (d.views || []).forEach((v) => {
        const wrap = document.createElement("div");
        wrap.className = "thumb-item";
        wrap.style.width = "68px";
        const im = document.createElement("img");
        im.src = v.url;
        im.style.cssText = "width:68px;height:68px;object-fit:cover;";
        im.title = v.label;
        wrap.appendChild(im);
        strip.appendChild(wrap);
      });
      refreshGalleryAssetsOnly();
    } catch (err) {
      st.style.color = "#fca5a5";
      st.textContent = `Turnaround render error: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  };

  $("useCharSheetBtn").onclick = async () => {
    const r = state.charSheetResult;
    if (!r) return;
    const f = await urlToFile(r.sheet_url, `${r.character_id}_sheet.png`, "image/png");
    state.charRefs = [f];
    renderCharRefThumbs();
    updateGenerateReady();
    showToast("Locked 2x2 Character Sheet into Create Character Ref ✓", "ok");
  };

  $("useCharViewsBtn").onclick = async () => {
    const r = state.charSheetResult;
    if (!r?.views?.length) return;
    const files = [];
    for (const v of r.views.slice(0, 4)) {
      files.push(await urlToFile(v.url, `${r.character_id}_${v.filename}`, "image/png"));
    }
    state.charRefs = files;
    renderCharRefThumbs();
    updateGenerateReady();
    showToast(`Locked ${files.length} turnaround views into Create Character Refs ✓`, "ok");
  };

  $("renderStageBtn").onclick = async () => {
    const btn = $("renderStageBtn");
    const st = $("stageStatusText");
    btn.disabled = true;
    st.style.color = "";
    st.textContent = "Rendering 3D stage camera angles via Blender 5.2 EEVEE (~15-30s)...";
    const fd = new FormData();
    fd.append("preset", $("stagePreset").value);
    fd.append("aspect_ratio", $("aspectRatio").value);
    fd.append("num_angles", $("stageAngles").value);
    fd.append("accent_color", $("stageAccentColor").value);
    fd.append("stage_mode", $("stageMode").value);
    if ($("stageMode").value === "photo_in_stage" && state.images.length > 0) {
      fd.append("subject_image", state.images[0]);
    }
    if ($("stageMode").value === "character_3d" && state.selectedCharId) {
      fd.append("character_id", state.selectedCharId);
      fd.append("character_collections", JSON.stringify(getSelectedCharCollections()));
      fd.append("pose_name", $("charPoseSelect").value);
    }
    try {
      const res = await fetch("/api/blender/stage", { method: "POST", body: fd });
      const d = await res.json();
      if (!res.ok || !d.ok) throw new Error(d.detail || "Stage render failed");
      state.stageImages = d.images || [];
      st.style.color = "#86efac";
      st.textContent = `Rendered ${state.stageImages.length} angles (${d.width}x${d.height}, ${d.preset}) via Blender 5.2 ✓`;
      if (d.blend_url) {
        $("downloadBlendLink").href = d.blend_url;
        $("downloadBlendLink").style.display = "inline-flex";
      }
      $("addAllStageBtn").style.display = state.stageImages.length ? "inline-flex" : "none";
      const grid = $("stagePreviewGrid");
      grid.innerHTML = "";
      state.stageImages.forEach((item) => {
        const wrap = document.createElement("div");
        wrap.className = "thumb-item";
        wrap.style.width = "110px";
        const im = document.createElement("img");
        im.src = item.url;
        im.style.width = "110px";
        im.style.height = "92px";
        im.title = item.label;
        const bar = document.createElement("div");
        bar.className = "thumb-actions";
        const addBtn = document.createElement("button");
        addBtn.type = "button";
        addBtn.className = "mini-btn";
        addBtn.textContent = "+ Use";
        addBtn.onclick = async () => {
          await addStageUrlToPictures(item.url, item.filename);
          showToast(`Added '${item.filename}' to Create Pictures ✓`, "ok");
        };
        const photoBtn = document.createElement("button");
        photoBtn.type = "button";
        photoBtn.className = "mini-btn";
        photoBtn.textContent = "✨";
        photoBtn.title = "Photorealize 3D angle & add to Create Pictures";
        photoBtn.onclick = async () => {
          try {
            const raw = await urlToFile(item.url, item.filename, "image/png");
            const pf = await photorealizeFile(raw, photoBtn, st);
            state.images.push(pf);
            renderThumbs();
            updateGenerateReady();
            st.style.color = "#86efac";
            st.textContent = `Photorealized '${item.filename}' -> '${pf.name}' added to Create ✓`;
            refreshGalleryAssetsOnly();
          } catch (err) {
            st.style.color = "#fca5a5";
            st.textContent = `Photorealize error: ${err.message}`;
          }
        };
        bar.append(addBtn, photoBtn);
        wrap.append(im, bar);
        grid.appendChild(wrap);
      });
      refreshGalleryAssetsOnly();
    } catch (err) {
      st.style.color = "#fca5a5";
      st.textContent = `Blender stage error: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  };

  $("addAllStageBtn").onclick = async () => {
    if (!state.stageImages.length) return;
    for (const item of state.stageImages) {
      await addStageUrlToPictures(item.url, item.filename);
    }
    showToast(`Added ${state.stageImages.length} stage angles to Create Pictures ✓`, "ok");
  };

  $("renderPrevisBtn").onclick = async () => {
    const btn = $("renderPrevisBtn");
    const st = $("previsStatusText");
    btn.disabled = true;
    st.style.color = "";
    st.textContent = "Rendering animated 3D Pre-Vis motion clip + depth/normal passes via Blender 5.2 (~15-35s)...";
    const fd = new FormData();
    fd.append("preset", $("previsPreset").value);
    fd.append("camera_move", $("previsCameraMove").value);
    fd.append("aspect_ratio", $("aspectRatio").value);
    fd.append("duration_sec", $("previsDuration").value);
    fd.append("accent_color", $("previsAccentColor").value);
    const charId = $("previsCharacterSelect").value;
    fd.append("character_id", charId);
    if (charId && charId === state.selectedCharId) {
      fd.append("collections", JSON.stringify(getSelectedCharCollections()));
    }
    fd.append("pose_name", $("charPoseSelect").value);
    fd.append("end_pose_name", $("previsEndPoseSelect").value);
    fd.append("export_passes", $("previsExportPasses").checked ? "true" : "false");
    try {
      const res = await fetch("/api/blender/previs", { method: "POST", body: fd });
      const d = await res.json();
      if (!res.ok || !d.ok) throw new Error(d.detail || "Pre-Vis failed");
      state.previsResult = d;
      st.style.color = "#86efac";
      const passesBadge = (d.depth_video_url || d.normal_video_url) ? " + Depth/Normal" : "";
      st.textContent = `3D Pre-Vis ready (${d.width}x${d.height}, ${d.frames}f, ${d.camera_move}${passesBadge}) ✓`;
      $("previsVideo").src = d.video_url;
      $("previsResultBox").style.display = "block";
      $("usePrevisDepthBtn").style.display = d.depth_video_url ? "inline-flex" : "none";
      $("usePrevisNormalBtn").style.display = d.normal_video_url ? "inline-flex" : "none";
      if (d.depth_video_url) {
        $("downloadPrevisDepthLink").href = d.depth_video_url;
        $("downloadPrevisDepthLink").style.display = "inline-flex";
      } else {
        $("downloadPrevisDepthLink").style.display = "none";
      }
      if (d.normal_video_url) {
        $("downloadPrevisNormalLink").href = d.normal_video_url;
        $("downloadPrevisNormalLink").style.display = "inline-flex";
      } else {
        $("downloadPrevisNormalLink").style.display = "none";
      }
      if (d.blend_url) {
        $("downloadPrevisBlendLink").href = d.blend_url;
        $("downloadPrevisBlendLink").style.display = "inline-flex";
      }
      refreshGalleryAssetsOnly();
    } catch (err) {
      st.style.color = "#fca5a5";
      st.textContent = `Pre-Vis error: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  };

  $("usePrevisMotionOnlyBtn").onclick = async () => {
    const r = state.previsResult;
    if (!r) return;
    const vid = await urlToFile(r.video_url, r.video_file || "previs_motion.mp4", "video/mp4");
    setMotionRefFile(vid);
    showToast("Loaded 3D Pre-Vis as Motion Ref (<Video 1>) ✓", "ok");
  };

  $("usePrevisBtn").onclick = async () => {
    const r = state.previsResult;
    if (!r) return;
    const vid = await urlToFile(r.video_url, r.video_file || "previs_motion.mp4", "video/mp4");
    setMotionRefFile(vid);
    await addStageUrlToPictures(r.first_frame_url, r.first_frame_file || "previs_first_frame.png");
    showToast("Loaded Pre-Vis as Motion Ref + Start Frame ✓", "ok");
  };

  $("photorealPrevisBtn").onclick = async () => {
    const r = state.previsResult;
    if (!r?.first_frame_url) return;
    try {
      const raw = await urlToFile(r.first_frame_url, r.first_frame_file || "previs_first_frame.png", "image/png");
      const pf = await photorealizeFile(raw, $("photorealPrevisBtn"), $("previsStatusText"));
      const vid = await urlToFile(r.video_url, r.video_file || "previs_motion.mp4", "video/mp4");
      setMotionRefFile(vid);
      state.images.push(pf);
      renderThumbs();
      updateGenerateReady();
      $("previsStatusText").style.color = "#86efac";
      $("previsStatusText").textContent = "Photorealized 1st Frame via ComfyUI H3 + Loaded Motion Ref ✓";
      showToast("Photorealized Pre-Vis 1st Frame staged in Create ✓", "ok");
      refreshGalleryAssetsOnly();
    } catch (err) {
      $("previsStatusText").style.color = "#fca5a5";
      $("previsStatusText").textContent = `Photorealize error: ${err.message}`;
    }
  };

  $("usePrevisDepthBtn").onclick = async () => {
    const r = state.previsResult;
    if (!r?.depth_video_url) return;
    const vid = await urlToFile(r.depth_video_url, "previs_depth.mp4", "video/mp4");
    setControlVideoFile(vid);
    showToast("Loaded Z-Depth pass as FunControlNet Guide ✓", "ok");
  };

  $("usePrevisNormalBtn").onclick = async () => {
    const r = state.previsResult;
    if (!r?.normal_video_url) return;
    const vid = await urlToFile(r.normal_video_url, "previs_normal.mp4", "video/mp4");
    setControlVideoFile(vid);
    showToast("Loaded Normal pass as FunControlNet Guide ✓", "ok");
  };

  async function searchDazLibrary() {
    const q = $("dazSearchInput").value.trim();
    const fig = $("dazFigureSelect").value;
    const tp = $("dazTypeSelect").value;
    const st = $("dazStatusText");
    const grid = $("dazLibGrid");
    try {
      const res = await fetch(`/api/daz/library?q=${encodeURIComponent(q)}&figure=${encodeURIComponent(fig)}&asset_type=${encodeURIComponent(tp)}&limit=36`);
      const d = await res.json();
      if (!d.ok) {
        st.textContent = d.error || "DAZ library unavailable";
        return;
      }
      const prods = d.products || [];
      $("studio3dKpiDaz").textContent = String(d.total_products || prods.length);
      st.textContent = `Showing ${prods.length} of ${d.total_products || "?"} DAZ 3D products (click Stage to extract into My Library)`;
      grid.innerHTML = "";
      prods.forEach((p) => {
        const card = document.createElement("div");
        card.className = "lib-card";
        card.style.cursor = "default";
        const im = document.createElement("img");
        if (p.has_preview) im.src = `/api/daz/preview/${encodeURIComponent(p.id)}`;
        const body = document.createElement("div");
        body.className = "lib-card-body";
        const figs = (p.figures || []).join(",") || "?";
        body.innerHTML = `
          <div class="lib-card-title" title="${escapeHtml(p.name)}">${escapeHtml(p.name)}</div>
          <div class="lib-card-sub">${escapeHtml(figs)} · ${p.size_mb} MB</div>
        `;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "mini-btn";
        btn.style.cssText = "margin-top:4px;width:100%;border:1px solid var(--border);border-radius:6px;padding:4px;color:" + (p.staged ? "#86efac" : "#e2e8f0");
        btn.textContent = p.staged ? "Staged ✓ (Re-stage)" : "Stage to DAZ";
        btn.onclick = async () => {
          btn.disabled = true;
          btn.textContent = "Staging...";
          const fd = new FormData();
          fd.append("product_id", p.id);
          try {
            const sres = await fetch("/api/daz/stage", { method: "POST", body: fd });
            const sd = await sres.json();
            if (!sres.ok || !sd.ok) throw new Error(sd.detail || "Stage failed");
            btn.textContent = "Staged ✓";
            btn.style.color = "#86efac";
            st.textContent = `Staged '${p.name}' (${sd.extracted_files} files) into ${sd.target_dir}`;
          } catch (err) {
            btn.textContent = "Stage Failed";
            st.textContent = `DAZ stage error: ${err.message}`;
          } finally {
            btn.disabled = false;
          }
        };
        body.appendChild(btn);
        card.append(im, body);
        grid.appendChild(card);
      });
    } catch {}
  }

  $("dazSearchBtn").onclick = searchDazLibrary;
  $("dazFigureSelect").onchange = searchDazLibrary;
  $("dazTypeSelect").onchange = searchDazLibrary;
  $("dazSearchInput").onkeydown = (e) => { if (e.key === "Enter") searchDazLibrary(); };

  // ==================== AI ENGINE & SETTINGS ====================
  function renderLoras() {
    const box = $("loraList");
    box.innerHTML = "";
    if (!state.loras.length) {
      updateEngineSummaryChips();
      box.innerHTML = `<div class="muted">No extra Power LoRAs configured. Click "+ Add LoRA" to add one.</div>`;
    }
    state.loras.forEach((entry, idx) => {
      const row = document.createElement("div");
      row.style.cssText = "display:grid;grid-template-columns:auto 1fr 96px auto;gap:8px;align-items:center;";

      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.checked = Boolean(entry.on);
      chk.onchange = () => {
        entry.on = chk.checked;
        updateEngineSummaryChips();
      };

      const sel = document.createElement("select");
      const opts = Array.from(new Set([...(entry.lora ? [entry.lora] : []), ...state.availableLoras]));
      if (!opts.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No LoRAs loaded (click Refresh LoRAs)";
        sel.appendChild(opt);
      } else {
        sel.add(new Option("Choose a LoRA", ""));
        opts.forEach((name) => {
          const opt = document.createElement("option");
          opt.value = name;
          opt.textContent = name;
          sel.appendChild(opt);
        });
      }
      sel.value = entry.lora || "";
      entry.lora = sel.value;
      sel.onchange = () => {
        entry.lora = sel.value;
        updateEngineSummaryChips();
      };

      const strInput = document.createElement("input");
      strInput.type = "number";
      strInput.step = "0.05";
      strInput.min = "-4";
      strInput.max = "4";
      strInput.value = entry.strength ?? 1.0;
      strInput.onchange = () => {
        const val = parseFloat(strInput.value);
        entry.strength = Number.isFinite(val) ? val : 1.0;
      };

      const rm = document.createElement("button");
      rm.type = "button";
      rm.className = "mini-btn";
      rm.textContent = "×";
      rm.style.fontSize = "16px";
      rm.onclick = () => {
        state.loras.splice(idx, 1);
        renderLoras();
      };

      row.append(chk, sel, strInput, rm);
      box.appendChild(row);
    });
    updateEngineSummaryChips();
  }

  async function refreshAvailableLoras() {
    const url = $("comfyUrl").value.trim();
    try {
      const res = await fetch(`/api/comfy/loras?url=${encodeURIComponent(url)}`);
      const d = await res.json();
      if (d.ok && Array.isArray(d.loras)) {
        state.availableLoras = d.loras;
        renderLoras();
      }
    } catch {}
  }

  $("addLoraBtn").onclick = () => {
    state.loras.push({ on: true, lora: "", strength: 1.0 });
    renderLoras();
  };
  $("refreshLorasBtn").onclick = refreshAvailableLoras;

  function renderUnetModels(selectedValue) {
    const sel = $("unetModel");
    const current = selectedValue || sel.value || "minimax_h3_ref2va_pruned_int8_convrot.safetensors";
    const opts = Array.from(new Set([...(current ? [current] : []), ...state.availableModels]));
    sel.innerHTML = "";
    opts.forEach((name) => {
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      sel.appendChild(opt);
    });
    sel.value = current;
    updateEngineSummaryChips();
  }

  async function refreshAvailableModels() {
    const url = $("comfyUrl").value.trim();
    try {
      const res = await fetch(`/api/comfy/models?url=${encodeURIComponent(url)}`);
      const d = await res.json();
      if (d.ok && Array.isArray(d.models)) {
        state.availableModels = d.models.filter(name=>!name.toLowerCase().includes("minimax_h3_image_"));
        renderUnetModels($("unetModel").value);
      }
    } catch {}
  }
  $("refreshModelsBtn").onclick = refreshAvailableModels;

  function renderFunPatches(selectedValue) {
    const sel = $("funControlPatch");
    const current = selectedValue !== undefined ? selectedValue : sel.value;
    sel.innerHTML = `<option value="">ControlNet Patch: Off</option>`;
    state.availablePatches.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p;
      opt.textContent = p;
      sel.appendChild(opt);
    });
    if (current && !state.availablePatches.includes(current)) {
      const opt = document.createElement("option");
      opt.value = current;
      opt.textContent = current;
      sel.appendChild(opt);
    }
    sel.value = current || "";
  }

  async function refreshAvailablePatches() {
    const url = $("comfyUrl").value.trim();
    try {
      const res = await fetch(`/api/comfy/patches?url=${encodeURIComponent(url)}`);
      const d = await res.json();
      if (d.ok && Array.isArray(d.patches)) {
        state.availablePatches = d.patches;
        renderFunPatches($("funControlPatch").value);
      }
    } catch {}
  }
  $("refreshPatchesBtn").onclick = refreshAvailablePatches;

  function collectSettingsPayload() {
    return {
      comfy_url: $("comfyUrl").value.trim(),
      prompt_ai_mode: $("promptAiMode").value,
      llm_base_url: $("llmBaseUrl").value.trim(),
      llm_model: $("llmModel").value.trim(),
      preserve_nsfw: $("preserveNsfw").checked,
      auto_lyrics: $("autoLyrics").checked,
      upscale_mode: $("upscaleMode").value,
      blender_finish_preset: $("blenderFinishPreset").value,
      blender_beat_reactive: $("blenderBeatReactive").checked,
      ref_image_size: $("refImageSize").value,
      chain_frames: parseInt($("chainFrames").value, 10) || 5,
      ref_binding_strength: parseFloat($("refBindingStrength").value) || 1.25,
      fun_controlnet_patch: $("funControlPatch").value,
      fun_controlnet_strength: parseFloat($("funControlStrength").value) || 0.75,
      aspect_ratio: $("aspectRatio").value,
      image_mode: $("imageMode").value,
      clip_seconds: parseFloat($("clipSeconds").value) || 12.0,
      unet_model: $("unetModel").value,
      relayvsr_chunk_len: parseInt($("relayvsrChunkLen").value, 10) || 16,
      custom_loras: state.loras,
    };
  }

  function applySettingsToForm(cfg) {
    if (!cfg) return;
    if (cfg.comfy_url) $("comfyUrl").value = cfg.comfy_url;
    if (cfg.prompt_ai_mode) $("promptAiMode").value = cfg.prompt_ai_mode;
    if (cfg.llm_base_url) $("llmBaseUrl").value = cfg.llm_base_url;
    if (cfg.llm_model !== undefined) $("llmModel").value = cfg.llm_model;
    if (cfg.preserve_nsfw !== undefined) $("preserveNsfw").checked = Boolean(cfg.preserve_nsfw);
    if (cfg.auto_lyrics !== undefined) $("autoLyrics").checked = Boolean(cfg.auto_lyrics);
    if (cfg.upscale_mode) $("upscaleMode").value = cfg.upscale_mode;
    if (cfg.blender_finish_preset) $("blenderFinishPreset").value = cfg.blender_finish_preset;
    if (cfg.blender_beat_reactive !== undefined) $("blenderBeatReactive").checked = Boolean(cfg.blender_beat_reactive);
    finishes.updateCreate();
    if (cfg.ref_image_size) $("refImageSize").value = cfg.ref_image_size;
    if (cfg.chain_frames !== undefined) $("chainFrames").value = String(cfg.chain_frames >= 5 ? 5 : 1);
    if (cfg.ref_binding_strength !== undefined) $("refBindingStrength").value = cfg.ref_binding_strength;
    if (cfg.fun_controlnet_patch !== undefined) renderFunPatches(cfg.fun_controlnet_patch);
    if (cfg.fun_controlnet_strength !== undefined) $("funControlStrength").value = cfg.fun_controlnet_strength;
    if (cfg.aspect_ratio) $("aspectRatio").value = cfg.aspect_ratio;
    if (cfg.image_mode) $("imageMode").value = cfg.image_mode;
    if (cfg.clip_seconds !== undefined) $("clipSeconds").value = cfg.clip_seconds;
    if (cfg.relayvsr_chunk_len !== undefined) $("relayvsrChunkLen").value = cfg.relayvsr_chunk_len;
    if (cfg.unet_model) renderUnetModels(cfg.unet_model);
    if (Array.isArray(cfg.custom_loras)) state.loras = cfg.custom_loras;
    renderLoras();
    updateEngineSummaryChips();
  }

  async function saveAllSettings(feedbackEl) {
    const payload = collectSettingsPayload();
    localStorage.setItem("mvs_prompt_ai_mode", payload.prompt_ai_mode);
    localStorage.setItem("mvs_llmBaseUrl", payload.llm_base_url);
    localStorage.setItem("mvs_llmModel", payload.llm_model);
    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const d = await res.json();
      if (!res.ok || !d.ok) throw new Error(d.detail || "Save failed");
      if ($("engineSaveStatus")) {
        $("engineSaveStatus").textContent = "Saved ✓";
        $("engineSaveStatus").style.color = "#86efac";
      }
      if (feedbackEl) {
        feedbackEl.textContent = "Saved to server config ✓";
        feedbackEl.style.color = "#86efac";
      }
      showToast("Settings saved to server config ✓", "ok");
    } catch (err) {
      if (feedbackEl) {
        feedbackEl.textContent = `Save error: ${err.message}`;
        feedbackEl.style.color = "#fca5a5";
      }
      showToast(`Save error: ${err.message}`, "err");
    }
  }

  function syncLlmPanel() {
    const mode = $("promptAiMode").value;
    $("llmPanel").style.display = mode === "openai_vlm" ? "block" : "none";
    localStorage.setItem("mvs_prompt_ai_mode", mode);
    updateEngineSummaryChips();
  }

  $("llmModelSelect").onchange = () => {
    if ($("llmModelSelect").value) {
      $("llmModel").value = $("llmModelSelect").value;
      localStorage.setItem("mvs_llmModel", $("llmModel").value);
    }
  };
  $("promptAiMode").onchange = syncLlmPanel;
  $("unetModel").onchange = updateEngineSummaryChips;
  $("chainFrames").onchange = updateEngineSummaryChips;
  $("refBindingStrength").onchange = updateEngineSummaryChips;
  async function refreshComfyCapabilities() {
    const url = $("comfyUrl").value.trim();
    const grid = $("comfyCapsGrid");
    const sum = $("comfyDiagSummary");
    const adv = $("comfyFlagsAdvice");
    if (!grid || !sum) return;
    try {
      const res = await fetch(`/api/comfy/capabilities?url=${encodeURIComponent(url)}`);
      const c = await res.json();
      if (!c.online) {
        sum.textContent = `ComfyUI unreachable (${c.error || "offline"})`;
        grid.innerHTML = "";
        if (adv) adv.innerHTML = "";
        return;
      }
      sum.textContent = `${c.gpu} · VRAM ${c.vram_free_gb}/${c.vram_total_gb} GB · RAM ${c.ram_free_gb}/${c.ram_total_gb} GB · ComfyUI ${c.comfy_version} · PyTorch ${c.pytorch_version}`;
      const options=await readCinema(url);
      if($("comfyUrl").value.trim()!==url)return;
      cinemaStatus={...options,url};
      updateEngineSummaryChips();
      const n = c.nodes || {};
      const f = c.flags || {};
      const badges = [
        ["pi-H3 1.5", !options.pi.length],
        ["Steppe H3 2×", !options.steppe.length],
        ["Timed guides", options.guides],
        ["WASH3LowVRAM", Boolean(n.WASH3LowVRAM)],
        ["SageAttention Flag", Boolean(f.sage_attention)],
        ["--fast Flag", Boolean(f.fast)],
        ["TS_FreeVRAM", Boolean(n.TS_FreeVRAM)],
        ["H3AdaLNLoRAFix", Boolean(n.H3AdaLNLoRAFix)],
        ["RIFE_VFI_Opt", Boolean(n.RIFE_VFI_Opt)],
        ["RelayVSR Streaming", Boolean(n.RelayVSRUpscaleStreaming)],
        ["--reserve-vram", Boolean(f.reserve_vram)],
        ["--cache-lru", Boolean(f.cache_lru)],
      ];
      grid.innerHTML = badges
        .map(([label, ok]) => `<div class="cap-pill ${ok ? "on" : "warn"}"><span>${escapeHtml(label)}</span><span>${ok ? "Ready ✓" : "Off"}</span></div>`)
        .join("");

      if (adv) {
        const rec = c.recommended_flags || [];
        if (rec.length) {
          const flagsStr = rec.join(" ");
          adv.innerHTML = `
            <div class="code-copy-box">
              <span><strong>Recommended ComfyUI Desktop Launch Flags for 12GB VRAM / 24GB RAM:</strong> <code>${escapeHtml(flagsStr)}</code></span>
              <span class="muted">Prevents OS VRAM starvation &amp; 24GB RAM swap bloat during long batches.</span>
            </div>
          `;
        } else {
          adv.innerHTML = `<div class="muted" style="margin-top:10px;color:#86efac;">All recommended ComfyUI 12GB VRAM &amp; RAM flags are active ✓</div>`;
        }
      }
    } catch (err) {
      sum.textContent = `Capability probe failed: ${err.message}`;
    }
  }
  if ($("refreshCapsBtn")) $("refreshCapsBtn").onclick = refreshComfyCapabilities;
  if ($("freeComfyVramBtn")) {
    $("freeComfyVramBtn").onclick = async () => {
      const url = $("comfyUrl").value.trim();
      const res = await fetch(`/api/comfy/free?url=${encodeURIComponent(url)}`, { method: "POST" });
      if (res.ok) {
        showToast("Freed ComfyUI models & VRAM cache ✓", "ok");
        refreshComfyStatus();
        refreshComfyCapabilities();
      }
    };
  }

  $("saveModelBtn").onclick = () => saveAllSettings($("llmStatusText"));
  $("saveDefaultsBtn").onclick = () => saveAllSettings($("readyHint"));
  $("saveEngineSettingsBtn").onclick = () => saveAllSettings(null);

  $("testLlmBtn").onclick = async () => {
    const base = $("llmBaseUrl").value.trim();
    $("llmStatusText").style.color = "";
    $("llmStatusText").textContent = "Connecting to local AI server...";
    try {
      const res = await fetch(`/api/llm/models?base_url=${encodeURIComponent(base)}`);
      const d = await res.json();
      if (d.ok) {
        const dl = $("llmModelsList");
        const sel = $("llmModelSelect");
        dl.innerHTML = "";
        sel.innerHTML = "";
        (d.models || []).forEach((m) => {
          const opt = document.createElement("option");
          opt.value = m;
          dl.appendChild(opt);
          const sopt = document.createElement("option");
          sopt.value = m;
          sopt.textContent = m;
          sel.appendChild(sopt);
        });
        sel.style.display = d.models?.length ? "block" : "none";
        if (d.models?.length) {
          if (!$("llmModel").value.trim()) {
            $("llmModel").value = d.models[0];
            localStorage.setItem("mvs_llmModel", d.models[0]);
          }
          sel.value = d.models.includes($("llmModel").value.trim()) ? $("llmModel").value.trim() : d.models[0];
        }
        $("llmStatusText").style.color = "#86efac";
        $("llmStatusText").textContent = `Connected to ${d.base_url} · Found ${d.models.length} model(s).`;
      } else {
        $("llmStatusText").style.color = "#fca5a5";
        $("llmStatusText").textContent = `Connection failed: ${d.error || "Unknown error"}`;
      }
    } catch (err) {
      $("llmStatusText").style.color = "#fca5a5";
      $("llmStatusText").textContent = `Connection error: ${err.message}`;
    }
  };

  // ==================== STARTUP ====================
  (async () => {
    try {
      const res = await fetch("/api/settings");
      if (res.ok) applySettingsToForm(await res.json());
    } catch {}
    ["llmBaseUrl", "llmModel"].forEach((id) => {
      const saved = localStorage.getItem("mvs_" + id);
      if (saved && !$(id).value) $(id).value = saved;
      $(id).onchange = () => localStorage.setItem("mvs_" + id, $(id).value);
    });
    const savedMode = localStorage.getItem("mvs_prompt_ai_mode");
    if (savedMode && !$("promptAiMode").value) $("promptAiMode").value = savedMode;
    syncLlmPanel();
    renderLoras();
    editor = window.createEditor({ state, $, showToast, updateGenerateReady, urlToFile,
      photorealizeFile, setMotionRefFile, setControlVideoFile });
    voiceStudio = window.createVoiceStudio({$,state,editor,showToast,updateGenerateReady,switchMainTab});
    imageStudio = window.createImageStudio({$,state,editor,showToast,updateGenerateReady,switchMainTab,stills,selectJob});
    if(state.mainTab==="tabImages")imageStudio.open();
    if(state.mainTab==="tabVoice")voiceStudio.open();
    editor.start(!location.hash || location.hash === "#create");
    updateGenerateReady();
    refreshAvailableLoras();
    refreshAvailableModels();
    refreshAvailablePatches();
    refreshComfyStatus();
    refreshComfyCapabilities();
    refreshBlenderStatus();
    loadBlenderCharacterLibrary();
    loadMustardPoses();
    searchDazLibrary();
    $("comfyUrl").addEventListener("change", () => {
      refreshComfyStatus();
      refreshComfyCapabilities();
      refreshAvailableLoras();
      refreshAvailableModels();
      refreshAvailablePatches();
    });
    setInterval(refreshComfyStatus, 5000);
    await Promise.all([loadJobsList(true), refreshGalleryAssetsOnly()]);

    const hash = window.location.hash.replace("#", "").toLowerCase();
    const map = {
      create: "tabCreate",
      voice: "tabVoice",
      images: "tabImages",
      production: "tabProduction",
      gallery: "tabGallery",
      studio3d: "tabStudio3d",
      engine: "tabEngine",
    };
    if (map[hash]) switchMainTab(map[hash]);
    window.addEventListener("hashchange", () => {
      const target = map[location.hash.slice(1)] || "tabCreate";
      if (target !== state.mainTab) switchMainTab(target);
    });
  })();
})();
