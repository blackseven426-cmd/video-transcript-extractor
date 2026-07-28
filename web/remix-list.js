(function () {
  const state = {loaded: false, projects: [], query: ''};
  const root = () => document.getElementById('remix-root');
  const notify = (message, tone) => typeof window.showToast === 'function' ? window.showToast(message, tone) : window.alert(message);
  const escapeHtml = value => String(value ?? '').replace(/[&<>'"]/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;',
  })[char]);

  async function api(url, options = {}) {
    const response = await fetch(url, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || '请求失败');
    return data;
  }

  async function open() {
    if (state.loaded) return render();
    root().innerHTML = '<div class="empty-state">正在加载混剪项目…</div>';
    try {
      const data = await api('/api/remix/projects');
      state.projects = data.projects || [];
      state.loaded = true;
      render();
    } catch (error) {
      root().innerHTML = `<div class="empty-state error">${escapeHtml(error.message)}</div>`;
    }
  }

  function render() {
    const projects = state.projects.filter(project => project.name.toLowerCase().includes(state.query.toLowerCase()));
    root().innerHTML = `
      <div class="remix-projects-head">
        <div><p class="eyebrow">REMIX PROJECTS</p><h2>混剪项目</h2><p>项目编辑将在独立页面打开，获得完整工作空间。</p></div>
        <div class="project-head-actions"><label class="project-search"><span>⌕</span><input placeholder="搜索项目" value="${escapeHtml(state.query)}" oninput="RemixWorkbench.search(this.value)"></label><button class="btn-primary" onclick="RemixWorkbench.showCreateModal()">＋ 新建项目</button></div>
      </div>
      ${projects.length ? `<div class="remix-project-grid">${projects.map(renderProjectCard).join('')}</div>` : renderEmpty()}`;
  }

  function renderProjectCard(project) {
    const status = project.status === 'archived' ? '已归档' : '草稿';
    return `<article class="remix-project-card">
      <div class="project-card-cover"><span>${project.structure_count || 0}</span><i>结构段</i><div class="project-cover-stack"><b></b><b></b><b></b></div></div>
      <div class="project-card-body">
        <div class="project-card-title"><div><strong>${escapeHtml(project.name)}</strong><span class="project-status">${status}</span></div><button class="icon-more" onclick="RemixWorkbench.deleteProject('${project.id}','${encodeURIComponent(project.name)}')" title="删除项目">×</button></div>
        <div class="project-stats"><span><b>${project.clip_count || 0}</b>片段</span><span><b>${project.audio_count || 0}</b>音轨</span><span><b>${project.preview_count || 0}</b>预览</span><span><b>${project.output_count || 0}</b>成片</span></div>
        <div class="project-card-foot"><small>更新于 ${escapeHtml(project.updated_at || '—')}</small><a class="btn-soft" href="/web/remix-project.html?project_id=${project.id}" target="_blank" rel="noopener">打开项目 ↗</a></div>
      </div>
    </article>`;
  }

  function renderEmpty() {
    return `<div class="remix-project-empty"><div class="remix-empty-art"><span>01</span><span>02</span><span>03</span><i>＋</i></div><h3>${state.query ? '没有匹配的项目' : '创建第一个混剪项目'}</h3><p>${state.query ? '换一个关键词试试。' : '项目列表只负责管理工程，结构、素材和音轨在独立编辑页中操作。'}</p>${state.query ? '' : '<button class="btn-primary" onclick="RemixWorkbench.showCreateModal()">新建混剪项目</button>'}</div>`;
  }

  function search(value) { state.query = value; render(); const input = document.querySelector('.project-search input'); input?.focus(); }

  const remixTaskTypes = new Set(['remix_final', 'split_prepare', 'split_export']);
  const taskTypeLabel = type => ({remix_final: '高清成片', split_prepare: '画面拆分预处理', split_export: '画面拆分导出'})[type] || type;
  const taskStatusLabel = status => ({queued: '排队中', running: '处理中', packing: '打包中', done: '已完成', partial: '部分完成', error: '失败'})[status] || status;

  async function showTasks() {
    showModal('<div class="modal-head"><div><p class="eyebrow">MY REMIX TASKS</p><h3>我的任务</h3></div><button onclick="RemixWorkbench.closeModal()">×</button></div><div class="remix-access-list"><div class="empty-state compact">正在加载任务…</div></div>');
    const list = document.querySelector('#remix-modal .remix-access-list');
    try {
      const data = await api('/tasks');
      const tasks = (data.tasks || []).filter(task => remixTaskTypes.has(task.type));
      if (!list?.isConnected) return;
      list.innerHTML = tasks.length ? tasks.map(task => {
        const complete = ['done', 'partial'].includes(task.status);
        const progress = task.total ? `${task.done || 0}/${task.total}` : '—';
        return `<article class="remix-access-row"><div><strong>${escapeHtml(task.title || taskTypeLabel(task.type))}</strong><small>${escapeHtml(taskTypeLabel(task.type))} · ${escapeHtml(task.created_at || '')} · ${progress}</small></div><div><span class="status-pill status-${escapeHtml(task.status || '')}">${escapeHtml(taskStatusLabel(task.status || ''))}</span>${task.type === 'remix_final' && complete ? `<a class="btn-soft" href="/download/${encodeURIComponent(task.id)}">下载 ZIP</a>` : ''}</div></article>`;
      }).join('') : '<div class="empty-state compact">暂无混剪任务。</div>';
    } catch (error) {
      if (list?.isConnected) list.innerHTML = `<div class="empty-state compact error">${escapeHtml(error.message)}</div>`;
    }
  }

  async function showArtifacts() {
    showModal('<div class="modal-head"><div><p class="eyebrow">REMIX ARTIFACTS</p><h3>产物中心</h3></div><button onclick="RemixWorkbench.closeModal()">×</button></div><div class="remix-access-list"><div class="empty-state compact">正在加载产物…</div></div>');
    const list = document.querySelector('#remix-modal .remix-access-list');
    try {
      const data = await api('/api/remix/artifacts');
      const artifacts = data.artifacts || [];
      if (!list?.isConnected) return;
      list.innerHTML = artifacts.length ? artifacts.map(item => `<article class="remix-access-row"><div><strong>${escapeHtml(item.name)}</strong><small>高清成片 ZIP · ${escapeHtml(item.updated_at || item.created_at || '')}</small></div><a class="btn-soft" href="${escapeHtml(item.download_url)}">下载 ZIP</a></article>`).join('') : '<div class="empty-state compact">暂无已完成的高清成片 ZIP。</div>';
    } catch (error) {
      if (list?.isConnected) list.innerHTML = `<div class="empty-state compact error">${escapeHtml(error.message)}</div>`;
    }
  }

  function showCreateModal() {
    showModal(`<div class="modal-head"><div><p class="eyebrow">NEW REMIX PROJECT</p><h3>新建混剪项目</h3></div><button onclick="RemixWorkbench.closeModal()">×</button></div>
      <form onsubmit="RemixWorkbench.createProject(event)" class="modal-form">
        <label>项目名称<input name="name" required autofocus placeholder="例如：7 月新品五段式混剪"></label>
        <div class="form-two"><label>画布比例<select name="canvas_ratio"><option value="9:16">9:16 竖屏</option><option value="16:9">16:9 横屏</option><option value="1:1">1:1 方形</option></select></label><label>输出分辨率<select name="resolution"><option value="1080x1920">1080 × 1920</option><option value="720x1280">720 × 1280</option><option value="1920x1080">1920 × 1080</option></select></label></div>
        <input type="hidden" name="audio_type" value="bgm_timeline">
        <p class="modal-note">项目内可添加多条 BGM，并分别设置从第几个结构播放到第几个结构。</p>
        <label>备注<textarea name="notes" rows="3" placeholder="可选：记录产品、批次或投放目的"></textarea></label>
        <div class="modal-actions"><button type="button" class="btn-ghost" onclick="RemixWorkbench.closeModal()">取消</button><button class="btn-primary" type="submit">创建并打开</button></div>
      </form>`);
  }

  function showModal(content) {
    closeModal();
    const modal = document.createElement('div');
    modal.id = 'remix-modal'; modal.className = 'modal-backdrop'; modal.innerHTML = `<div class="app-modal">${content}</div>`;
    modal.addEventListener('click', event => { if (event.target === modal) closeModal(); });
    document.body.appendChild(modal);
  }
  function closeModal() { document.getElementById('remix-modal')?.remove(); }

  async function createProject(event) {
    event.preventDefault();
    try {
      const data = await api('/api/remix/projects', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(Object.fromEntries(new FormData(event.target).entries()))});
      location.href = `/web/remix-project.html?project_id=${data.project.id}`;
    } catch (error) { notify(error.message, 'error'); }
  }

  async function deleteProject(id, encodedName) {
    const name = decodeURIComponent(encodedName);
    if (!confirm(`确定删除「${name}」？项目素材、预览和正式成片都会从本地磁盘删除，无法恢复。`)) return;
    try {
      await api(`/api/remix/projects/${id}`, {method: 'DELETE'});
      state.projects = state.projects.filter(project => project.id !== id);
      render(); notify('项目及本地文件已删除', 'success');
    } catch (error) { notify(error.message, 'error'); }
  }

  window.RemixWorkbench = {open, search, showTasks, showArtifacts, showCreateModal, closeModal, createProject, deleteProject};
})();
