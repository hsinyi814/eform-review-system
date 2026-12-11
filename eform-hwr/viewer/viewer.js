// 手寫辨識結果頁：讀 hwr_server.py 的 /api，辨識中每 3 秒自動更新
const LABEL = {
  OK: '可辨識', NEEDS_REVIEW: '需人工核對', MISSING: '空白', ALIGN_FAILED: '對不上範本', NOT_UPLOADED: '未附', ERROR: '錯誤',
  PASS: '通過', ANOMALY: '退件', RETURN: '退件', INFO: '參考', SKIPPED: '未辨識', FIELD: '欄位檢查',
  NO_ANOMALY_FOUND: '通過', NEEDS_MANUAL_REVIEW: '需人工核對', SUSPECTED_ANOMALY: '退件', PROCESSING_FAILED: '前置處理失敗', HWR_FAILED: '辨識失敗',
  PENDING: '等待前置處理', QUEUED: '等待辨識', RUNNING: '辨識中…', STOPPED: '已終止',
};
const ORDER = ['RETURN', 'PROCESSING_FAILED', 'HWR_FAILED', 'NEEDS_MANUAL_REVIEW', 'NO_ANOMALY_FOUND', 'SKIPPED', 'STOPPED', 'RUNNING', 'QUEUED', 'PENDING'];
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
// 批次時間：2026/11/29 13:14:53（批次編號 2026-11-29_13-14-53 就是建立時間；讀不出來時改用 createdAt）
function batchLabel(v) {
  const m = String(v.jobId || '').match(/^(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})$/);
  if (m) return `${m[1]}/${m[2]}/${m[3]} ${m[4]}:${m[5]}:${m[6]}`;
  const d = v.createdAt ? new Date(v.createdAt) : null;
  if (!d || isNaN(d)) return String(v.jobId || '');
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}/${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
const pill = (code, text) => `<span class="pill st-${esc(code)}">${esc(text || LABEL[code] || code)}</span>`;

let JOB = null;            // 目前顯示的批次
let filter = null;         // 卡片篩選
const opened = new Set();  // 展開中的人員（自動更新時保留）
let timer = null;

function statusOf(e) {
  if (e.state && e.state !== 'DONE') return e.state;
  if (e.ocr) return e.ocr.overall_status === 'SUSPECTED_ANOMALY' ? 'RETURN' : e.ocr.overall_status;   // 舊批次的疑似異常 → 退件
  if (e.skipped) return 'SKIPPED';
  return e.prepError ? 'PROCESSING_FAILED' : 'HWR_FAILED';   // v17：前置處理失敗和辨識失敗分開
}

const jobFileUrl = (rel) => `/jobfiles/${encodeURIComponent(JOB.jobId)}/${rel.split('/').map(encodeURIComponent).join('/')}`;   // v4：hwr_clean_crops
const fileUrl = (e, rel) => `/files/${encodeURIComponent(JOB.jobId)}/${encodeURIComponent(e.pointNo)}/${rel.split('/').map(encodeURIComponent).join('/')}`;

// ---------- 列表 ----------
// 「缺件」的欄位提醒已轉成「退件」規則項目，有辨識結果時就不重複列出
const fieldWarnings = (e) => (e.欄位提醒 || []).filter((w) => !(e.ocr && /：缺件/.test(w)));

// 「退件／需人工核對的項目」只寫有什麼問題（文件｜問題）；判斷的細節看明細的「規則檢查」
function issueText(c) {
  // v17：每一項都寫「哪份文件｜實際的疑慮」，不寫規則名稱（例如不寫「…與系統一致」）
  const rule = String(c.rule || ''), d = String(c.detail || '');
  const segs = rule.split('｜');
  const short = (s) => s.replace(/^學習與勞僱型態同意書/, '型態同意書');
  const doc = short(segs.length > 1 ? segs.slice(0, -1).join('｜') : segs[0]);
  const docAll = short(rule);
  const notFound = /對不上範本|找不到欄位|ALIGN_FAILED|無法比對（欄位狀態|未附|錯誤|ERROR/;
  if (/應附未附|缺件（|缺件$/.test(rule)) return /應附未附/.test(rule) ? `${doc}｜缺件` : docAll;
  if (/簽在應簽欄位$/.test(rule)) {
    if (/卻簽在/.test(d)) return '型態同意書｜簽錯欄';
    if (/兩欄皆空白|但兩欄皆空白/.test(d)) return '型態同意書｜沒有簽名';
    if (/未提供聘用類別/.test(d)) return '型態同意書｜無法判斷簽對欄位（系統沒有聘用類別）';
    if (/無法判斷/.test(d)) return '型態同意書｜找不到簽名欄（表單對不上範本）';
    return '型態同意書｜簽名欄字跡辨識不清';
  }
  if (/期間｜與系統起訖日一致$/.test(rule)) {
    const p = segs[0];   // 學習期間／僱用期間
    if (/系統起訖日不完整/.test(d)) return '系統資料｜起訖日不完整，無法比對';
    if (/未填寫期間/.test(d)) return `型態同意書｜${p}沒填`;
    if (/找不到期間欄位/.test(d)) return `型態同意書｜找不到${p}欄位（表單對不上範本）`;
    if (/無法解析/.test(d)) return `型態同意書｜${p}字跡辨識不清`;
    if (/未寫年份/.test(d)) return `型態同意書｜${p}沒寫年份，和系統起訖日對不上`;
    if (/兩種裁切圖讀到的日期都和系統不同|只有一次讀數|信心不足/.test(d)) return `型態同意書｜${p}和系統起訖日不同（也可能是字跡辨識不清）`;
    if (/≠\s*系統/.test(d)) return `型態同意書｜${p}和系統起訖日不同`;
    return `型態同意書｜${p}字跡辨識不清`;
  }
  if (/與系統姓名一致$/.test(rule)) {
    if (notFound.test(d)) return `${doc}｜找不到簽名欄（表單對不上範本）`;
    if (/簽名欄空白/.test(d)) return `${doc}｜空白`;
    if (/請確認有簽名/.test(d)) return `${doc}｜簽名字跡辨識不清，請確認有簽名`;
    if (/讀不到任何文字/.test(d)) return `${doc}｜簽名字跡辨識不清`;
    return `${doc}｜簽名和系統姓名不像（也可能是字跡辨識不清）`;
  }
  if (rule === '簽名姓名') return '系統資料｜沒有姓名，無法比對簽名';
  if (/ 已簽署$/.test(rule)) {
    const f = short(rule.replace(/ 已簽署$/, ''));
    if (d === '空白') return `${f}｜空白`;
    if (notFound.test(d)) return `${f}｜找不到欄位（表單對不上範本）`;
    return `${f}｜無法判斷有沒有簽`;
  }
  if (/經費流水號與系統一致$/.test(rule)) {
    if (/系統沒有經費流水號/.test(d)) return '系統資料｜沒有經費流水號，無法比對';
    if (/找不到流水號欄位/.test(d)) return '型態同意書｜找不到經費流水號欄位（表單對不上範本）';
    if (/未填寫流水號/.test(d)) return '型態同意書｜經費流水號沒填';
    if (/辨識不出/.test(d)) return '型態同意書｜經費流水號字跡辨識不清';
    if (/≠/.test(d)) return '型態同意書｜經費流水號和系統不同（也可能是字跡辨識不清）';
    return '型態同意書｜經費流水號字跡辨識不清';
  }
  if (/研究成果歸屬（(.+?)）/.test(rule)) {
    const g = rule.match(/研究成果歸屬（(.+?)）/)[1];
    return /找不到/.test(d) ? `型態同意書｜找不到研究成果歸屬（${g}）的勾選框（表單對不上範本）` : `型態同意書｜研究成果歸屬（${g}）沒有勾選`;
  }
  if (/^身分證｜身分證字號/.test(rule)) {
    if (/系統沒有/.test(d)) return '系統資料｜沒有身分證字號，無法比對';
    if (/讀不到任何文字/.test(d)) return '身分證｜影像看不清楚（讀不到任何字）';
    if (/不同/.test(d)) return '身分證｜字號和系統不同';
    return '身分證｜找不到身分證字號（字跡或影像不清）';
  }
  if (/^身分證｜姓名/.test(rule)) {
    if (/系統沒有/.test(d)) return '系統資料｜沒有中文姓名，無法比對';
    if (/找不到姓名/.test(d)) return '身分證｜找不到姓名（影像不清）';
    return '身分證｜姓名和系統不像（也可能是辨識不清）';
  }
  if (/^居留證｜/.test(rule)) {
    if (/讀不到任何文字/.test(d)) return '居留證｜影像看不清楚（讀不到任何字）';
    if (/找不到居留期限/.test(d)) return '居留證｜找不到居留期限（影像不清）';
    if (/推定/.test(d)) return '居留證｜居留期限看不清楚，要人工確認';
    if (/早於或等於/.test(d)) return '居留證｜已過期';
    return '居留證｜居留期限要人工確認';
  }
  if (/國科會計畫/.test(rule)) return /不足 4 碼/.test(d) ? '國科會計畫｜流水號不完整，無法判斷' : '國科會計畫｜不能聘用中國大陸人士';
  return docAll.replace(/｜與系統[^｜]*一致$/, '').replace(/一致$/, '不一致或看不清楚');   // 其他：只寫文件和問題
}

function reasons(e) {
  const fw = fieldWarnings(e).map((w) => `<li>${pill('FIELD')} ${esc(w)}</li>`).join('');
  let base;
  if (e.state === 'PENDING') base = '<span class="muted">等待前置處理完成</span>';
  else if (e.state === 'QUEUED') base = '<span class="muted">排隊等待辨識</span>';
  else if (e.state === 'RUNNING') base = `<span class="muted">${esc(e.step || '辨識中')}…</span>`;
  else if (e.skipped) base = `<span class="muted">${esc(e.skipped)}</span>`;
  else if (e.prepError) base = `<ul class="reasons"><li>前置處理失敗：${esc(e.prepError)}（這位沒有進手寫辨識，請人工審核，或關閉服務後重新處理）</li></ul>`;
  else if (e.error) base = `<ul class="reasons"><li>辨識失敗：${esc(e.error)}（前置處理已完成，是手寫辨識出錯；可以按「重新辨識」）</li></ul>`;
  else {
    const r = e.ocr;
    const RANK = ['RETURN', 'NEEDS_REVIEW'];
    const lv = (c) => (c.result === 'ANOMALY' ? 'RETURN' : c.result);   // 舊批次的疑似異常 → 退件
    const items = r.checks.filter((c) => RANK.includes(lv(c)) && c.rule !== '流水號')   // 只列有問題的項目（通過的看明細）
      .sort((a, b) => RANK.indexOf(lv(a)) - RANK.indexOf(lv(b)))
      .map((c) => `<li>${pill(lv(c))} ${esc(issueText(c) + (c.why ? `（${c.why}）` : ''))}</li>`);
    const failForms = Object.values(r.forms || {}).filter((f) => f.uploaded && !f.found);
    for (const f of failForms) items.unshift(`<li>${pill('PROCESSING_FAILED')} ${esc(f.title)}：前置處理失敗（${esc(f.prepError || '檔案對不上範本')}），這份沒有辨識；其他文件照常辨識</li>`);
    base = items.length ? `<ul class="reasons">${items.join('')}</ul>` : '<span class="muted">—</span>';
  }
  return fw ? base + `<ul class="reasons">${fw}</ul>` : base;
}

// ---------- 明細 ----------
function fieldTable(e, list) {
  // 2026-12-08：不顯示信心值；研究成果歸屬（著作權／專利權）有規則在檢查，不標「不審核」
  const audited = (f) => (f.audit || /研究成果歸屬/.test(f.label)) && !/不審核/.test(f.label);
  const note = (f) => (f.notes || []).filter((n) => !/信心/.test(n)).pop();
  return `<table><tr><th style="width:30%">欄位</th><th>辨識值</th><th style="width:30%">手寫裁切</th></tr>
    ${list.map((f) => `<tr><td>${esc(f.label.split('｜').pop().replace(/\s*[（(]不審核[）)]\s*/g, ''))}${audited(f) ? '' : ' <span class="muted small">（不審核）</span>'}</td>
      <td>${(f.reads && f.reads.length > 1)
        ? f.reads.map((r) => `<div><span class="muted small">${esc(r.variant)}：</span><b>${esc(r.text || '—')}</b></div>`).join('')
        : (f.value != null ? '<b>' + esc(f.value) + '</b>' : '<span class="muted">—</span>')}${note(f) && f.status !== 'OK' ? ` <span class="muted small">${esc(note(f))}</span>` : ''}</td>
      <td>${f.crop ? `<img class="crop" alt="" src="${fileUrl(e, f.crop)}" data-cap="${esc(f.label)}（原圖）">` : ''}</td></tr>`).join('')}</table>`;
}

function detail(e) {
  if (!e.ocr) {
    const pn = (e.prepNotes || []).map((n) => `<li>${esc(n)}</li>`).join('');
    return `<span class="muted">${esc(e.skipped || (e.prepError ? '前置處理失敗：' + e.prepError + '（這位沒有進手寫辨識，請人工審核，或關閉服務後重新處理）' : '') || e.error || LABEL[e.state] || '')}</span>` + (pn ? `<h3>前置處理備註</h3><ul>${pn}</ul>` : '')
      + ((e.state === 'DONE' && !e.prepError) || (e.state === 'STOPPED' && !/前置處理/.test(e.skipped || '')) ? `<div style="margin-top:8px"><button class="rowbtn" data-rerun="${esc(e.pointNo)}">重新辨識</button></div>` : '');
  }
  const r = e.ocr;
  const forms = Object.entries(r.forms || {}).filter(([, f]) => f.uploaded || f.found);
  const formCards = forms.map(([name, f]) => `<div class="form${name === 'consent' ? ' wide' : ''}"><div class="t">${esc(f.title)}</div>`
    + (f.found ? `<img alt="" src="${fileUrl(e, f.preview)}" data-full="${fileUrl(e, f.aligned)}" data-cap="${esc(f.title)}（已對齊）">`
      + `<div class="s">範本：${esc(f.version || f.template || '')}｜來源：${esc(f.sourceField)}・${esc(f.sourceKind)}・第 ${esc(f.sourcePage)} 頁・${esc(f.inputOrientation)}${f.rotation ? `・已轉正 ${f.rotation}°` : ''}・吻合點 ${esc(f.inliers)}</div>`
      : `<div class="s">${pill('ALIGN_FAILED')} ${esc(f.reason || '')}</div>`) + '</div>').join('');
  const notes = (r.notes || []).map((n) => `<li>${esc(n)}</li>`).join('');
  const byForm = (name) => r.fields.filter((f) => f.form === name && f.status !== 'NOT_UPLOADED');
  // v7：結果是「參考」（INFO）的項目不放在規則檢查。對應到欄位的（簽名日期、服務單位、勾選、經費流水號）在 (1)(2) 表格裡看得到；
  //     其他參考項目（例如「未附；此人不須附」「系統經費流水號」）改成灰色小字放在 (1)(2) 標題下
  const FIELD_INFO = /簽名日期（不審核）|勾選的型態（不審核）|經費流水號（不審核）|服務單位（不審核）|日期（不審核）/;
  const infoNotes = r.checks.filter((c) => c.result === 'INFO' && !FIELD_INFO.test(c.rule));
  const noteOf = (test) => infoNotes.filter((c) => test(c.rule)).map((c) => `<div class="muted small">${esc(c.rule)}：${esc(c.detail)}</div>`).join('');
  const consentNotes = noteOf((rule) => /^學習與勞僱型態同意書|^流水號|^同意書／保密同意書/.test(rule));
  const confNotes = noteOf((rule) => /^保密同意書/.test(rule));
  const section = (title, list, notesHtml) => (list.length || notesHtml)
    ? `<h3>${title}</h3>${notesHtml}${list.length ? fieldTable(e, list) : ''}` : '';
  const audited = r.checks.filter((c) => c.result !== 'INFO');
  return `<div class="muted small">系統姓名「${esc(r.name)}」｜${esc(e.身份別職稱 || e.型態 || '')}｜經費流水號 ${esc(r.serial || '—')}｜審核日 ${esc(r.review_date)}
      <button class="rowbtn" data-rerun="${esc(e.pointNo)}" style="margin-left:8px">重新辨識</button></div>`
    + (forms.length ? `<h3>表單對齊預覽（綠框＝偵測到筆跡、灰框＝空白；點圖放大）</h3><div class="forms">${formCards}</div>` : '')
    + (notes ? `<h3>前置處理備註</h3><ul class="small">${notes}</ul>` : '')
    + section('學習與勞僱型態同意書', byForm('consent'), consentNotes)
    + section('保密同意書', byForm('confidential'), confNotes)
    + (r.docs || []).map((d) => `<h3>${esc(d.doc)}${d.kind ? '（' + esc(d.kind) + '）' : ''}｜辨識到的文字</h3>`
      + `<div class="docimgs">${(d.images || []).map((im) => `<img alt="" src="${fileUrl(e, im)}" data-cap="${esc(d.doc)}">`).join('')}</div>`
      + `<div class="doclines">${d.lines.length ? d.lines.map(esc).join('｜') : '（讀不到文字）'}</div>`).join('')
    + `<h3>規則檢查</h3><table><tr><th style="width:12%">結果</th><th style="width:34%">規則／問題</th><th>說明</th></tr>
      ${audited.map((c) => `<tr><td>${pill(c.result)}</td><td>${esc(c.result === 'PASS' ? c.rule : issueText(c))}</td><td>${esc(c.detail)}</td></tr>`).join('') || '<tr><td colspan="3" class="muted">沒有需要審核的項目</td></tr>'}</table>`;
}

// ---------- 畫面 ----------
function render() {
  const v = JOB;
  if (!v) return;
  const people = v.entries.slice().sort((a, b) => ORDER.indexOf(statusOf(a)) - ORDER.indexOf(statusOf(b)));
  const done = v.entries.filter((e) => e.state === 'DONE').length;
  $('#meta').textContent = `批次 ${batchLabel(v)}｜已完成 ${done}/${v.entries.length}${v.isMock ? '｜模擬頁' : ''}`;
  // 服務狀態列（v10，白話；技術訊息只在服務視窗裡）：模型服務、前置處理服務有問題時優先顯示
  const banner = $('#banner');
  const sv = v.services || {};
  const left = v.entries.some((e) => /PENDING|QUEUED|RUNNING/.test(e.state));   // 還有人沒辨識完
  const msg = sv.prep === 'failed' && !v.prepFinished ? '⚠ 前置處理服務無法啟動'
    : sv.prep === 'down' && !v.prepFinished && left ? '⚠ 前置處理服務沒有開啟：請在批次簽核頁按插件的「一鍵下載並前置處理」重新執行'
    : left && sv.engine === 'starting' ? '模型服務啟動中，辨識會稍後開始（第一次啟動要下載模型，會比較久）'
    : left && (sv.engine === 'failed' || sv.engine === 'down') ? '⚠ 模型服務無法啟動，辨識已暫停'
    : !v.prepFinished && v.entries.some((e) => e.state === 'PENDING') ? '前置處理進行中，完成的人會自動開始辨識。執行中請不要關閉或離開批次簽核頁。'
    : '';
  banner.hidden = !msg;
  banner.textContent = msg;
  banner.title = msg && v.engineError ? v.engineError : '';   // 技術訊息：滑鼠移上才看得到

  const count = {};
  people.forEach((e) => { const s = statusOf(e); count[s] = (count[s] || 0) + 1; });
  $('#cards').innerHTML = `<div class="card${filter ? '' : ' on'}" data-f="">聘用人員<b>${people.length}</b></div>`
    + ORDER.filter((s) => count[s]).map((s) => `<div class="card${filter === s ? ' on' : ''}" data-f="${s}">${pill(s)}<b>${count[s]}</b></div>`).join('')
    + (v.failures.length ? `<div class="card static">頁面讀取失敗<b>${v.failures.length}</b></div>` : '');

  const q = $('#q').value.trim();
  const shown = people.filter((e) => (!filter || statusOf(e) === filter) && (!q || String(e.姓名).includes(q) || String(e.pointNo).includes(q)));
  $('#rows').innerHTML = shown.map((e, i) => `
    <tr class="person" data-no="${esc(e.pointNo)}"><td>${i + 1}</td><td><b>${esc(e.姓名)}</b><br><span class="muted">${esc(e.pointNo)}</span></td>
      <td>${esc(e.類別)}</td><td>${pill(statusOf(e))}</td><td>${reasons(e)}</td></tr>
    <tr class="detail" data-for="${esc(e.pointNo)}" ${opened.has(String(e.pointNo)) ? '' : 'hidden'}><td colspan="5">${detail(e)}</td></tr>`).join('')
    || '<tr><td colspan="5" class="muted">沒有符合的人員</td></tr>';
}

async function api(path, opts) {
  const r = await fetch(path, { cache: 'no-store', ...opts });
  const js = await r.json().catch(() => ({ ok: false, error: `HTTP ${r.status}` }));
  if (!js.ok) throw new Error(js.error || `HTTP ${r.status}`);
  return js;
}

async function loadJobs(selectId) {
  // v7：不提供切換批次。擴充套件開啟結果頁時網址會帶 #批次編號 → 顯示那一批；沒帶就顯示最新一批
  const { jobs } = await api('/api/jobs');
  if (!jobs.length) {
    JOB = null;
    $('#meta').textContent = '還沒有任何批次。請先在批次簽核頁按插件的「一鍵下載並前置處理」。';
    $('#rows').innerHTML = ''; $('#cards').innerHTML = '';
    return null;
  }
  return selectId && jobs.some((j) => j.jobId === selectId) ? selectId : jobs[0].jobId;
}

async function loadJob(id, keepOpen) {
  clearTimeout(timer);
  try {
    JOB = await api('/api/jobs/' + encodeURIComponent(id));
  } catch (e) {
    $('#meta').textContent = '讀取失敗：' + e.message;
    return;
  }
  if (!keepOpen) opened.clear();
  render();
  // 2026-12-07：已終止的批次只等還在排隊／辨識中的人（結果頁按了重新辨識的那幾位），不再等前置處理
  const busy = JOB.entries.some((e) => ['QUEUED', 'RUNNING'].includes(e.state))
    || (!JOB.stopped && (JOB.entries.some((e) => e.state === 'PENDING') || !JOB.prepFinished));
  if (busy) timer = setTimeout(() => loadJob(id, true), 3000);
}

function focusPerson(no) {
  opened.add(String(no));
  render();
  const tr = document.querySelector(`tr.person[data-no="${CSS.escape(String(no))}"]`);
  if (!tr) return;
  tr.scrollIntoView({ block: 'start', behavior: 'smooth' });
  tr.style.transition = 'background .6s'; tr.style.background = '#fff4d6';
  setTimeout(() => (tr.style.background = ''), 1600);
}

// ---------- 事件 ----------
document.addEventListener('click', async (ev) => {
  const t = ev.target;
  const img = t.closest('img[data-cap]');
  if (img) {
    const lb = $('#lightbox');
    lb.querySelector('img').src = img.dataset.full || img.src;
    lb.querySelector('.cap').textContent = img.dataset.cap || '';
    lb.hidden = false;
    return;
  }
  if (t.closest('#lightbox')) { $('#lightbox').hidden = true; return; }
  const rr = t.closest('[data-rerun]');
  if (rr) {
    ev.stopPropagation();
    await api(`/api/jobs/${encodeURIComponent(JOB.jobId)}/${encodeURIComponent(rr.dataset.rerun)}/rerun`, { method: 'POST' });
    loadJob(JOB.jobId, true);
    return;
  }
  const card = t.closest('.card[data-f]');
  if (card) { filter = card.dataset.f && filter !== card.dataset.f ? card.dataset.f : null; render(); return; }   // 聘用人員（data-f 空的）＝顯示全部
  const tr = t.closest('tr.person');
  if (tr) {
    const no = tr.dataset.no;
    if (opened.has(no)) opened.delete(no); else opened.add(no);
    const d = document.querySelector(`tr.detail[data-for="${CSS.escape(no)}"]`);
    if (d) d.hidden = !opened.has(no);
  }
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') $('#lightbox').hidden = true; });
$('#q').addEventListener('input', render);
$('#expandAll').onclick = () => { JOB?.entries.forEach((e) => opened.add(String(e.pointNo))); render(); };
$('#collapseAll').onclick = () => { opened.clear(); render(); };
$('#rerunAll').onclick = async () => {
  if (!JOB || !confirm('整批重新辨識？已完成的結果會被清掉重跑（前置處理結果保留）。')) return;
  await api(`/api/jobs/${encodeURIComponent(JOB.jobId)}/rerun`, { method: 'POST' });
  loadJob(JOB.jobId, true);
};
$('#deleteJob').onclick = async () => {
  if (!JOB || !confirm(`刪除批次 ${JOB.jobId} 的所有資料？\n（附件、裁切圖、辨識結果都會從這台電腦刪除，無法復原）`)) return;
  try {
    await api(`/api/jobs/${encodeURIComponent(JOB.jobId)}/delete`, { method: 'POST' });
  } catch (e) { alert(e.message); return; }
  location.hash = '';
  boot();
};
$('#csv').onclick = () => {
  if (!JOB) return;
  const rows = [['編號', '姓名', '類別', '整體結果', '退件／需人工核對項目', '欄位檢查提醒']];
  for (const e of JOB.entries) {
    const items = e.ocr ? e.ocr.checks.filter((c) => ['RETURN', 'ANOMALY', 'NEEDS_REVIEW'].includes(c.result)).map((c) => `[${LABEL[c.result]}] ${issueText(c)}：${c.detail}`) : [];
    rows.push([e.pointNo, e.姓名, e.類別, LABEL[statusOf(e)] || statusOf(e), items.join('\n'), fieldWarnings(e).join('\n')]);
  }
  const csv = '﻿' + rows.map((r) => r.map((c) => `"${String(c == null ? '' : c).replace(/"/g, '""')}"`).join(',')).join('\r\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
  a.download = `辨識結果_${JOB.jobId}.csv`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
};

async function boot() {
  const [jid, no] = decodeURIComponent(location.hash.slice(1)).split('/');
  const id = await loadJobs(jid).catch((e) => { $('#meta').textContent = '連不上手寫辨識服務：' + e.message; return null; });
  if (!id) return;
  await loadJob(id, false);
  if (no) focusPerson(no);
}
window.addEventListener('hashchange', boot);
boot();

// v21：右下角圓形的「回到最上面」按鈕：往下捲超過 300px 才出現，點了平滑捲回最上面
(function () {
  const btn = document.getElementById('toTop');
  if (!btn) return;
  const update = () => { btn.hidden = window.scrollY < 300; };
  window.addEventListener('scroll', update, { passive: true });
  btn.addEventListener('click', () => window.scrollTo({ top: 0, behavior: 'smooth' }));
  update();
})();
