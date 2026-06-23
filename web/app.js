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

const VIEW_TITLES = {
  extract: '文案提取', tasks: '我的任务', users: '用户管理',
  analyze: '文案分析', structure: '文案结构化', script: '脚本生成', edit: '自动剪辑',
};
let currentViewName = 'extract';

// 页面加载时从后端获取配置
window.addEventListener('DOMContentLoaded', async () => {
  try {
    const cfg = await fetch('/app_config').then(r => r.json());
    hasServerCookie = cfg.has_server_cookie;
    hasBrowserCookie = !!cfg.has_browser_cookie;
    hasYgjToken = !!cfg.has_ygj_token;
    document.getElementById('user-label').textContent = cfg.current_user;
    const av = document.getElementById('user-avatar');
    if (av && cfg.current_user) av.textContent = cfg.current_user.charAt(0).toUpperCase();
    if (cfg.default_excel) {
      excelPathReal = cfg.default_excel;
      const dl = document.getElementById('drop-label');
      dl.textContent = cfg.default_excel.split(/[/\\]/).pop();
      document.getElementById('excel-drop').classList.add('has-file');
    }
    if (cfg.default_outdir) document.getElementById('out-dir').value = cfg.default_outdir;
    if (cfg.is_admin) document.getElementById('tab-users').style.display = '';
    if (cfg.script_gen_enabled) {
      document.getElementById('tab-script').style.display = '';
      loadProfiles();
    }
    if (cfg.auto_edit_enabled) {
      document.getElementById('tab-edit').style.display = '';
    }
    if (cfg.deepseek_enabled) {
      document.getElementById('tab-structure').style.display = '';
      document.getElementById('ai-section').style.display = '';
      const pm = document.getElementById('punct-mode');
      const opt = document.createElement('option');
      opt.value = 'ai'; opt.textContent = 'AI 标点（DeepSeek）';
      pm.appendChild(opt);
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

  onSourceTypeChange();
  detectTotal();

  // GSAP 入场动画
  if (typeof gsap !== 'undefined') {
    const visibleNav = [...document.querySelectorAll('.nav-item')].filter(el => el.style.display !== 'none');
    gsap.from('.sidebar-brand', { opacity: 0, y: -20, duration: 0.5, ease: 'power2.out', clearProps: 'all' });
    gsap.from(visibleNav, { opacity: 0, x: -16, duration: 0.3, stagger: 0.04, ease: 'power2.out', delay: 0.1, clearProps: 'all' });
    gsap.from('.main-header', { opacity: 0, y: -10, duration: 0.35, ease: 'power2.out', delay: 0.15, clearProps: 'all' });
    gsap.from('#view-extract', { opacity: 0, y: 16, duration: 0.4, ease: 'power2.out', delay: 0.25, clearProps: 'all' });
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
  const isDy = document.getElementById('source-type').value === 'douyin';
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
          `<label style="display:flex;align-items:center;gap:5px;cursor:pointer;color:#cbd5e1;font-size:13px">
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
function onSourceTypeChange() {
  const t = document.getElementById('source-type').value;
  document.getElementById('cookie-row').style.display = (t === 'douyin') ? '' : 'none';
  document.getElementById('ygj-token-row').style.display = (t === 'ygj') ? '' : 'none';
  document.querySelectorAll('.date-filter').forEach(e => e.style.display = (t === 'douyin' || t === 'ygj') ? 'none' : '');
  if (t === 'douyin') {
    loadExcelSheets(excelPathReal);
  } else {
    document.getElementById('sheet-select-wrap').style.display = 'none';
  }
  detectTotal();
}
function detectTotal() {
  const path = excelPathReal;
  const hint = document.getElementById('total-hint');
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
const ALL_VIEWS = ['extract','tasks','users','analyze','structure','script','edit'];

function switchView(v) {
  ALL_VIEWS.forEach(name => {
    const el = document.getElementById('tab-' + name);
    if (el) el.classList.toggle('active', v === name);
  });
  // 侧边栏导航项单独处理（tasks/users 不在侧边栏里了）
  document.querySelectorAll('.sidebar-nav .nav-item').forEach(btn => {
    const id = btn.id.replace('tab-', '');
    btn.classList.toggle('active', v === id);
  });

  const title = document.getElementById('page-title');
  if (title) title.textContent = VIEW_TITLES[v] || '';

  // 移动端关闭侧边栏
  if (window.innerWidth <= 768) closeSidebar();

  const oldView = document.getElementById('view-' + currentViewName);
  const newView = document.getElementById('view-' + v);

  if (typeof gsap !== 'undefined' && oldView && newView && oldView !== newView) {
    gsap.to(oldView, {
      opacity: 0, duration: 0.12, ease: 'power2.in',
      onComplete() {
        oldView.style.display = 'none';
        newView.style.display = '';
        gsap.fromTo(newView, { opacity: 0, y: 14 }, { opacity: 1, y: 0, duration: 0.28, ease: 'power2.out' });
      }
    });
  } else {
    ALL_VIEWS.forEach(name => {
      const view = document.getElementById('view-' + name);
      if (view) view.style.display = (v === name) ? '' : 'none';
    });
  }
  currentViewName = v;
}

// ── 侧边栏 ──
function toggleSidebar() {
  const sidebar = document.getElementById('sidebar');
  const overlay = document.getElementById('sidebar-overlay');
  sidebar.classList.toggle('open');
  overlay.classList.toggle('open');
}
function closeSidebar() {
  document.getElementById('sidebar').classList.remove('open');
  document.getElementById('sidebar-overlay').classList.remove('open');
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
        const st = escHtml(t.status || '');
        const canDownload = t.out_path && t.status === 'done';
        const canOpen = ['queued','running','stopping'].includes(t.status);
        return `<tr>
          <td>${escHtml(t.created_at || '')}</td>
          <td>${escHtml(t.user || '')}</td>
          <td>${escHtml(t.type || '')}</td>
          <td>${escHtml(t.source_type || '')}</td>
          <td><span class="status-pill status-${st}">${statusText(st)}</span></td>
          <td>${progress}</td>
          <td title="${escHtml(t.title || '')}">${escHtml(t.title || '-')}</td>
          <td>
            ${canOpen ? `<button class="copy-btn" onclick="resumeTask('${t.id}')">查看进度</button>` : ''}
            ${canDownload ? `<button class="copy-btn" onclick="location.href='/download/${t.id}'">下载</button>` : ''}
          </td>
        </tr>`;
      }).join('');
    });
}
function statusText(s) {
  return ({queued:'排队中', running:'处理中', stopping:'停止中', done:'已完成', error:'失败'})[s] || s;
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
          `<label style="display:flex;align-items:center;gap:5px;cursor:pointer;color:#cbd5e1;font-size:13px">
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
    })
    .catch(e => { document.getElementById('btn-analyze').disabled = false; st.textContent = '失败：' + e; });
}
function renderAna(d) {
  const nf = n => (n || 0).toLocaleString();
  const sb = document.getElementById('sent-body');
  document.getElementById('sent-count').textContent = d.sentences.length + ' 句';
  sb.innerHTML = d.sentences.length ? d.sentences.map(r =>
    `<tr><td style="color:#10b981;font-weight:600">${r[1]}</td><td>${nf(r[2])}</td><td>${nf(r[3])}</td><td>${r[4]}%</td><td style="word-break:break-all">${escHtml(r[0])}</td></tr>`).join('')
    : '<tr><td colspan="5" class="empty">没有出现多次的完全相同句（正常，口播文案多为相似句式，看下方高频短语）</td></tr>';
  const pb = document.getElementById('phrase-body');
  document.getElementById('phrase-count').textContent = d.phrases.length + ' 条';
  pb.innerHTML = d.phrases.length ? d.phrases.map(r =>
    `<tr><td style="color:#10b981;font-weight:600">${r[2]}</td><td>${nf(r[3])}</td><td>${nf(r[4])}</td><td>${r[1]}</td><td style="word-break:break-all">${escHtml(r[0])}</td></tr>`).join('')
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
          document.getElementById('stru-bar').style.width = '100%';
          document.getElementById('stru-text').textContent = `结构化完成，共 ${struCount} 条`;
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
  struCount++;
  document.getElementById('stru-count').textContent = struCount + ' 条';
  const tr = document.createElement('tr');
  const td = v => `<td style="max-width:240px;word-break:break-all">${escHtml(v || '')}</td>`;
  tr.innerHTML = td(row['文案']) + td(row['顺序拆解']) + td(row['钩子']) + td(row['痛点']) + td(row['功效'])
    + td(row['买点']) + td(row['促单']) + `<td style="white-space:nowrap;color:#6366f1">${escHtml(row['结构序列'] || '')}</td>`
    + `<td style="color:#dc2626;font-weight:500">${escHtml(row['备注'] || '')}</td>`
    + `<td style="color:#f59e0b">${escHtml(row['高频句命中'] || '')}</td>`;
  tbody.appendChild(tr);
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
    `<label style="display:flex;align-items:center;gap:6px;cursor:pointer;color:#cbd5e1;font-size:13px">
      <input type="checkbox" class="gen-seq-cb" value="${escHtml(x[0])}" ${i < 5 ? 'checked' : ''} style="width:auto;cursor:pointer">
      <span style="color:#6366f1">${escHtml(x[0])}</span><span style="color:#64748b">（${x[1]} 条）</span>
    </label>`).join('');
}

function collectProduct() {
  return {
    name: document.getElementById('gen-p-name').value.trim(),
    category: document.getElementById('gen-p-category').value.trim(),
    ingredients: document.getElementById('gen-p-ingredients').value.trim(),
    benefits: document.getElementById('gen-p-benefits').value.trim(),
    audience: document.getElementById('gen-p-audience').value.trim(),
    usage: document.getElementById('gen-p-usage').value.trim(),
    offer: document.getElementById('gen-p-offer').value.trim(),
    selling_points: document.getElementById('gen-p-selling').value.trim(),
    banned: document.getElementById('gen-p-banned').value.trim(),
  };
}

function loadProfiles() {
  fetch('/product_profiles')
    .then(r => r.json())
    .then(d => { genProfiles = d.profiles || {}; renderProfileSelect(); })
    .catch(() => {});
}
function renderProfileSelect() {
  const sel = document.getElementById('gen-profile-select');
  const cur = sel.value;
  sel.innerHTML = '<option value="">— 新建 / 选择已存产品 —</option>'
    + Object.keys(genProfiles).map(n => `<option value="${escHtml(n)}">${escHtml(n)}</option>`).join('');
  if (cur && genProfiles[cur] !== undefined) sel.value = cur;
}
function applyProfile() {
  const name = document.getElementById('gen-profile-select').value;
  const p = genProfiles[name];
  if (!p) return;
  document.getElementById('gen-p-name').value = p.name || name;
  document.getElementById('gen-p-category').value = p.category || '';
  document.getElementById('gen-p-ingredients').value = p.ingredients || '';
  document.getElementById('gen-p-benefits').value = p.benefits || '';
  document.getElementById('gen-p-audience').value = p.audience || '';
  document.getElementById('gen-p-usage').value = p.usage || '';
  document.getElementById('gen-p-offer').value = p.offer || '';
  document.getElementById('gen-p-selling').value = p.selling_points || '';
  document.getElementById('gen-p-banned').value = p.banned || '';
}
function saveProfile() {
  const p = collectProduct();
  if (!p.name) { alert('请先填写产品名称'); return; }
  fetch('/product_profiles', { method: 'POST', headers: {'Content-Type':'application/json'},
                               body: JSON.stringify({ name: p.name, profile: p }) })
    .then(r => r.json())
    .then(d => {
      if (d.error) { alert(d.error); return; }
      genProfiles = d.profiles || {};
      renderProfileSelect();
      document.getElementById('gen-profile-select').value = p.name;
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

function startScriptGen() {
  if (!genLibId) { alert('请先点「解析素材库」'); return; }
  const product = collectProduct();
  if (!product.name) { alert('请填写产品名称'); return; }
  const selected = {};
  GEN_FIELDS.forEach(f => {
    const all = [...document.querySelectorAll(`.gen-cb[data-field="${f}"]`)];
    const sel = all.filter(cb => cb.checked).map(cb => cb.value);
    if (sel.length < all.length) selected[f] = sel;
  });
  const sequences = [...document.querySelectorAll('.gen-seq-cb:checked')].map(cb => cb.value);
  const config = {
    lib_id: genLibId,
    excel_path: document.getElementById('gen-path').value.trim(),
    selected: selected,
    sequences: sequences,
    product: product,
    count: document.getElementById('gen-count').value,
    word_min: document.getElementById('gen-wmin').value,
    word_max: document.getElementById('gen-wmax').value,
    concurrency: document.getElementById('gen-conc').value,
  };
  document.getElementById('gen-body').innerHTML = '';
  document.getElementById('gen-log').innerHTML = '';
  document.getElementById('gen-bar').style.width = '0%';
  document.getElementById('gen-text').textContent = '初始化…';
  document.getElementById('btn-gen-start').disabled = true;
  document.getElementById('btn-gen-stop').style.display = 'inline-block';
  genResultCount = 0; genTotal = 0;
  document.getElementById('gen-count-label').textContent = '0 条';
  fetch('/start_script_gen', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(config) })
    .then(r => r.json())
    .then(data => {
      if (data.error || !data.job_id) {
        alert(data.error || '启动失败');
        document.getElementById('btn-gen-start').disabled = false;
        document.getElementById('btn-gen-stop').style.display = 'none';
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
          const box = document.getElementById('gen-log');
          box.appendChild(div); box.scrollTop = box.scrollHeight;
        } else if (msg.type === 'total') {
          genTotal = msg.total;
        } else if (msg.type === 'result') {
          genAppend(msg.row);
          if (genTotal) document.getElementById('gen-bar').style.width = (msg.current / genTotal * 100) + '%';
          document.getElementById('gen-text').textContent = `生成中 ${msg.current}/${genTotal}`;
        } else if (msg.type === 'done') {
          genEs.close();
          document.getElementById('btn-gen-start').disabled = false;
          document.getElementById('btn-gen-stop').style.display = 'none';
          document.getElementById('gen-bar').style.width = '100%';
          document.getElementById('gen-text').textContent = `生成完成，共 ${genResultCount} 条`;
        }
      };
    });
}
function stopScriptGen() {
  if (genJobId) fetch('/stop/' + genJobId, { method: 'POST' });
  document.getElementById('gen-text').textContent = '正在停止…';
}
function genAppend(row) {
  const tbody = document.getElementById('gen-body');
  if (genResultCount === 0) tbody.innerHTML = '';
  genResultCount++;
  document.getElementById('gen-count-label').textContent = genResultCount + ' 条';
  const tr = document.createElement('tr');
  const id = 'gen-row-' + row['序号'];
  tr.innerHTML = `
    <td>${row['序号']}</td>
    <td style="white-space:nowrap;color:#6366f1">${escHtml(row['结构序列'] || '')}</td>
    <td class="td-transcript" id="${id}">${escHtml(row['脚本'] || '（生成失败，见日志）')}</td>
    <td>${row['字数'] || '-'}</td>
    <td style="max-width:280px;word-break:break-all;color:#94a3b8;font-size:11px">${escHtml(row['素材组合'] || '')}</td>
    <td><button class="copy-btn" onclick="copyText('${id}')">复制</button> <button class="copy-btn" onclick="genToEdit(${row['序号']})">剪辑</button></td>`;
  tbody.appendChild(tr);
  // 存储分段数据供剪辑使用
  if (!window._genRows) window._genRows = {};
  window._genRows[row['序号']] = row;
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
        dl.textContent = origName;
        drop.classList.add('has-file');
        document.getElementById('date-from').value = '';
        document.getElementById('date-to').value = '';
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
  const ckDrop = document.getElementById('cookie-drop');
  if (!ckDrop) return;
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
})();

// ── 提取任务 ──
function startJob() {
  const selSheets = [...document.querySelectorAll('.sheet-cb:checked')].map(cb => cb.value);
  const allSheets = [...document.querySelectorAll('.sheet-cb')].map(cb => cb.value);
  const config = {
    excel_path: excelPathReal,
    out_dir:    document.getElementById('out-dir').value.trim(),
    limit:      document.getElementById('limit').value,
    punct_mode:  document.getElementById('punct-mode').value,
    concurrency: document.getElementById('concurrency').value,
    date_from:  document.getElementById('date-from').value,
    date_to:    document.getElementById('date-to').value,
    source_type: document.getElementById('source-type').value,
    cookie_path: '',
    ygj_token: document.getElementById('ygj-token').value.trim(),
    sheets_filter: (selSheets.length > 0 && selSheets.length < allSheets.length) ? selSheets : [],
  };
  if (!config.excel_path) { alert('请填写 Excel 路径'); return; }
  if (!config.limit || config.limit < 1) { alert('请填写处理条数'); return; }
  if (config.source_type === 'douyin' && !hasServerCookie && !hasBrowserCookie) {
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
  document.getElementById('btn-download').style.display = 'none';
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
      if (resultCount > 0) {
        document.getElementById('btn-download').style.display = 'inline-block';
      }
      document.getElementById('prog-text').textContent = `完成！共 ${resultCount} 条`;
      loadTasks();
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
  document.getElementById('btn-download').style.display = 'none';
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
let editSessionId = '';
let editSegments = [];  // [{环节, 内容, asset_path, asset_name}]
let editJobId = null, editEs = null;

function editUploadScript() {
  const fi = document.getElementById('edit-file');
  if (!fi.files.length) return;
  const fd = new FormData();
  fd.append('file', fi.files[0]);
  const dl = document.getElementById('edit-drop-label');
  dl.textContent = '解析中…';
  fetch('/edit_parse', { method: 'POST', body: fd })
    .then(r => r.json())
    .then(d => {
      if (d.error) { dl.textContent = d.error; return; }
      dl.textContent = fi.files[0].name;
      document.getElementById('edit-drop').classList.add('has-file');
      editRenderScriptList(d.scripts);
    })
    .catch(e => { dl.textContent = '上传失败: ' + e; });
}

function editRenderScriptList(scripts) {
  const wrap = document.getElementById('edit-script-list-wrap');
  const body = document.getElementById('edit-script-body');
  if (!scripts.length) { wrap.style.display = 'none'; return; }
  wrap.style.display = '';
  body.innerHTML = scripts.map(s =>
    `<tr>
      <td>${escHtml(String(s['序号']))}</td>
      <td style="white-space:nowrap;color:#6366f1">${escHtml(s['结构序列'])}</td>
      <td class="td-transcript">${escHtml(s['脚本'])}</td>
      <td>${escHtml(String(s['字数']))}</td>
      <td><button class="copy-btn" onclick="editSelectScript(${s.index})">选择</button></td>
    </tr>`
  ).join('');
  // 存储脚本数据供后续使用
  window._editScripts = scripts;
}

function editSelectScript(index) {
  const s = window._editScripts[index];
  if (!s || !s['分段']) { alert('该脚本没有分段数据'); return; }
  fetch('/edit_segments', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ segment_text: s['分段'] })
  })
    .then(r => r.json())
    .then(d => {
      if (d.error) { alert(d.error); return; }
      editSessionId = Math.random().toString(36).slice(2, 14);
      editSegments = d.segments.map(seg => ({...seg, asset_path: '', asset_name: ''}));
      editRenderSegments();
    });
}

function editRenderSegments() {
  const wrap = document.getElementById('edit-segments-wrap');
  const list = document.getElementById('edit-segments-list');
  wrap.style.display = '';
  list.innerHTML = editSegments.map((seg, i) => {
    const hasAsset = !!seg.asset_path;
    return `<div class="edit-seg-card">
      <div class="edit-seg-header">
        <span class="edit-seg-label">${escHtml(seg['环节'])}</span>
        <span class="edit-seg-text">${escHtml(seg['内容'])}</span>
      </div>
      <div class="edit-seg-upload">
        <input type="file" id="edit-asset-${i}" accept="video/*" style="display:none"
               onchange="editUploadAsset(${i})">
        <div class="edit-seg-drop ${hasAsset ? 'has-file' : ''}"
             onclick="document.getElementById('edit-asset-${i}').click()">
          <span>${hasAsset ? '✅ ' + escHtml(seg.asset_name) : '点击上传视频素材'}</span>
        </div>
      </div>
    </div>`;
  }).join('');
  editUpdateStartBtn();
}

function editUploadAsset(index) {
  const fi = document.getElementById('edit-asset-' + index);
  if (!fi.files.length) return;
  const fd = new FormData();
  fd.append('file', fi.files[0]);
  fd.append('session_id', editSessionId);
  fd.append('label', editSegments[index]['环节']);
  fd.append('index', String(index));
  const card = fi.closest('.edit-seg-card');
  const drop = card.querySelector('.edit-seg-drop span');
  drop.textContent = '上传中…';
  fetch('/edit_upload_asset', { method: 'POST', body: fd })
    .then(r => r.json())
    .then(d => {
      if (d.error) { drop.textContent = d.error; return; }
      editSessionId = d.session_id;
      editSegments[index].asset_path = d.path;
      editSegments[index].asset_name = d.filename;
      editRenderSegments();
    })
    .catch(e => { drop.textContent = '上传失败'; });
}

function editUpdateStartBtn() {
  const btn = document.getElementById('btn-edit-start');
  const allReady = editSegments.length > 0 && editSegments.every(s => s.asset_path);
  btn.disabled = !allReady;
  btn.style.opacity = allReady ? '1' : '0.5';
}

function startAutoEdit() {
  if (!editSegments.length) return;
  const canvasVal = document.getElementById('edit-canvas').value.split('x');
  const capcutUrl = document.getElementById('edit-capcut-url').value.trim();
  const config = {
    segments: editSegments.map(s => ({
      '环节': s['环节'],
      '内容': s['内容'],
      asset_path: s.asset_path,
    })),
    voice: document.getElementById('edit-voice').value,
    canvas: { width: parseInt(canvasVal[0]), height: parseInt(canvasVal[1]) },
  };
  if (capcutUrl) config.capcut_url = capcutUrl;

  document.getElementById('edit-log').innerHTML = '';
  document.getElementById('edit-bar').style.width = '0%';
  document.getElementById('edit-text').textContent = '初始化…';
  document.getElementById('btn-edit-start').disabled = true;
  document.getElementById('btn-edit-stop').style.display = 'inline-block';

  fetch('/edit_start', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify(config)
  })
    .then(r => r.json())
    .then(data => {
      if (data.error || !data.job_id) {
        alert(data.error || '启动失败');
        document.getElementById('btn-edit-start').disabled = false;
        document.getElementById('btn-edit-stop').style.display = 'none';
        return;
      }
      editJobId = data.job_id;
      editEs = new EventSource('/stream/' + editJobId);
      editEs.onmessage = function(e) {
        const msg = JSON.parse(e.data);
        if (msg.type === 'log') {
          const div = document.createElement('div');
          div.className = 'log-' + (msg.level || 'info');
          div.textContent = msg.msg;
          const box = document.getElementById('edit-log');
          box.appendChild(div);
          box.scrollTop = box.scrollHeight;
        } else if (msg.type === 'progress') {
          const pct = msg.total ? (msg.current / msg.total * 100) : 0;
          document.getElementById('edit-bar').style.width = pct + '%';
          document.getElementById('edit-text').textContent = `处理中 ${msg.current}/${msg.total}`;
        } else if (msg.type === 'done') {
          editEs.close();
          document.getElementById('btn-edit-start').disabled = false;
          document.getElementById('btn-edit-stop').style.display = 'none';
          document.getElementById('edit-bar').style.width = '100%';
          document.getElementById('edit-text').textContent = '✅ 草稿生成完成！可在剪映中打开';
        }
      };
    });
}

function genToEdit(rowNum) {
  const row = (window._genRows || {})[rowNum];
  if (!row || !row['分段']) { alert('该脚本没有分段数据'); return; }
  fetch('/edit_segments', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ segment_text: row['分段'] })
  })
    .then(r => r.json())
    .then(d => {
      if (d.error) { alert(d.error); return; }
      switchView('edit');
      editSessionId = Math.random().toString(36).slice(2, 14);
      editSegments = d.segments.map(seg => ({...seg, asset_path: '', asset_name: ''}));
      editRenderSegments();
    });
}

function stopAutoEdit() {
  if (editJobId) fetch('/stop/' + editJobId, { method: 'POST' });
  document.getElementById('edit-text').textContent = '正在停止…';
}
