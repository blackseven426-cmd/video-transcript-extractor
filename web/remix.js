(function () {
  const state = {
    projectId: location.pathname.split('/').filter(Boolean).pop(),
    project: null,
    activeSlotId: null,
    plan: null,
    previewBatch: null,
    finalBatch: null,
    selected: new Set(),
    dragSlotId: null,
    clipQuery: '',
    saving: false,
    saveQueued: false,
    savePromise: null,
    pollTimer: null,
  };
  const root = () => document.getElementById('remix-root');
  const escapeHtml = value => String(value ?? '').replace(/[&<>'"]/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'})[char]);
  const uid = prefix => `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;

  async function api(url, options = {}) {
    const response = await fetch(url, options);
    const data = await response.json().catch(() => ({}));
    if (response.status === 401) { location.href = '/login'; throw new Error('请先登录'); }
    if (!response.ok) throw new Error(data.error || '请求失败');
    return data;
  }

  function toast(message, tone = 'info') {
    let stack = document.getElementById('toast-stack');
    if (!stack) { stack = document.createElement('div'); stack.id = 'toast-stack'; stack.className = 'toast-stack'; document.body.appendChild(stack); }
    const item = document.createElement('div'); item.className = `toast toast-${tone}`; item.textContent = message; stack.appendChild(item);
    setTimeout(() => item.classList.add('show'), 10);
    setTimeout(() => { item.classList.remove('show'); setTimeout(() => item.remove(), 220); }, 3200);
  }

  function normalizeProject(project) {
    const spec = project.spec;
    spec.slots ||= []; spec.audio_assets ||= [];
    spec.master_volume ??= 1; spec.main_track_volume ??= 1; spec.original_volume ??= 1; spec.bgm_duck_volume ??= .2;
    spec.target_count ||= 10; spec.seed ||= 2026; spec.dedupe ??= true;
    spec.slots.forEach(slot => {
      slot.enabled ??= true; slot.required ??= true; slot.sound_mode ||= 'main'; slot.duration_strategy ||= 'auto';
      slot.main_volume ??= 1; slot.original_volume ??= 1; slot.clip_assets ||= [];
      slot.clip_assets.forEach(clip => { clip.enabled ??= true; clip.volume ??= 1; clip.weight ??= 1; });
    });
    spec.audio_assets.forEach(audio => { audio.enabled ??= true; audio.volume ??= 1; audio.weight ??= 1; });
    return project;
  }

  async function open() {
    try {
      const data = await api(`/api/remix/projects/${state.projectId}`);
      state.project = normalizeProject(data.project);
      state.activeSlotId = state.project.spec.slots[0]?.id || null;
      document.getElementById('editor-project-name').textContent = state.project.name;
      document.title = `${state.project.name} · AI HUB`;
      await loadLatest();
      render();
      updateSaveLabel('✓ 已保存', false);
    } catch (error) {
      root().innerHTML = `<div class="empty-state error">${escapeHtml(error.message)}<br><a href="/#mix">返回项目列表</a></div>`;
    }
  }

  async function loadLatest() {
    const data = await api(`/api/remix/projects/${state.projectId}/latest-plan`);
    state.plan = data.plan;
    state.previewBatch = (data.batches || []).find(item => item.kind === 'preview') || null;
    state.finalBatch = (data.batches || []).find(item => item.kind === 'final') || null;
    if (state.previewBatch?.status === 'running' || state.previewBatch?.status === 'queued') pollBatch(state.previewBatch.id, 'preview');
    else if (state.finalBatch?.status === 'running' || state.finalBatch?.status === 'queued') pollBatch(state.finalBatch.id, 'final');
  }

  function calculateCapacity(spec) {
    const slots = spec.slots.filter(slot => slot.enabled !== false);
    if (!slots.length) return 0;
    let capacity = 1, needsAudio = spec.audio_type === 'bgm';
    for (const slot of slots) {
      const count = slot.clip_assets.filter(clip => clip.enabled !== false).length;
      if (!count && slot.required !== false) return 0;
      capacity *= Math.max(1, count + (slot.required === false ? 1 : 0));
      needsAudio ||= slot.sound_mode !== 'original';
    }
    const audios = spec.audio_assets.filter(audio => audio.enabled !== false).length;
    if (needsAudio && !audios) return 0;
    return capacity * (needsAudio ? audios : 1);
  }

  function render() {
    if (!state.project) return;
    const project = state.project, spec = project.spec, slots = spec.slots;
    const activeSlot = slots.find(slot => slot.id === state.activeSlotId) || slots[0];
    const capacity = calculateCapacity(spec);
    root().innerHTML = `
      <div class="mix-project-bar editor-project-bar">
        <input class="mix-project-title" value="${escapeHtml(project.name)}" onchange="RemixWorkbench.renameProject(this.value)" aria-label="项目名称">
        <span class="project-meta">${slots.length} 个结构 · ${countClips()} 个片段 · ${spec.audio_assets.length} 条音轨</span>
        <span class="save-state ${state.saving ? 'saving' : ''}">${state.saving ? '保存中…' : '✓ 已保存'}</span>
        <button class="btn-ghost" onclick="RemixWorkbench.showSettings()">项目设置</button>
      </div>
      <div class="mix-workspace-grid editor-grid">
        <section class="mix-panel structure-panel">
          <div class="mix-panel-head"><div><p class="eyebrow">MIX SCRIPT</p><h3>结构脚本</h3></div><span>${slots.length} 段</span></div>
          <div class="structure-list">${slots.length ? slots.map((slot, index) => renderSlot(slot, index)).join('') : '<div class="empty-state compact">还没有结构段</div>'}</div>
          <div class="structure-actions"><button class="btn-soft block" onclick="RemixWorkbench.addSlot()">＋ 新建结构段</button><label class="btn-ghost block file-button">导入单个结构<input type="file" accept=".json" onchange="RemixWorkbench.importSlot(this.files[0]);this.value=''" hidden></label></div>
        </section>
        <section class="mix-panel clips-panel">${activeSlot ? renderClipPool(activeSlot) : '<div class="empty-state"><h3>先创建一个结构段</h3><p>每个结构段拥有独立的包装片段池。</p></div>'}</section>
        <section class="mix-panel audio-panel">${renderAudioPanel(spec, capacity)}</section>
      </div>
      ${renderPlan()}
      <div class="mix-action-bar editor-action-bar">
        <div><span>可用唯一组合</span><strong>${capacity.toLocaleString()}</strong><small>${capacity ? '预生成会输出低清成片供筛选' : '请补齐必选片段与主音轨'}</small></div>
        <span class="selection-summary">已选 ${state.selected.size} 条</span>
        <button class="btn-ghost" onclick="RemixWorkbench.save()">保存项目</button>
        <button class="btn-soft" ${capacity && !isRendering() ? '' : 'disabled'} onclick="RemixWorkbench.plan()">预生成低清成片</button>
        <button class="btn-primary" ${state.selected.size && !isRendering() ? '' : 'disabled'} onclick="RemixWorkbench.startRender()">生成选中高清成片</button>
      </div>`;
  }

  function renderSlot(slot, index) {
    return `<article class="structure-card ${slot.id === state.activeSlotId ? 'active' : ''}" draggable="true" ondragstart="RemixWorkbench.dragStart('${slot.id}')" ondragover="event.preventDefault()" ondrop="RemixWorkbench.dropSlot('${slot.id}')" onclick="RemixWorkbench.selectSlot('${slot.id}')">
      <span class="structure-index">${String(index + 1).padStart(2, '0')}</span><div class="structure-info"><strong>${escapeHtml(slot.name)}</strong><span>${slot.clip_assets.length} 个片段 · ${slot.required === false ? '可选' : '必选'}</span></div><span class="sound-chip ${slot.sound_mode === 'original' ? 'original' : ''}">${slot.sound_mode === 'original' ? '原声' : '主音轨'}</span><button class="icon-more" onclick="event.stopPropagation();RemixWorkbench.removeSlot('${slot.id}')">×</button>
    </article>`;
  }

  function renderClipPool(slot) {
    const visible = slot.clip_assets.filter(clip => clip.name.toLowerCase().includes(state.clipQuery.toLowerCase()));
    return `<div class="mix-panel-head clip-head"><div><p class="eyebrow">PACKAGED CLIPS</p><h3>${escapeHtml(slot.name)} · 素材库</h3></div><div class="clip-head-actions"><label class="compact-search">⌕<input placeholder="搜索素材" value="${escapeHtml(state.clipQuery)}" oninput="RemixWorkbench.searchClips(this.value)"></label><label class="btn-soft file-button">＋ 上传素材<input type="file" multiple accept="video/mp4,video/quicktime,video/webm" onchange="RemixWorkbench.uploadClips(this.files);this.value=''" hidden></label></div></div>
      <div class="slot-config-row editor-slot-config">
        <label>结构名称<input value="${escapeHtml(slot.name)}" onchange="RemixWorkbench.updateSlot('name',this.value)"></label>
        <label>声音模式<select onchange="RemixWorkbench.updateSlot('sound_mode',this.value)"><option value="main" ${slot.sound_mode !== 'original' ? 'selected' : ''}>使用主音轨</option><option value="original" ${slot.sound_mode === 'original' ? 'selected' : ''}>保留片段原声</option></select></label>
        <label>结构类型<select onchange="RemixWorkbench.updateSlot('required',this.value==='required')"><option value="required" ${slot.required !== false ? 'selected' : ''}>必选</option><option value="optional" ${slot.required === false ? 'selected' : ''}>可选</option></select></label>
        ${volumeField('本段主音轨', slot.main_volume, `RemixWorkbench.updateSlot('main_volume',Number(this.value)/100)`)}
        ${volumeField('本段原声', slot.original_volume, `RemixWorkbench.updateSlot('original_volume',Number(this.value)/100)`)}
      </div>
      <div class="compact-clip-grid">${visible.length ? visible.map(renderClipCard).join('') : renderClipEmpty(slot.clip_assets.length > 0)}</div>`;
  }

  function renderClipCard(clip) {
    return `<article class="compact-clip-card ${clip.enabled === false ? 'disabled' : ''}">
      <div class="compact-clip-preview"><video src="${clip.url}" muted preload="metadata" onmouseenter="this.play()" onmouseleave="this.pause();this.currentTime=0"></video><span>${formatDuration(clip.duration)}</span><button onclick="RemixWorkbench.deleteAsset('clip','${clip.id}','${encodeURIComponent(clip.name)}')" title="从项目和本地磁盘删除">×</button></div>
      <div class="compact-clip-meta"><strong title="${escapeHtml(clip.name)}">${escapeHtml(clip.name)}</strong><small>${clip.width ? `${clip.width}×${clip.height}` : '尺寸待检测'} · ${clip.has_audio == null ? '音轨待检测' : clip.has_audio ? '有原声' : '无原声'}</small></div>
      <div class="asset-control-row"><label title="素材音量"><span>音量</span><input type="range" min="0" max="200" value="${Math.round((clip.volume ?? 1) * 100)}" onchange="RemixWorkbench.updateAsset('clip','${clip.id}','volume',Number(this.value)/100)"><b>${Math.round((clip.volume ?? 1) * 100)}%</b></label><label class="tiny-switch"><input type="checkbox" ${clip.enabled !== false ? 'checked' : ''} onchange="RemixWorkbench.updateAsset('clip','${clip.id}','enabled',this.checked)"><i></i></label></div>
    </article>`;
  }

  function renderClipEmpty(filtered) {
    if (filtered) return '<div class="empty-state compact">没有匹配的素材</div>';
    return '<label class="clip-upload-empty compact-upload file-button"><input type="file" multiple accept="video/mp4,video/quicktime,video/webm" onchange="RemixWorkbench.uploadClips(this.files);this.value=\'\'" hidden><span>＋</span><strong>上传包装好的视频片段</strong><small>支持 MP4、MOV、WebM，可多选</small></label>';
  }

  function renderAudioPanel(spec, capacity) {
    return `<div class="mix-panel-head"><div><p class="eyebrow">MASTER AUDIO</p><h3>独立音轨池</h3></div><label class="btn-soft file-button">＋ 添加音轨<input type="file" multiple accept="audio/*" onchange="RemixWorkbench.uploadAudio(this.files);this.value=''" hidden></label></div>
      <p class="panel-help">只会从你主动添加并启用的音轨中匹配。每条音轨可以试听、调音量或删除。</p>
      <div class="editor-audio-list">${spec.audio_assets.length ? spec.audio_assets.map(renderAudioItem).join('') : '<label class="audio-upload-empty file-button"><input type="file" multiple accept="audio/*" onchange="RemixWorkbench.uploadAudio(this.files);this.value=\'\'" hidden><span>♫</span><strong>选择本地音轨</strong><small>支持 MP3、WAV、M4A、AAC、FLAC</small></label>'}</div>
      <div class="batch-settings editor-batch-settings"><div class="mix-panel-head"><div><p class="eyebrow">MIX & VOLUME</p><h3>批次与全局音量</h3></div></div>
        <div class="batch-number-grid"><label>预览数量<input type="number" min="1" max="100" value="${spec.target_count}" onchange="RemixWorkbench.updateSpec('target_count',Number(this.value))"></label><label>随机种子<input type="number" value="${spec.seed}" onchange="RemixWorkbench.updateSpec('seed',Number(this.value))"></label></div>
        ${volumeField('总输出', spec.master_volume, `RemixWorkbench.updateSpec('master_volume',Number(this.value)/100)`)}
        ${volumeField('独立主音轨', spec.main_track_volume, `RemixWorkbench.updateSpec('main_track_volume',Number(this.value)/100)`)}
        ${volumeField('结构原声', spec.original_volume, `RemixWorkbench.updateSpec('original_volume',Number(this.value)/100)`)}
        ${spec.audio_type === 'bgm' ? volumeField('原声段 BGM 压低', spec.bgm_duck_volume, `RemixWorkbench.updateSpec('bgm_duck_volume',Number(this.value)/100)`) : ''}
        <div class="capacity-box"><span>理论组合上限</span><strong>${capacity.toLocaleString()}</strong><small>启用片段组合 × 启用音轨</small></div>
      </div>`;
  }

  function renderAudioItem(audio) {
    return `<article class="editor-audio-item ${audio.enabled === false ? 'disabled' : ''}"><audio id="audio-${audio.id}" src="${audio.url}" preload="metadata"></audio><button class="audio-play" onclick="RemixWorkbench.toggleAudio('${audio.id}',this)">▶</button><div class="audio-wave"><i></i><i></i><i></i><i></i><i></i><i></i></div><div class="audio-main"><strong title="${escapeHtml(audio.name)}">${escapeHtml(audio.name)}</strong><span>${formatDuration(audio.duration)} · ${formatSize(audio.size)}</span><label><span>音量</span><input type="range" min="0" max="200" value="${Math.round((audio.volume ?? 1) * 100)}" onchange="RemixWorkbench.updateAsset('audio','${audio.id}','volume',Number(this.value)/100)"><b>${Math.round((audio.volume ?? 1) * 100)}%</b></label></div><label class="tiny-switch" title="本批次启用"><input type="checkbox" ${audio.enabled !== false ? 'checked' : ''} onchange="RemixWorkbench.updateAsset('audio','${audio.id}','enabled',this.checked)"><i></i></label><button class="icon-more delete-media" onclick="RemixWorkbench.deleteAsset('audio','${audio.id}','${encodeURIComponent(audio.name)}')" title="删除本地文件">×</button></article>`;
  }

  function volumeField(label, value, handler) {
    const percent = Math.round((value ?? 1) * 100);
    return `<label class="volume-field"><span>${label}</span><div><input type="range" min="0" max="200" value="${percent}" onchange="${handler}"><b>${percent}%</b></div></label>`;
  }

  function renderPlan() {
    if (!state.plan?.items?.length) return '<section class="plan-panel empty-plan"><div><p class="eyebrow">VIDEO PREVIEW</p><h3>低清成片预览</h3><span>点击“预生成低清成片”后，在这里播放并勾选满意的组合。</span></div></section>';
    const previewOutputs = outputMap(state.previewBatch), finalOutputs = outputMap(state.finalBatch);
    const batch = isRendering() ? (state.previewBatch?.status === 'running' || state.previewBatch?.status === 'queued' ? state.previewBatch : state.finalBatch) : null;
    return `<section class="plan-panel preview-plan-panel"><div class="mix-panel-head"><div><p class="eyebrow">VIDEO PREVIEW</p><h3>低清成片预览</h3></div><span>${state.plan.items.length} 个组合</span></div>${batch ? renderBatchProgress(batch) : ''}<div class="preview-card-grid">${state.plan.items.map(item => renderPreviewCard(item, previewOutputs[item.signature], finalOutputs[item.signature])).join('')}</div></section>`;
  }

  function renderPreviewCard(item, preview, finalOutput) {
    const checked = state.selected.has(item.signature);
    let media = '<div class="preview-waiting"><span>○</span><small>等待生成预览</small></div>';
    if (preview?.status === 'running' || preview?.status === 'queued') media = '<div class="preview-waiting rendering"><span></span><small>正在生成低清预览…</small></div>';
    if (preview?.status === 'error') media = `<div class="preview-waiting failed"><span>!</span><small>${escapeHtml(preview.error || '生成失败')}</small></div>`;
    if (preview?.status === 'done') media = `<video controls preload="metadata" src="${preview.url}"></video>`;
    return `<article class="preview-result-card ${checked ? 'selected' : ''}"><div class="preview-video">${media}<label class="preview-select"><input type="checkbox" ${checked ? 'checked' : ''} ${preview?.status === 'done' ? '' : 'disabled'} onchange="RemixWorkbench.toggleSelection('${escapeHtml(item.signature)}',this.checked)"><span>${checked ? '已选中' : '选择'}</span></label></div><div class="preview-result-meta"><div><strong>组合 ${String(item.index).padStart(2,'0')}</strong><span>${escapeHtml(item.audio_name)}</span></div><p>${item.segments.map(segment => `${escapeHtml(segment.slot_name)}：${escapeHtml(segment.clip_name)}`).join('<br>')}</p>${finalOutput?.status === 'done' ? `<a class="final-download" href="${finalOutput.url}" download>下载高清成片 ↓</a>` : finalOutput?.status === 'error' ? '<span class="render-error">高清生成失败</span>' : ''}</div></article>`;
  }

  function renderBatchProgress(batch) {
    const percent = batch.total ? Math.round(batch.done / batch.total * 100) : 0;
    return `<div class="render-progress"><div><span>${batch.kind === 'preview' ? '正在生成低清预览' : '正在生成高清成片'}</span><b>${batch.done}/${batch.total}</b></div><i><b style="width:${percent}%"></b></i></div>`;
  }

  function outputMap(batch) { return Object.fromEntries((batch?.outputs || []).map(output => [output.signature, output])); }
  function isRendering() { return [state.previewBatch, state.finalBatch].some(batch => batch && ['queued','running'].includes(batch.status)); }
  function countClips() { return state.project.spec.slots.reduce((total, slot) => total + slot.clip_assets.length, 0); }
  function activeSlot() { return state.project.spec.slots.find(slot => slot.id === state.activeSlotId); }

  async function save() {
    if (!state.project) return false;
    state.saveQueued = true;
    if (state.savePromise) return state.savePromise;
    state.saving = true; updateSaveLabel('保存中…', true);
    state.savePromise = (async () => {
      try {
        while (state.saveQueued) {
          state.saveQueued = false;
          const payload = JSON.stringify({name: state.project.name, spec: state.project.spec});
          const data = await api(`/api/remix/projects/${state.projectId}`, {method:'PUT',headers:{'Content-Type':'application/json'},body:payload});
          state.project.updated_at = data.project.updated_at;
        }
        return true;
      } catch (error) { toast(error.message,'error'); return false; }
    })();
    let success = false;
    try { success = await state.savePromise; }
    finally { state.savePromise = null; state.saving = false; updateSaveLabel('✓ 已保存', false); }
    return success;
  }

  function updateSaveLabel(text, saving) {
    document.querySelectorAll('.save-state').forEach(label => { label.textContent = text; label.classList.toggle('saving', saving); });
  }
  function renameProject(name) { state.project.name = name.trim() || '未命名混剪项目'; document.getElementById('editor-project-name').textContent = state.project.name; save(); }
  function selectSlot(id) { state.activeSlotId = id; state.clipQuery = ''; render(); }
  function searchClips(value) { state.clipQuery = value; render(); document.querySelector('.compact-search input')?.focus(); }

  function addSlot() {
    const slots = state.project.spec.slots;
    const slot = {id:uid('slot'),name:`结构段 ${slots.length+1}`,enabled:true,required:true,pick_count:1,sound_mode:'main',duration_strategy:'auto',main_volume:1,original_volume:1,clip_assets:[]};
    slots.push(slot); state.activeSlotId = slot.id; clearPlan(); render(); save();
  }
  async function importSlot(file) {
    if (!file) return;
    try { const raw=JSON.parse(await file.text()); const data=raw.slot||raw; if(!data.name) throw new Error('结构文件缺少 name 字段'); const slot={id:uid('slot'),name:String(data.name),enabled:true,required:data.required!==false,pick_count:1,sound_mode:data.sound_mode==='original'?'original':'main',duration_strategy:data.duration_strategy||'auto',main_volume:Number(data.main_volume??1),original_volume:Number(data.original_volume??1),clip_assets:[]}; state.project.spec.slots.push(slot); state.activeSlotId=slot.id; clearPlan(); render(); await save(); toast('已导入 1 个结构段','success'); } catch(error){toast(`导入失败：${error.message}`,'error');}
  }
  async function removeSlot(id) {
    const slot=state.project.spec.slots.find(item=>item.id===id); if(!slot||!confirm(`删除「${slot.name}」？其中 ${slot.clip_assets.length} 个素材也会从本地磁盘永久删除。`)) return;
    try { const data=await api(`/api/remix/projects/${state.projectId}/slots/${id}`,{method:'DELETE'}); state.project=normalizeProject(data.project); state.activeSlotId=state.project.spec.slots[0]?.id||null; clearPlan(); render(); toast(`结构段和 ${data.deleted_assets} 个本地素材已删除`,'success'); } catch(error){toast(error.message,'error');}
  }
  function updateSlot(key,value){const slot=activeSlot();if(!slot)return;slot[key]=value;clearPlan();render();save();}
  function updateSpec(key,value){state.project.spec[key]=value;clearPlan();render();save();}
  function dragStart(id){state.dragSlotId=id;}
  function dropSlot(targetId){if(!state.dragSlotId||state.dragSlotId===targetId)return;const slots=state.project.spec.slots;const from=slots.findIndex(x=>x.id===state.dragSlotId),to=slots.findIndex(x=>x.id===targetId);const[moved]=slots.splice(from,1);slots.splice(to,0,moved);state.dragSlotId=null;clearPlan();render();save();}

  async function upload(kind,slotId,files){if(!files?.length)return;const form=new FormData();form.append('kind',kind);if(slotId)form.append('slot_id',slotId);Array.from(files).forEach(file=>form.append('files',file));toast(`正在检测并上传 ${files.length} 个文件…`);try{const data=await api(`/api/remix/projects/${state.projectId}/media`,{method:'POST',body:form});if(kind==='clip')activeSlot().clip_assets.push(...data.assets);else state.project.spec.audio_assets.push(...data.assets);clearPlan();render();await save();toast(`已上传并检测 ${data.assets.length} 个文件`,'success');}catch(error){toast(error.message,'error');}}
  const uploadClips=files=>upload('clip',state.activeSlotId,files), uploadAudio=files=>upload('audio',null,files);

  function updateAsset(kind,id,key,value){const assets=kind==='clip'?activeSlot().clip_assets:state.project.spec.audio_assets;const asset=assets.find(item=>item.id===id);if(asset)asset[key]=value;clearPlan();render();save();}
  async function deleteAsset(kind,id,encodedName){const name=decodeURIComponent(encodedName);if(!confirm(`确定删除「${name}」？文件会从本地磁盘永久删除，已有成片不受影响。`))return;try{const data=await api(`/api/remix/projects/${state.projectId}/media/${id}`,{method:'DELETE'});state.project=normalizeProject(data.project);if(!state.project.spec.slots.some(slot=>slot.id===state.activeSlotId))state.activeSlotId=state.project.spec.slots[0]?.id||null;clearPlan();render();toast('素材及本地文件已删除','success');}catch(error){toast(error.message,'error');}}
  function toggleAudio(id,button){const audio=document.getElementById(`audio-${id}`);if(!audio)return;if(audio.paused){document.querySelectorAll('.editor-audio-item audio').forEach(item=>{if(item!==audio)item.pause();});audio.play();button.textContent='❚❚';audio.onended=()=>button.textContent='▶';}else{audio.pause();button.textContent='▶';}}

  async function plan(){try{if(!(await save()))throw new Error('项目保存失败，请稍后重试');const spec=state.project.spec;const data=await api(`/api/remix/projects/${state.projectId}/plan`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({target_count:spec.target_count,seed:spec.seed})});state.plan=data;state.previewBatch=null;state.finalBatch=null;state.selected.clear();render();await startBatch('preview',data.items.map(item=>item.signature));}catch(error){toast(error.message,'error');}}
  async function startBatch(kind,signatures){try{const data=await api(`/api/remix/projects/${state.projectId}/plans/${state.plan.plan_id}/render`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind,signatures})});if(kind==='preview')state.previewBatch=data.batch;else state.finalBatch=data.batch;render();pollBatch(data.batch.id,kind);}catch(error){toast(error.message,'error');}}
  function pollBatch(batchId,kind){clearTimeout(state.pollTimer);state.pollTimer=setTimeout(async()=>{try{const data=await api(`/api/remix/render-batches/${batchId}`);if(kind==='preview')state.previewBatch=data.batch;else state.finalBatch=data.batch;render();if(['queued','running'].includes(data.batch.status))pollBatch(batchId,kind);else{toast(data.batch.status==='done'?(kind==='preview'?'低清预览已生成，请勾选满意组合':'高清成片已生成'):`生成完成，${data.batch.error||'部分项目失败'}`,data.batch.status==='done'?'success':'error');}}catch(error){toast(error.message,'error');}},1100);}
  function toggleSelection(signature,checked){if(checked)state.selected.add(signature);else state.selected.delete(signature);render();}
  function startRender(){if(!state.selected.size)return toast('请先勾选满意的低清预览','error');startBatch('final',[...state.selected]);}
  function clearPlan(){state.plan=null;state.previewBatch=null;state.finalBatch=null;state.selected.clear();clearTimeout(state.pollTimer);}

  function showSettings(){const spec=state.project.spec;showModal(`<div class="modal-head"><div><p class="eyebrow">PROJECT SETTINGS</p><h3>项目设置</h3></div><button onclick="RemixWorkbench.closeModal()">×</button></div><form onsubmit="RemixWorkbench.saveSettings(event)" class="modal-form"><div class="form-two"><label>画布比例<select name="canvas_ratio"><option ${spec.canvas_ratio==='9:16'?'selected':''}>9:16</option><option ${spec.canvas_ratio==='16:9'?'selected':''}>16:9</option><option ${spec.canvas_ratio==='1:1'?'selected':''}>1:1</option></select></label><label>输出分辨率<input name="resolution" value="${escapeHtml(spec.resolution||'1080x1920')}"></label></div><label>主音轨类型<select name="audio_type"><option value="voiceover" ${spec.audio_type!=='bgm'?'selected':''}>口播音轨：原声段暂停后续播</option><option value="bgm" ${spec.audio_type==='bgm'?'selected':''}>BGM：原声段自动压低</option></select></label><label>项目备注<textarea name="notes" rows="3">${escapeHtml(spec.notes||'')}</textarea></label><div class="modal-actions"><button type="button" class="btn-ghost" onclick="RemixWorkbench.closeModal()">取消</button><button class="btn-primary">保存设置</button></div></form>`);}
  function showModal(content){closeModal();const modal=document.createElement('div');modal.id='remix-modal';modal.className='modal-backdrop';modal.innerHTML=`<div class="app-modal">${content}</div>`;modal.addEventListener('click',event=>{if(event.target===modal)closeModal();});document.body.appendChild(modal);}
  function closeModal(){document.getElementById('remix-modal')?.remove();}
  function saveSettings(event){event.preventDefault();Object.assign(state.project.spec,Object.fromEntries(new FormData(event.target).entries()));closeModal();clearPlan();render();save();toast('项目设置已保存','success');}
  function formatSize(bytes){if(!bytes)return'—';return bytes>1048576?`${(bytes/1048576).toFixed(1)} MB`:`${Math.ceil(bytes/1024)} KB`;}
  function formatDuration(seconds){if(!seconds)return'—';const value=Math.round(seconds);return `${Math.floor(value/60)}:${String(value%60).padStart(2,'0')}`;}

  window.RemixWorkbench={open,save,renameProject,selectSlot,searchClips,addSlot,importSlot,removeSlot,updateSlot,updateSpec,dragStart,dropSlot,uploadClips,uploadAudio,updateAsset,deleteAsset,toggleAudio,plan,toggleSelection,startRender,showSettings,closeModal,saveSettings};
  window.addEventListener('DOMContentLoaded',open);
})();
