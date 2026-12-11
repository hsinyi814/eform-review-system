// popup：只負責「開始」。v10：整批工作在看不到的背景頁（offscreen.html）執行，按下後只會開結果頁
//   服務沒開的話，背景程式會叫本機啟動器先把三個服務開起來（附件一律另存到「下載」資料夾、一律前置處理與辨識）
const $ = (s) => document.querySelector(s);
const send = (msg) => new Promise((r) => chrome.runtime.sendMessage(msg, (x) => r(chrome.runtime.lastError ? { ok: false, error: chrome.runtime.lastError.message } : x)));
// 批次簽核頁（本機 demo 頁也算）
const isBatchPage = (url) => (url || '').startsWith(EftCfg.SITE_ORIGIN + EftCfg.SITE_PATH_PREFIX) || /^file:/i.test(url || '');

// 服務狀態：每 2 秒更新；有任何一個服務開著才顯示「關閉服務」
let SVC = null;
async function refresh() {
  SVC = await send({ type: 'eft-services' });
  const s = SVC || {};
  const n = [s.prep, s.hwr, s.engine].filter(Boolean).length;
  // 標題下方：服務狀態；按鈕下方：「關閉服務」，按下一鍵後換成「啟動中…」（兩個在同一個位置，不同時出現）
  // 背景的進度：準備中（等服務啟動、讀人員清單）→ 前置處理中 → 前置處理完成、辨識中（辨識完背景頁就結束）；前置處理做完不能寫「處理完成」
  const busy = s.state === 'paused' ? '｜已暫停' : s.running ? '｜前置處理中' : s.preparing ? '｜準備中' : s.job ? '｜前置處理完成，辨識中' : '';
  const NAME = { prep: '前置處理服務', hwr: '手寫辨識服務', engine: '模型服務' };
  const failed = (s.failed || []).map((k) => NAME[k]);
  $('#svcLine').textContent = (failed.length ? '服務狀態：🔴 ' + failed.join('、') + '無法啟動'
    : n === 3 ? '服務狀態：🟢 已啟動'
    : n === 0 ? '服務狀態：⚪ 未啟動（按下方按鈕會自動啟動）'
    : s.prep && s.hwr && !s.engine ? '服務狀態：🟡 啟動中（模型服務載入中）'
    : '服務狀態：🟡 部分啟動（按下方按鈕會把沒開的補開）') + busy;
  $('#stopSvc').hidden = n === 0 || !$('#starting').hidden;
}
refresh();
setInterval(refresh, 2000);

$('#run').addEventListener('click', async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const onPage = isBatchPage(tab && tab.url);
  $('#run').disabled = true;
  $('#msg').textContent = '';
  $('#starting').hidden = false;
  $('#stopSvc').hidden = true;
  const r = await send({ type: 'eft-run', tabId: tab.id, fresh: false, onPage });
  $('#run').disabled = false;
  $('#starting').hidden = true;
  refresh();
  if (!r || !r.ok) { $('#msg').textContent = (r && r.error) || '無法開始，請重新載入插件後再試一次'; return; }
  if (!onPage) { $('#msg').textContent = (r.launchError ? r.launchError + '。' : '服務啟動中。') + '請到批次簽核頁再按一次。'; return; }
  if (r.launchError) { $('#msg').textContent = r.launchError; return; }   // 留著小視窗讓承辦人看到
  window.close();
});

$('#view').addEventListener('click', async () => {
  const r = await send({ type: 'eft-results', active: true });
  if (!r || !r.ok) { $('#msg').textContent = (r && r.error) || '無法開啟結果頁'; return; }
  window.close();
});

// 關閉服務：3 秒內按兩次才關（關掉後結果頁會打不開；還在處理的話會中斷）
let stopArmed = 0;
$('#stopSvc').addEventListener('click', async () => {
  const b = $('#stopSvc');
  if (SVC && SVC.preparing) { $('#msg').textContent = '還在準備中（等服務啟動、讀人員清單），請稍等再按。'; return; }
  if (Date.now() - stopArmed > 3000) {
    stopArmed = Date.now();
    b.textContent = SVC && SVC.running ? '還在處理中，再按一次會中斷並關閉服務' : '再按一次確認關閉（關閉後結果頁會打不開）';
    setTimeout(() => { if (Date.now() - stopArmed >= 3000) b.textContent = '關閉服務'; }, 3100);
    return;
  }
  stopArmed = 0;
  b.textContent = '關閉中…';
  const r = await send({ type: 'eft-stop-services' });
  b.textContent = '關閉服務';
  $('#msg').textContent = r && r.ok ? '服務已關閉。' : (r && r.error) || '關閉失敗';
  refresh();
});

// 處理紀錄：中途終止或重跑時，附件沒變的人直接沿用之前的結果（小視窗不顯示上一次的狀態）
$('#clearCache').addEventListener('click', async () => {
  const n = await ReviewCache.clear();
  $('#msg').textContent = n ? `已清除 ${n} 筆處理紀錄，下次會全部重新處理。` : '目前沒有處理紀錄。';
});

// 清除所有資料：3 秒內按兩次才清（刪除後無法復原）
//   會刪：桌面 eform-test 的附件備份、前置處理與辨識結果（eform-data）、插件的處理紀錄、服務記錄；這一頁的標示也一起清掉
let wipeArmed = 0;
$('#wipe').addEventListener('click', async () => {
  const b = $('#wipe');
  if (SVC && SVC.preparing) { $('#msg').textContent = '還在準備中（等服務啟動、讀人員清單），請稍等再按。'; return; }
  if (SVC && SVC.running) { $('#msg').textContent = '還在處理中，請等處理完或在批次簽核頁的面板按「終止處理」後再清除。'; return; }
  if (Date.now() - wipeArmed > 3000) {
    wipeArmed = Date.now();
    b.textContent = SVC && SVC.job ? '辨識中，再按一次會中斷並清除' : '再按一次確認清除';
    $('#msg').textContent = '會刪除所有附件備份（桌面的 eform-test）、前置處理與辨識結果、處理紀錄和服務記錄，刪除後無法復原。';
    setTimeout(() => { if (Date.now() - wipeArmed >= 3000) b.textContent = '清除所有資料'; }, 3100);
    return;
  }
  wipeArmed = 0;
  b.textContent = '清除中…';
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const r = await send({ type: 'eft-wipe' });
  b.textContent = '清除所有資料';
  try {
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: () => { self.__eftUserCleared = true; return self.__eftHL ? self.__eftHL.clear() : false; } });
  } catch {}
  // 2026-12-07：清除成功明確寫「已完成清除所有資料」；有檔案正在使用沒刪掉才補一句
  const left = r && r.ok ? (String(r.message || '').match(/有 \d+ 個檔案正在使用中.*$/) || [''])[0] : '';
  $('#msg').textContent = r && r.ok ? '✅ 已完成清除所有資料。' + left : (r && r.error) || '清除失敗';
  refresh();
});

$('#unmark').addEventListener('click', async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  try {
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: () => { self.__eftUserCleared = true; return self.__eftHL ? self.__eftHL.clear() : false; } });
    $('#msg').textContent = '已清除此頁的標示。';
  } catch { $('#msg').textContent = '無法存取這個頁面。'; }
});
