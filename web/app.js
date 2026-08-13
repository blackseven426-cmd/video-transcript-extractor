let jobId = null;
let es = null;
let total = 0;
let resultCount = 0;
let _pathTimer = null;
let excelPathReal = '';
let hasServerCookie = false;
let hasBrowserCookie = false;
let hasYgjToken = false;
let totalVideos = 0;
let paused = false;
let _analysis_done = false;
let lastAnalysis = null;
let struJobId = null, struEs = null, struCount = 0, struTotal = 0;
let hasKimiVisual = false, kimiVisualModel = 'kimi-k2.6';
let visualReviewJobId = null, visualReviewEs = null, visualReviewReconnectTimer = null, visualReviewItems = [];
let visualReviewSelectedId = null, visualReviewTypeLabels = [], visualReviewAudioItems = [];
let visualReviewAudioTypeLabel = 'AI音频';
let visualReviewFilter = 'pending', currentUserIsAdmin = false;
let structureRows = [], structureVisualSelectedKey = '';
let extractInputMode = 'links', localVideoFiles = [];
const STRUCTURE_FIELDS = ['钩子','痛点','功效','买点','促单'];

const VIEW_TITLES = {
  home: '首页', extract: '文案提取', tasks: '我的任务', users: '系统管理',
  analyze: '文案分析', structure: '文案结构化', 'visual-review': 'AI 画面审核', script: '脚本生成',
  mix: '混剪工作台', artifacts: '产物中心',
};
const VIEW_SUBTITLES = {
  home: '概览与快捷入口', extract: '上传视频数据并批量提取文案', analyze: '识别高频话术与内容趋势',
  structure: '将文案拆解为可复用结构', 'visual-review': '只人工复核 AI 疑似画面', script: '文案生产流程的最终步骤', mix: '独立管理结构、片段、音轨与组合方案',
  tasks: '查看全部后台任务状态', artifacts: '集中管理生成产物', users: '账号与系统设置',
};
let currentViewName = 'home';

// 页面加载时从后端获取配置
window.addEventListener('DOMContentLoaded', async () => {
  try {
    const cfg = await fetch('/app_config').then(r => r.json());
    hasServerCookie = cfg.has_server_cookie;
    hasBrowserCookie = !!cfg.has_browser_cookie;
    hasYgjToken = !!cfg.has_ygj_token;
    hasKimiVisual = !!cfg.kimi_visual_enabled;
    kimiVisualModel = cfg.kimi_visual_model || 'kimi-k2.6';
    currentUserIsAdmin = !!cfg.is_admin;
    document.getElementById('user-label').textContent = cfg.current_user;
    document.getElementById('sidebar-user-label').textContent = cfg.current_user || '用户';
    document.getElementById('home-user-name').textContent = cfg.current_user || '创作者';
    const av = document.getElementById('user-avatar');
    if (av && cfg.current_user) av.textContent = cfg.current_user.charAt(0).toUpperCase();
    const sideAv = document.getElementById('sidebar-user-avatar');
    if (sideAv && cfg.current_user) sideAv.textContent = cfg.current_user.charAt(0).toUpperCase();
    if (cfg.default_excel) {
      excelPathReal = cfg.default_excel;
      const dl = document.getElementById('drop-label');
      dl.textContent = cfg.default_excel.split(/[/\\]/).pop();
      document.getElementById('excel-drop').classList.add('has-file');
    }
    if (cfg.default_outdir) document.getElementById('out-dir').value = cfg.default_outdir;
    if (cfg.is_admin) {
      document.getElementById('tab-users').style.display = '';
      document.getElementById('header-users').style.display = '';
      const typeManager = document.getElementById('btn-ai-type-manager');
      if (typeManager) typeManager.style.display = '';
    }
    if (cfg.script_gen_enabled) {
      loadProfiles();
      addProductCard();
    }
    if (cfg.deepseek_enabled) {
      document.getElementById('ai-section').style.display = '';
      const pm = document.getElementById('punct-mode');
      const opt = document.createElement('option');
      opt.value = 'ai'; opt.textContent = 'AI 标点（DeepSeek）';
      pm.appendChild(opt);
    }
    const visualButton = document.getElementById('btn-visual-review');
    if (visualButton && !hasKimiVisual) {
      visualButton.disabled = true;
      document.getElementById('visual-review-status').textContent = '服务器未配置 KIMI_API_KEY 或 MOONSHOT_API_KEY。';
    }
    const savedVisualReview = localStorage.getItem('visualReviewJobId');
    if (savedVisualReview) {
      visualReviewJobId = savedVisualReview;
      loadVisualReview().catch(() => localStorage.removeItem('visualReviewJobId'));
    }
    if (hasBrowserCookie || cfg.has_server_cookie) {
      document.getElementById('cookie-hint').textContent = '（Cookie 已配置）';
    } else {
      document.getElementById('cookie-hint').textContent = '（未检测到 Cookie，请粘贴后保存）';
    }
    document.getElementById('ygj-token-hint').textContent = hasYgjToken
      ? '（服务器已配置，通常不用填写）'
      : '（服务器未配置时才需要填写）';
  } catch(e) {}

  window.addEventListener('douyin-cookie-synced', () => {
    hasBrowserCookie = true;
    document.getElementById('cookie-hint').textContent = '（Cookie 已配置）';
  });

  setExtractInputMode('links');
  detectTotal();
  switchView(location.hash === '#mix' ? 'mix' : 'home');

  // GSAP 入场动画
  if (typeof gsap !== 'undefined') {
    gsap.from('.main-header', { opacity: 0, y: -10, duration: 0.35, ease: 'power2.out', clearProps: 'all' });
    gsap.from('.home-view', { opacity: 0, y: 12, duration: 0.35, ease: 'power2.out', delay: 0.08, clearProps: 'opacity,transform' });
  }

  const saved = localStorage.getItem('videoJobId');
  if (!saved) return;
  fetch('/status/' + saved)
    .then(r => r.ok ? r.json() : null)
    .then(data => {
      if (!data || data.error) { localStorage.removeItem('videoJobId'); return; }
      jobId = saved;
      if (data.results && data.results.length > 0) {
        document.getElementById('result-body').innerHTML = '';
        data.results.forEach(row => appendRow(row));
      }
      if (data.status === 'running') {
        document.getElementById('btn-start').disabled = true;
        document.getElementById('btn-stop').style.display = 'inline-block';
        document.getElementById('btn-pause').style.display = 'inline-block';
        paused = !!data.paused;
        document.getElementById('btn-pause').textContent = paused ? '▶ 继续' : '⏸ 暂停';
        document.getElementById('prog-text').textContent = paused ? '已暂停' : `处理中，已完成 ${resultCount} 条`;
        connectStream();
      } else {
        document.getElementById('prog-bar').style.width = '100%';
        document.getElementById('prog-text').textContent = `已完成，共 ${resultCount} 条`;
        if (data.out_path) {
          document.getElementById('btn-download').style.display = 'inline-block';
        }
      }
    })
    .catch(() => localStorage.removeItem('videoJobId'));
});

function loadExcelSheets(path) {
  const isDy = ['douyin','feigua'].includes(document.getElementById('source-type').value);
  if (!isDy || !path) { document.getElementById('sheet-select-wrap').style.display = 'none'; return; }
  fetch('/excel_sheets', { method: 'POST', headers: {'Content-Type':'application/json'},
                           body: JSON.stringify({ excel_path: path }) })
    .then(r => r.json())
    .then(d => {
      const wrap = document.getElementById('sheet-select-wrap');
      const list = document.getElementById('sheet-select-list');
      if (d.sheets && d.sheets.length > 1) {
        wrap.style.display = '';
        list.innerHTML = d.sheets.map(s =>
          `<label style="display:flex;align-items:center;gap:5px;cursor:pointer;color:var(--text-2);font-size:13px">
            <input type="checkbox" class="sheet-cb" value="${escHtml(s)}" checked style="width:auto;cursor:pointer" onchange="detectTotal()">
            ${escHtml(s)}
          </label>`).join('');
      } else {
        wrap.style.display = 'none';
      }
    })
    .catch(() => {});
}
function sheetSelectAll(checked) {
  document.querySelectorAll('.sheet-cb').forEach(cb => cb.checked = checked);
  detectTotal();
}
function parseDouyinLinks(value) {
  const matches = String(value || '').match(/https?:\/\/[^\s]+/g) || [];
  return [...new Set(matches.map(value => value.replace(/[，。,.）)]+$/, '')).filter(value => /douyin\.com/i.test(value)))];
}
function updateDirectLinkCount() {
  const links = parseDouyinLinks(document.getElementById('douyin-links').value);
  totalVideos = links.length;
  document.getElementById('douyin-links-status').textContent = links.length ? `已识别 ${links.length} 条抖音链接` : '等待粘贴链接';
  document.getElementById('limit').value = links.length || '';
}
function setExtractInputMode(mode) {
  extractInputMode = mode;
  document.querySelectorAll('.extract-source-card').forEach(card => card.classList.toggle('active', card.dataset.sourceMode === mode));
  document.getElementById('douyin-links-row').style.display = mode === 'links' ? '' : 'none';
  document.getElementById('local-video-row').style.display = mode === 'local' ? '' : 'none';
  document.getElementById('spreadsheet-format-row').style.display = mode === 'spreadsheet' ? '' : 'none';
  document.getElementById('excel-source-row').style.display = mode === 'spreadsheet' ? '' : 'none';
  onSourceTypeChange();
  detectTotal();
}
function onSourceTypeChange() {
  const t = document.getElementById('source-type').value;
  const needsCookie = extractInputMode === 'links' || (extractInputMode === 'spreadsheet' && ['auto','douyin','feigua'].includes(t));
  document.getElementById('cookie-row').style.display = needsCookie ? '' : 'none';
  document.getElementById('ygj-token-row').style.display = (extractInputMode === 'spreadsheet' && t === 'ygj') ? '' : 'none';
  document.querySelectorAll('.date-filter').forEach(e => e.style.display = (extractInputMode === 'spreadsheet' && t === 'direct') ? '' : 'none');
  if (extractInputMode === 'spreadsheet' && ['douyin','feigua'].includes(t)) {
    loadExcelSheets(excelPathReal);
  } else {
    document.getElementById('sheet-select-wrap').style.display = 'none';
  }
  detectTotal();
}
function detectTotal() {
  const hint = document.getElementById('total-hint');
  if (extractInputMode === 'links') {
    updateDirectLinkCount();
    hint.textContent = totalVideos ? `（已识别 ${totalVideos} 条）` : '';
    return;
  }
  if (extractInputMode === 'local') {
    totalVideos = localVideoFiles.length;
    hint.textContent = totalVideos ? `（已上传 ${totalVideos} 条）` : '';
    if (totalVideos) document.getElementById('limit').value = totalVideos;
    return;
  }
  const path = excelPathReal;
  if (!path) { hint.textContent = ''; return; }
  const st = document.getElementById('source-type').value;
  const df = document.getElementById('date-from').value;
  const dt = document.getElementById('date-to').value;
  let sheetsParam = '';
  if (st === 'douyin') {
    const sel = [...document.querySelectorAll('.sheet-cb:checked')].map(cb => cb.value);
    const all = [...document.querySelectorAll('.sheet-cb')].map(cb => cb.value);
    if (sel.length > 0 && sel.length < all.length) sheetsParam = '&sheets=' + encodeURIComponent(sel.join('|'));
  }
  hint.textContent = '（检测中…）';
  fetch('/count?excel_path=' + encodeURIComponent(path)
        + '&source_type=' + st + '&date_from=' + df + '&date_to=' + dt + sheetsParam)
    .then(r => r.json())
    .then(d => {
      if (d.count !== undefined) {
        totalVideos = d.count;
        hint.textContent = `（共 ${d.count} 条，点击填入全部）`;
        applyDateRange(d.date_min, d.date_max);
      } else {
        hint.textContent = '（' + (d.error || '检测失败') + '）';
      }
    })
    .catch(() => { hint.textContent = '（检测失败）'; });
}
function applyDateRange(dmin, dmax) {
  const f = document.getElementById('date-from');
  const t = document.getElementById('date-to');
  if (dmin && dmax) {
    f.min = t.min = dmin;
    f.max = t.max = dmax;
    document.getElementById('range-hint').textContent = `可选 ${dmin} ~ ${dmax}`;
  } else {
    f.removeAttribute('min'); f.removeAttribute('max');
    t.removeAttribute('min'); t.removeAttribute('max');
    document.getElementById('range-hint').textContent = '';
  }
}
function fillTotal() {
  if (totalVideos > 0) document.getElementById('limit').value = totalVideos;
}

// ── 视图切换 ──
const ALL_VIEWS = ['home','extract','tasks','users','analyze','structure','visual-review','script','mix','artifacts'];
const PIPE_VIEWS = ['extract','analyze','structure','script'];

function switchView(v) {
  const mainWrap = document.querySelector('.main-wrap');
  if (mainWrap) mainWrap.classList.toggle('visual-review-mode', v === 'visual-review');
  const title = document.getElementById('page-title');
  if (title) title.textContent = VIEW_TITLES[v] || '';
  const subtitle = document.getElementById('page-subtitle');
  if (subtitle) subtitle.textContent = VIEW_SUBTITLES[v] || '';

  const isPipe = PIPE_VIEWS.includes(v);
  const workspace = document.getElementById('workspace');
  const artifactPanel = document.getElementById('artifact-panel');
  const standalone = ['home', 'tasks', 'users', 'mix', 'artifacts', 'visual-review'];
  standalone.forEach(name => {
    const view = document.getElementById('view-' + name);
    if (view) view.style.display = name === v ? '' : 'none';
  });
  document.querySelectorAll('[data-view]').forEach(item => {
    item.classList.toggle('active', item.dataset.view === v);
  });

  if (isPipe) {
    workspace.style.display = '';
    renderArtifacts();
    // 左栏：手风琴展开
    PIPE_VIEWS.forEach(step => {
      const ws = document.getElementById('ws-' + step);
      if (ws) ws.classList.toggle('active', step === v);
    });

    // 右栏：显示对应结果
    PIPE_VIEWS.forEach(step => {
      const r = document.getElementById('result-' + step);
      if (r) r.style.display = (step === v) ? '' : 'none';
    });

    // 滚动左栏到当前步骤
    const activeStep = document.getElementById('ws-' + v);
    if (activeStep) activeStep.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } else {
    workspace.style.display = 'none';
    if (artifactPanel) artifactPanel.style.display = 'none';
    if (v === 'home') loadHomeDashboard();
    if (v === 'mix' && window.RemixWorkbench) window.RemixWorkbench.open();
    if (v === 'artifacts') renderArtifactCenter();
    if (v === 'visual-review' && visualReviewJobId) loadVisualReview().catch(() => {});
  }

  currentViewName = v;
}

// ── 用户管理 ──
function loadUsers() {
  const body = document.getElementById('users-body');
  if (!body) return;
  fetch('/users')
    .then(r => r.json())
    .then(d => {
      if (d.error) {
        body.innerHTML = `<tr><td class="empty">${escHtml(d.error)}</td></tr>`;
        return;
      }
      const users = d.users || [];
      body.innerHTML = users.length
        ? users.map(u => `<tr><td>${escHtml(u)}</td></tr>`).join('')
        : '<tr><td class="empty">暂无用户</td></tr>';
    });
}
function uploadUsers() {
  const fi = document.getElementById('users-file');
  const status = document.getElementById('users-status');
  if (!fi || !fi.files.length) { alert('请选择用户表'); return; }
  const fd = new FormData();
  fd.append('file', fi.files[0]);
  status.textContent = '上传中...';
  fetch('/upload_users', { method: 'POST', body: fd })
    .then(r => r.json())
    .then(d => {
      if (d.error) { status.textContent = '失败：' + d.error; return; }
      status.textContent = `已更新 ${d.count} 个用户`;
      loadUsers();
    })
    .catch(e => { status.textContent = '失败：' + e; });
}

// ── 任务列表 ──
function loadTasks() {
  fetch('/tasks')
    .then(r => r.json())
    .then(d => {
      const body = document.getElementById('task-body');
      if (!body) return;
      const tasks = d.tasks || [];
      if (!tasks.length) {
        body.innerHTML = '<tr><td colspan="8" class="empty">暂无任务</td></tr>';
        return;
      }
      body.innerHTML = tasks.map(t => {
        const done = t.done || 0, total = t.total || 0;
        const progress = total ? `${done}/${total}` : '-';
        const isVisualReview = t.type === 'visual_review';
        const needsManualReview = isVisualReview && t.status === 'done' && Number(t.review_pending || 0) > 0;
        const st = escHtml(needsManualReview ? 'manual_review' : (t.status || ''));
        const canDownload = !isVisualReview && t.out_path && ['done','partial'].includes(t.status);
        const canOpen = !isVisualReview && ['queued','running','packing','stopping'].includes(t.status);
        const canOpenVisualReview = isVisualReview && !t.review_ready;
        const canDownloadVisualReview = isVisualReview && t.status === 'done' && t.review_ready;
        const isRemixFinal = t.type === 'remix_final';
        const isSplitTask = ['split_prepare','split_export'].includes(t.type);
        return `<tr>
          <td>${escHtml(t.created_at || '')}</td>
          <td>${escHtml(t.user || '')}</td>
          <td>${escHtml(taskTypeText(t.type || ''))}</td>
          <td>${escHtml(t.source_type || '')}</td>
          <td><span class="status-pill status-${st}">${statusText(st)}</span></td>
          <td>${progress}</td>
          <td title="${escHtml(t.title || '')}">${escHtml(t.title || '-')}</td>
          <td>
            ${canOpen ? `<button class="copy-btn" onclick="${isRemixFinal ? `openRemixTask('${t.id}')` : isSplitTask ? `openRemixSplitTask('${t.id}')` : `resumeTask('${t.id}')`}">查看进度</button>` : ''}
            ${canOpenVisualReview ? `<button class="copy-btn" onclick="openVisualReviewTask('${t.id}')">${needsManualReview ? '去人工校对' : '查看详情'}</button>` : ''}
            ${canDownloadVisualReview ? `<button class="copy-btn" onclick="location.href='/api/visual-review/${t.id}/export'">下载</button>` : ''}
            ${canDownload ? `<button class="copy-btn" onclick="location.href='/download/${t.id}'">${isRemixFinal ? '下载 ZIP' : '下载'}</button>` : ''}
          </td>
        </tr>`;
      }).join('');
    });
}
function statusText(s) {
  return ({queued:'排队中', running:'处理中', packing:'打包中', stopping:'停止中', done:'已完成', partial:'部分完成', error:'失败', manual_review:'待人工校对'})[s] || s;
}
function taskTypeText(type) {
  return ({extract:'文案提取', structure:'文案结构化', visual_review:'AI 画面审核', script_gen:'脚本生成', auto_edit:'旧版自动剪辑', remix_final:'混剪成片', split_prepare:'画面拆分预处理', split_export:'画面拆分导出'})[type] || type;
}
async function openRemixTask(id) {
  try {
    const response = await fetch('/api/remix/render-batches/' + encodeURIComponent(id));
    const data = await response.json();
    if (!response.ok || !data.batch?.project_id) throw new Error(data.error || '任务不存在');
    location.href = '/remix/projects/' + encodeURIComponent(data.batch.project_id);
  } catch (error) {
    alert('无法打开混剪项目：' + error.message);
  }
}
async function openRemixSplitTask(id) {
  try {
    const response = await fetch('/api/remix/split-tasks/' + encodeURIComponent(id));
    const data = await response.json();
    if (!response.ok || !data.project_id || !data.split_project_id) throw new Error(data.error || '任务不存在');
    const target = data.project_id ? `/remix/splitter?project_id=${encodeURIComponent(data.project_id)}` : '/remix/splitter';
    location.href = `${target}${target.includes('?') ? '&' : '?'}split_project_id=${encodeURIComponent(data.split_project_id)}`;
  } catch (error) {
    alert('无法打开画面拆分项目：' + error.message);
  }
}
function resumeTask(id) {
  jobId = id;
  localStorage.setItem('videoJobId', jobId);
  switchView('extract');
  clearLiveViewOnly();
  document.getElementById('btn-start').disabled = true;
  document.getElementById('btn-stop').style.display = 'inline-block';
  document.getElementById('btn-pause').style.display = 'inline-block';
  document.getElementById('prog-text').textContent = '连接任务进度...';
  connectStream();
}

// ── 文案分析 ──
function loadAnaProducts(path) {
  fetch('/analyze_products', { method: 'POST', headers: {'Content-Type':'application/json'},
                               body: JSON.stringify({ excel_path: path }) })
    .then(r => r.json())
    .then(d => {
      const wrap = document.getElementById('ana-product-wrap');
      const list = document.getElementById('ana-product-list');
      if (d.products && d.products.length > 0) {
        wrap.style.display = '';
        list.innerHTML = d.products.map(p =>
          `<label style="display:flex;align-items:center;gap:5px;cursor:pointer;color:var(--text-2);font-size:13px">
            <input type="checkbox" class="ana-prod-cb" value="${escHtml(p)}" checked style="width:auto;cursor:pointer">
            ${escHtml(p)}
          </label>`).join('');
      } else {
        wrap.style.display = 'none';
        list.innerHTML = '';
      }
    })
    .catch(() => {});
}
function anaSelectAll(checked) {
  document.querySelectorAll('.ana-prod-cb').forEach(cb => cb.checked = checked);
}
function runAnalyze() {
  const p = document.getElementById('ana-path').value.trim();
  if (!p) { alert('请填写或上传结果 Excel'); return; }
  const st = document.getElementById('ana-status');
  st.textContent = '分析中，请稍候…';
  document.getElementById('btn-analyze').disabled = true;
  const dedup = document.getElementById('ana-dedup').checked;
  const selProds = [...document.querySelectorAll('.ana-prod-cb:checked')].map(cb => cb.value);
  const allProds = [...document.querySelectorAll('.ana-prod-cb')].map(cb => cb.value);
  const products = (selProds.length > 0 && selProds.length < allProds.length) ? selProds : [];
  fetch('/analyze', { method: 'POST', headers: {'Content-Type':'application/json'},
                      body: JSON.stringify({ excel_path: p, dedup: dedup, products: products }) })
    .then(r => r.json())
    .then(d => {
      document.getElementById('btn-analyze').disabled = false;
      if (d.error) { st.textContent = '失败：' + d.error; return; }
      const dd = d.deduped ? `，已去除 ${d.deduped} 条重复` : '';
      const pf = products.length ? `，产品：${products.join('、')}` : '';
      st.textContent = `分析完成：共 ${d.total} 条文案${dd}${pf}`;
      _analysis_done = true;
      lastAnalysis = d;
      renderAna(d);
      pipelineMarkDone('analyze', d.out_path || document.getElementById('ana-path').value.trim());
    })
    .catch(e => { document.getElementById('btn-analyze').disabled = false; st.textContent = '失败：' + e; });
}
function renderAna(d) {
  const nf = n => (n || 0).toLocaleString();
  const sb = document.getElementById('sent-body');
  document.getElementById('sent-count').textContent = d.sentences.length + ' 句';
  sb.innerHTML = d.sentences.length ? d.sentences.map(r =>
    `<tr><td style="color:var(--success);font-weight:600">${r[1]}</td><td>${nf(r[2])}</td><td>${nf(r[3])}</td><td>${r[4]}%</td><td style="word-break:break-all">${escHtml(r[0])}</td></tr>`).join('')
    : '<tr><td colspan="5" class="empty">没有出现多次的完全相同句（正常，口播文案多为相似句式，看下方高频短语）</td></tr>';
  const pb = document.getElementById('phrase-body');
  document.getElementById('phrase-count').textContent = d.phrases.length + ' 条';
  pb.innerHTML = d.phrases.length ? d.phrases.map(r =>
    `<tr><td style="color:var(--success);font-weight:600">${r[2]}</td><td>${nf(r[3])}</td><td>${nf(r[4])}</td><td>${r[1]}</td><td style="word-break:break-all">${escHtml(r[0])}</td></tr>`).join('')
    : '<tr><td colspan="5" class="empty">暂无数据</td></tr>';
}
function downloadAnalysis() {
  if (!_analysis_done) { alert('请先点「开始分析」'); return; }
  window.location = '/download_analysis';
}

function _aiCall(question) {
  if (!lastAnalysis) { alert('请先点「开始分析」生成高频表'); return; }
  const box = document.getElementById('ai-result');
  box.textContent = 'AI 思考中，请稍候（约 10-30 秒）…';
  document.getElementById('btn-ai').disabled = true;
  document.getElementById('btn-ai-ask').disabled = true;
  fetch('/ai_summary', { method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ sentences: lastAnalysis.sentences, phrases: lastAnalysis.phrases, question: question }) })
    .then(r => r.json())
    .then(d => {
      document.getElementById('btn-ai').disabled = false;
      document.getElementById('btn-ai-ask').disabled = false;
      box.textContent = d.error ? ('失败：' + d.error) : d.text;
    })
    .catch(e => {
      document.getElementById('btn-ai').disabled = false;
      document.getElementById('btn-ai-ask').disabled = false;
      box.textContent = '失败：' + e;
    });
}
function aiSummary() { _aiCall(''); }
function aiAsk() {
  const q = document.getElementById('ai-question').value.trim();
  if (!q) { alert('请输入要问的问题'); return; }
  _aiCall(q);
}

// ── 文案结构化 ──
function startStructure() {
  const config = {
    excel_path: document.getElementById('stru-path').value.trim(),
    hot_sentences_path: document.getElementById('stru-hot-path').value.trim(),
    case_library_path: document.getElementById('stru-case-path').value.trim(),
    case_k: document.getElementById('stru-case-k').value,
    limit: document.getElementById('stru-limit').value,
    concurrency: document.getElementById('stru-conc').value,
    dedup: document.getElementById('stru-dedup').checked,
  };
  if (!config.hot_sentences_path && lastAnalysis && lastAnalysis.sentences && lastAnalysis.sentences.length > 0) {
    config.hot_sentences = lastAnalysis.sentences.map(s => s[0]);
  }
  if (!config.excel_path) { alert('请填写或上传结果 Excel'); return; }
  if (!config.limit || config.limit < 1) { alert('请填写处理条数'); return; }
  document.getElementById('stru-body').innerHTML = '';
  document.getElementById('stru-log').innerHTML = '';
  document.getElementById('stru-bar').style.width = '0%';
  document.getElementById('stru-text').textContent = '初始化…';
  document.getElementById('btn-stru-start').disabled = true;
  document.getElementById('btn-stru-stop').style.display = 'inline-block';
  struCount = 0; struTotal = 0;
  structureRows = [];
  structureVisualSelectedKey = '';
  visualReviewItems = [];
  visualReviewSelectedId = null;
  visualReviewJobId = null;
  if (visualReviewEs) { visualReviewEs.close(); visualReviewEs = null; }
  if (visualReviewReconnectTimer) { clearTimeout(visualReviewReconnectTimer); visualReviewReconnectTimer = null; }
  localStorage.removeItem('visualReviewJobId');
  document.getElementById('structure-visual-workbench').style.display = 'none';
  document.getElementById('structure-visual-status').textContent = '结构化处理中，完成画面初筛后会补充每个结构的六帧拼图。';
  document.getElementById('stru-count').textContent = '0 条';
  fetch('/start_structure', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(config) })
    .then(r => r.json())
    .then(data => {
      if (data.error || !data.job_id) {
        alert(data.error || '启动失败');
        document.getElementById('btn-stru-start').disabled = false;
        document.getElementById('btn-stru-stop').style.display = 'none';
        return;
      }
      struJobId = data.job_id;
      localStorage.setItem('structureJobId', struJobId);
      struEs = new EventSource('/stream/' + struJobId);
      struEs.onmessage = function(e) {
        const msg = JSON.parse(e.data);
        if (msg.type === 'log') {
          const div = document.createElement('div');
          div.className = 'log-' + (msg.level || 'info');
          div.textContent = msg.msg;
          const box = document.getElementById('stru-log');
          box.appendChild(div); box.scrollTop = box.scrollHeight;
        } else if (msg.type === 'total') {
          struTotal = msg.total;
        } else if (msg.type === 'result') {
          struAppend(msg.row);
          if (struTotal) document.getElementById('stru-bar').style.width = (msg.current / struTotal * 100) + '%';
          document.getElementById('stru-text').textContent = `结构化中 ${msg.current}/${struTotal}`;
        } else if (msg.type === 'done') {
          struEs.close();
          document.getElementById('btn-stru-start').disabled = false;
          document.getElementById('btn-stru-stop').style.display = 'none';
          const stopped = msg.status === 'partial';
          document.getElementById('stru-bar').style.width = stopped && struTotal ? (struCount / struTotal * 100) + '%' : '100%';
          document.getElementById('stru-text').textContent = stopped
            ? `已停止，已保留 ${struCount}/${struTotal} 条结果`
            : `结构化完成，共 ${struCount} 条`;
          if (hasKimiVisual && !stopped) {
            document.getElementById('visual-review-status').textContent = `结构化已完成，可使用 ${kimiVisualModel} 开始画面初筛。`;
            document.getElementById('structure-visual-status').textContent = `结构化已完成，可使用 ${kimiVisualModel} 生成每个结构的六帧拼图。`;
            const entryStatus = document.getElementById('visual-review-entry-status');
            if (entryStatus) entryStatus.textContent = `结构化已完成，可使用 ${kimiVisualModel} 开始画面初筛。`;
          }
          fetch('/status/' + struJobId).then(r => r.json()).then(d => {
            pipelineMarkDone('structure', d.out_path || null);
          }).catch(() => { pipelineMarkDone('structure', null); });
        }
      };
    });
}
function stopStructure() {
  if (struJobId) fetch('/stop/' + struJobId, { method: 'POST' });
  document.getElementById('stru-text').textContent = '正在停止…';
}
function struAppend(row) {
  const tbody = document.getElementById('stru-body');
  if (struCount === 0) tbody.innerHTML = '';
  structureRows.push(row);
  struCount++;
  document.getElementById('stru-count').textContent = struCount + ' 条';
  const tr = document.createElement('tr');
  const td = v => `<td style="max-width:240px;word-break:break-all">${escHtml(v || '')}</td>`;
  tr.innerHTML = td(row['文案']) + td(row['顺序拆解']) + td(row['钩子']) + td(row['痛点']) + td(row['功效'])
    + td(row['买点']) + td(row['促单']) + `<td style="white-space:nowrap;color:var(--primary)">${escHtml(row['结构序列'] || '')}</td>`
    + `<td style="color:var(--error);font-weight:500">${escHtml(row['备注'] || '')}</td>`
    + `<td style="color:var(--warning)">${escHtml(row['高频句命中'] || '')}</td>`;
  tbody.appendChild(tr);
  renderStructureVisualWorkbench();
}

function openVisualReviewTask(id) {
  visualReviewJobId = id;
  visualReviewSelectedId = null;
  localStorage.setItem('visualReviewJobId', id);
  openVisualReviewWorkspace();
}

function structureRowKey(row, fallbackIndex=0) {
  return String(row?.['素材ID'] || `row-${row?._row_order ?? fallbackIndex}`);
}

function structureSemanticParts(row) {
  const ordered = String(row?.['顺序拆解'] || '');
  const pattern = /(?:^|｜)(钩子|痛点|功效|买点|促单)：(.*?)(?=｜(?:钩子|痛点|功效|买点|促单)：|$)/gs;
  const parts = [];
  let match;
  while ((match = pattern.exec(ordered)) !== null) {
    const text = String(match[2] || '').trim();
    if (text) parts.push({label:match[1], text, mapping_status:'pending'});
  }
  if (parts.length) return parts;
  return STRUCTURE_FIELDS
    .filter(label => String(row?.[label] || '').trim())
    .map(label => ({label, text:String(row[label]).trim(), mapping_status:'pending'}));
}

function structureVisualGroups() {
  const groups = new Map();
  visualReviewItems.forEach((segment, index) => {
    const key = String(segment.media_id || `row-${segment.source_row ?? index}`);
    if (!groups.has(key)) {
      groups.set(key, {
        key,
        order:Number(segment.source_row ?? index),
        title:segment.title || `视频 ${Number(segment.source_row ?? index) + 1}`,
        sourceUrl:segment.source_url || '',
        row:null,
        segments:[],
      });
    }
    groups.get(key).segments.push(segment);
  });
  structureRows.forEach((row, index) => {
    const key = structureRowKey(row, index);
    const title = row['标题'] || String(row['文案'] || '').slice(0, 28) || `视频 ${index + 1}`;
    if (!groups.has(key)) {
      groups.set(key, {
        key,
        order:Number(row._row_order ?? index),
        title,
        sourceUrl:row['抖音链接'] || '',
        row,
        segments:structureSemanticParts(row),
      });
    } else {
      const group = groups.get(key);
      group.row = row;
      if (row['标题']) group.title = row['标题'];
    }
  });
  return [...groups.values()]
    .map(group => ({...group, segments:[...group.segments].sort((a,b) => Number(a.segment_order || 0) - Number(b.segment_order || 0))}))
    .sort((a,b) => a.order - b.order);
}

function structureVisualState(segment) {
  if (!segment.contact_sheet_url) {
    if (segment.mapping_status === 'unmapped') return {label:'时间戳未匹配', className:'error'};
    if (segment.review_error) return {label:'取帧失败', className:'error'};
    return {label:'待画面初筛', className:'pending'};
  }
  if (segment.human_decision === 'confirmed_ai') return {label:'人工：有 AI', className:'suspect'};
  if (segment.human_decision === 'confirmed_no_ai') return {label:'人工：无 AI', className:''};
  if (segment.human_decision === 'uncertain') return {label:'人工：待定', className:'pending'};
  if (segment.review_status === 'auto_passed') return {label:'无 AI', className:''};
  if (segment.review_status === 'auto_ai') return {label:'自动：有 AI', className:'suspect'};
  if (segment.review_status === 'unrecognized') return {label:'无法识别', className:'error'};
  return {label:'待人工确认', className:'pending'};
}

function renderStructureVisualWorkbench() {
  const workbench = document.getElementById('structure-visual-workbench');
  if (!workbench) return;
  const groups = structureVisualGroups();
  if (!groups.length) {
    workbench.style.display = 'none';
    return;
  }
  workbench.style.display = 'grid';
  if (!struCount) {
    struCount = groups.length;
    document.getElementById('stru-count').textContent = `${struCount} 条`;
  }
  if (!groups.some(group => group.key === structureVisualSelectedKey)) structureVisualSelectedKey = groups[0].key;
  document.getElementById('structure-visual-list-count').textContent = `${groups.length} 条`;
  document.getElementById('structure-visual-list').innerHTML = groups.map((group, index) => {
    const pending = group.segments.filter(segment => !segment.contact_sheet_url).length;
    const status = pending ? `${group.segments.length} 个结构 · 待取帧` : `${group.segments.length} 个结构 · 画面已生成`;
    return `<button class="structure-visual-video${group.key === structureVisualSelectedKey ? ' active' : ''}" data-structure-key="${escHtml(group.key)}" onclick="selectStructureVisualRow('${group.key}')">
      <span>${String(index + 1).padStart(2,'0')}</span><div><strong>${escHtml(group.title)}</strong><small>${escHtml(status)}</small></div>
    </button>`;
  }).join('');
  const selected = groups.find(group => group.key === structureVisualSelectedKey) || groups[0];
  renderStructureVisualDetail(selected);
  const generated = visualReviewItems.filter(item => item.contact_sheet_url).length;
  document.getElementById('structure-visual-status').textContent = generated
    ? `已生成 ${generated} 个结构的六帧拼图。拼图用于核对画面与文案结构是否匹配，右侧状态只表示 AI 初筛结论。`
    : '结构化结果已显示；完成画面初筛后，这里会补充每个结构的六帧拼图。';
}

function selectStructureVisualRow(key) {
  structureVisualSelectedKey = String(key);
  const groups = structureVisualGroups();
  document.querySelectorAll('.structure-visual-video').forEach(button => {
    button.classList.toggle('active', button.dataset.structureKey === structureVisualSelectedKey);
  });
  const selected = groups.find(group => group.key === structureVisualSelectedKey);
  if (selected) renderStructureVisualDetail(selected);
}

function renderStructureVisualDetail(group) {
  document.getElementById('structure-visual-title').textContent = group.title;
  document.getElementById('structure-visual-subtitle').textContent = `${group.segments.length} 个语义结构 · 点击“播放片段”可查看原视频对应时间段`;
  const list = document.getElementById('structure-semantic-list');
  if (!group.segments.length) {
    list.innerHTML = '<div class="visual-review-empty">这条文案没有识别到可展示的语义结构。</div>';
    return;
  }
  list.innerHTML = group.segments.map((segment, index) => {
    const state = structureVisualState(segment);
    const hasTime = Number(segment.end_ms) > Number(segment.start_ms);
    const time = hasTime ? `${vrFormatTime(segment.start_ms)}–${vrFormatTime(segment.end_ms)}` : '等待时间戳';
    const image = segment.contact_sheet_url
      ? `<img loading="lazy" src="${segment.contact_sheet_url}" alt="${escHtml(segment.label || '结构')}的六帧画面拼图"><button onclick="openStructureSegmentPreview('${segment.id}')">播放片段</button>`
      : `<span>${segment.mapping_status === 'unmapped' ? '结构文案未准确匹配到时间戳' : '画面初筛后显示六帧拼图'}</span>`;
    return `<div class="structure-semantic-row">
      <div class="structure-semantic-kind"><strong>${escHtml(segment.label || `结构 ${index + 1}`)}</strong><time>${escHtml(time)}</time></div>
      <div class="structure-contact-sheet">${image}</div>
      <div class="structure-semantic-copy"><strong>${escHtml(segment.text || '')}</strong><p>${escHtml(segment.ai_reason || '六帧画面用于人工核对这一段文案与实际镜头是否匹配。')}</p></div>
      <span class="structure-semantic-state ${state.className}">${escHtml(state.label)}</span>
    </div>`;
  }).join('');
}

function openStructureSegmentPreview(segmentId) {
  const item = visualReviewItems.find(segment => segment.id === segmentId);
  if (!item) return;
  visualReviewSelectedId = segmentId;
  setVisualReviewFilter('all');
  openVisualReviewWorkspace();
  selectVisualReview(segmentId);
}
function downloadStructure() {
  if (!struJobId) { alert('请先完成结构化'); return; }
  window.location = '/download/' + struJobId;
}
function exportTraining() {
  if (!struJobId) { alert('请先完成结构化'); return; }
  window.location = '/export_training/' + struJobId;
}
async function convertExcelToJsonl() {
  const path = document.getElementById('train-excel-path').value.trim();
  if (!path) { alert('请填写 Excel 路径'); return; }
  const btn = document.getElementById('btn-train-convert');
  const status = document.getElementById('train-convert-status');
  btn.disabled = true; btn.textContent = '转换中…'; status.textContent = '';
  try {
    const r = await fetch('/convert_excel_to_jsonl', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({excel_path: path})
    });
    if (!r.ok) { const d = await r.json(); alert(d.error || '转换失败'); return; }
    const count = r.headers.get('X-Row-Count') || '?';
    const structCount = r.headers.get('X-Struct-Row-Count') || '0';
    const hotCount = r.headers.get('X-Hot-Row-Count') || '0';
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `训练集_${new Date().toISOString().slice(0,10)}.jsonl`;
    a.click(); URL.revokeObjectURL(url);
    status.textContent = `✓ 已转换 ${count} 条（结构化 ${structCount}，高频句 ${hotCount}）`;
  } catch(e) { alert('请求失败: ' + e); }
  finally { btn.disabled = false; btn.textContent = '🔄 转换并下载 JSONL'; }
}
function structureTemplate() {
  if (!struJobId) { alert('请先完成结构化'); return; }
  const box = document.getElementById('stru-tpl-result');
  box.textContent = 'AI 提炼中，请稍候…';
  document.getElementById('btn-stru-tpl').disabled = true;
  fetch('/structure_template', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ job_id: struJobId }) })
    .then(r => r.json())
    .then(d => {
      document.getElementById('btn-stru-tpl').disabled = false;
      if (d.error) { box.textContent = '失败：' + d.error; return; }
      let head = '';
      if (d.dist && d.dist.length) {
        head = '【结构分布 TOP】\n' + d.dist.map(x => `  ${x[1]} 条　${x[0]}`).join('\n') + '\n\n――――――\n\n';
      }
      box.textContent = head + d.text;
    })
    .catch(e => { document.getElementById('btn-stru-tpl').disabled = false; box.textContent = '失败：' + e; });
}

// ── AI 画面审核 ──
function vrFormatTime(ms) {
  const totalMs = Math.max(0, Number(ms) || 0);
  const min = Math.floor(totalMs / 60000);
  const sec = Math.floor((totalMs % 60000) / 1000);
  const milli = Math.floor(totalMs % 1000);
  return `${String(min).padStart(2, '0')}:${String(sec).padStart(2, '0')}.${String(milli).padStart(3, '0')}`;
}

function isFinalVisualReviewDecision(decision) {
  return ['confirmed_ai','confirmed_no_ai'].includes(decision);
}

function openVisualReviewWorkspace() {
  switchView('visual-review');
  const model = document.getElementById('visual-review-model-name');
  if (model) model.textContent = kimiVisualModel;
  if (visualReviewJobId) loadVisualReview().catch(error => {
    document.getElementById('visual-review-status').textContent = '读取审核任务失败：' + error.message;
  });
}

async function startVisualReview() {
  if (!struJobId) struJobId = localStorage.getItem('structureJobId');
  if (!struJobId) { alert('请先完成本次文案结构化'); return; }
  if (!hasKimiVisual) { alert('服务器未配置 Kimi API Key'); return; }
  switchView('visual-review');
  const estimateText = struCount
    ? `按每条约 7 段预估，本次约 ¥${(struCount * 7 * 0.016).toFixed(2)}～¥${(struCount * 7 * 0.029).toFixed(2)}。`
    : '开始后会按实际语义段显示费用估算。';
  if (!confirm(`将调用 ${kimiVisualModel} 审核结构化语义段。\n${estimateText}\n后端会复用缓存，不重复计费。\n\n是否开始？`)) return;
  const button = document.getElementById('btn-visual-review');
  button.disabled = true;
  document.getElementById('btn-visual-review-export').style.display = 'none';
  document.getElementById('visual-review-status').textContent = '正在准备原视频、时间戳和语义段…';
  try {
    const response = await fetch('/api/visual-review/start', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({structure_job_id: struJobId}),
    });
    const data = await response.json();
    if (!response.ok || data.error) throw new Error(data.error || '画面审核启动失败');
    visualReviewJobId = data.job_id;
    localStorage.setItem('visualReviewJobId', visualReviewJobId);
    document.getElementById('visual-review-count').textContent = `${data.total || 0} 段`;
    if (data.status === 'done' || data.status === 'partial') {
      await loadVisualReview();
      button.disabled = false;
      return;
    }
    document.getElementById('btn-visual-review-stop').style.display = 'inline-block';
    document.getElementById('visual-review-status').textContent = data.resumed
      ? `正在使用 ${data.model || kimiVisualModel} 从 ${data.done || 0}/${data.total || 0} 继续，剩余 ${data.remaining || 0} 段，预计 ¥${data.estimated_cost_min || 0}～¥${data.estimated_cost_max || 0}`
      : `正在使用 ${data.model || kimiVisualModel} 初筛 ${data.total || 0} 段，预计 ¥${data.estimated_cost_min || 0}～¥${data.estimated_cost_max || 0}`;
    connectVisualReviewStream();
  } catch (error) {
    button.disabled = false;
    document.getElementById('visual-review-status').textContent = '启动失败：' + error.message;
    alert(error.message);
  }
}

function connectVisualReviewStream() {
  if (!visualReviewJobId) return;
  if (visualReviewReconnectTimer) {
    clearTimeout(visualReviewReconnectTimer);
    visualReviewReconnectTimer = null;
  }
  if (visualReviewEs) visualReviewEs.close();
  const eventSource = new EventSource('/stream/' + visualReviewJobId);
  visualReviewEs = eventSource;
  let done = 0, totalCount = 0;
  eventSource.onmessage = async event => {
    const message = JSON.parse(event.data);
    if (message.type === 'total') {
      totalCount = message.total || 0;
      done = message.done || 0;
      document.getElementById('visual-review-count').textContent = `${totalCount} 段`;
      document.getElementById('visual-review-status').textContent =
        `Kimi 初筛中 ${done}/${totalCount}，预计剩余 ¥${message.estimated_cost_min || 0}～¥${message.estimated_cost_max || 0}`;
    } else if (message.type === 'result') {
      done = message.current || done + 1;
      document.getElementById('visual-review-status').textContent = `Kimi 初筛中 ${done}/${totalCount}`;
    } else if (message.type === 'done') {
      eventSource.close();
      if (visualReviewEs === eventSource) visualReviewEs = null;
      document.getElementById('btn-visual-review').disabled = false;
      document.getElementById('btn-visual-review-stop').style.display = 'none';
      await loadVisualReview();
    }
  };
  eventSource.onerror = async () => {
    if (visualReviewEs !== eventSource) return;
    eventSource.close();
    visualReviewEs = null;
    document.getElementById('visual-review-status').textContent = '进度连接暂时断开，正在读取已保存进度并自动重连…';
    let data = null;
    try {
      data = await loadVisualReview(false);
    } catch (_) {}
    if ((!data || data.status === 'running') && visualReviewJobId && !visualReviewEs) {
      visualReviewReconnectTimer = setTimeout(() => {
        visualReviewReconnectTimer = null;
        connectVisualReviewStream();
      }, 2000);
    }
  };
}

function stopVisualReview() {
  if (!visualReviewJobId) return;
  fetch('/stop/' + visualReviewJobId, {method: 'POST'});
  document.getElementById('visual-review-status').textContent = '正在停止，已完成的审核结果会保留…';
}

function updateVisualReviewSummary(summary) {
  summary = summary || {};
  const pending = Number(summary.pending || 0) + Number(summary.audio?.needs_review || 0);
  document.getElementById('visual-review-summary').style.display = 'grid';
  document.getElementById('vr-total').textContent = summary.total || 0;
  document.getElementById('vr-auto').textContent = summary.auto_passed || 0;
  document.getElementById('vr-auto-ai').textContent = summary.auto_ai || 0;
  document.getElementById('vr-reviewed').textContent = summary.reviewed || 0;
  document.getElementById('vr-pending').textContent = pending;
  document.getElementById('vr-unrecognized').textContent = summary.unrecognized || 0;
  document.getElementById('visual-review-count').textContent = `${pending} 待人工`;
  const entryCount = document.getElementById('visual-review-entry-count');
  const entryStatus = document.getElementById('visual-review-entry-status');
  const exportButton = document.getElementById('btn-visual-review-export');
  if (entryCount) entryCount.textContent = `${pending} 待审核`;
  if (entryStatus) entryStatus.textContent = `自动无 AI ${summary.auto_passed || 0} 段，自动有 AI ${summary.auto_ai || 0} 段。`;
  if (exportButton && pending === 0 && visualReviewItems.length) exportButton.style.display = 'inline-block';
}

async function loadVisualReview(reconnectStream = true) {
  if (!visualReviewJobId) return;
  const response = await fetch('/api/visual-review/' + visualReviewJobId);
  const data = await response.json();
  if (!response.ok || data.error) throw new Error(data.error || '读取画面审核结果失败');
  visualReviewItems = data.segments || [];
  visualReviewAudioItems = data.audio_reviews || [];
  visualReviewTypeLabels = data.ai_type_labels || [];
  visualReviewAudioTypeLabel = data.audio_type_label || 'AI音频';
  updateVisualReviewSummary(data.summary);
  const status = data.status === 'running'
    ? `AI 初筛仍在运行${data.total ? ` ${data.done || 0}/${data.total}` : ''}`
    : data.status === 'partial'
      ? `初筛已停止，已保存 ${data.done || visualReviewItems.length}/${data.total || visualReviewItems.length} 段，可点击开始继续`
      : data.status === 'error'
        ? `上次初筛已中断${data.error ? `：${data.error}` : ''}，可点击开始继续`
        : 'AI 初筛完成';
  document.getElementById('visual-review-status').textContent =
    `${status}：自动无 AI ${data.summary?.auto_passed || 0} 段，自动有 AI ${data.summary?.auto_ai || 0} 段，${Number(data.summary?.pending || 0) + Number(data.summary?.audio?.needs_review || 0)} 项待人工校对。`;
  document.getElementById('visual-review-workspace').style.display =
    data.status !== 'running' && visualReviewItems.length ? 'grid' : 'none';
  document.getElementById('btn-visual-review-export').style.display =
    data.status === 'done' && visualReviewItems.length
      && Number(data.summary?.pending || 0) + Number(data.summary?.audio?.needs_review || 0) === 0
      ? 'inline-block' : 'none';
  document.getElementById('btn-visual-review').disabled = data.status === 'running' || !hasKimiVisual;
  document.getElementById('btn-visual-review-stop').style.display = data.status === 'running' ? 'inline-block' : 'none';
  if (reconnectStream && data.status === 'running' && !visualReviewEs && !visualReviewReconnectTimer) {
    connectVisualReviewStream();
  }
  renderStructureVisualWorkbench();
  renderVisualReviewQueue();
  const selected = visualReviewItems.find(item => item.id === visualReviewSelectedId)
    || visualReviewItems.find(item => ['needs_review','auto_ai'].includes(item.review_status) && !isFinalVisualReviewDecision(item.human_decision))
    || visualReviewItems[0];
  if (selected) selectVisualReview(selected.id);
  return data;
}

async function exportVisualReviewWorkbook() {
  if (!visualReviewJobId) { alert('请先完成画面审核'); return; }
  const button = document.getElementById('btn-visual-review-export');
  const originalText = button.textContent;
  button.disabled = true;
  button.textContent = '正在合并…';
  try {
    const response = await fetch(`/api/visual-review/${visualReviewJobId}/export`);
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.error || '导出失败');
    }
    const disposition = response.headers.get('Content-Disposition') || '';
    const encodedName = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
    const filename = encodedName ? decodeURIComponent(encodedName) : '结构化-画面审核.xlsx';
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(url);
    document.getElementById('visual-review-status').textContent = `已导出 ${filename}`;
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    button.textContent = originalText;
  }
}

function setVisualReviewFilter(filter) {
  visualReviewFilter = ['pending','auto_ai','all','auto_passed','unrecognized'].includes(filter) ? filter : 'pending';
  document.querySelectorAll('[data-vr-filter]').forEach(button => {
    button.classList.toggle('active', button.dataset.vrFilter === visualReviewFilter);
  });
  renderVisualReviewQueue();
}

function renderVisualReviewQueue() {
  const queue = document.getElementById('visual-review-queue');
  const visible = visualReviewItems.filter(item => {
    if (visualReviewFilter === 'all') return true;
    if (visualReviewFilter === 'pending') {
      return (item.review_status === 'needs_review' && !isFinalVisualReviewDecision(item.human_decision))
        || (item.review_status === 'auto_ai' && !(item.human_types || []).length);
    }
    return item.review_status === visualReviewFilter;
  });
  const sorted = [...visible].sort((a, b) => Number(isFinalVisualReviewDecision(a.human_decision)) - Number(isFinalVisualReviewDecision(b.human_decision)));
  const pending = visualReviewItems.filter(item =>
    (item.review_status === 'needs_review' && !isFinalVisualReviewDecision(item.human_decision))
    || (item.review_status === 'auto_ai' && !(item.human_types || []).length)
  ).length;
  document.getElementById('vr-queue-caption').textContent = `${sorted.length} 条画面 · ${pending} 条待审核`;
  if (!sorted.length) {
    queue.innerHTML = '<div class="visual-review-empty">当前筛选下没有画面片段。</div>';
    return;
  }
  const labelMap = Object.fromEntries(visualReviewTypeLabels.map(item => [item.id, item.name]));
  queue.innerHTML = sorted.map(item => {
    const types = (item.human_types || []).map(type => labelMap[type] || type).join('、');
    const reviewed = isFinalVisualReviewDecision(item.human_decision) ? ' reviewed' : '';
    const active = item.id === visualReviewSelectedId ? ' active' : '';
    const badge = item.human_decision === 'uncertain'
      ? '人工待定'
      : item.human_decision
      ? '已复核'
      : item.review_status === 'auto_passed'
        ? '自动无 AI'
        : item.review_status === 'auto_ai'
          ? ((item.human_types || []).length ? '自动有 AI' : '待确认类型')
          : item.review_status === 'unrecognized' ? '无法识别' : '待人工确认';
    return `<button class="visual-review-queue-item${reviewed}${active}" onclick="selectVisualReview('${item.id}')">
      <span><b>${escHtml(item.label || '片段')}</b><i>${escHtml(badge)}</i></span>
      <strong>${escHtml(item.title || '视频')}</strong>
      <p>${escHtml(item.text || '')}</p>
      <small>${vrFormatTime(item.start_ms)} — ${vrFormatTime(item.end_ms)}${types ? ' · ' + escHtml(types) : ''}</small>
    </button>`;
  }).join('');
}

function selectVisualReview(segmentId) {
  const item = visualReviewItems.find(segment => segment.id === segmentId);
  if (!item) return;
  visualReviewSelectedId = segmentId;
  renderVisualReviewQueue();
  document.querySelector('#visual-review-detail .visual-review-empty').style.display = 'none';
  document.getElementById('visual-review-detail-body').style.display = '';
  const video = document.getElementById('visual-review-video');
  const startSeconds = (Number(item.start_ms) || 0) / 1000;
  const endSeconds = (Number(item.end_ms) || 0) / 1000;
  video.src = item.media_url;
  video.onloadedmetadata = () => { video.currentTime = Math.min(startSeconds, video.duration || startSeconds); };
  video.ontimeupdate = () => {
    if (!video.paused && endSeconds > startSeconds && video.currentTime >= endSeconds) video.currentTime = startSeconds;
  };
  const contact = document.getElementById('visual-review-contact');
  contact.style.display = item.contact_sheet_url ? '' : 'none';
  if (item.contact_sheet_url) contact.src = item.contact_sheet_url;
  document.getElementById('visual-review-time').textContent = `${vrFormatTime(item.start_ms)} — ${vrFormatTime(item.end_ms)}`;
  document.getElementById('visual-review-label').textContent = item.label || '片段';
  document.getElementById('visual-review-title').textContent = item.title || '视频';
  document.getElementById('visual-review-text').textContent = item.text || '';
  document.getElementById('visual-review-confidence').textContent = `无 AI 置信度 ${Math.round((item.non_ai_confidence || 0) * 100)}%`;
  const stateLabels = {auto_passed:'自动判定无 AI',auto_ai:'自动判定有 AI',needs_review:'待人工确认',unrecognized:'无法识别'};
  document.getElementById('visual-review-auto-state').textContent = stateLabels[item.review_status] || '待处理';
  document.getElementById('visual-review-reason').textContent = item.ai_reason || item.review_error || 'Kimi 未提供文字说明';
  document.getElementById('visual-review-evidence').innerHTML = (item.evidence || []).map(value => `<li>${escHtml(value)}</li>`).join('');
  const labelMap = Object.fromEntries(visualReviewTypeLabels.map(label => [label.id, label.name]));
  const suggested = labelMap[item.suggested_type_id] || '未建议';
  const alternate = labelMap[item.alternate_type_id] || '';
  document.getElementById('visual-review-suggested-type').textContent = suggested;
  document.getElementById('visual-review-type-confidence').textContent = item.suggested_type_id ? `建议可信度 ${Math.round((item.type_confidence || 0) * 100)}%` : '';
  document.getElementById('visual-review-type-reason').textContent = item.type_reason || 'Kimi 没有给出可靠的业务类型建议。';
  document.getElementById('visual-review-alternate-type').textContent = alternate ? `备选：${alternate}` : '';
  const typeSelect = document.getElementById('visual-review-type-select');
  typeSelect.innerHTML = '<option value="">请选择 AI 类型</option>' + visualReviewTypeLabels.map(label =>
    `<option value="${escHtml(label.id)}">${escHtml(label.name)}</option>`
  ).join('');
  typeSelect.value = (item.human_types || [])[0] || '';
  document.getElementById('visual-review-note').value = item.human_note || '';
  const needsHuman = ['needs_review','auto_ai'].includes(item.review_status);
  document.querySelector('.visual-review-human').style.display = needsHuman ? '' : 'none';
  document.querySelector('.visual-review-inspector-actions').style.display = needsHuman ? '' : 'none';
  document.getElementById('btn-visual-confirm-ai').textContent = item.review_status === 'auto_ai' ? '保存 AI 类型并进入下一条 →' : '确认有 AI 并保存类型 →';

  const materialTypes = [...new Set(visualReviewItems.filter(segment => segment.media_id === item.media_id)
    .flatMap(segment => (segment.human_types || []).map(type => labelMap[type] || type)))];
  const audioReview = visualReviewAudioItems.find(review => review.media_id === item.media_id);
  if (audioReview?.human_decision === 'confirmed_ai') materialTypes.push(visualReviewAudioTypeLabel);
  document.getElementById('visual-review-material-types').innerHTML = materialTypes.length
    ? [...new Set(materialTypes)].map(type => `<span>${escHtml(type)}</span>`).join('')
    : '<small>尚无已确认类型</small>';
  renderVisualAudioReview(audioReview);
}

function renderVisualAudioReview(review) {
  const state = document.getElementById('visual-review-audio-state');
  const reason = document.getElementById('visual-review-audio-reason');
  const samples = document.getElementById('visual-review-audio-samples');
  const actions = document.querySelector('.visual-review-audio-actions');
  if (!review) {
    state.textContent = '无审核数据'; reason.textContent = '';
    samples.innerHTML = ''; actions.style.display = 'none'; return;
  }
  const humanStates = {confirmed_ai:'确认 AI 音频',confirmed_no_ai:'确认真人音频',uncertain:'暂时待定'};
  const autoStates = {auto_passed:'自动通过',suspected_ai:'疑似 AI 音频',uncertain:'无法确认',unrecognized:'无法识别',not_configured:'本地模型未配置'};
  state.textContent = humanStates[review.human_decision] || autoStates[review.status] || '待处理';
  reason.textContent = review.reason || '';
  samples.innerHTML = (review.samples || []).map((sample, index) =>
    `<button class="visual-review-audio-sample" onclick="playVisualAudioSample(${index})"><span>▶ 片段 ${index + 1}</span><small>${vrFormatTime(sample.start_ms)}–${vrFormatTime(sample.end_ms)}</small></button>`
  ).join('') || '<small>没有可试听的人声片段</small>';
  actions.style.display = review.status === 'auto_passed' && !review.human_decision ? 'none' : 'grid';
}

function playVisualAudioSample(index) {
  const item = visualReviewItems.find(segment => segment.id === visualReviewSelectedId);
  const review = item && visualReviewAudioItems.find(audio => audio.media_id === item.media_id);
  const sample = review?.samples?.[index];
  const video = document.getElementById('visual-review-video');
  if (!sample || !video) return;
  video.currentTime = (Number(sample.start_ms) || 0) / 1000;
  video.play().catch(() => {});
}

function adoptKimiType() {
  const item = visualReviewItems.find(segment => segment.id === visualReviewSelectedId);
  if (!item) return;
  if (!item.suggested_type_id) { alert('Kimi 没有给出可采用的类型建议'); return; }
  document.getElementById('visual-review-type-select').value = item.suggested_type_id;
  saveVisualReview('confirmed_ai', 'adopted_suggestion');
}

function saveSelectedVisualType() {
  saveVisualReview('confirmed_ai', 'manual');
}

async function saveVisualReview(decision, typeAction = 'manual') {
  const item = visualReviewItems.find(segment => segment.id === visualReviewSelectedId);
  if (!item) return;
  const selectedType = document.getElementById('visual-review-type-select').value;
  const types = selectedType ? [selectedType] : [];
  if (decision === 'confirmed_ai' && !types.length) { alert('确认有 AI 时，请从管理员维护的下拉框选择 AI 类型'); return; }
  const response = await fetch(`/api/visual-review/${visualReviewJobId}/segments/${item.id}`, {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      human_decision: decision,
      human_types: types,
      human_note: document.getElementById('visual-review-note').value.trim(),
      type_action: typeAction,
    }),
  });
  const data = await response.json();
  if (!response.ok || data.error) { alert(data.error || '保存失败'); return; }
  Object.assign(item, data.segment || {});
  updateVisualReviewSummary(data.summary);
  renderVisualReviewQueue();
  renderStructureVisualWorkbench();
  const next = visualReviewItems.find(segment =>
    segment.id !== item.id && (
      (segment.review_status === 'needs_review' && !isFinalVisualReviewDecision(segment.human_decision))
      || (segment.review_status === 'auto_ai' && !(segment.human_types || []).length)
    )
  );
  if (next) selectVisualReview(next.id);
  else document.getElementById('visual-review-status').textContent = decision === 'uncertain'
    ? '当前片段仍为人工待定，确认结论后才能完成审核。'
    : '所有画面待处理项均已完成。';
}

async function saveVisualAudioReview(decision) {
  const item = visualReviewItems.find(segment => segment.id === visualReviewSelectedId);
  const review = item && visualReviewAudioItems.find(audio => audio.media_id === item.media_id);
  if (!review) return;
  const response = await fetch(`/api/visual-review/${visualReviewJobId}/audio/${encodeURIComponent(review.media_id)}`, {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({human_decision: decision}),
  });
  const data = await response.json();
  if (!response.ok || data.error) { alert(data.error || '保存音频审核失败'); return; }
  Object.assign(review, data.audio_review || {});
  updateVisualReviewSummary(data.summary);
  selectVisualReview(item.id);
}

async function openAiTypeManager() {
  if (!currentUserIsAdmin) return;
  const response = await fetch('/api/visual-review/labels');
  const data = await response.json();
  if (!response.ok || data.error) { alert(data.error || '读取 AI 类型失败'); return; }
  renderAiTypeManager(data.labels || []);
  document.getElementById('ai-type-manager-modal').style.display = 'flex';
}

function closeAiTypeManager() {
  document.getElementById('ai-type-manager-modal').style.display = 'none';
}

function renderAiTypeManager(labels) {
  document.getElementById('ai-type-manager-list').innerHTML = labels.map(label => `
    <div class="ai-type-manager-row" data-label-id="${escHtml(label.id)}">
      <input name="name" value="${escHtml(label.name)}" maxlength="30">
      <input name="description" value="${escHtml(label.description || '')}" placeholder="判定说明">
      <input name="sort_order" type="number" value="${Number(label.sort_order) || 0}">
      <label><input name="enabled" type="checkbox" ${label.enabled ? 'checked' : ''}> 启用</label>
      <button class="btn-soft" onclick="saveAiTypeLabel('${escHtml(label.id)}')">保存</button>
    </div>`).join('');
}

async function createAiTypeLabel(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const response = await fetch('/api/visual-review/labels', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({name:form.name.value.trim(), description:form.description.value.trim()}),
  });
  const data = await response.json();
  if (!response.ok || data.error) { alert(data.error || '新增标签失败'); return; }
  form.reset(); renderAiTypeManager(data.labels || []);
}

async function saveAiTypeLabel(labelId) {
  const row = document.querySelector(`[data-label-id="${CSS.escape(labelId)}"]`);
  if (!row) return;
  const response = await fetch(`/api/visual-review/labels/${encodeURIComponent(labelId)}`, {
    method:'PATCH', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({
      name:row.querySelector('[name="name"]').value.trim(),
      description:row.querySelector('[name="description"]').value.trim(),
      sort_order:Number(row.querySelector('[name="sort_order"]').value) || 0,
      enabled:row.querySelector('[name="enabled"]').checked,
    }),
  });
  const data = await response.json();
  if (!response.ok || data.error) { alert(data.error || '保存标签失败'); return; }
  renderAiTypeManager(data.labels || []);
  if (visualReviewJobId) loadVisualReview().catch(() => {});
}

// ── 脚本生成 ──
const GEN_FIELDS = ['钩子','痛点','功效','买点','促单'];
let genLibId = null, genJobId = null, genEs = null, genResultCount = 0, genTotal = 0;
let genProfiles = {};

function parseScriptMaterials() {
  const path = document.getElementById('gen-path').value.trim();
  if (!path) { alert('请填写或上传结构化 Excel'); return; }
  const status = document.getElementById('gen-lib-status');
  const btn = document.getElementById('btn-gen-parse');
  status.textContent = '解析中…';
  btn.disabled = true;
  fetch('/script_materials', { method: 'POST', headers: {'Content-Type':'application/json'},
                               body: JSON.stringify({ excel_path: path }) })
    .then(r => r.json())
    .then(d => {
      btn.disabled = false;
      if (d.error) { status.textContent = '失败：' + d.error; return; }
      genLibId = d.lib_id;
      status.textContent = `已解析 ${d.rows} 条文案，按字段勾选要参与组合的素材`;
      renderGenMaterials(d.fields);
      renderGenSequences(d.sequences);
    })
    .catch(e => { btn.disabled = false; status.textContent = '失败：' + e; });
}

function renderGenMaterials(fields) {
  const fmtExp = n => n >= 10000 ? (n / 10000).toFixed(1) + 'w' : String(n || 0);
  document.getElementById('gen-materials').innerHTML = GEN_FIELDS.map(f => {
    const items = fields[f] || [];
    const list = items.map(s =>
      `<label class="gen-seg" data-text="${escHtml(s.text)}">
        <input type="checkbox" class="gen-cb" data-field="${f}" value="${s.id}" checked>
        <span class="gen-seg-meta">${s.count > 1 ? s.count + '次·' : ''}曝${fmtExp(s.exposure)}${s.hot ? '·🔥' : ''}</span>
        <span>${escHtml(s.text)}</span>
      </label>`).join('');
    return `<div class="gen-field-block">
      <div class="gen-field-head">
        <b>${f}</b><span class="gen-field-count">${items.length} 条</span>
        <input type="text" class="gen-field-filter" placeholder="筛选关键词" oninput="genFilterField('${f}', this.value)">
        <button type="button" class="copy-btn" onclick="genFieldSelectAll('${f}', true)">全选</button>
        <button type="button" class="copy-btn" onclick="genFieldSelectAll('${f}', false)">全不选</button>
      </div>
      <div class="gen-field-list" id="gen-list-${f}">${list || '<div class="empty" style="padding:14px">该字段没有素材</div>'}</div>
    </div>`;
  }).join('');
}

function genFilterField(field, kw) {
  kw = kw.trim();
  document.querySelectorAll(`#gen-list-${field} .gen-seg`).forEach(el => {
    el.style.display = (!kw || el.dataset.text.includes(kw)) ? '' : 'none';
  });
}

function genFieldSelectAll(field, checked) {
  document.querySelectorAll(`#gen-list-${field} .gen-seg`).forEach(el => {
    if (el.style.display === 'none') return;
    const cb = el.querySelector('.gen-cb');
    if (cb) cb.checked = checked;
  });
}

function renderGenSequences(seqs) {
  const wrap = document.getElementById('gen-seq-wrap');
  const list = document.getElementById('gen-seq-list');
  if (!seqs || !seqs.length) { wrap.style.display = 'none'; return; }
  wrap.style.display = '';
  list.innerHTML = seqs.map((x, i) =>
    `<label style="display:flex;align-items:center;gap:6px;cursor:pointer;color:var(--text-2);font-size:13px">
      <input type="checkbox" class="gen-seq-cb" value="${escHtml(x[0])}" ${i < 5 ? 'checked' : ''} style="width:auto;cursor:pointer">
      <span style="color:var(--primary)">${escHtml(x[0])}</span><span style="color:var(--text-3)">（${x[1]} 条）</span>
    </label>`).join('');
}

let productCards = [];
let productIdCounter = 0;

function addProductCard(profile) {
  const id = ++productIdCounter;
  const p = profile || {};
  const card = { id, ...p };
  productCards.push(card);
  renderProductCards();
  return id;
}

function removeProductCard(id) {
  productCards = productCards.filter(c => c.id !== id);
  renderProductCards();
}

function toggleProductCard(id) {
  const el = document.getElementById('product-card-' + id);
  if (el) el.classList.toggle('collapsed');
}

function renderProductCards() {
  const list = document.getElementById('gen-product-list');
  if (!list) return;
  const FIELDS = [
    ['name', '产品名称（必填）', '如：XX 美白精华霜'],
    ['category', '品类', '如：面部精华 / 代餐奶昔'],
    ['ingredients', '核心成分', '如：烟酰胺、玻尿酸、积雪草提取物', true],
    ['benefits', '可用功效', '脚本只允许出现这里列出的功效，注意合规', true, true],
    ['audience', '适用人群', '如：熬夜党、25-40岁女性、暗沉肌'],
    ['usage', '使用方法 / 场景', '如：早晚洁面后取2泵涂全脸'],
    ['offer', '价格机制 / 优惠', '如：今天直播间第二件半价，再送小样3支'],
    ['selling_points', '其他卖点', '如：官旗发货、已售10万+、敏感肌可用'],
    ['banned', '禁用词', '如：美白、祛斑、治疗、第一、最强', true],
  ];
  list.innerHTML = productCards.map(c => {
    const title = c.name || '新产品';
    const fields = FIELDS.map(([key, label, ph, full, textarea]) => {
      const cls = full ? 'form-group full' : 'form-group';
      const inp = textarea
        ? `<textarea id="gp-${c.id}-${key}" rows="2" placeholder="${ph}">${escHtml(c[key] || '')}</textarea>`
        : `<input id="gp-${c.id}-${key}" type="text" placeholder="${ph}" value="${escHtml(c[key] || '')}">`;
      const hint = key === 'benefits' ? ' <span class="hint hint-amber">（注意合规）</span>'
                 : key === 'banned' ? ' <span class="hint hint-red">（绝对不能出现在脚本里的词）</span>' : '';
      return `<div class="${cls}"><label>${label}${hint}</label>${inp}</div>`;
    }).join('');
    return `<div class="product-card" id="product-card-${c.id}">
      <div class="product-card-head" onclick="toggleProductCard(${c.id})">
        <span class="product-tag">产品 ${productCards.indexOf(c) + 1}</span>
        <b id="product-title-${c.id}">${escHtml(title)}</b>
        <div class="product-card-actions">
          <button type="button" class="copy-btn" onclick="event.stopPropagation();saveProductProfile(${c.id})">保存</button>
          <button type="button" class="copy-btn" onclick="event.stopPropagation();removeProductCard(${c.id})">移除</button>
        </div>
        <span class="product-card-toggle">▾</span>
      </div>
      <div class="product-card-body"><div class="form-grid">${fields}</div></div>
    </div>`;
  }).join('');

  productCards.forEach(c => {
    const nameInp = document.getElementById('gp-' + c.id + '-name');
    if (nameInp) {
      nameInp.addEventListener('input', () => {
        const t = document.getElementById('product-title-' + c.id);
        if (t) t.textContent = nameInp.value.trim() || '新产品';
      });
    }
  });
}

function collectProduct(cardId) {
  const g = k => (document.getElementById('gp-' + cardId + '-' + k) || {}).value || '';
  return {
    name: g('name').trim(),
    category: g('category').trim(),
    ingredients: g('ingredients').trim(),
    benefits: g('benefits').trim(),
    audience: g('audience').trim(),
    usage: g('usage').trim(),
    offer: g('offer').trim(),
    selling_points: g('selling_points').trim(),
    banned: g('banned').trim(),
  };
}

function collectAllProducts() {
  return productCards.map(c => collectProduct(c.id)).filter(p => p.name);
}

function loadProfiles() {
  fetch('/product_profiles')
    .then(r => r.json())
    .then(d => { genProfiles = d.profiles || {}; renderProfileSelect(); })
    .catch(() => {});
}
function renderProfileSelect() {
  const sel = document.getElementById('gen-profile-select');
  sel.innerHTML = '<option value="">— 选择已存产品添加到列表 —</option>'
    + Object.keys(genProfiles).map(n => `<option value="${escHtml(n)}">${escHtml(n)}</option>`).join('');
}
function applyProfile() {
  const sel = document.getElementById('gen-profile-select');
  const name = sel.value;
  const p = genProfiles[name];
  if (!p) return;
  addProductCard({ name: p.name || name, ...p });
  sel.value = '';
}
function saveProductProfile(cardId) {
  const p = collectProduct(cardId);
  if (!p.name) { alert('请先填写产品名称'); return; }
  fetch('/product_profiles', { method: 'POST', headers: {'Content-Type':'application/json'},
                               body: JSON.stringify({ name: p.name, profile: p }) })
    .then(r => r.json())
    .then(d => {
      if (d.error) { alert(d.error); return; }
      genProfiles = d.profiles || {};
      renderProfileSelect();
    });
}
function deleteProfile() {
  const name = document.getElementById('gen-profile-select').value;
  if (!name) { alert('请先选择要删除的产品'); return; }
  if (!confirm(`确定删除产品「${name}」的信息卡？`)) return;
  fetch('/product_profiles/delete', { method: 'POST', headers: {'Content-Type':'application/json'},
                                      body: JSON.stringify({ name }) })
    .then(r => r.json())
    .then(d => { genProfiles = d.profiles || {}; renderProfileSelect(); });
}

let _genQueue = [];
let _genQueueIdx = 0;

function startScriptGen() {
  if (!genLibId) { alert('请先点「解析素材库」'); return; }
  const products = collectAllProducts();
  if (!products.length) { alert('请至少添加一个产品并填写名称'); return; }

  const selected = {};
  GEN_FIELDS.forEach(f => {
    const all = [...document.querySelectorAll(`.gen-cb[data-field="${f}"]`)];
    const sel = all.filter(cb => cb.checked).map(cb => cb.value);
    if (sel.length < all.length) selected[f] = sel;
  });
  const sequences = [...document.querySelectorAll('.gen-seq-cb:checked')].map(cb => cb.value);

  _genQueue = products.map(product => ({
    lib_id: genLibId,
    excel_path: document.getElementById('gen-path').value.trim(),
    selected,
    sequences,
    product,
    count: document.getElementById('gen-count').value,
    word_min: document.getElementById('gen-wmin').value,
    word_max: document.getElementById('gen-wmax').value,
    concurrency: document.getElementById('gen-conc').value,
  }));
  _genQueueIdx = 0;

  document.getElementById('gen-body').innerHTML = '';
  document.getElementById('gen-log').innerHTML = '';
  document.getElementById('gen-bar').style.width = '0%';
  document.getElementById('btn-gen-start').disabled = true;
  document.getElementById('btn-gen-stop').style.display = 'inline-block';
  genResultCount = 0; genTotal = 0;
  document.getElementById('gen-count-label').textContent = '0 条';

  runNextGenProduct();
}

function runNextGenProduct() {
  if (_genQueueIdx >= _genQueue.length) {
    document.getElementById('btn-gen-start').disabled = false;
    document.getElementById('btn-gen-stop').style.display = 'none';
    document.getElementById('gen-bar').style.width = '100%';
    document.getElementById('gen-text').textContent = `全部完成，共 ${genResultCount} 条（${_genQueue.length} 个产品）`;
    pipelineMarkDone('script', null);
    return;
  }
  const config = _genQueue[_genQueueIdx];
  const pName = config.product.name;
  const pIdx = _genQueueIdx + 1;
  const pTotal = _genQueue.length;
  document.getElementById('gen-text').textContent = `[${pIdx}/${pTotal}] ${pName} 初始化…`;

  const logDiv = document.createElement('div');
  logDiv.className = 'log-info';
  logDiv.textContent = `── 产品 ${pIdx}/${pTotal}：${pName} ──`;
  logDiv.style.fontWeight = '700';
  const box = document.getElementById('gen-log');
  box.appendChild(logDiv); box.scrollTop = box.scrollHeight;

  fetch('/start_script_gen', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(config) })
    .then(r => r.json())
    .then(data => {
      if (data.error || !data.job_id) {
        alert(data.error || `产品「${pName}」启动失败`);
        _genQueueIdx++;
        runNextGenProduct();
        return;
      }
      genJobId = data.job_id;
      genEs = new EventSource('/stream/' + genJobId);
      genEs.onmessage = function(e) {
        const msg = JSON.parse(e.data);
        if (msg.type === 'log') {
          const div = document.createElement('div');
          div.className = 'log-' + (msg.level || 'info');
          div.textContent = msg.msg;
          box.appendChild(div); box.scrollTop = box.scrollHeight;
        } else if (msg.type === 'total') {
          genTotal += msg.total;
        } else if (msg.type === 'result') {
          msg.row['产品'] = pName;
          genAppend(msg.row);
          document.getElementById('gen-text').textContent = `[${pIdx}/${pTotal}] ${pName} 生成中 ${msg.current}/${msg.total || '?'}`;
          if (genTotal) document.getElementById('gen-bar').style.width = (genResultCount / genTotal * 100) + '%';
        } else if (msg.type === 'done') {
          genEs.close();
          _genQueueIdx++;
          runNextGenProduct();
        }
      };
    });
}
function stopScriptGen() {
  _genQueue = [];
  _genQueueIdx = 0;
  if (genJobId) fetch('/stop/' + genJobId, { method: 'POST' });
  document.getElementById('gen-text').textContent = '正在停止…';
  document.getElementById('btn-gen-start').disabled = false;
  document.getElementById('btn-gen-stop').style.display = 'none';
}
function genAppend(row) {
  const tbody = document.getElementById('gen-body');
  if (genResultCount === 0) tbody.innerHTML = '';
  genResultCount++;
  document.getElementById('gen-count-label').textContent = genResultCount + ' 条';
  const tr = document.createElement('tr');
  const rid = 'gen-row-' + genResultCount;
  const pTag = row['产品'] ? `<span style="font-size:10px;padding:1px 6px;border-radius:4px;background:var(--primary-bg);color:var(--primary);margin-right:4px">${escHtml(row['产品'])}</span>` : '';
  tr.innerHTML = `
    <td>${genResultCount}</td>
    <td style="white-space:nowrap;color:var(--primary)">${pTag}${escHtml(row['结构序列'] || '')}</td>
    <td class="td-transcript" id="${rid}">${escHtml(row['脚本'] || '（生成失败，见日志）')}</td>
    <td>${row['字数'] || '-'}</td>
    <td style="max-width:280px;word-break:break-all;color:var(--text-3);font-size:11px">${escHtml(row['素材组合'] || '')}</td>
    <td><button class="copy-btn" onclick="copyText('${rid}')">复制</button></td>`;
  tbody.appendChild(tr);
  if (!window._genRows) window._genRows = {};
  window._genRows[genResultCount] = row;
}
function downloadScriptGen() {
  if (!genJobId) { alert('请先完成生成'); return; }
  window.location = '/download/' + genJobId;
}

// ── Excel 上传 ──
function uploadStructureExcel(fileId, pathId, statusId, doneText) {
  const fi = document.getElementById(fileId);
  if (!fi.files.length) return;
  const fd = new FormData();
  fd.append('file', fi.files[0]);
  const status = document.getElementById(statusId);
  status.textContent = '上传中…';
  fetch('/upload_result', { method: 'POST', body: fd })
    .then(r => r.json())
    .then(d => {
      if (d.path) {
        const inp = document.getElementById(pathId);
        inp.value = d.path;
        inp.title = d.path;
        status.textContent = doneText || '上传完成';
      } else {
        status.textContent = d.error || '上传失败';
      }
    })
    .catch(() => { status.textContent = '上传失败'; });
}

function uploadCaseLibrary() {
  const fi = document.getElementById('stru-case-file');
  if (!fi.files.length) return;
  const fd = new FormData();
  fd.append('file', fi.files[0]);
  const status = document.getElementById('stru-text');
  status.textContent = '案例库上传中…';
  fetch('/upload_case_library', { method: 'POST', body: fd })
    .then(r => r.json())
    .then(d => {
      if (d.path) {
        const inp = document.getElementById('stru-case-path');
        inp.value = d.path;
        inp.title = d.path;
        status.textContent = '已上传案例库，结构化时会自动参考相似案例';
      } else {
        status.textContent = d.error || '案例库上传失败';
      }
    })
    .catch(() => { status.textContent = '案例库上传失败'; });
}

function uploadResultExcel(fileId, pathId, dropId, labelId) {
  const fi = document.getElementById(fileId);
  const f = fi.files.length ? fi.files[0] : null;
  if (!f) return;
  const origName = f.name;
  const fd = new FormData();
  fd.append('file', f);
  const label = document.getElementById(labelId);
  const drop = document.getElementById(dropId);
  label.textContent = '上传中…';
  fetch('/upload_result', { method: 'POST', body: fd })
    .then(r => r.json())
    .then(d => {
      if (d.path) {
        document.getElementById(pathId).value = d.path;
        label.textContent = origName;
        drop.classList.add('has-file');
        if (pathId === 'ana-path') loadAnaProducts(d.path);
      } else {
        label.textContent = d.error || '上传失败，点击重试';
        drop.classList.remove('has-file');
      }
    })
    .catch(() => {
      label.textContent = '上传失败，点击重试';
      drop.classList.remove('has-file');
    });
}

function uploadExcel(file) {
  const fi = document.getElementById('excel-file');
  const f = file || (fi.files.length ? fi.files[0] : null);
  if (!f) return;
  const origName = f.name;
  const fd = new FormData();
  fd.append('file', f);
  fd.append('source_type', document.getElementById('source-type').value);
  const dl = document.getElementById('drop-label');
  const drop = document.getElementById('excel-drop');
  dl.textContent = '上传中…';
  fetch('/upload', { method: 'POST', body: fd })
    .then(r => r.json())
    .then(d => {
      if (d.path) {
        excelPathReal = d.path;
        if (d.source_type) document.getElementById('source-type').value = d.source_type;
        dl.textContent = origName;
        drop.classList.add('has-file');
        document.getElementById('date-from').value = '';
        document.getElementById('date-to').value = '';
        onSourceTypeChange();
        loadExcelSheets(excelPathReal);
        detectTotal();
      } else {
        dl.textContent = d.error || '上传失败，点击重试';
        drop.classList.remove('has-file');
      }
    })
    .catch(() => {
      dl.textContent = '上传失败，点击重试';
      drop.classList.remove('has-file');
    });
}

function uploadLocalVideos(files) {
  const input = document.getElementById('local-video-file');
  const selected = [...(files || input.files || [])];
  if (!selected.length) return;
  const form = new FormData();
  selected.forEach(file => form.append('files', file));
  const label = document.getElementById('local-video-label');
  const status = document.getElementById('local-video-status');
  const drop = document.getElementById('local-video-drop');
  label.textContent = `正在上传 ${selected.length} 个视频…`;
  status.textContent = '上传完成前请勿开始任务';
  fetch('/upload_local_videos', {method:'POST', body:form})
    .then(async response => ({ok:response.ok, data:await response.json()}))
    .then(({ok, data}) => {
      if (!ok || data.error) throw new Error(data.error || '视频上传失败');
      localVideoFiles = data.files || [];
      label.textContent = localVideoFiles.length === 1 ? localVideoFiles[0].name : `已选择 ${localVideoFiles.length} 个视频`;
      status.textContent = `已上传 ${localVideoFiles.length} 条，可直接开始提取`;
      drop.classList.add('has-file');
      detectTotal();
    })
    .catch(error => {
      localVideoFiles = [];
      label.textContent = '点击或拖拽视频到此处，可多选';
      status.textContent = error.message;
      drop.classList.remove('has-file');
      detectTotal();
    });
}

(function initDropZone() {
  const drop = document.getElementById('excel-drop');
  if (!drop) return;
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('drag-over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('drag-over'));
  drop.addEventListener('drop', e => {
    e.preventDefault();
    drop.classList.remove('drag-over');
    const f = e.dataTransfer.files[0];
    if (f && /\.xlsx?$/i.test(f.name)) uploadExcel(f);
  });
  const localDrop = document.getElementById('local-video-drop');
  if (localDrop) {
    localDrop.addEventListener('dragover', e => { e.preventDefault(); localDrop.classList.add('drag-over'); });
    localDrop.addEventListener('dragleave', () => localDrop.classList.remove('drag-over'));
    localDrop.addEventListener('drop', e => {
      e.preventDefault();
      localDrop.classList.remove('drag-over');
      uploadLocalVideos(e.dataTransfer.files);
    });
  }
  const ckDrop = document.getElementById('cookie-drop');
  if (ckDrop) {
    ckDrop.addEventListener('dragover', e => { e.preventDefault(); ckDrop.classList.add('drag-over'); });
    ckDrop.addEventListener('dragleave', () => ckDrop.classList.remove('drag-over'));
    ckDrop.addEventListener('drop', e => {
      e.preventDefault();
      ckDrop.classList.remove('drag-over');
      const f = e.dataTransfer.files[0];
      if (f && /\.txt$/i.test(f.name)) {
        const dt = new DataTransfer();
        dt.items.add(f);
        document.getElementById('cookie-file').files = dt.files;
        uploadCookieFile();
      }
    });
  }

  const resultDrops = [
    ['ana-drop', 'ana-file'],
    ['stru-drop', 'stru-file'],
    ['stru-hot-drop', 'stru-hot-file'],
    ['stru-case-drop', 'stru-case-file'],
    ['gen-drop', 'gen-file'],
    ['train-excel-drop', 'train-excel-file'],
  ];
  resultDrops.forEach(([dropId, fileId]) => {
    const d = document.getElementById(dropId);
    if (!d) return;
    d.addEventListener('dragover', e => { e.preventDefault(); d.classList.add('drag-over'); });
    d.addEventListener('dragleave', () => d.classList.remove('drag-over'));
    d.addEventListener('drop', e => {
      e.preventDefault();
      d.classList.remove('drag-over');
      const f = e.dataTransfer.files[0];
      if (f && /\.(xlsx?|jsonl)$/i.test(f.name)) {
        const dt = new DataTransfer();
        dt.items.add(f);
        document.getElementById(fileId).files = dt.files;
        document.getElementById(fileId).dispatchEvent(new Event('change'));
      }
    });
  });
})();

// ── 提取任务 ──
function startJob() {
  const selSheets = [...document.querySelectorAll('.sheet-cb:checked')].map(cb => cb.value);
  const allSheets = [...document.querySelectorAll('.sheet-cb')].map(cb => cb.value);
  const directLinks = parseDouyinLinks(document.getElementById('douyin-links').value);
  const sourceType = extractInputMode === 'links'
    ? 'douyin_links'
    : extractInputMode === 'local'
      ? 'local'
      : document.getElementById('source-type').value;
  const config = {
    excel_path: excelPathReal,
    out_dir:    document.getElementById('out-dir').value.trim(),
    limit:      document.getElementById('limit').value,
    punct_mode:  document.getElementById('punct-mode').value,
    concurrency: document.getElementById('concurrency').value,
    date_from:  document.getElementById('date-from').value,
    date_to:    document.getElementById('date-to').value,
    source_type: sourceType,
    douyin_urls: directLinks,
    local_files: localVideoFiles,
    cookie_path: '',
    ygj_token: document.getElementById('ygj-token').value.trim(),
    sheets_filter: (selSheets.length > 0 && selSheets.length < allSheets.length) ? selSheets : [],
  };
  if (extractInputMode === 'links' && !directLinks.length) { alert('请先粘贴有效的抖音链接'); return; }
  if (extractInputMode === 'local' && !localVideoFiles.length) { alert('请先上传本地视频'); return; }
  if (extractInputMode === 'spreadsheet' && !config.excel_path) { alert('请先上传 Excel 表格'); return; }
  if (config.source_type === 'auto') { alert('请重新上传表格，让系统完成格式识别'); return; }
  if (!config.limit || config.limit < 1) { alert('请填写处理条数'); return; }
  if (['douyin','douyin_links','feigua'].includes(config.source_type) && !hasServerCookie && !hasBrowserCookie) {
    alert('抖音模式需要 Cookie，请先在上方粘贴并保存');
    return;
  }
  if (config.source_type === 'ygj' && !config.ygj_token && !hasYgjToken) {
    alert('云管家模式需要填写 token，或先在服务器配置 YGJ_TOKEN');
    return;
  }

  document.getElementById('result-body').innerHTML = '';
  document.getElementById('log-box').innerHTML = '';
  document.getElementById('prog-bar').style.width = '0%';
  document.getElementById('prog-text').textContent = '初始化...';
  document.getElementById('btn-start').disabled = true;
  document.getElementById('btn-stop').style.display = 'inline-block';
  document.getElementById('btn-pause').style.display = 'inline-block';
  document.getElementById('btn-pause').textContent = '⏸ 暂停';
  paused = false;
  document.getElementById('btn-download-wrap').style.display = 'none';
  resultCount = 0;
  total = 0;
  updateCount();

  fetch('/start', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(config)
  })
  .then(r => r.json())
  .then(data => {
    if (data.error || !data.job_id) {
      alert(data.error || '启动失败');
      document.getElementById('btn-start').disabled = false;
      document.getElementById('btn-stop').style.display = 'none';
      document.getElementById('prog-text').textContent = '等待开始';
      return;
    }
    jobId = data.job_id;
    localStorage.setItem('videoJobId', jobId);
    document.getElementById('prog-text').textContent = data.status === 'queued' ? '已进入队列，等待前面的任务完成...' : '初始化...';
    loadTasks();
    connectStream();
  });
}

function connectStream() {
  es = new EventSource('/stream/' + jobId);
  es.onmessage = function(e) {
    const msg = JSON.parse(e.data);
    if (msg.type === 'ping') return;
    if (msg.type === 'log') {
      appendLog(msg.msg, msg.level);
    } else if (msg.type === 'total') {
      total = msg.total;
      setProgress(0, total);
    } else if (msg.type === 'result') {
      appendRow(msg.row);
      setProgress(msg.current, total);
    } else if (msg.type === 'done') {
      es.close();
      document.getElementById('btn-start').disabled = false;
      document.getElementById('btn-stop').style.display = 'none';
      document.getElementById('btn-pause').style.display = 'none';
      document.getElementById('prog-text').textContent = `完成！共 ${resultCount} 条`;
      loadTasks();
      fetch('/status/' + jobId).then(r => r.json()).then(d => {
        const paths = d.out_paths && d.out_paths.length ? d.out_paths : (d.out_path ? [d.out_path] : []);
        paths.forEach(p => addArtifact('extract', p));
        if (paths.length) pipelineMarkDone('extract', paths[0]);
        if (paths.length || resultCount > 0) {
          document.getElementById('btn-download-wrap').style.display = '';
          const listEl = document.getElementById('btn-download-list');
          if (paths.length > 1) {
            listEl.innerHTML = paths.map(p => {
              const name = p.split(/[/\\]/).pop();
              return `<button class="btn-dl-single" onclick="window.open('/download_artifact?path='+encodeURIComponent('${p.replace(/'/g, "\\'")}'),'_blank')">${escHtml(name)}</button>`;
            }).join('');
          } else {
            listEl.innerHTML = '';
          }
        }
      }).catch(() => {
        if (resultCount > 0) document.getElementById('btn-download-wrap').style.display = '';
      });
    }
  };
}

function togglePause() {
  if (!jobId) return;
  paused = !paused;
  fetch('/' + (paused ? 'pause' : 'resume') + '/' + jobId, {method: 'POST'});
  document.getElementById('btn-pause').textContent = paused ? '▶ 继续' : '⏸ 暂停';
  appendLog(paused ? '已暂停（在途的几条会先跑完，之后停住）' : '继续处理...', 'warn');
}

function stopJob() {
  if (!jobId) return;
  fetch('/stop/' + jobId, {method: 'POST'});
  document.getElementById('btn-pause').style.display = 'none';
  appendLog('正在停止...', 'warn');
}

function downloadExcel() {
  if (!jobId) return;
  window.location.href = '/download/' + jobId;
}

function uploadCookieFile() {
  const fi = document.getElementById('cookie-file');
  if (!fi.files.length) return;
  const fd = new FormData();
  fd.append('file', fi.files[0]);
  document.getElementById('cookie-drop-label').textContent = '上传中…';
  fetch('/api/cookies/douyin_file', { method: 'POST', body: fd })
    .then(r => r.json())
    .then(d => {
      if (d.ok) {
        hasBrowserCookie = true;
        document.getElementById('cookie-hint').textContent = '（Cookie 已导入 ✓）';
        document.getElementById('cookie-drop-label').textContent = fi.files[0].name;
        document.getElementById('cookie-drop').classList.add('has-file');
      } else {
        alert('导入失败: ' + (d.msg || ''));
        document.getElementById('cookie-drop-label').textContent = '点击或拖拽 cookies.txt 文件到此处';
      }
    })
    .catch(() => {
      alert('导入失败，请检查服务是否运行');
      document.getElementById('cookie-drop-label').textContent = '点击或拖拽 cookies.txt 文件到此处';
    });
}

function appendLog(msg, level) {
  level = level || 'info';
  const box = document.getElementById('log-box');
  const line = document.createElement('div');
  line.className = `log-${level}`;
  line.textContent = msg;
  box.appendChild(line);
  box.scrollTop = box.scrollHeight;
}

function setProgress(current, total) {
  const pct = total > 0 ? Math.round(current / total * 100) : 0;
  document.getElementById('prog-bar').style.width = pct + '%';
  document.getElementById('prog-text').textContent = `${current} / ${total}  (${pct}%)`;
}

function appendRow(row) {
  const tbody = document.getElementById('result-body');
  if (resultCount === 0) tbody.innerHTML = '';
  resultCount++;
  updateCount();
  const tr = document.createElement('tr');
  const douyin = row['抖音链接']
    ? `<a class="douyin-link" href="${row['抖音链接']}" target="_blank">查看</a>` : '-';
  const id = 'row-' + resultCount;
  const cover = row['cover_url']
    ? `<a href="${row['cover_url']}" target="_blank"><img class="cover-thumb" src="${row['cover_url']}" loading="lazy"></a>` : '-';
  const col2 = row['曝光'] || row['标题'] || '-';
  const col3 = row['时间'] || '-';
  const col4 = row['三级类目'] || row['关键词'] || '-';
  tr.innerHTML = `
    <td>${cover}</td>
    <td>${escHtml(String(col2))}</td>
    <td>${escHtml(String(col3))}</td>
    <td>${escHtml(String(col4))}</td>
    <td>${douyin}</td>
    <td class="td-transcript" id="${id}">${escHtml(row['文案'] || '')}</td>
    <td><button class="copy-btn" onclick="copyText('${id}')">复制</button></td>
  `;
  tbody.appendChild(tr);
}

function updateCount() {
  document.getElementById('result-count').textContent = resultCount + ' 条';
}

function clearSession() {
  if (es) { es.close(); es = null; }
  localStorage.removeItem('videoJobId');
  jobId = null; total = 0; resultCount = 0;
  clearLiveViewOnly();
  updateCount();
}

function clearLiveViewOnly() {
  total = 0; resultCount = 0;
  document.getElementById('result-body').innerHTML = '<tr><td colspan="7" class="empty">暂无数据，点击"开始提取"</td></tr>';
  document.getElementById('log-box').innerHTML = '';
  document.getElementById('prog-bar').style.width = '0%';
  document.getElementById('prog-text').textContent = '等待开始';
  document.getElementById('btn-start').disabled = false;
  document.getElementById('btn-stop').style.display = 'none';
  document.getElementById('btn-download-wrap').style.display = 'none';
  updateCount();
}

function copyText(id) {
  const text = document.getElementById(id).textContent;
  navigator.clipboard.writeText(text).then(() => {
    const btn = document.querySelector(`#${id} ~ td .copy-btn`);
    if (btn) { btn.textContent = '已复制'; setTimeout(() => btn.textContent = '复制', 1500); }
  });
}

function escHtml(s) {
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

// ── 自动剪辑 ──
// ── Pipeline 工作流 ──
const pipeline = {
  extractOutput: null,
  analyzeOutput: null,
  structureOutput: null,
  scriptOutput: null,
  completed: new Set(),
};

const PIPE_STEPS = ['extract', 'analyze', 'structure', 'script'];

function pipelineMarkDone(step, outputPath) {
  pipeline.completed.add(step);
  if (step === 'extract') pipeline.extractOutput = outputPath;
  else if (step === 'analyze') pipeline.analyzeOutput = outputPath;
  else if (step === 'structure') pipeline.structureOutput = outputPath;
  else if (step === 'script') pipeline.scriptOutput = outputPath;
  updatePipelineUI();
  const nextEl = document.getElementById('next-' + step);
  if (nextEl) nextEl.style.display = '';
  if (outputPath) addArtifact(step, outputPath);
  triggerAutoContinue(step);
}

function updatePipelineUI() {
  PIPE_STEPS.forEach(step => {
    const ws = document.getElementById('ws-' + step);
    if (ws) ws.classList.toggle('done', pipeline.completed.has(step));
  });
}

function pipelineNext(targetView) {
  if (targetView === 'analyze' && pipeline.extractOutput) {
    const inp = document.getElementById('ana-path');
    inp.value = pipeline.extractOutput;
    loadAnaProducts(pipeline.extractOutput);
    document.getElementById('ana-auto-source').style.display = '';
    document.getElementById('ana-path-wrap').style.display = 'none';
  }
  if (targetView === 'structure' && pipeline.extractOutput) {
    const inp = document.getElementById('stru-path');
    inp.value = pipeline.extractOutput;
    document.getElementById('stru-auto-source').style.display = '';
    document.getElementById('stru-path-wrap').style.display = 'none';
  }
  if (targetView === 'script' && pipeline.structureOutput) {
    const inp = document.getElementById('gen-path');
    inp.value = pipeline.structureOutput;
    document.getElementById('gen-auto-source').style.display = '';
    document.getElementById('gen-path-wrap').style.display = 'none';
  }
  switchView(targetView);
}

function toggleManualPath(prefix) {
  const autoEl = document.getElementById(prefix + '-auto-source');
  const pathEl = document.getElementById(prefix + '-path-wrap');
  if (autoEl) autoEl.style.display = 'none';
  if (pathEl) pathEl.style.display = '';
}

// Auto-continue after step completion
const NEXT_STEP_MAP = { extract: 'analyze', analyze: 'structure', structure: 'script' };
const AUTO_STEPS = {
  analyze: () => { document.getElementById('btn-analyze').click(); },
  structure: () => { document.getElementById('btn-stru-start').click(); },
  script: () => { document.getElementById('btn-gen-start').click(); },
};
let _autoContinueTimer = null;

function triggerAutoContinue(completedStep) {
  const next = NEXT_STEP_MAP[completedStep];
  if (!next || !document.getElementById('auto-continue').checked) return;
  const el = document.getElementById('auto-countdown');
  const txt = document.getElementById('auto-countdown-text');
  el.style.display = '';
  let remaining = 3;
  txt.textContent = `${remaining} 秒后自动开始「${VIEW_TITLES[next]}」…`;
  _autoContinueTimer = setInterval(() => {
    remaining--;
    if (remaining <= 0) {
      clearInterval(_autoContinueTimer);
      _autoContinueTimer = null;
      el.style.display = 'none';
      pipelineNext(next);
      const autoFn = AUTO_STEPS[next];
      if (autoFn) setTimeout(autoFn, 300);
    } else {
      txt.textContent = `${remaining} 秒后自动开始「${VIEW_TITLES[next]}」…`;
    }
  }, 1000);
}

function cancelAutoContinue() {
  if (_autoContinueTimer) { clearInterval(_autoContinueTimer); _autoContinueTimer = null; }
  const el = document.getElementById('auto-countdown');
  if (el) el.style.display = 'none';
}

// ── 产物库 ──
const ARTIFACT_KEY = 'aihub_artifacts';
const STEP_LABELS = { extract: '文案提取', analyze: '文案分析', structure: '结构化', visual_review: 'AI 画面审核', script: '脚本生成', remix_final: '混剪成片', split_prepare: '画面拆分预处理', split_export: '画面拆分导出' };

function loadArtifacts() {
  try { return JSON.parse(localStorage.getItem(ARTIFACT_KEY)) || []; }
  catch { return []; }
}

function saveArtifacts(list) {
  localStorage.setItem(ARTIFACT_KEY, JSON.stringify(list));
}

function addArtifact(step, path, fileName) {
  if (!path) return;
  const list = loadArtifacts();
  if (list.some(a => a.path === path)) return;
  const name = fileName || path.split(/[/\\]/).pop();
  list.push({ step, path, name, ts: Date.now() });
  saveArtifacts(list);
  renderArtifacts();
}

function downloadArtifact(idx) {
  const list = loadArtifacts();
  const a = list[idx];
  if (!a) return;
  window.open('/download_artifact?path=' + encodeURIComponent(a.path), '_blank');
}

function removeArtifact(idx) {
  const list = loadArtifacts();
  list.splice(idx, 1);
  saveArtifacts(list);
  renderArtifacts();
}

function clearArtifacts() {
  localStorage.removeItem(ARTIFACT_KEY);
  renderArtifacts();
}

function toggleArtifactPanel() {
  document.getElementById('artifact-panel').classList.toggle('collapsed');
}

function renderArtifacts() {
  const list = loadArtifacts();
  const panel = document.getElementById('artifact-panel');
  const countEl = document.getElementById('artifact-count');
  const listEl = document.getElementById('artifact-list');
  if (!list.length) {
    panel.style.display = 'none';
    return;
  }
  panel.style.display = '';
  countEl.textContent = list.length;
  listEl.innerHTML = list.map((a, i) =>
    `<div class="artifact-chip" draggable="true"
          ondragstart="artifactDragStart(event, ${i})"
          ondragend="artifactDragEnd(event)"
          title="${escHtml(a.path)}">
      <span class="artifact-chip-icon">📄</span>
      <div class="artifact-chip-info">
        <span class="artifact-chip-name">${escHtml(a.name)}</span>
        <span class="artifact-chip-step">${STEP_LABELS[a.step] || a.step}</span>
      </div>
      <button class="artifact-chip-dl" onclick="event.stopPropagation();downloadArtifact(${i})" title="下载">⬇</button>
      <button class="artifact-chip-del" onclick="event.stopPropagation();removeArtifact(${i})" title="删除">×</button>
    </div>`
  ).join('');
}

async function loadHomeDashboard() {
  const taskList = document.getElementById('home-task-list');
  if (!taskList) return;
  try {
    const [taskData, projectData, artifactData, storageData] = await Promise.all([
      fetch('/tasks').then(r => r.json()),
      fetch('/api/remix/projects').then(r => r.json()),
      fetch('/api/remix/artifacts').then(r => r.json()),
      fetch('/api/workspace-storage').then(r => r.ok ? r.json() : null),
    ]);
    const tasks = taskData.tasks || [];
    const projects = projectData.projects || [];
    const remixArtifacts = artifactData.artifacts || [];
    document.getElementById('metric-tasks').textContent = tasks.length;
    document.getElementById('metric-projects').textContent = projects.length;
    document.getElementById('metric-artifacts').textContent = loadArtifacts().length + remixArtifacts.length;
    document.getElementById('metric-capacity').textContent = projects[0]?.capacity || 0;
    updateWorkspaceStorage(storageData);
    taskList.innerHTML = tasks.length ? tasks.slice(0, 5).map(task => {
      const value = task.total ? Math.min(100, Math.round((task.done || 0) / task.total * 100)) : (task.status === 'done' ? 100 : 0);
      return `<button class="home-task-row" onclick="switchView('tasks');loadTasks()">
        <span class="task-type-icon">${task.type === 'script_gen' ? '稿' : task.type === 'remix_final' ? '片' : '任'}</span>
        <span class="task-main"><strong>${escHtml(task.title || task.type || '未命名任务')}</strong><small>${escHtml(taskTypeText(task.type || ''))} · ${escHtml(task.created_at || '')}</small></span>
        <span class="task-progress"><i><b style="width:${value}%"></b></i><small>${value}%</small></span>
        <span class="status-pill status-${escHtml(task.status || '')}">${statusText(task.status || '')}</span>
      </button>`;
    }).join('') : '<div class="empty-state compact">还没有任务，从上方快捷入口开始吧</div>';
  } catch (error) {
    taskList.innerHTML = '<div class="empty-state compact">暂时无法加载概览</div>';
  }
}

function formatArtifactSize(bytes) {
  const value = Number(bytes || 0);
  if (value < 1024) return value + ' B';
  if (value < 1024 * 1024) return (value / 1024).toFixed(1) + ' KB';
  if (value < 1024 * 1024 * 1024) return (value / 1024 / 1024).toFixed(1) + ' MB';
  return (value / 1024 / 1024 / 1024).toFixed(2) + ' GB';
}

function updateWorkspaceStorage(storage) {
  const value = document.getElementById('workspace-storage-value');
  const detail = document.getElementById('workspace-storage-detail');
  const meter = document.getElementById('workspace-storage-meter');
  const card = document.getElementById('workspace-storage-card');
  if (!value || !detail || !meter || !card || !storage) return;
  const total = Number(storage.total_bytes || 0);
  const free = Number(storage.free_bytes || 0);
  const usedPercent = total ? Math.min(100, Math.round((1 - free / total) * 100)) : 0;
  value.textContent = `剩余 ${formatArtifactSize(free)} / ${formatArtifactSize(total)}`;
  detail.textContent = `AI HUB 已用 ${formatArtifactSize(storage.workspace_bytes || 0)}`;
  meter.style.width = `${Math.max(3, usedPercent)}%`;
  card.classList.toggle('storage-warning', storage.status === 'warning');
  card.classList.toggle('storage-danger', storage.status === 'danger');
}

async function deleteRemixArtifact(id) {
  if (!confirm('确定删除这个高清成片压缩包？项目中的单条 MP4 会继续保留。')) return;
  const response = await fetch('/api/remix/artifacts/' + encodeURIComponent(id), { method: 'DELETE' });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) return showToast(data.error || '删除失败', 'error');
  showToast('压缩包已删除，单条高清成片仍保留', 'success');
  renderArtifactCenter();
}

async function renderArtifactCenter() {
  const root = document.getElementById('artifact-center-grid');
  if (!root) return;
  root.innerHTML = '<div class="empty-state">正在加载产物…</div>';
  const localArtifacts = loadArtifacts();
  let remixArtifacts = [];
  try {
    const response = await fetch('/api/remix/artifacts');
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '加载失败');
    remixArtifacts = data.artifacts || [];
  } catch (error) {
    showToast('混剪产物加载失败：' + error.message, 'error');
  }
  const localCards = localArtifacts.map((artifact, index) => `<article class="artifact-file-card">
    <div class="file-icon">XLSX</div>
    <div><strong>${escHtml(artifact.name)}</strong><span>${STEP_LABELS[artifact.step] || artifact.step}</span><small>${new Date(artifact.ts).toLocaleString('zh-CN')}</small></div>
    <button class="icon-more" onclick="downloadArtifact(${index})" title="下载">↓</button>
  </article>`).join('');
  const remixCards = remixArtifacts.map(artifact => `<article class="artifact-file-card remix-artifact-card">
    <div class="file-icon zip-icon">ZIP</div>
    <div><strong title="${escHtml(artifact.name)}">${escHtml(artifact.name)}</strong><span>混剪成片 · ${escHtml(artifact.user || '')}</span><small>${formatArtifactSize(artifact.size)} · ${escHtml(artifact.updated_at || artifact.created_at || '')}</small></div>
    <div class="artifact-card-actions"><button class="icon-more" onclick="location.href='${artifact.download_url}'" title="下载压缩包">↓</button><button class="icon-more artifact-delete" onclick="deleteRemixArtifact('${artifact.id}')" title="删除压缩包">×</button></div>
  </article>`).join('');
  root.innerHTML = remixCards + localCards || '<div class="empty-state">暂无产物。高清混剪完成并打包后，ZIP 会出现在这里。</div>';
}

function showToast(message, tone = 'info') {
  let stack = document.getElementById('toast-stack');
  if (!stack) {
    stack = document.createElement('div');
    stack.id = 'toast-stack';
    stack.className = 'toast-stack';
    document.body.appendChild(stack);
  }
  const toast = document.createElement('div');
  toast.className = `toast toast-${tone}`;
  toast.textContent = message;
  stack.appendChild(toast);
  setTimeout(() => toast.classList.add('show'), 10);
  setTimeout(() => { toast.classList.remove('show'); setTimeout(() => toast.remove(), 220); }, 2800);
}

function artifactDragStart(e, idx) {
  const list = loadArtifacts();
  const a = list[idx];
  if (!a) return;
  e.dataTransfer.setData('text/artifact-path', a.path);
  e.dataTransfer.setData('text/artifact-name', a.name);
  e.dataTransfer.effectAllowed = 'copy';
  e.target.classList.add('dragging');
  document.querySelectorAll('.drop-zone').forEach(d => {
    d.addEventListener('dragover', artifactDropZoneOver);
    d.addEventListener('dragleave', artifactDropZoneLeave);
    d.addEventListener('drop', artifactDropZoneDrop);
  });
}

function artifactDragEnd(e) {
  e.target.classList.remove('dragging');
  document.querySelectorAll('.drop-zone').forEach(d => {
    d.classList.remove('artifact-drag-over');
    d.removeEventListener('dragover', artifactDropZoneOver);
    d.removeEventListener('dragleave', artifactDropZoneLeave);
    d.removeEventListener('drop', artifactDropZoneDrop);
  });
}

function artifactDropZoneOver(e) {
  e.preventDefault();
  e.dataTransfer.dropEffect = 'copy';
  this.classList.add('artifact-drag-over');
}

function artifactDropZoneLeave(e) {
  this.classList.remove('artifact-drag-over');
}

function artifactDropZoneDrop(e) {
  e.preventDefault();
  e.stopPropagation();
  this.classList.remove('artifact-drag-over');
  const path = e.dataTransfer.getData('text/artifact-path');
  const name = e.dataTransfer.getData('text/artifact-name');
  if (!path) return;

  const dropMap = {
    'excel-drop': { labelId: 'drop-label', callback: p => { excelPathReal = p; loadExcelSheets(p); detectTotal(); } },
    'ana-drop': { pathId: 'ana-path', labelId: 'ana-drop-label', callback: p => loadAnaProducts(p) },
    'stru-drop': { pathId: 'stru-path', labelId: 'stru-drop-label' },
    'stru-hot-drop': { pathId: 'stru-hot-path', labelId: 'stru-hot-drop-label' },
    'stru-case-drop': { pathId: 'stru-case-path', labelId: 'stru-case-drop-label' },
    'gen-drop': { pathId: 'gen-path', labelId: 'gen-drop-label' },
    'train-excel-drop': { pathId: 'train-excel-path', labelId: 'train-excel-drop-label' },
  };

  const cfg = dropMap[this.id];
  if (!cfg) return;
  if (cfg.pathId) document.getElementById(cfg.pathId).value = path;
  document.getElementById(cfg.labelId).textContent = name;
  this.classList.add('has-file');
  if (cfg.callback) cfg.callback(path);
}

// 页面加载时渲染产物库
renderArtifacts();
