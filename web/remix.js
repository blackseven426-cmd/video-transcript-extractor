(function () {
  const query = new URLSearchParams(location.search);
  const pathProjectId = location.pathname.startsWith('/remix/projects/')
    ? location.pathname.split('/').filter(Boolean).pop()
    : '';
  const state = {
    projectId: query.get('project_id') || pathProjectId,
    project: null,
    activeSlotId: null,
    plan: null,
    previewBatch: null,
    finalBatch: null,
    selected: new Set(),
    previewSort: 'difference',
    previewTagFilter: 'all',
    dragSlotId: null,
    clipQuery: '',
    saving: false,
    saveQueued: false,
    savePromise: null,
    saveTimer: null,
    pollTimer: null,
    batchStarting: false,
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
    const watermark = spec.watermark && typeof spec.watermark === 'object' ? spec.watermark : {};
    spec.watermark = {
      enabled: Boolean(watermark.enabled && watermark.asset_id), asset_id: watermark.asset_id || null,
      name: watermark.name || '', url: watermark.url || '',
      position: ['top_left','top_right','bottom_left','bottom_right','center'].includes(watermark.position) ? watermark.position : 'bottom_right',
      scale: Math.max(.05, Math.min(.6, Number(watermark.scale || .15))),
      opacity: Math.max(.05, Math.min(1, Number(watermark.opacity || 1))),
    };
    spec.audio_type = spec.audio_type === 'bgm_global' ? 'bgm_global' : 'bgm_timeline';
    delete spec.master_volume; delete spec.main_track_volume; delete spec.original_volume; delete spec.bgm_duck_volume; delete spec.global_bgm_id;
    spec.target_count ||= 10; spec.seed ||= 2026; spec.dedupe ??= true;
    spec.slots.forEach(slot => {
      slot.enabled ??= true; slot.required ??= true; slot.use_original ??= slot.sound_mode ? slot.sound_mode === 'original' : true; slot.duration_strategy ||= 'auto';
      slot.edit_mode ||= Number(slot.pick_count || 1) > 1 ? 'smart' : 'single';
      slot.shot_count = slot.edit_mode === 'smart' ? Math.max(2, Number(slot.shot_count || slot.pick_count || 2)) : 1;
      delete slot.main_volume; slot.original_volume ??= 1; slot.clip_assets ||= [];
      slot.clip_assets.forEach(clip => { clip.enabled ??= true; clip.use_bgm ??= true; clip.volume ??= 1; clip.weight ??= 1; });
    });
    const slotCount = Math.max(1, spec.slots.length);
    const needsMigration = spec.audio_assets.length && spec.audio_assets.every(audio => audio.start_slot == null && audio.end_slot == null);
    spec.audio_assets.forEach((audio, index) => {
      audio.enabled ??= true; audio.volume ??= 1; audio.weight ??= 1;
      if (needsMigration) {
        if (spec.audio_type === 'bgm_global') {
          audio.start_slot = 1;
          audio.end_slot = slotCount;
        } else if (index < slotCount) {
          if (spec.audio_assets.length <= slotCount) {
            audio.start_slot = Math.floor(index * slotCount / spec.audio_assets.length) + 1;
            audio.end_slot = Math.max(audio.start_slot, Math.floor((index + 1) * slotCount / spec.audio_assets.length));
          } else {
            audio.start_slot = audio.end_slot = index + 1;
          }
        } else {
          audio.start_slot = audio.end_slot = index % slotCount + 1;
        }
      } else {
        audio.start_slot = Math.min(slotCount, Math.max(1, Number(audio.start_slot || 1)));
        audio.end_slot = Math.min(slotCount, Math.max(audio.start_slot, Number(audio.end_slot || slotCount)));
      }
    });
    return project;
  }

  async function open() {
    if (!state.projectId) {
      root().innerHTML = '<div class="empty-state error">项目链接无效，请从项目列表重新打开。<br><a href="/#mix">返回项目列表</a></div>';
      return;
    }
    try {
      const [data, latest] = await Promise.all([
        api(`/api/remix/projects/${state.projectId}`),
        api(`/api/remix/projects/${state.projectId}/latest-plan`),
      ]);
      state.project = normalizeProject(data.project);
      state.activeSlotId = state.project.spec.slots[0]?.id || null;
      document.getElementById('editor-project-name').textContent = state.project.name;
      document.title = `${state.project.name} · AI HUB`;
      applyLatest(latest);
      render();
      updateSaveLabel('✓ 已保存', false);
    } catch (error) {
      root().innerHTML = `<div class="empty-state error">${escapeHtml(error.message)}<br><a href="/#mix">返回项目列表</a></div>`;
    }
  }

  function applyLatest(data) {
    state.plan = data.plan;
    state.previewBatch = (data.batches || []).find(item => item.kind === 'preview') || null;
    state.finalBatch = (data.batches || []).find(item => item.kind === 'final') || null;
    if (state.previewBatch?.status === 'running' || state.previewBatch?.status === 'queued') pollBatch(state.previewBatch.id, 'preview');
    else if (state.finalBatch?.status === 'running' || state.finalBatch?.status === 'queued') pollBatch(state.finalBatch.id, 'final');
  }
  async function loadLatest() { applyLatest(await api(`/api/remix/projects/${state.projectId}/latest-plan`)); }

  function calculateCapacity(spec) {
    const slots = spec.slots.filter(slot => slot.enabled !== false);
    if (!slots.length) return 0;
    let capacity = 1;
    for (const slot of slots) {
      const count = slot.clip_assets.filter(clip => clip.enabled !== false).length;
      if (!count && slot.required !== false) return 0;
      const shotCount = slot.edit_mode === 'smart' ? Math.max(2, Number(slot.shot_count || 2)) : 1;
      if (shotCount > count) return 0;
      let choices = 1;
      for (let index = 0; index < shotCount; index++) choices *= count - index;
      if (slot.required === false) choices += 1;
      capacity = Math.min(Number.MAX_SAFE_INTEGER, capacity * choices);
    }
    const coverage = slots.map(() => 0);
    const enabledAudio = spec.audio_assets.filter(audio => audio.enabled !== false);
    const audioGroups = [];
    let invalidAudioRange = false;
    if (enabledAudio.length && spec.audio_type === 'bgm_global') {
      audioGroups.push({start:1,end:slots.length,count:enabledAudio.length});
    } else if (enabledAudio.length) {
      const grouped = new Map();
      enabledAudio.forEach(audio => {
        const start = Number(audio.start_slot || 1), end = Number(audio.end_slot || slots.length);
        if (start < 1 || end < start || end > slots.length) { invalidAudioRange = true; return; }
        const key = `${start}:${end}`;
        if (!grouped.has(key)) grouped.set(key,{start,end,count:0});
        grouped.get(key).count += 1;
      });
      audioGroups.push(...grouped.values());
    }
    if (invalidAudioRange) return 0;
    audioGroups.forEach(group => {
      for (let index=group.start-1; index<group.end; index++) if (coverage[index] != null) coverage[index] += 1;
      capacity = Math.min(Number.MAX_SAFE_INTEGER, capacity * group.count);
    });
    if (coverage.some(count => count > 1)) return 0;
    return capacity;
  }

  function missingBgmSlots(spec) {
    const slots = spec.slots.filter(slot => slot.enabled !== false);
    const tracks = spec.audio_assets.filter(audio => audio.enabled !== false);
    if (!slots.length || !tracks.length) return slots;
    if (spec.audio_type === 'bgm_global') return [];
    return slots.filter((slot, index) => !tracks.some(audio => {
      const start = Number(audio.start_slot || 1), end = Number(audio.end_slot || slots.length);
      return start <= index + 1 && index + 1 <= end;
    }));
  }

  function render() {
    if (!state.project) return;
    const scrollState = {
      page: window.scrollY,
      clips: root()?.querySelector('.compact-clip-grid')?.scrollTop || 0,
      audio: root()?.querySelector('.editor-audio-list')?.scrollTop || 0,
    };
    const project = state.project, spec = project.spec, slots = spec.slots;
    const activeSlot = slots.find(slot => slot.id === state.activeSlotId) || slots[0];
    const capacity = calculateCapacity(spec);
    const noBgmAllOriginal = !spec.audio_assets.some(audio => audio.enabled !== false) && slots.every(slot => slot.enabled === false || slot.use_original);
    root().innerHTML = `
      <div class="mix-project-bar editor-project-bar">
        <input class="mix-project-title" value="${escapeHtml(project.name)}" onchange="RemixWorkbench.renameProject(this.value)" aria-label="项目名称">
        <span class="project-meta">${slots.length} 个结构 · ${countClips()} 个片段 · ${spec.audio_assets.length} 条音轨</span>
        <span class="save-state ${state.saving ? 'saving' : ''}">${state.saving ? '保存中…' : '✓ 已保存'}</span>
        <a class="btn-ghost" href="/remix/splitter?project_id=${encodeURIComponent(state.projectId)}">素材库</a>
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
        <div><span>可用唯一组合</span><strong>${capacity.toLocaleString()}</strong><small>${capacity ? (noBgmAllOriginal ? '未导入 BGM，全部结构使用原声，可直接预生成' : '预生成会输出低清成片供筛选') : '请检查镜头数量与 BGM 设置'}</small></div>
        <span class="selection-summary">已选 ${state.selected.size} 条</span>
        <button class="btn-ghost" onclick="RemixWorkbench.save()">保存项目</button>
        <button class="btn-soft" ${capacity && !isRendering() ? '' : 'disabled'} onclick="RemixWorkbench.plan()">预生成低清成片</button>
        <button class="btn-primary" ${state.selected.size && !isRendering() ? '' : 'disabled'} onclick="RemixWorkbench.startRender()">生成选中高清成片</button>
      </div>`;
    root().querySelector('.compact-clip-grid')?.scrollTo({top: scrollState.clips});
    root().querySelector('.editor-audio-list')?.scrollTo({top: scrollState.audio});
    requestAnimationFrame(() => window.scrollTo({top: scrollState.page}));
  }

  function renderSlot(slot, index) {
    return `<article class="structure-card ${slot.id === state.activeSlotId ? 'active' : ''}" draggable="true" ondragstart="RemixWorkbench.dragStart('${slot.id}')" ondragover="event.preventDefault()" ondrop="RemixWorkbench.dropSlot('${slot.id}')" onclick="RemixWorkbench.selectSlot('${slot.id}')">
      <span class="structure-index">${String(index + 1).padStart(2, '0')}</span><div class="structure-info"><strong>${escapeHtml(slot.name)}</strong><span>${slot.clip_assets.length} 个素材 · ${slot.edit_mode === 'smart' ? `智能 ${slot.shot_count} 镜头` : '单镜头'}</span></div><span class="sound-chip ${slot.use_original ? 'original' : ''}">原声：${slot.use_original ? '是' : '否'}</span><button class="icon-more" onclick="event.stopPropagation();RemixWorkbench.removeSlot('${slot.id}')">×</button>
    </article>`;
  }

  function renderClipPool(slot) {
    const visible = slot.clip_assets.filter(clip => clip.name.toLowerCase().includes(state.clipQuery.toLowerCase()));
    return `<div class="mix-panel-head clip-head"><div><p class="eyebrow">PACKAGED CLIPS</p><h3>${escapeHtml(slot.name)} · 素材库</h3></div><div class="clip-head-actions"><label class="compact-search">⌕<input placeholder="搜索素材" value="${escapeHtml(state.clipQuery)}" oninput="RemixWorkbench.searchClips(this.value)"></label><button class="btn-soft" onclick="RemixWorkbench.openAssetLibrary()">前往素材库</button></div></div>
      <div class="slot-config-row editor-slot-config">
        <label>结构名称<input value="${escapeHtml(slot.name)}" onchange="RemixWorkbench.updateSlot('name',this.value)"></label>
        <label>剪辑模式<select onchange="RemixWorkbench.updateEditMode(this.value)"><option value="single" ${slot.edit_mode !== 'smart' ? 'selected' : ''}>单镜头</option><option value="smart" ${slot.edit_mode === 'smart' ? 'selected' : ''}>智能混剪</option></select></label>
        ${slot.edit_mode === 'smart' ? `<label>镜头数量<input type="number" min="2" max="${Math.max(2, slot.clip_assets.filter(clip => clip.enabled !== false).length)}" value="${slot.shot_count}" onchange="RemixWorkbench.updateShotCount(this.value)"></label>` : '<label class="mode-readonly">镜头数量<strong>固定 1 个</strong></label>'}
        <label>需要原声<select onchange="RemixWorkbench.updateSlot('use_original',this.value==='yes')"><option value="no" ${!slot.use_original ? 'selected' : ''}>否</option><option value="yes" ${slot.use_original ? 'selected' : ''}>是</option></select></label>
        <label>结构类型<select onchange="RemixWorkbench.updateSlot('required',this.value==='required')"><option value="required" ${slot.required !== false ? 'selected' : ''}>必选</option><option value="optional" ${slot.required === false ? 'selected' : ''}>可选</option></select></label>
        ${volumeField('本段原声', slot.original_volume, `RemixWorkbench.updateSlot('original_volume',Number(this.value)/100)`)}
      </div>
      <div class="compact-clip-grid">${visible.length ? visible.map(clip => renderClipCard(clip, slot.use_original)).join('') : renderClipEmpty(slot.clip_assets.length > 0)}</div>`;
  }

  function renderClipCard(clip, usesOriginal) {
    return `<article class="compact-clip-card ${clip.enabled === false ? 'disabled' : ''}">
      <div class="compact-clip-preview"><video src="${clip.url}" muted preload="metadata" onmouseenter="this.play()" onmouseleave="this.pause();this.currentTime=0"></video><span>${formatDuration(clip.duration)}</span><button onclick="RemixWorkbench.deleteAsset('clip','${clip.id}','${encodeURIComponent(clip.name)}')" title="从项目和本地磁盘删除">×</button></div>
      <div class="compact-clip-meta"><strong title="${escapeHtml(clip.name)}">${escapeHtml(clip.name)}</strong><small>${clip.width ? `${clip.width}×${clip.height}` : '尺寸待检测'} · ${clip.has_audio == null ? '音轨待检测' : clip.has_audio ? '有原声' : '无原声'}</small></div>
      <div class="asset-control-row"><label title="素材音量"><span>音量</span>${volumeControl(clip.volume, `RemixWorkbench.updateAsset('clip','${clip.id}','volume',Number(this.value)/100)`)}</label>${usesOriginal ? `<label class="tiny-switch" title="该素材是否叠加 BGM"><input type="checkbox" ${clip.use_bgm !== false ? 'checked' : ''} onchange="RemixWorkbench.updateAsset('clip','${clip.id}','use_bgm',this.checked)"><i></i><span>BGM</span></label>` : ''}<label class="tiny-switch" title="启用素材"><input type="checkbox" ${clip.enabled !== false ? 'checked' : ''} onchange="RemixWorkbench.updateAsset('clip','${clip.id}','enabled',this.checked)"><i></i></label></div>
    </article>`;
  }

  function renderClipEmpty(filtered) {
    if (filtered) return '<div class="empty-state compact">没有匹配的素材</div>';
    return '<button class="clip-upload-empty compact-upload" onclick="RemixWorkbench.openAssetLibrary()"><span>＋</span><strong>前往素材库选择或上传片段</strong><small>素材库支持本地上传与已拆分片段复用</small></button>';
  }

  function renderAudioPanel(spec, capacity) {
    const globalMode = spec.audio_type === 'bgm_global';
    const uncovered = missingBgmSlots(spec);
    return `<div class="mix-panel-head"><div><p class="eyebrow">MASTER AUDIO</p><h3>${globalMode ? '全局单 BGM' : '多段 BGM 时间线'}</h3></div><label class="btn-soft file-button">＋ 添加音轨<input type="file" multiple accept="audio/*" onchange="RemixWorkbench.uploadAudio(this.files);this.value=''" hidden></label></div>
      <div class="audio-mode-switch"><button class="${globalMode ? 'active' : ''}" onclick="RemixWorkbench.updateAudioMode('bgm_global')">全局单 BGM</button><button class="${globalMode ? '' : 'active'}" onclick="RemixWorkbench.updateAudioMode('bgm_timeline')">多段时间线</button></div>
      <p class="panel-help">${globalMode ? '每条成片从已启用的音轨池随机选择 1 条 BGM，循环覆盖全片。' : '起止结构相同的 BGM 自动成为候选组；每条成片从每组随机选择 1 条。不同组的区间不能重叠。'}</p>
      ${uncovered.length ? `<p class="audio-warning">未选择 BGM：${uncovered.map(slot => `结构 ${spec.slots.filter(item => item.enabled !== false).indexOf(slot) + 1}「${escapeHtml(slot.name)}」`).join('、')}。仍可生成；原声结构保留原声，其他结构为静音。</p>` : ''}
      <div class="editor-audio-list">${spec.audio_assets.length ? spec.audio_assets.map(audio => renderAudioItem(audio, globalMode)).join('') : '<label class="audio-upload-empty file-button"><input type="file" multiple accept="audio/*" onchange="RemixWorkbench.uploadAudio(this.files);this.value=\'\'" hidden><span>♫</span><strong>选择本地音轨</strong><small>支持 MP3、WAV、M4A、AAC、FLAC</small></label>'}</div>
      <div class="batch-settings editor-batch-settings"><div class="mix-panel-head"><div><p class="eyebrow">GENERATE SETTINGS</p><h3>预生成设置</h3></div></div>
        <div class="batch-number-grid"><label>预览数量<input type="number" min="1" max="100" value="${spec.target_count}" onchange="RemixWorkbench.updateSpec('target_count',Number(this.value))"></label><label>随机种子<input type="number" value="${spec.seed}" onchange="RemixWorkbench.updateSpec('seed',Number(this.value))"></label></div>
        <div class="capacity-box"><span>理论组合上限</span><strong>${capacity.toLocaleString()}</strong><small>${spec.audio_assets.some(audio => audio.enabled !== false) ? '画面组合 × BGM 候选组合' : '画面组合（仅结构原声）'}</small></div>
      </div>`;
  }

  function renderAudioItem(audio, globalMode) {
    const candidates = state.project.spec.audio_assets.filter(item => item.enabled !== false && (
      globalMode || (Number(item.start_slot || 1) === Number(audio.start_slot || 1) && Number(item.end_slot || state.project.spec.slots.length) === Number(audio.end_slot || state.project.spec.slots.length))
    )).length;
    const groupHint = audio.enabled === false ? '未加入候选组合' : globalMode ? `全局候选池 · ${candidates} 条` : `当前区间 · ${candidates} 条候选`;
    return `<article class="editor-audio-item ${audio.enabled === false ? 'disabled' : ''}">
      <audio id="audio-${audio.id}" src="${audio.url}" preload="metadata"></audio>
      <div class="audio-item-top"><button class="audio-play" onclick="RemixWorkbench.toggleAudio('${audio.id}',this)">▶</button><div class="audio-wave"><i></i><i></i><i></i><i></i><i></i><i></i></div><div class="audio-main"><strong title="${escapeHtml(audio.name)}">${escapeHtml(audio.name)}</strong><span>${formatDuration(audio.duration)} · ${formatSize(audio.size)}</span></div><label class="tiny-switch" title="加入 BGM 候选池"><input type="checkbox" ${audio.enabled !== false ? 'checked' : ''} onchange="RemixWorkbench.updateAsset('audio','${audio.id}','enabled',this.checked)"><i></i></label><button class="icon-more delete-media" onclick="RemixWorkbench.deleteAsset('audio','${audio.id}','${encodeURIComponent(audio.name)}')" title="删除本地文件">×</button></div>
      ${globalMode ? '<div class="global-audio-range">候选范围：整条成片</div>' : `<div class="audio-range-row"><label>从${slotSelect(audio.start_slot, `RemixWorkbench.updateAudioRange('${audio.id}','start_slot',this.value)`)}</label><span>播放至</span><label>${slotSelect(audio.end_slot, `RemixWorkbench.updateAudioRange('${audio.id}','end_slot',this.value)`)}</label></div>`}
      <div class="audio-group-hint">${groupHint}</div>
      <label class="audio-volume-row"><span>音量</span>${volumeControl(audio.volume, `RemixWorkbench.updateAsset('audio','${audio.id}','volume',Number(this.value)/100)`)}</label>
    </article>`;
  }

  function slotSelect(value, handler) {
    const options = state.project.spec.slots.map((slot, index) => `<option value="${index + 1}" ${Number(value) === index + 1 ? 'selected' : ''}>结构 ${index + 1} · ${escapeHtml(slot.name)}</option>`).join('');
    return `<select onchange="${handler}">${options || '<option value="1">尚无结构</option>'}</select>`;
  }

  function volumeControl(value, handler) {
    const percent = Math.max(0, Math.min(200, Math.round((value ?? 1) * 100)));
    return `<div class="volume-control"><input type="range" min="0" max="200" value="${percent}" oninput="this.parentElement.querySelector('input[type=number]').value=this.value" onchange="${handler}"><input type="number" min="0" max="200" step="1" value="${percent}" aria-label="音量百分比" oninput="this.parentElement.querySelector('input[type=range]').value=Math.max(0,Math.min(200,Number(this.value)||0))" onchange="${handler}"><small>%</small></div>`;
  }

  function volumeField(label, value, handler) {
    return `<label class="volume-field"><span>${label}</span>${volumeControl(value, handler)}</label>`;
  }

  function renderPlan() {
    if (!state.plan?.items?.length) return '<section class="plan-panel empty-plan"><div><p class="eyebrow">VIDEO PREVIEW</p><h3>低清成片预览</h3><span>点击“预生成低清成片”后，在这里播放并勾选满意的组合。</span></div></section>';
    const previewOutputs = outputMap(state.previewBatch), finalOutputs = outputMap(state.finalBatch);
    const batch = [state.previewBatch, state.finalBatch].find(item => item && ['queued','running'].includes(item.status)) || null;
    const items = filteredPlanItems();
    const selectableCount = items.filter(item => previewOutputs[item.signature]?.status === 'done').length;
    return `<section class="plan-panel preview-plan-panel"><div class="mix-panel-head preview-plan-head"><div><p class="eyebrow">VIDEO PREVIEW</p><h3>低清成片预览</h3></div><div class="preview-review-tools"><label>标签筛选<select onchange="RemixWorkbench.setPreviewTagFilter(this.value)"><option value="all" ${state.previewTagFilter==='all'?'selected':''}>全部标签</option><option value="untagged" ${state.previewTagFilter==='untagged'?'selected':''}>未标记</option><option value="favorite" ${state.previewTagFilter==='favorite'?'selected':''}>优选</option><option value="candidate" ${state.previewTagFilter==='candidate'?'selected':''}>备选</option><option value="reject" ${state.previewTagFilter==='reject'?'selected':''}>淘汰</option></select></label><label>排序<select onchange="RemixWorkbench.setPreviewSort(this.value)"><option value="difference" ${state.previewSort==='difference'?'selected':''}>视频差异度优先</option><option value="original" ${state.previewSort==='original'?'selected':''}>原组合顺序</option></select></label><span>${items.length}/${state.plan.items.length} 个组合</span><div class="preview-selection-tools"><button class="btn-ghost" ${selectableCount?'':'disabled'} onclick="RemixWorkbench.selectPreviewItems('all')">全选当前结果</button><button class="btn-ghost" ${state.selected.size?'':'disabled'} onclick="RemixWorkbench.selectPreviewItems('clear')">取消全选</button><button class="btn-ghost" ${selectableCount?'':'disabled'} onclick="RemixWorkbench.selectPreviewItems('invert')">反选当前结果</button><button class="btn-soft" onclick="RemixWorkbench.selectFavorites()">选中全部优选</button></div></div></div>${batch ? renderBatchProgress(batch) : ''}<div class="preview-card-grid">${items.length ? items.map(item => renderPreviewCard(item, previewOutputs[item.signature], finalOutputs[item.signature])).join('') : '<div class="empty-state compact">当前标签下没有成片</div>'}</div></section>`;
  }

  function renderPreviewCard(item, preview, finalOutput) {
    const checked = state.selected.has(item.signature);
    let media = '<div class="preview-waiting"><span>○</span><small>等待生成预览</small></div>';
    if (preview?.status === 'running' || preview?.status === 'queued') media = '<div class="preview-waiting rendering"><span></span><small>正在生成低清预览…</small></div>';
    if (preview?.status === 'error' || preview?.status === 'cancelled') media = `<div class="preview-waiting failed"><span>!</span><small>${escapeHtml(preview.error || '生成失败')}</small></div>`;
    if (preview?.status === 'done') media = `<video controls preload="metadata" src="${preview.url}"></video>`;
    return `<article class="preview-result-card ${checked ? 'selected' : ''} ${item.review_tag ? `review-${item.review_tag}` : ''}"><div class="preview-video">${media}<label class="preview-select"><input type="checkbox" ${checked ? 'checked' : ''} ${preview?.status === 'done' ? '' : 'disabled'} onchange="RemixWorkbench.toggleSelection('${escapeHtml(item.signature)}',this.checked)"><span>${checked ? '已选中' : '选择'}</span></label><span class="preview-difference">差异度 ${Number(item.video_difference_score||0).toFixed(1)}%</span></div><div class="preview-result-meta"><div><strong>组合 ${String(item.index).padStart(2,'0')}</strong><span title="${escapeHtml(item.audio_name)}">${escapeHtml(item.audio_name)}</span></div><div class="preview-review-tags"><button class="${item.review_tag==='favorite'?'active':''}" onclick="RemixWorkbench.setReviewTag('${escapeHtml(item.signature)}','favorite')">优选</button><button class="${item.review_tag==='candidate'?'active':''}" onclick="RemixWorkbench.setReviewTag('${escapeHtml(item.signature)}','candidate')">备选</button><button class="${item.review_tag==='reject'?'active':''}" onclick="RemixWorkbench.setReviewTag('${escapeHtml(item.signature)}','reject')">淘汰</button></div><p>${item.segments.map(segment => `${escapeHtml(segment.slot_name)}（${segment.shot_count || 1} 镜头）：${(segment.clips || [{clip_name:segment.clip_name}]).map(clip => escapeHtml(clip.clip_name)).join(' → ')}`).join('<br>')}</p>${finalOutput?.status === 'done' ? `<a class="final-download" href="${finalOutput.url}" download>下载高清成片 ↓</a>` : ['error','cancelled'].includes(finalOutput?.status) ? '<span class="render-error">高清生成未完成</span>' : ''}</div></article>`;
  }

  function renderBatchProgress(batch) {
    const percent = batch.total ? Math.round(batch.done / batch.total * 100) : 0;
    return `<div class="render-progress"><div><span>${batch.kind === 'preview' ? '正在生成低清预览' : '正在生成高清成片'}</span><span><b>${batch.done}/${batch.total}</b> <button class="btn-ghost" onclick="RemixWorkbench.cancelBatch('${escapeHtml(batch.id)}')">终止任务</button></span></div><i><b style="width:${percent}%"></b></i></div>`;
  }

  function outputMap(batch) { return Object.fromEntries((batch?.outputs || []).map(output => [output.signature, output])); }
  function filteredPlanItems() {
    const filtered = state.plan.items.filter(item => state.previewTagFilter === 'all' || (state.previewTagFilter === 'untagged' ? !item.review_tag : item.review_tag === state.previewTagFilter));
    return [...filtered].sort((left,right) => state.previewSort === 'difference' ? (Number(right.video_difference_score||0)-Number(left.video_difference_score||0) || Number(left.index)-Number(right.index)) : Number(left.index)-Number(right.index));
  }
  function isRendering() { return state.batchStarting || [state.previewBatch, state.finalBatch].some(batch => batch && ['queued','running'].includes(batch.status)); }
  function countClips() { return state.project.spec.slots.reduce((total, slot) => total + slot.clip_assets.length, 0); }
  function activeSlot() { return state.project.spec.slots.find(slot => slot.id === state.activeSlotId); }

  async function save() {
    if (!state.project) return false;
    if (state.saveTimer) { clearTimeout(state.saveTimer); state.saveTimer = null; }
    state.saveQueued = true;
    if (state.savePromise) return state.savePromise;
    state.saving = true; updateSaveLabel('保存中…', true);
    state.savePromise = (async () => {
      try {
        while (state.saveQueued) {
          state.saveQueued = false;
          const payload = JSON.stringify({name: state.project.name, spec: state.project.spec});
          const data = await api(`/api/remix/projects/${state.projectId}`, {method:'PUT',headers:{'Content-Type':'application/json'},body:payload});
          state.project.updated_at = data.updated_at;
        }
        return true;
      } catch (error) { toast(error.message,'error'); return false; }
    })();
    let success = false;
    try { success = await state.savePromise; }
    finally { state.savePromise = null; state.saving = false; updateSaveLabel(state.saveTimer ? '等待保存…' : '✓ 已保存', Boolean(state.saveTimer)); }
    return success;
  }

  function scheduleSave() {
    if (!state.project) return;
    clearTimeout(state.saveTimer);
    updateSaveLabel('等待保存…', true);
    state.saveTimer = setTimeout(() => { state.saveTimer = null; save(); }, 700);
  }

  function updateSaveLabel(text, saving) {
    document.querySelectorAll('.save-state').forEach(label => { label.textContent = text; label.classList.toggle('saving', saving); });
  }
  function renameProject(name) { state.project.name = name.trim() || '未命名混剪项目'; document.getElementById('editor-project-name').textContent = state.project.name; scheduleSave(); }
  function selectSlot(id) { state.activeSlotId = id; state.clipQuery = ''; render(); }
  function searchClips(value) { state.clipQuery = value; render(); document.querySelector('.compact-search input')?.focus(); }
  function openAssetLibrary(){const slot=activeSlot();if(!slot)return toast('请先创建一个结构段','error');location.href=`/remix/splitter?project_id=${encodeURIComponent(state.projectId)}&slot_id=${encodeURIComponent(slot.id)}`;}

  function addSlot() {
    const slots = state.project.spec.slots;
    const slot = {id:uid('slot'),name:`结构段 ${slots.length+1}`,enabled:true,required:true,edit_mode:'single',shot_count:1,use_original:true,duration_strategy:'auto',original_volume:1,clip_assets:[]};
    slots.push(slot); state.activeSlotId = slot.id; clearPlan(); render(); save();
  }
  async function importSlot(file) {
    if (!file) return;
    try { const raw=JSON.parse(await file.text()); const data=raw.slot||raw; if(!data.name) throw new Error('结构文件缺少 name 字段'); const mode=data.edit_mode==='smart'?'smart':'single'; const slot={id:uid('slot'),name:String(data.name),enabled:true,required:data.required!==false,edit_mode:mode,shot_count:mode==='smart'?Math.max(2,Number(data.shot_count||2)):1,use_original:data.use_original??(data.sound_mode ? data.sound_mode==='original' : true),duration_strategy:data.duration_strategy||'auto',original_volume:Number(data.original_volume??1),clip_assets:[]}; state.project.spec.slots.push(slot); state.activeSlotId=slot.id; clearPlan(); render(); await save(); toast('已导入 1 个结构段','success'); } catch(error){toast(`导入失败：${error.message}`,'error');}
  }
  async function removeSlot(id) {
    const slot=state.project.spec.slots.find(item=>item.id===id); if(!slot||!confirm(`删除「${slot.name}」？其中 ${slot.clip_assets.length} 个素材也会从本地磁盘永久删除。`)) return;
    try { const data=await api(`/api/remix/projects/${state.projectId}/slots/${id}`,{method:'DELETE'}); state.project=normalizeProject(data.project); state.activeSlotId=state.project.spec.slots[0]?.id||null; clearPlan(); render(); toast(`结构段和 ${data.deleted_assets} 个本地素材已删除`,'success'); } catch(error){toast(error.message,'error');}
  }
  function updateSlot(key,value){const slot=activeSlot();if(!slot)return;slot[key]=value;clearPlan();render();scheduleSave();}
  function updateEditMode(value){const slot=activeSlot();if(!slot)return;slot.edit_mode=value==='smart'?'smart':'single';slot.shot_count=slot.edit_mode==='smart'?Math.max(2,Number(slot.shot_count||2)):1;clearPlan();render();scheduleSave();}
  function updateShotCount(value){const slot=activeSlot();if(!slot)return;const available=slot.clip_assets.filter(clip=>clip.enabled!==false).length;slot.shot_count=Math.max(2,Math.min(available||2,Number(value)||2));clearPlan();render();scheduleSave();}
  function updateSpec(key,value){state.project.spec[key]=value;clearPlan();render();scheduleSave();}
  function updateAudioMode(value){state.project.spec.audio_type=value==='bgm_global'?'bgm_global':'bgm_timeline';clearPlan();render();scheduleSave();}
  function dragStart(id){state.dragSlotId=id;}
  function dropSlot(targetId){if(!state.dragSlotId||state.dragSlotId===targetId)return;const slots=state.project.spec.slots;const from=slots.findIndex(x=>x.id===state.dragSlotId),to=slots.findIndex(x=>x.id===targetId);const[moved]=slots.splice(from,1);slots.splice(to,0,moved);state.dragSlotId=null;clearPlan();render();scheduleSave();}

  async function upload(kind,slotId,files){if(!files?.length)return;const form=new FormData();form.append('kind',kind);if(slotId)form.append('slot_id',slotId);Array.from(files).forEach(file=>form.append('files',file));toast(`正在检测并上传 ${files.length} 个文件…`);try{const data=await api(`/api/remix/projects/${state.projectId}/media`,{method:'POST',body:form});if(kind==='clip')activeSlot().clip_assets.push(...data.assets);else assignAudioRanges(data.assets);clearPlan();render();await save();toast(`已上传并检测 ${data.assets.length} 个文件`,'success');}catch(error){toast(error.message,'error');}}
  const uploadAudio=files=>upload('audio',null,files);

  function updateAsset(kind,id,key,value){const assets=kind==='clip'?activeSlot().clip_assets:state.project.spec.audio_assets;const asset=assets.find(item=>item.id===id);if(asset)asset[key]=value;clearPlan();render();scheduleSave();}
  function assignAudioRanges(assets){const spec=state.project.spec,slotCount=Math.max(1,spec.slots.length);if(spec.audio_type==='bgm_global'){assets.forEach(audio=>{audio.start_slot=1;audio.end_slot=slotCount;audio.enabled=true;spec.audio_assets.push(audio);});return;}if(!spec.audio_assets.length){assets.forEach((audio,index)=>{if(assets.length<=slotCount){audio.start_slot=Math.floor(index*slotCount/assets.length)+1;audio.end_slot=Math.max(audio.start_slot,Math.floor((index+1)*slotCount/assets.length));}else{audio.start_slot=audio.end_slot=index%slotCount+1;}audio.enabled=true;spec.audio_assets.push(audio);});return;}const enabled=spec.audio_assets.filter(item=>item.enabled!==false),groups=[...new Map(enabled.map(item=>[`${item.start_slot||1}:${item.end_slot||slotCount}`,{start:Number(item.start_slot||1),end:Number(item.end_slot||slotCount)}])).values()],occupied=new Set();groups.forEach(group=>{for(let i=group.start;i<=group.end;i++)occupied.add(i);});assets.forEach((audio,index)=>{const available=Array.from({length:slotCount},(_,i)=>i+1).find(slot=>!occupied.has(slot));const group=available?{start:available,end:available}:groups[index%Math.max(1,groups.length)]||{start:1,end:slotCount};audio.start_slot=group.start;audio.end_slot=group.end;audio.enabled=true;spec.audio_assets.push(audio);if(available){occupied.add(available);groups.push(group);}});}
  function updateAudioRange(id,key,value){const audio=state.project.spec.audio_assets.find(item=>item.id===id);if(!audio)return;audio[key]=Number(value);if(key==='start_slot'&&audio.end_slot<audio.start_slot)audio.end_slot=audio.start_slot;if(key==='end_slot'&&audio.start_slot>audio.end_slot)audio.start_slot=audio.end_slot;clearPlan();render();scheduleSave();}
  async function deleteAsset(kind,id,encodedName){const name=decodeURIComponent(encodedName);if(!confirm(`确定删除「${name}」？文件会从本地磁盘永久删除，已有成片不受影响。`))return;try{const data=await api(`/api/remix/projects/${state.projectId}/media/${id}`,{method:'DELETE'});state.project=normalizeProject(data.project);if(!state.project.spec.slots.some(slot=>slot.id===state.activeSlotId))state.activeSlotId=state.project.spec.slots[0]?.id||null;clearPlan();render();toast('素材及本地文件已删除','success');}catch(error){toast(error.message,'error');}}
  function toggleAudio(id,button){const audio=document.getElementById(`audio-${id}`);if(!audio)return;if(audio.paused){document.querySelectorAll('.editor-audio-item audio').forEach(item=>{if(item!==audio)item.pause();});audio.play();button.textContent='❚❚';audio.onended=()=>button.textContent='▶';}else{audio.pause();button.textContent='▶';}}

  async function requestBatch(kind,signatures,exportName=''){const data=await api(`/api/remix/projects/${state.projectId}/plans/${state.plan.plan_id}/render`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind,signatures,export_name:kind==='final'?exportName:''})});if(kind==='preview')state.previewBatch=data.batch;else state.finalBatch=data.batch;render();pollBatch(data.batch.id,kind);}
  async function plan(){if(isRendering())return;state.batchStarting=true;render();try{if(!(await save()))throw new Error('项目保存失败，请稍后重试');const spec=state.project.spec;const data=await api(`/api/remix/projects/${state.projectId}/plan`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({target_count:spec.target_count,seed:spec.seed})});state.plan=data;state.previewBatch=null;state.finalBatch=null;state.selected.clear();render();await requestBatch('preview',data.items.map(item=>item.signature));}catch(error){toast(error.message,'error');}finally{state.batchStarting=false;render();}}
  async function startBatch(kind,signatures,exportName=''){if(isRendering())return;state.batchStarting=true;render();try{await requestBatch(kind,signatures,exportName);}catch(error){toast(error.message,'error');}finally{state.batchStarting=false;render();}}
    function pollBatch(batchId,kind){clearTimeout(state.pollTimer);state.pollTimer=setTimeout(async()=>{try{const data=await api(`/api/remix/render-batches/${batchId}`);if(kind==='preview')state.previewBatch=data.batch;else state.finalBatch=data.batch;render();if(['queued','running'].includes(data.batch.status))pollBatch(batchId,kind);else if(data.batch.status==='cancelled'){toast('渲染任务已终止');}else{toast(data.batch.status==='done'?(kind==='preview'?'低清预览已生成，请勾选满意组合':'高清成片已生成，并已打包到产物中心'):`生成完成，${data.batch.error||'部分项目失败'}`,data.batch.status==='done'?'success':'error');}}catch(error){toast(error.message,'error');}},1100);}
  async function cancelBatch(batchId){if(!confirm('确定终止当前渲染任务？'))return;try{const data=await api(`/api/remix/render-batches/${batchId}/cancel`,{method:'POST'});clearTimeout(state.pollTimer);if(state.previewBatch?.id===batchId)state.previewBatch=data.batch;if(state.finalBatch?.id===batchId)state.finalBatch=data.batch;render();toast('渲染任务已终止');}catch(error){toast(error.message,'error');}}
  function toggleSelection(signature,checked){if(checked)state.selected.add(signature);else state.selected.delete(signature);render();}
  function selectPreviewItems(mode){const outputs=outputMap(state.previewBatch),items=filteredPlanItems().filter(item=>outputs[item.signature]?.status==='done');if(!items.length)return toast('当前筛选下没有可选择的低清预览','error');items.forEach(item=>{if(mode==='all')state.selected.add(item.signature);else if(mode==='clear')state.selected.delete(item.signature);else if(state.selected.has(item.signature))state.selected.delete(item.signature);else state.selected.add(item.signature);});render();}
  function selectFavorites(){const outputs=outputMap(state.previewBatch),items=state.plan.items.filter(item=>item.review_tag==='favorite'&&outputs[item.signature]?.status==='done');if(!items.length)return toast('还没有已生成的优选低清预览','error');items.forEach(item=>state.selected.add(item.signature));render();}
  function setPreviewSort(value){state.previewSort=value==='original'?'original':'difference';render();}
  function setPreviewTagFilter(value){state.previewTagFilter=['all','untagged','favorite','candidate','reject'].includes(value)?value:'all';render();}
  async function setReviewTag(signature,reviewTag){const item=state.plan?.items?.find(row=>row.signature===signature);if(!item)return;const previous=item.review_tag||'',next=previous===reviewTag?'':reviewTag;item.review_tag=next;render();try{await api(`/api/remix/projects/${state.projectId}/plans/${state.plan.plan_id}/review`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({signature,review_tag:next})});toast(next?`已标记为${next==='favorite'?'优选':next==='candidate'?'备选':'淘汰'}`:'已取消标记','success');}catch(error){item.review_tag=previous;render();toast(error.message,'error');}}
  function startRender(){if(!state.selected.size)return toast('请先勾选满意的低清预览','error');showModal(`<div class="modal-head"><div><p class="eyebrow">EXPORT NAME</p><h3>设置导出名称</h3></div><button type="button" onclick="RemixWorkbench.closeModal()">×</button></div><form class="modal-form" onsubmit="RemixWorkbench.submitFinalRender(event)"><label>导出名称<input name="export_name" maxlength="60" value="${escapeHtml(state.project.name)}" required autofocus></label><p class="modal-note">该名称会用于高清成片文件和 ZIP 压缩包；非法文件名字符会自动替换。</p><div class="modal-actions"><button type="button" class="btn-ghost" onclick="RemixWorkbench.closeModal()">取消</button><button class="btn-primary">生成高清成片</button></div></form>`);}
  function submitFinalRender(event){event.preventDefault();const name=String(new FormData(event.target).get('export_name')||'').trim()||state.project.name;closeModal();startBatch('final',[...state.selected],name);}
  function clearPlan(){state.plan=null;state.previewBatch=null;state.finalBatch=null;state.selected.clear();clearTimeout(state.pollTimer);}

  async function showLibraryImport(){
    try {
      const data=await api('/api/remix/asset-structures');
      const structures=data.structures||[];
      showModal(`<div class="modal-head"><div><p class="eyebrow">ASSET STRUCTURES</p><h3>从素材结构库导入</h3></div><button onclick="RemixWorkbench.closeModal()">×</button></div><p class="modal-note">将一个已沉淀的素材结构中的所有片段导入当前结构「${escapeHtml(activeSlot()?.name||'')}」。重复素材会自动跳过。</p><div class="library-import-list">${structures.length?structures.map(item=>`<article><div><strong>${escapeHtml(item.name)}</strong><small>${item.clip_count} 个已导出片段</small></div><button class="btn-soft" ${item.clip_count?'':'disabled'} onclick="RemixWorkbench.importLibraryStructure('${item.id}')">导入</button></article>`).join(''):'<div class="empty-state compact">素材结构库为空。请先到素材工作台进行人工拆分和归档。</div>'}</div>`);
    } catch(error){toast(error.message,'error');}
  }
  async function importLibraryStructure(structureId){
    const slot=activeSlot(); if(!slot)return;
    try {const data=await api(`/api/remix/projects/${state.projectId}/asset-structures/${structureId}/import`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({slot_id:slot.id})});state.project=normalizeProject(data.project);clearPlan();closeModal();render();toast(`已导入 ${data.imported} 个片段${data.skipped?`，跳过 ${data.skipped} 个重复项`:''}`,'success');}catch(error){toast(error.message,'error');}
  }
  function showSettings(){const spec=state.project.spec,watermark=spec.watermark;const option=(value,label)=>`<option value="${value}" ${watermark.position===value?'selected':''}>${label}</option>`;const watermarkSource=watermark.asset_id?`<div class="watermark-file"><img src="${escapeHtml(watermark.url)}" alt="水印预览"><div><strong title="${escapeHtml(watermark.name)}">${escapeHtml(watermark.name)}</strong><small>将叠加到新生成的预览和高清成片</small></div><button type="button" class="btn-ghost" onclick="RemixWorkbench.deleteWatermark()">删除</button></div>`:`<label class="watermark-upload file-button"><input type="file" accept=".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp" onchange="RemixWorkbench.uploadWatermark(this.files);this.value=''" hidden><span>＋</span><strong>上传图片水印</strong><small>支持 PNG、JPG、WebP，推荐透明 PNG</small></label>`;showModal(`<div class="modal-head"><div><p class="eyebrow">PROJECT SETTINGS</p><h3>项目设置</h3></div><button onclick="RemixWorkbench.closeModal()">×</button></div><form onsubmit="RemixWorkbench.saveSettings(event)" class="modal-form"><div class="form-two"><label>画布比例<select name="canvas_ratio"><option ${spec.canvas_ratio==='9:16'?'selected':''}>9:16</option><option ${spec.canvas_ratio==='16:9'?'selected':''}>16:9</option><option ${spec.canvas_ratio==='1:1'?'selected':''}>1:1</option></select></label><label>输出分辨率<input name="resolution" value="${escapeHtml(spec.resolution||'1080x1920')}"></label></div><section class="watermark-settings"><div class="watermark-settings-head"><div><strong>图片水印</strong><small>项目级设置，只影响之后新生成的视频</small></div>${watermark.asset_id?`<label class="tiny-switch"><input name="watermark_enabled" type="checkbox" ${watermark.enabled?'checked':''}><i></i><span>${watermark.enabled?'已启用':'已停用'}</span></label>`:''}</div>${watermarkSource}${watermark.asset_id?`<div class="form-two watermark-controls"><label>位置<select name="watermark_position">${option('top_left','左上')}${option('top_right','右上')}${option('bottom_left','左下')}${option('bottom_right','右下')}${option('center','居中')}</select></label><label>大小<input name="watermark_scale" type="range" min="5" max="60" value="${Math.round(watermark.scale*100)}"><small>${Math.round(watermark.scale*100)}% 画布宽度</small></label><label>透明度<input name="watermark_opacity" type="range" min="5" max="100" value="${Math.round(watermark.opacity*100)}"><small>${Math.round(watermark.opacity*100)}%</small></label></div>`:''}</section><p class="modal-note">当前音频模式：${spec.audio_type==='bgm_global'?'全局单 BGM':'多段 BGM 时间线'}。可在工作台右侧随时切换。</p><label>项目备注<textarea name="notes" rows="3">${escapeHtml(spec.notes||'')}</textarea></label><div class="modal-actions"><button type="button" class="btn-ghost" onclick="RemixWorkbench.closeModal()">取消</button><button class="btn-primary">保存设置</button></div></form>`);}
  function showModal(content){closeModal();const modal=document.createElement('div');modal.id='remix-modal';modal.className='modal-backdrop';modal.innerHTML=`<div class="app-modal">${content}</div>`;modal.addEventListener('click',event=>{if(event.target===modal)closeModal();});document.body.appendChild(modal);}
  function closeModal(){document.getElementById('remix-modal')?.remove();}
  async function uploadWatermark(files){if(!files?.length)return;const form=new FormData();form.append('kind','watermark');form.append('files',files[0]);try{const data=await api(`/api/remix/projects/${state.projectId}/media`,{method:'POST',body:form});state.project.spec.watermark={...state.project.spec.watermark,...data.watermark};closeModal();clearPlan();render();await save();showSettings();toast('水印已上传，之后生成的视频会自动叠加','success');}catch(error){toast(error.message,'error');}}
  async function deleteWatermark(){const watermark=state.project.spec.watermark;if(!watermark.asset_id||!confirm(`删除水印「${watermark.name}」？之后生成的视频将不再叠加该图片。`))return;try{const data=await api(`/api/remix/projects/${state.projectId}/media/${watermark.asset_id}`,{method:'DELETE'});state.project=normalizeProject(data.project);closeModal();clearPlan();render();await save();showSettings();toast('水印已删除','success');}catch(error){toast(error.message,'error');}}
  function saveSettings(event){event.preventDefault();const values=Object.fromEntries(new FormData(event.target).entries()),{watermark_enabled,watermark_position,watermark_scale,watermark_opacity,...projectValues}=values;Object.assign(state.project.spec,projectValues);const watermark=state.project.spec.watermark;if(watermark.asset_id){watermark.enabled=event.target.elements.watermark_enabled?.checked||false;watermark.position=watermark_position||watermark.position;watermark.scale=Math.max(.05,Math.min(.6,Number(watermark_scale||watermark.scale*100)/100));watermark.opacity=Math.max(.05,Math.min(1,Number(watermark_opacity||watermark.opacity*100)/100));}closeModal();clearPlan();render();save();toast('项目设置已保存','success');}
  function formatSize(bytes){if(!bytes)return'—';return bytes>1048576?`${(bytes/1048576).toFixed(1)} MB`:`${Math.ceil(bytes/1024)} KB`;}
  function formatDuration(seconds){if(!seconds)return'—';const value=Math.round(seconds);return `${Math.floor(value/60)}:${String(value%60).padStart(2,'0')}`;}

  window.RemixWorkbench={open,save,renameProject,selectSlot,searchClips,openAssetLibrary,addSlot,importSlot,removeSlot,updateSlot,updateEditMode,updateShotCount,updateSpec,updateAudioMode,dragStart,dropSlot,uploadAudio,uploadWatermark,updateAsset,updateAudioRange,deleteAsset,deleteWatermark,toggleAudio,plan,cancelBatch,toggleSelection,selectPreviewItems,selectFavorites,setPreviewSort,setPreviewTagFilter,setReviewTag,startRender,submitFinalRender,showLibraryImport,importLibraryStructure,showSettings,closeModal,saveSettings};
  window.addEventListener('DOMContentLoaded',open);
})();
