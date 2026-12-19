/* OnePost UI 交互逻辑 — 原生 JS，无框架无构建 */

const $ = (id) => document.getElementById(id);

const el = {
  healthPill: $('healthPill'),
  modeTabs: $('modeTabs'), dzTitle: $('dzTitle'), dzHint: $('dzHint'),
  dropzone: $('dropzone'), fileInput: $('fileInput'),
  fileCard: $('fileCard'), fileName: $('fileName'), fileStats: $('fileStats'), fileRemove: $('fileRemove'),
  analyzeStrip: $('analyzeStrip'), anSize: $('anSize'), anImgs: $('anImgs'), anRatio: $('anRatio'),
  presets: $('presets'), targetInput: $('targetInput'), startBtn: $('startBtn'),
  step2Title: $('step2Title'), convertModes: $('convertModes'), losslessNote: $('losslessNote'),
  targetControls: $('targetControls'),
  emptyState: $('emptyState'), workingState: $('workingState'), doneState: $('doneState'), errorState: $('errorState'),
  workPhase: $('workPhase'), progressFill: $('progressFill'), workPct: $('workPct'),
  cmpBefore: $('cmpBefore'), cmpAfter: $('cmpAfter'), reduction: $('reduction'),
  doneTitle: $('doneTitle'), doneSub: $('doneSub'), verifyLine: $('verifyLine'),
  downloadBtn: $('downloadBtn'), downloadLabel: $('downloadLabel'), againBtn: $('againBtn'), errorAgain: $('errorAgain'), errorMsg: $('errorMsg'),
  themeToggle: $('themeToggle'),
};

const state = { mode: 'docx', file: null, analysis: null, jobId: null, pollTimer: null, activePreset: null, convertMode: 'target' };

function fmtMB(bytes) {
  return (bytes / 1024 / 1024).toFixed(2) + ' MB';
}

function showOnly(which) {
  ['emptyState', 'workingState', 'doneState', 'errorState'].forEach(k => {
    el[k].hidden = (k !== which);
  });
}

// ---------- 主题切换 ----------
function applyTheme(theme) {
  const light = theme === 'light';
  if (light) document.documentElement.setAttribute('data-theme', 'light');
  else document.documentElement.removeAttribute('data-theme');
  el.themeToggle.querySelector('.icon-moon').hidden = light;
  el.themeToggle.querySelector('.icon-sun').hidden = !light;
  const label = light ? '切换到暗色主题' : '切换到明亮主题';
  el.themeToggle.title = label;
  el.themeToggle.setAttribute('aria-label', label);
  try { localStorage.setItem('onepost-theme', theme); } catch (e) {}
}

function initTheme() {
  let saved = null;
  try { saved = localStorage.getItem('onepost-theme'); } catch (e) {}
  applyTheme(saved === 'light' ? 'light' : 'dark');
}

async function checkHealth() {
  try {
    const r = await fetch('/api/health');
    const d = await r.json();
    if (d.status === 'ok') {
      el.healthPill.className = 'status-pill ok';
      el.healthPill.innerHTML = '<span class="dot"></span>服务在线';
    } else throw 0;
  } catch {
    el.healthPill.className = 'status-pill err';
    el.healthPill.innerHTML = '<span class="dot"></span>服务离线';
  }
}

const ALLOWED_EXT = { docx: ['.docx'], md: ['.md', '.markdown'] };

function setMode(mode) {
  if (state.mode === mode) return;
  state.mode = mode;
  clearFile();
  const isMd = mode === 'md';
  el.modeTabs.querySelectorAll('.mode-tab').forEach(b => {
    const on = b.dataset.mode === mode;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  el.fileInput.accept = isMd ? '.md,.markdown' : '.docx';
  el.dzTitle.textContent = isMd ? '拖拽 Markdown 到这里' : '拖拽 docx 到这里';
  el.dzHint.innerHTML = isMd
    ? '或 <span class="link">点击选择文件</span> · 支持 .md（图床图片自动下载转换）'
    : '或 <span class="link">点击选择文件</span> · 支持 .docx';
  el.step2Title.textContent = isMd ? '转换方式' : '目标大小';
  el.convertModes.hidden = !isMd;
  document.querySelector('.result-panel .panel-head h2').textContent = isMd ? '转换结果' : '压缩结果';
  applyConvertMode();
}

function applyConvertMode() {
  const isMd = state.mode === 'md';
  const lossless = isMd && state.convertMode === 'lossless';
  el.convertModes.querySelectorAll('.convert-mode').forEach(b => {
    const on = b.dataset.convert === state.convertMode;
    b.classList.toggle('active', on);
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
  el.losslessNote.hidden = !lossless;
  el.targetControls.hidden = lossless;
  el.startBtn.querySelector('.btn-label').textContent = lossless
    ? '无损转换' : (isMd ? '开始转换' : '开始压缩');
}

function setFile(file) {
  if (!file) return;
  const ext = ALLOWED_EXT[state.mode];
  if (!ext.some(e => file.name.toLowerCase().endsWith(e))) {
    alert(state.mode === 'md' ? '请选择 .md 文件' : '请选择 .docx 文件');
    return;
  }
  state.file = file;
  state.analysis = null;
  el.dropzone.hidden = true;
  el.fileCard.hidden = false;
  el.analyzeStrip.hidden = true;
  el.fileName.textContent = file.name;
  el.fileStats.textContent = fmtMB(file.size) + ' · 正在分析…';
  el.startBtn.disabled = true;
  showOnly('emptyState');
  analyzeFile(file);
}

async function analyzeFile(file) {
  const isMd = state.mode === 'md';
  const form = new FormData();
  form.append('file', file);
  try {
    const r = await fetch(isMd ? '/api/analyze-md' : '/api/analyze', { method: 'POST', body: form });
    if (!r.ok) throw new Error('分析失败');
    const d = await r.json();
    state.analysis = d;
    if (isMd) {
      el.fileStats.textContent = `${d.image_count} 张图 · 原图约 ${fmtMB(d.estimated_media_bytes)}`;
      el.anSize.textContent = fmtMB(d.estimated_media_bytes);
      el.anImgs.textContent = d.image_count;
      el.anRatio.textContent = d.image_count ? '图床' : '无图';
      document.querySelectorAll('.an-label')[0].textContent = '原图预估';
      document.querySelectorAll('.an-label')[2].textContent = '图片来源';
    } else {
      el.fileStats.textContent = `${fmtMB(d.total_size)} · ${d.image_count} 张图片`;
      el.anSize.textContent = (d.total_size / 1024 / 1024).toFixed(1) + 'M';
      el.anImgs.textContent = d.image_count;
      el.anRatio.textContent = Math.round(100 * d.media_size / d.total_size) + '%';
      document.querySelectorAll('.an-label')[0].textContent = '原始大小';
      document.querySelectorAll('.an-label')[2].textContent = '图片占比';
    }
    el.analyzeStrip.hidden = false;
    el.startBtn.disabled = false;
  } catch (e) {
    el.fileStats.textContent = fmtMB(file.size) + ' · 分析失败，仍可继续';
    el.startBtn.disabled = false;
  }
}

function clearFile() {
  state.file = null; state.analysis = null; state.jobId = null;
  stopPoll();
  el.fileInput.value = '';
  el.fileCard.hidden = true;
  el.dropzone.hidden = false;
  el.analyzeStrip.hidden = true;
  el.startBtn.disabled = true;
  showOnly('emptyState');
}

function selectPreset(btn) {
  el.presets.querySelectorAll('.preset').forEach(b => b.classList.remove('active'));
  if (state.activePreset === btn) {
    state.activePreset = null;
    return;
  }
  btn.classList.add('active');
  state.activePreset = btn;
  el.targetInput.value = btn.dataset.mb;
}

async function startCompress() {
  if (!state.file) return;
  const isMd = state.mode === 'md';
  const lossless = isMd && state.convertMode === 'lossless';
  const target = parseFloat(el.targetInput.value);
  if (!lossless && (!target || target <= 0)) { alert('请输入有效的目标大小'); return; }
  if (!isMd && state.analysis && state.analysis.total_size <= target * 1024 * 1024) {
    if (!confirm('文档已小于目标大小，仍要压缩吗？')) return;
  }

  stopPoll();
  showOnly('workingState');
  el.workPhase.textContent = lossless ? '下载图片并生成无损 docx…' : (isMd ? '下载图片并转换中…' : '上传中…');
  el.progressFill.style.width = '0%';
  el.workPct.textContent = '0%';
  el.startBtn.disabled = true;

  const form = new FormData();
  form.append('file', state.file);
  // 参数走 query string：实测当前 FastAPI 版本对 multipart 里的普通表单字段解析不可靠，
  // query 参数稳定生效。文件仍用 FormData 上传。
  let url = isMd ? '/api/convert-md' : '/api/compress';
  if (isMd) {
    url += lossless ? '?lossless=true' : '?target_mb=' + target;
  } else {
    form.append('target_mb', target);
  }
  try {
    const r = await fetch(url, { method: 'POST', body: form });
    if (!r.ok) throw new Error((await r.json()).detail || '上传失败');
    const d = await r.json();
    state.jobId = d.job_id;
    pollJob();
  } catch (e) {
    showError(e.message || '上传失败');
    el.startBtn.disabled = false;
  }
}

function pollJob() {
  clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    try {
      const r = await fetch('/api/job/' + state.jobId);
      if (!r.ok) throw new Error('任务查询失败');
      const d = await r.json();
      el.workPhase.textContent = d.phase || '处理中…';
      const pct = d.progress || 0;
      el.progressFill.style.width = pct + '%';
      el.workPct.textContent = pct + '%';
      if (d.status === 'done') { clearInterval(state.pollTimer); showResult(d); }
      else if (d.status === 'error') { clearInterval(state.pollTimer); showError(d.error || '压缩失败'); }
    } catch (e) {
      clearInterval(state.pollTimer);
      showError('无法获取任务状态：' + e.message);
    }
  }, 500);
}

function stopPoll() { if (state.pollTimer) clearInterval(state.pollTimer); state.pollTimer = null; }

function showResult(d) {
  const res = d.result;
  const isMd = d.source_type === 'markdown';
  const isLossless = d.branch === 'lossless';
  const explicitLossless = !!d.lossless_requested;
  if (d.verify && !d.verify.ok) {
    el.verifyLine.textContent = '⚠ 完整性检查发现 ' + d.verify.problems.length + ' 个问题，建议本地打开确认';
    el.verifyLine.className = 'verify-line bad';
  } else {
    el.verifyLine.textContent = '✓ 已通过完整性检查：图片引用、格式声明、动画均正常';
    el.verifyLine.className = 'verify-line';
  }

  // "原始"基准：md 用无损 docx 体积（图嵌入后），docx 用源文件体积
  const beforeBytes = isMd ? (res.lossless_size || res.source_size) : res.source_size;

  if (isLossless) {
    el.doneTitle.textContent = '无损转换完成';
    el.doneSub.textContent = explicitLossless
      ? '原图直接嵌入，未做任何压缩，画质零损失'
      : '体积已在目标内，原图直接嵌入，零画质损失';
  } else if (res.achieved) {
    el.doneTitle.textContent = isMd ? '转换并压缩完成' : '压缩完成';
    el.doneSub.textContent = (res.warning || '') || '已压到目标大小以下';
  } else {
    el.doneTitle.textContent = '已压至画质底线';
    el.doneSub.textContent = res.warning || '受可接受画质限制，略高于目标';
  }
  el.cmpBefore.textContent = (beforeBytes / 1024 / 1024).toFixed(1) + 'M';
  el.cmpAfter.textContent = (res.result_size / 1024 / 1024).toFixed(1) + 'M';
  document.querySelectorAll('.cmp-label')[0].textContent = isMd ? '无损版' : '原始';
  document.querySelectorAll('.cmp-label')[1].textContent = isLossless ? '输出' : '压缩后';

  const cut = beforeBytes > 0 ? Math.round((1 - res.result_size / beforeBytes) * 100) : 0;
  let detail = `处理 ${res.image_count} 张图片`;
  if (isLossless) {
    el.reduction.innerHTML = `未压缩 · ${detail} · 画质零损失`;
  } else {
    el.reduction.innerHTML = `体积减少 <b>${cut}%</b> · ${detail}`;
  }
  showOnly('doneState');
  el.downloadLabel.textContent = isLossless ? '下载无损文档' : '下载压缩文档';
  el.downloadBtn.disabled = false;
}

function showError(msg) {
  el.errorMsg.textContent = msg;
  showOnly('errorState');
  el.startBtn.disabled = false;
}

// ---------- events ----------
el.modeTabs.addEventListener('click', (e) => {
  const b = e.target.closest('.mode-tab');
  if (b) setMode(b.dataset.mode);
});
el.dropzone.addEventListener('click', () => el.fileInput.click());
el.dropzone.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); el.fileInput.click(); } });
el.fileInput.addEventListener('change', (e) => setFile(e.target.files[0]));
['dragenter', 'dragover'].forEach(t => el.dropzone.addEventListener(t, (e) => { e.preventDefault(); el.dropzone.classList.add('dragover'); }));
['dragleave', 'drop'].forEach(t => el.dropzone.addEventListener(t, (e) => { e.preventDefault(); el.dropzone.classList.remove('dragover'); }));
el.dropzone.addEventListener('drop', (e) => { if (e.dataTransfer.files[0]) setFile(e.dataTransfer.files[0]); });
el.fileRemove.addEventListener('click', clearFile);
el.presets.addEventListener('click', (e) => { const b = e.target.closest('.preset'); if (b) selectPreset(b); });
el.targetInput.addEventListener('input', () => {
  el.presets.querySelectorAll('.preset').forEach(b => b.classList.remove('active'));
  state.activePreset = null;
});
el.convertModes.addEventListener('click', (e) => {
  const b = e.target.closest('.convert-mode');
  if (b) { state.convertMode = b.dataset.convert; applyConvertMode(); }
});
el.startBtn.addEventListener('click', startCompress);
el.downloadBtn.addEventListener('click', () => {
  if (state.jobId) window.location.href = '/api/download/' + state.jobId;
});
el.againBtn.addEventListener('click', clearFile);
el.errorAgain.addEventListener('click', () => { showOnly('emptyState'); el.startBtn.disabled = !!state.file === false; });

el.themeToggle.addEventListener('click', () => {
  const isLight = document.documentElement.getAttribute('data-theme') === 'light';
  applyTheme(isLight ? 'dark' : 'light');
});

initTheme();
checkHealth();
