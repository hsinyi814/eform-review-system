// 把每位人員的前置處理狀態整理成「頁面標示」資料，送到批次簽核頁（highlight/annotate.js）
// offscreen.html（執行中即時標示）與 background.js（代為注入頁面）共用；需先載入 resume.js（issueText、fmtTime）
//
// 懸浮標示是給一般行政人員看的：只寫「結果」，用白話（文件｜問題），不寫處理細節
//   不出現：轉正角度、範本吻合比例、配對點、HTTP 錯誤碼、轉檔工具、程式錯誤訊息 → 這些只寫進執行紀錄.txt
// 前置處理能看出的問題（v9：狀態名稱與等級一律以 hwr v8 為準）：
//   退件                     缺件、簽名欄／本文姓名欄／簽章欄空白、高風險（國科會計畫聘中國大陸人士）；2026-12-03 起沒有疑似異常
//   處理失敗                 下載失敗、轉檔失敗、處理時出錯
//   待辨識（辨識中）         對不上範本、「表單版面被修改過，欄位可能讀錯」、放錯欄位…這類只是「可能要人工核對」的問題
//                            不先下判斷：寫在懸浮卡（說明｜…），等手寫辨識做完換成 hwr 的判斷（見 hwrlink.js）
const SHORT_FORM = { consent: '型態同意書', confidential: '保密同意書' };
const FIELD_SHORT = { 學習型態同意書: '型態同意書', 學習與勞僱型態同意書: '型態同意書', 保密同意書: '保密同意書', 身份證影像檔: '身分證', 身分證影像檔: '身分證', 居留證: '居留證', 居留證影像檔: '居留證' };
const docOf = (label) => FIELD_SHORT[label] || (/保密同意書/.test(label) ? '保密同意書' : /勞僱型態|學習型態/.test(label) ? '型態同意書' : String(label || '附件').replace(/上傳$|影像檔$|電子檔$/, ''));

const LEVEL = { RETURN: 4, ERROR: 2, NEEDS_REVIEW: 1, INFO: 0 };

// 欄位提醒的白話版（懸浮標示用；執行紀錄仍用 resume.js 的 issueText，保留較完整的說明）
function plainField(w) {
  const m = String(w).match(/^\[.+?\] (.+?)：(.+)$/);
  if (!m) return String(w);
  const f = FIELD_NAME[m[1]] || m[1], st = m[2];
  if (/缺件$/.test(st) && !/身分未確定/.test(st)) return `${f}｜缺件`;
  if (/缺件（身分未確定）/.test(st)) return `${f}｜非本校生缺件（身分未確定）`;   // 有附身分證等 → 推定非本校生；外校生必附、校外人士免附
  if (/系統值空白/.test(st)) return `系統資料｜「${f}」是空白的`;
  return `${f}｜${st.replace(/^(高風險|退件|疑似異常|需人工核對)：/, '')}`;
}

function prepIssues(e) {
  const out = [];
  const add = (result, text) => { if (!out.some((x) => x.text === text)) out.push({ result, text }); };

  // 擷取階段的欄位檢查（缺件、高風險…）
  for (const w of e.欄位提醒 || []) add(/：缺件$|高風險|退件|疑似異常/.test(w) ? 'RETURN' : 'NEEDS_REVIEW', plainField(w));   // 缺件、高風險都標退件

  // 附件打不開（下載失敗、轉檔失敗、回傳網頁）
  for (const f of e.files || []) {
    if (f.error || /網頁/.test(f.warning || '')) add('ERROR', `${docOf(f.欄位)}｜下載失敗`);
    else if (f.prepError) add('ERROR', `${docOf(f.欄位)}｜轉檔失敗`);
  }
  if (e.error) add('ERROR', `前置處理失敗：${e.error}（這位沒有進手寫辨識，請人工審核，或關閉服務後重新處理）`);   // v17：寫出原因、說明不會進手寫辨識

  // 表單與簽名
  const s = e.summary;
  if (s) {
    // 放錯欄位的表單（只寫在 notes 裡）
    const misplaced = new Set((s.notes || []).map((n) => (String(n).match(/^「.+?」欄位上傳的檔案裡有(.+?)（放錯欄位/) || [])[1]).filter(Boolean).map(docOf));
    for (const [name, f] of Object.entries(s.forms || {})) {
      const d = SHORT_FORM[name] || f.title;
      // 版面被修改過、放錯欄位：欄位位置可能偏掉，看起來空白不一定真的沒簽 → 空白改標需人工核對，不判退件
      const blank = f.layoutWarning || misplaced.has(d) ? 'NEEDS_REVIEW' : 'RETURN';
      if (!f.found) { add('NEEDS_REVIEW', `${d}｜對不上範本`); continue; }
      if (f.layoutWarning) add('NEEDS_REVIEW', `${d}｜表單版面被修改過，欄位可能讀錯`);
      const ink = f.ink || {};
      if (name === 'consent' && ('p1s.scholar_signature' in ink || 'p1.assistant_signature' in ink)
        && !ink['p1s.scholar_signature'] && !ink['p1.assistant_signature']) add(blank, '型態同意書｜簽名欄空白');
      if (name === 'confidential') {
        if ('p2.signer_name_body' in ink && !ink['p2.signer_name_body']) add(blank, '保密同意書｜本文姓名欄空白');
        if ('p2.signer_signature' in ink && !ink['p2.signer_signature']) add(blank, '保密同意書｜簽章欄空白');
      }
    }
    // 提醒裡只留「放錯欄位」；轉正角度、版面吻合比例、錯誤訊息都只寫進執行紀錄.txt
    for (const n of s.notes || []) {
      const m = String(n).match(/^「(.+?)」欄位上傳的檔案裡有(.+?)（放錯欄位/);
      if (m) add('NEEDS_REVIEW', `${docOf(m[2])}｜放錯欄位`);
    }
  }
  out.sort((a, b) => LEVEL[b.result] - LEVEL[a.result]);
  return out;
}

const PAGE_LABEL = {
  PENDING: '等待辨識', RUNNING: '辨識中…', NO_ANOMALY_FOUND: '通過', NEEDS_MANUAL_REVIEW: '需人工核對',
  PROCESSING_FAILED: '前置處理失敗', HWR_FAILED: '辨識失敗', SKIPPED: '未辨識', RETURN: '退件',
};

// entry：prepRun.people 的一筆；state：強制狀態（PENDING / RUNNING）
function markOf(e, state) {
  let status = state, items = [];
  if (!state) {
    if (e.stopped) { status = 'SKIPPED'; items = [{ result: 'SKIPPED', text: e.stopped }]; }
    else {
      items = prepIssues(e);
      const has = (r) => items.some((i) => i.result === r);
      // 下載失敗、轉檔失敗：這位還是會送去辨識（prep.json 照樣寫出），所以先標「待辨識」，問題寫在懸浮卡，等辨識完再換成最後結果
      //   只有整位前置處理失敗（e.error，沒有 prep.json、不會再辨識）才標「處理失敗」
      // 「需人工核對」等級的問題不先下判斷：一樣標「待辨識」（合併後顯示「辨識中…」），問題改成「說明」寫在懸浮卡，等辨識完再換成最後結果
      status = has('RETURN') ? 'RETURN' : e.error ? 'PROCESSING_FAILED' : 'PENDING';
      if (status === 'PENDING') items = items.map((i) => (i.result === 'NEEDS_REVIEW' ? { ...i, result: 'INFO' } : i));
    }
  }
  const n = items.filter((i) => i.result !== 'SKIPPED').length;
  return {
    pointNo: String(e.pointNo), name: e.姓名, category: e.類別, status, items,
    short: PAGE_LABEL[status] + (n && !/PENDING|RUNNING/.test(status) ? `・${n} 項` : ''),
    cachedAt: e.reused ? e.reused.at : null,
    prepDone: !state && !e.stopped,   // 前置處理做完了（hwrlink.js 合併時用）
  };
}

const failMark = (f) => ({
  pointNo: String(f.pointNo), name: null, category: '', status: 'PROCESSING_FAILED', short: '前置處理失敗', prepDone: true,
  items: [{ result: 'ERROR', text: '頁面｜讀取失敗（這位沒有前置處理，也沒有進手寫辨識）' }],
});

// 從上次存的 prepRun 還原所有標示
const marksFromRun = (run) => [...(run.people || []).map((e) => markOf(e)), ...(run.failures || []).map(failMark)];

// 這次載入的插件版本代號：每次重新載入插件都不同（chrome.storage.session 會在重新載入時清空）
//   頁面上的標示程式和這個代號不同 → 是插件更新前注入的舊版 → 重新注入換成新版，不用手動重新整理頁面
async function eftBuild() {
  try {
    const { eftBuild: b } = await chrome.storage.session.get('eftBuild');
    if (b) return b;
    const nb = Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    await chrome.storage.session.set({ eftBuild: nb });
    return nb;
  } catch (e) { return 'v9'; }
}

// 把標示程式注入頁面（extra：另外要一起注入的檔案）
async function injectHL(tabId, extra = []) {
  const b = await eftBuild();
  await chrome.scripting.executeScript({ target: { tabId }, func: (v) => { self.__eftBuild = v; }, args: [b] });
  await chrome.scripting.executeScript({ target: { tabId }, files: ['highlight/matcher.js', 'highlight/notes.js', 'highlight/annotate.js', ...extra] });
}

// 送到頁面；頁面重新整理過（模組不在了）或頁面上是插件更新前的舊版，就重新注入
async function pushMarks(tabId, list, opts = {}) {
  const b = await eftBuild();
  const call = () => chrome.scripting.executeScript({
    target: { tabId },
    func: (l, o, v) => (self.__eftHL && self.__eftHL.build === v && self.__eftHL.alive && self.__eftHL.alive() ? self.__eftHL.apply(l, o) : false),
    args: [list, opts, b],
  });
  try {
    let [r] = await call();
    if (!r || !r.result) {
      await injectHL(tabId);
      [r] = await call();
    }
    return !!(r && r.result);
  } catch (e) {
    return false; // 使用者已離開該頁面等：標示失敗不影響前置處理
  }
}
