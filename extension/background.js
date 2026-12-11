// 背景程式（v9 從 hwr v8 的 marker-extension 併進來）
//   - 替批次簽核頁上的標示程式向手寫辨識服務取結果（擴充套件有 host 權限，不受網頁 CORS 限制）
//   - 點姓名／面板按鈕：開結果頁（一律開在另一個分頁，而且只開一個，已經開著就切過去）
// v10
//   - 一鍵處理：叫本機啟動器（launcher）開三個服務 → 建立看不到的背景頁（offscreen.html）跑整批工作
//   - 替背景頁代做它不能做的事：讀頁面、下載附件、另存檔案、標示、存取儲存空間（offscreen-api.js 的 offApi）
//   - 小視窗的「關閉服務」：叫啟動器關掉三個服務
importScripts('config.js', 'hwrlink.js', 'extract.js', 'resume.js', 'marks.js');   // 共用設定；讀頁面與下載附件；標示
const HWR_URL = EftCfg.HWR_URL;

const lastJobId = async () => ((await chrome.storage.local.get('prepRun')).prepRun || {}).jobId || '';
const resultsUrl = EftHwr.resultsUrl;

const hwrUp = async () => !!(await EftCfg.health(HWR_URL));

// 開結果頁（active=false：在背景開，不切換畫面）
async function openResults(jobId, pointNo, active = true) {
  if (!(await hwrUp())) return { ok: false, error: '手寫辨識服務沒有啟動：請在批次簽核頁按「一鍵下載並前置處理」，會自動啟動服務' };
  const url = resultsUrl(jobId, pointNo);
  const [t] = await chrome.tabs.query({ url: HWR_URL + '/*' });
  if (t) {
    await chrome.tabs.update(t.id, Object.assign({ url }, active ? { active: true } : {}));
    if (active) await chrome.windows.update(t.windowId, { focused: true });
    return { ok: true, tabId: t.id, reused: true };
  }
  const n = await chrome.tabs.create({ url, active });
  return { ok: true, tabId: n.id, reused: false };
}


// 取這一批的辨識結果：知道批次編號就直接取；不知道（例如前置處理在別台電腦做的）就照網址找，找不到用最新一批
async function fetchView(jobId, url) {
  try {
    if (jobId) {
      const r = await fetch(`${HWR_URL}/api/jobs/${encodeURIComponent(jobId)}`, { cache: 'no-store' });
      if (r.ok) { const v = await r.json(); if (v.ok) return v; }
    }
    const v = await (await fetch(`${HWR_URL}/api/marks?url=${encodeURIComponent(url || '')}`, { cache: 'no-store' })).json();
    return v;
  } catch (e) {
    return { ok: false, error: '連不上手寫辨識服務（按「一鍵下載並前置處理」會自動啟動）', offline: true };
  }
}

// 2026-12-06：懸浮卡的手寫裁切圖 —— 頁面是 https，直接連 127.0.0.1 的圖會被 Chrome 擋或跳權限，改由背景程式取圖再轉成 data URL
const IMG_CACHE = new Map();
async function fetchCrop(jobId, pointNo, src) {
  const ok = (v) => /^[A-Za-z0-9_\-]+$/.test(String(v || ''));
  if (!ok(jobId) || !ok(pointNo) || !/^[\w\-./]+\.(png|jpe?g)$/i.test(src || '') || /(^|\/)\.\.(\/|$)/.test(src)) return { ok: false, error: '圖片路徑不正確' };
  const url = `${HWR_URL}/files/${encodeURIComponent(jobId)}/${encodeURIComponent(pointNo)}/${src.split('/').map(encodeURIComponent).join('/')}`;
  if (IMG_CACHE.has(url)) return { ok: true, data: IMG_CACHE.get(url) };
  try {
    const r = await fetch(url, { cache: 'no-store' });
    if (!r.ok) return { ok: false, error: '找不到圖片（' + r.status + '）' };
    const type = r.headers.get('content-type') || 'image/png';
    const bytes = new Uint8Array(await r.arrayBuffer());
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    const data = `data:${type};base64,${btoa(bin)}`;
    if (IMG_CACHE.size > 300) IMG_CACHE.clear();
    IMG_CACHE.set(url, data);
    return { ok: true, data };
  } catch (e) {
    return { ok: false, error: '連不上手寫辨識服務' };
  }
}

// ---------------- 本機啟動器（launcher\install_launcher.bat 登記的 Native Messaging 小程式） ----------------
const LAUNCHER = 'org.eform.review.launcher';
function native(action) {
  return new Promise((resolve) => {
    try {
      chrome.runtime.sendNativeMessage(LAUNCHER, { action }, (r) => {
        const e = chrome.runtime.lastError;
        if (e) resolve({ ok: false, error: e.message, notInstalled: /not found|not exist|forbidden|Specified native messaging host/i.test(e.message) });
        else resolve(r || { ok: false, error: '啟動器沒有回應' });
      });
    } catch (e) { resolve({ ok: false, error: String(e && e.message || e) }); }
  });
}

// 三個服務的狀態（模型服務的狀態由手寫辨識服務回報）
async function services() {
  const [p, h] = await Promise.all([EftCfg.health(EftCfg.PREP_URL), EftCfg.health(HWR_URL)]);
  const r = { prep: !!p, hwr: !!h, engine: !!(h && h.engineOk), failed: [] };
  if (!(r.prep && r.hwr && r.engine)) {   // 有服務沒開：問啟動器是「還在啟動」還是「啟動失敗」（沒裝啟動器就照舊顯示）
    const s = await native('status');
    if (s && s.ok && s.state) r.failed = ['prep', 'hwr', 'engine'].filter((k) => !r[k] && s.state[k] === 'failed');
  }
  return r;
}
const launchErrorOf = (r) => (r.notInstalled
  ? '無法自動啟動服務：這台電腦還沒有安裝啟動器（請先雙擊 eform 資料夾裡的「第一次安裝.bat」，只要一次）'
  : '服務啟動失敗（' + (r.error || '原因不明') + '）');

// ---------------- 背景頁（offscreen.html） ----------------
async function hasOffscreen() {
  const ctx = await chrome.runtime.getContexts({ contextTypes: ['OFFSCREEN_DOCUMENT'] });
  return ctx.length > 0;
}
async function ensureOffscreen() {
  if (await hasOffscreen()) return;
  await chrome.offscreen.createDocument({ url: 'offscreen.html', reasons: ['BLOBS'], justification: '在背景執行整批下載與前置處理（不另外開處理進度頁面）' });
}
const ask = (msg) => new Promise((r) => chrome.runtime.sendMessage(msg, (x) => r(chrome.runtime.lastError ? null : x)));
async function toOffscreen(msg) {
  for (let i = 0; i < 15; i++) {   // 背景頁剛建立時可能還沒準備好接收
    const r = await ask(msg);
    if (r) return r;
    await new Promise((ok) => setTimeout(ok, 200));
  }
  return null;
}
// 背景頁現在有沒有在跑前置處理（沒有背景頁 → 沒在跑）
const runState = async () => ((await hasOffscreen()) ? (await ask({ type: 'eft-state' })) : null) || { running: false, job: false };

// 一鍵處理：服務沒開的叫啟動器開（已經開著的不重複開），再交給背景頁
async function startRun(msg) {
  // 只有前置處理真的在跑才擋；已經終止或做完、只剩等辨識的上一批，會被這一次取代（背景頁的 off-run）
  const prev = await runState();
  if (prev.running) return { ok: false, error: '已經在執行中，請等這一批做完（或在批次簽核頁的面板按終止處理）' };
  if (prev.state === 'stopped') return { ok: false, error: '上一批正在終止，請等幾秒再按一次' };
  if (prev.preparing) return { ok: false, error: '還在準備中（等服務啟動、讀人員清單），請稍等再按' };
  const st = await services();
  let launchError = '';
  if (!(st.prep && st.hwr && st.engine)) {
    const r = await native('start');
    if (!r.ok) launchError = launchErrorOf(r);
  }
  if (!msg.onPage) return { ok: true, servicesOnly: true, launchError };   // 不在批次簽核頁：只啟動服務
  await ensureOffscreen();
  const r = await toOffscreen({ type: 'off-run', tabId: msg.tabId, fresh: !!msg.fresh, launchError, version: chrome.runtime.getManifest().version });
  return r ? Object.assign(r, { launchError }) : { ok: false, error: '背景執行沒有回應，請重新載入插件後再試一次' };
}

// 關閉服務：還在跑的話先終止（小視窗已經跟承辦人確認過）
async function stopServices() {
  const st = await runState();
  if (st.preparing) return { ok: false, error: '還在準備中（等服務啟動、讀人員清單），請稍等再按' };   // 背景還在等服務，這時強制結束會出錯
  if (st.running) {
    await ask({ type: 'eft-control', action: 'stop', from: '小視窗按了關閉服務' });
    // 等背景頁收尾（清掉處理到一半的那位、寫完執行紀錄）再關服務，最多等 10 秒
    for (let i = 0; i < 50 && /running|paused|stopped/.test((await runState()).state || ''); i++) await new Promise((ok) => setTimeout(ok, 200));
  }
  if (st.job) await ask({ type: 'off-quit' });
  const r = await native('stop');
  if (!r.ok) return { ok: false, error: r.notInstalled ? '這台電腦還沒有安裝啟動器，請直接關掉服務的視窗' : '關閉失敗（' + (r.error || '原因不明') + '）' };
  return r;
}

// 清除所有資料（小視窗的「清除所有資料」）：前置處理與辨識結果、桌面的附件備份、服務記錄（啟動器刪）＋插件的處理紀錄
//   前置處理正在跑時不能清；只剩辨識時，先停止追蹤再清
async function wipeAll() {
  const st = await runState();
  if (st.preparing) return { ok: false, error: '還在準備中（等服務啟動、讀人員清單），請稍等再按' };
  if (st.running || st.state === 'stopped') return { ok: false, error: '還在處理中，請等處理完或在批次簽核頁的面板按「終止處理」後再清除' };
  if (st.job) await ask({ type: 'off-quit' });
  const r = await native('wipe');
  const all = await chrome.storage.local.get(null);      // 插件的處理紀錄（保留「標籤」顯示方式的設定）
  const keys = Object.keys(all).filter((k) => k.startsWith('rc:') || k === 'prepRun');
  if (keys.length) await chrome.storage.local.remove(keys);
  if (!r.ok) {
    return { ok: false, error: r.notInstalled ? '這台電腦還沒有安裝啟動器，只清掉了插件的處理紀錄（請先執行 launcher\\install_launcher.bat）'
      : '清除失敗（' + (r.error || '原因不明') + '），插件的處理紀錄已清掉' };
  }
  return { ok: true, message: r.message || '已清除所有資料。' };
}

// 背景頁要代做的事
const OPS = {
  async extract(tabId) {
    await chrome.scripting.executeScript({ target: { tabId }, files: ['eform-batch-extractor.js'] });
    const [r] = await chrome.scripting.executeScript({ target: { tabId }, func: runExtract });
    return { ok: true, result: r && r.result };
  },
  async fetchFile(tabId, url) {
    const [r] = await chrome.scripting.executeScript({ target: { tabId }, func: fetchFile, args: [url, SETTINGS.maxFileMB * 1024 * 1024] });
    return { ok: true, result: r && r.result };
  },
  async pushMarks(tabId, list, opts) { return { ok: true, result: await pushMarks(tabId, list, opts) }; },
  async storage(area, method, arg) { return { ok: true, result: await chrome.storage[area][method](arg) }; },
};

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || !msg.type) return;
  const reply = (p) => { p.then(sendResponse, (e) => sendResponse({ ok: false, error: String(e && e.message || e) })); return true; };
  if (msg.type === 'off-api') return reply((async () => { const f = OPS[msg.op]; if (!f) throw new Error('未知的動作 ' + msg.op); return f(...(msg.args || [])); })());
  if (msg.type === 'off-done') { chrome.offscreen.closeDocument().catch(() => {}); return; }
  if (msg.type === 'eft-run') return reply(startRun(msg));
  if (msg.type === 'eft-services') return reply((async () => { const r = await runState(); return Object.assign(await services(), { running: r.running, state: r.state || 'idle', job: !!r.job, preparing: !!r.preparing }); })());
  if (msg.type === 'eft-stop-services') return reply(stopServices());
  if (msg.type === 'eft-wipe') return reply(wipeAll());
  if (msg.type === 'eft-fetch') return reply(fetchView(msg.jobId, msg.url));
  if (msg.type === 'eft-img') return reply(fetchCrop(msg.jobId, msg.pointNo, msg.src));
  if (msg.type === 'eft-results') return reply((async () => openResults(msg.jobId || await lastJobId(), msg.pointNo, msg.active !== false))());
  if (msg.type === 'eft-open') {   // 點姓名：有辨識結果 → 結果頁明細；還沒有 → 提示
    return reply((async () => (msg.stage === 'hwr' ? openResults(msg.jobId || await lastJobId(), msg.pointNo)
      : { ok: false, error: '這位還沒有辨識結果，辨識完成後再點一次' }))());
  }
});
