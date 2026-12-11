// offscreen.js：看不到的背景頁（v10，取代處理進度頁面 run.html／run.js）
//   - 收到背景程式的「開始」→ 跑整批前置處理（runner.js）
//   - 每 3 秒檢查手寫辨識服務：有結果 → 在背景開結果頁；前置處理全部做完 → 切到結果頁
//   - 前置處理做完後，繼續把辨識結果合併到批次簽核頁的標示，辨識完就結束並請背景程式關掉這一頁
//   - 回應批次簽核頁面板的「暫停／繼續／終止」，以及「現在有沒有在跑」的詢問
//   - 執行紀錄存成那一批資料夾裡的「執行紀錄.txt」（不顯示在畫面上）

// 標示一律請背景程式代做（marks.js 的 pushMarks 在背景頁不能用 chrome.scripting）
pushMarks = async (tabId, list, opts = {}) => {
  const r = await offApi('pushMarks', tabId, list, opts);
  return !!(r && r.ok && r.result);
};

let JOB = null;        // 目前這一次：{ tabId, prepDone, run, resultsOpened, switched, launchError, notice, prepFinishAt }
let pollTimer = null;

// ---------------- 執行紀錄 → 執行紀錄.txt ----------------
let logTimer = null, logSent = 0, logBusy = false;
function scheduleFlush() { if (!logTimer) logTimer = setTimeout(() => { logTimer = null; flushLog(); }, 5000); }
async function flushLog() {
  if (logBusy || !RunLog.jobId || logSent >= RunLog.lines.length) return;
  logBusy = true;
  const upto = RunLog.lines.length;
  try {
    const res = await fetch(PREP_URL + '/job/log', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ jobId: RunLog.jobId, text: RunLog.lines.slice(logSent, upto).join('\n') + '\n' }),
    });
    if ((await res.json()).ok) logSent = upto;
  } catch {}
  logBusy = false;
}

// ---------------- 結果頁 ----------------
function openResults(active) {
  if (!HwrLive.jobId) return;
  chrome.runtime.sendMessage({ type: 'eft-results', jobId: HwrLive.jobId, active }, () => void chrome.runtime.lastError);
}

// ---------------- 面板上的提醒（服務沒開、啟動失敗） ----------------
async function setNotice(text) {
  if (!JOB || (JOB.notice === text && !text)) return;   // 有提醒就每次都推（頁面重新標示後才不會不見）
  JOB.notice = text;
  await pushMarks(JOB.tabId, [], { notice: text });
}

// 2026-12-07：請手寫辨識服務停止辨識這一批（批次簽核頁的「終止處理」）
async function stopHwr(jobId) {
  if (!jobId) return false;
  try {
    const r = await fetch(`${HWR_URL}/api/jobs/${encodeURIComponent(jobId)}/stop`, { method: 'POST' });
    const ok = !!(await r.json()).ok;
    log(ok ? '⏹ 已通知手寫辨識服務停止辨識這一批' : '⚠️ 手寫辨識服務找不到這一批（可能還沒建立），由前置處理服務的終止紀錄停止辨識');
    return ok;
  } catch (e) {
    log('⚠️ 無法通知手寫辨識服務停止（服務可能沒開）：' + (e.message || e));
    return false;
  }
}

// ---------------- 服務被關掉 → 服務結束（v17） ----------------
// 承辦人把模型程式、手寫辨識或前置處理的視窗關掉後：
//   按暫停／終止 → 先確認服務還在不在；不在就直接結束這一次，面板寫「○○已關閉，服務結束」，按鈕收起來
//   前置處理做完後，每 3 秒的檢查連續兩次發現服務不見了，也一樣直接結束（不再顯示「等待辨識」等 30 分鐘）
//   只算「這一次有看過它開著」的服務：還在啟動中的服務不會被誤判成關閉
async function deadService() {
  if (!JOB) return '';
  for (let i = 0; i < 2; i++) {   // 問兩次（隔 1.5 秒），避免模型剛好在忙、一次沒回應就誤判
    const [p, h] = await Promise.all([health(PREP_URL), health(HWR_URL)]);
    if (h) JOB.seenHwr = true;
    if (h && h.engineOk) JOB.seenEngine = true;
    const down = !h && JOB.seenHwr ? '手寫辨識服務'
      : h && !h.engineOk && JOB.seenEngine ? '模型服務'
      : !p && (JOB.prepDone || /running|paused/.test(RunControl.state)) ? '前置處理服務' : '';
    if (!down) return '';
    if (i === 0) await new Promise((ok) => setTimeout(ok, 1500));
    else return down;
  }
  return '';
}
async function endService(down) {
  if (!JOB || JOB.ended) return;
  const text = `${down}已關閉，服務結束`;
  log('⏹ ' + text);
  JOB.ended = true;
  JOB.notice = text;
  if (/running|paused/.test(RunControl.state)) RunControl.stop();
  if (JOB.run) JOB.run.stopped = true;
  if (down !== '手寫辨識服務') stopHwr(HwrLive.jobId);
  await pushMarks(JOB.tabId, [], { notice: text, runState: 'ended', finished: true });
  if (JOB.prepDone) finish();   // 前置處理還在收尾：等它停下來（start() 會看 JOB.ended）再結束
}

// ---------------- 每 3 秒檢查 hwr ----------------
async function poll() {
  clearTimeout(pollTimer);
  const me = JOB;
  if (!me) return;
  const h = await health(HWR_URL);
  let view = null;
  if (h && HwrLive.jobId) {
    try {
      const v = await (await fetch(`${HWR_URL}/api/jobs/${encodeURIComponent(HwrLive.jobId)}`, { cache: 'no-store' })).json();
      if (v.ok && v.jobId === HwrLive.jobId) view = v;   // 2026-12-06：等回應時已換成新的一批 → 上一批的結果不用
    } catch {}
  }
  if (JOB !== me) return;   // 等回應的時候換成了新的一批（或已經結束）：這一輪作廢
  if (JOB.ended) return;
  HwrLive.view = view;
  if (h) JOB.seenHwr = true;
  if (h && h.engineOk) JOB.seenEngine = true;
  // v17：前置處理做完後，手寫辨識或模型服務被關掉 → 連續兩次（約 6 秒）都沒有 → 服務結束
  const gone = (!h && JOB.seenHwr) ? '手寫辨識服務' : (h && !h.engineOk && JOB.seenEngine) ? '模型服務' : '';
  JOB.goneCount = gone ? (JOB.goneCount || 0) + 1 : 0;
  if (JOB.prepDone && gone) {   // 第一次沒看到先等下一輪確認（這一輪不更新標示，也不當作辨識完成）
    if (JOB.goneCount >= 2) return endService(gone);
    pollTimer = setTimeout(poll, 3000);
    return;
  }

  // 自動開結果頁：執行中 → 在背景開（不切換畫面）；前置處理全部做完 → 切過去（已開著就切過去，不會再開一個）
  if (h && view) {
    if (JOB.prepDone && !JOB.switched) { openResults(true); JOB.switched = JOB.resultsOpened = true; }
    else if (!JOB.resultsOpened) { openResults(false); JOB.resultsOpened = true; }
  }

  // 面板提醒：啟動器失敗 → 一開始就提醒；前置處理做完 1 分鐘了手寫辨識服務還是沒開 → 提醒
  const waited = JOB.prepDone && JOB.prepFinishAt && Date.now() - JOB.prepFinishAt > 60_000;
  await setNotice(h ? '' : JOB.launchError ? JOB.launchError
    : waited ? '手寫辨識服務沒有啟動，無法辨識文字' : '');

  // 批次簽核頁的標示：執行中由 runner 推；前置處理結束後由這裡接著推 hwr 的結果
  if (!JOB.prepDone && HwrLive.repush && view) HwrLive.repush();
  const run = JOB.run;
  if (JOB.prepDone && run) {
    await pushMarks(JOB.tabId, EftHwr.merge(marksFromRun(run), view),
      { finished: !!view && !EftHwr.busy(view), runState: run.stopped ? 'stopped' : 'prepDone', soft: true });   // soft：承辦人按了清除就不再標
  }

  if (JOB !== me) return;
  // 結束：辨識也做完了；或手寫辨識服務一直沒開（前置處理做完 30 分鐘後放棄）
  if (JOB.prepDone && ((h && view && !EftHwr.busy(view)) || Date.now() - JOB.prepFinishAt > 30 * 60_000)) return finish();
  pollTimer = setTimeout(poll, 3000);
}

async function finish() {
  clearTimeout(pollTimer);
  // v17：服務結束 → 前置處理停下來時頁面會被改成「已終止」，最後再推一次「服務結束」
  if (JOB && JOB.ended) await pushMarks(JOB.tabId, [], { notice: JOB.notice, runState: 'ended', finished: true });
  RunLog.onLine = null;
  await flushLog();
  JOB = null;
  chrome.runtime.sendMessage({ type: 'off-done' }, () => void chrome.runtime.lastError);   // 背景程式會關掉這一頁
}

// ---------------- 開始 ----------------
async function start({ tabId, fresh, launchError, version }) {
  if (version) self.__eftManifest = { version };
  JOB = { tabId, prepDone: false, run: null, resultsOpened: false, switched: false, launchError: launchError || '', notice: null, prepFinishAt: 0 };
  Object.assign(RunLog, { lines: [], jobId: null, onLine: scheduleFlush });
  logSent = 0;
  if (launchError) log('⚠️ ' + launchError);
  await pushMarks(tabId, [], { reset: true, runState: 'running', notice: '' });   // 先清掉上一次留在頁面上的標示和面板（已終止、執行中斷…）
  poll();
  const run = await runJob(tabId, true, true, null, !!fresh);
  JOB.prepDone = true;
  JOB.prepFinishAt = Date.now();
  if (JOB.ended) return finish();   // v17：按暫停／終止時發現服務已關閉，面板已經寫「服務結束」
  if (!run || run.error) {   // 中斷：依原因寫提醒，面板改成「執行中斷」並收起暫停／終止
    const e = (run && run.error) || 'crash', m = (run && run.message) || '';
    const text = e === 'prep-down' ? (JOB.launchError || '前置處理服務沒有啟動')
      : e === 'page' && /Cannot access|permission|file:/i.test(m) ? '沒有權限讀這個頁面：demo 頁要在擴充套件「詳細資料」開啟「允許存取檔案網址」，重新整理頁面後再按一次'
      : e === 'page' ? '讀不到批次簽核頁的人員清單，請重新整理頁面後再按一次'
      : '執行中斷（程式出錯）' + (m ? '：' + m : '') + `；完整紀錄在 eform-data\\jobs\\${run && run.jobId || ''}\\執行紀錄.txt`;
    JOB.notice = text;
    await pushMarks(JOB.tabId, [], { notice: text, runState: 'failed', finished: true });
    return finish();
  }
  JOB.run = run;
  await flushLog();
  poll();
}

// ---------------- 訊息 ----------------
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || !msg.type) return;
  if (msg.type === 'off-run') {
    if (/running|paused|stopped/.test(RunControl.state)) { sendResponse({ ok: false, error: '已經在執行中，請等這一批做完' }); return; }
    (async () => {
      if (JOB) {   // 上一批已經終止或做完、只剩等辨識：把上一批的紀錄寫完，停止追蹤，改做這一批
        clearTimeout(pollTimer);
        JOB = null;
        RunLog.onLine = null;
        await flushLog();
      }
      start(msg);
    })();
    sendResponse({ ok: true });
    return;
  }
  // 小視窗按了「關閉服務」：不用再等辨識，直接結束（不然 1 分鐘後會誤報「手寫辨識服務沒有啟動」）
  if (msg.type === 'off-quit') {
    sendResponse({ ok: true });
    (async () => { while (/running|paused|stopped/.test(RunControl.state) && JOB && !JOB.prepDone) await new Promise((r) => setTimeout(r, 200)); if (JOB) finish(); })();
    return;
  }
  // 現在有沒有在跑（小視窗「關閉服務」、批次簽核頁面板用）
  if (msg.type === 'eft-state') {
    // preparing：已經按了一鍵處理，但還在等前置處理服務啟動、讀人員清單（前置處理還沒開始，也還沒做完）
    sendResponse({ ok: true, running: /running|paused/.test(RunControl.state), state: RunControl.state, job: !!JOB,
      preparing: !!JOB && !JOB.prepDone && !/running|paused|stopped/.test(RunControl.state) });
    return;
  }
  // 批次簽核頁面板的「暫停處理／繼續處理／終止處理」
  if (msg.type === 'eft-control') {
    // v17：先確認服務還開著；被關掉了 → 直接服務結束，不再暫停／終止
    //   小視窗「關閉服務」自己會關服務，不用檢查
    if (JOB && !msg.from) {
      (async () => {
        const down = await deadService();
        if (down) { await endService(down); sendResponse({ ok: false, ended: true, error: `${down}已關閉，服務結束` }); return; }
        control(msg, sendResponse);
      })();
      return true;
    }
    control(msg, sendResponse);
    return;
  }
});

function control(msg, sendResponse) {
  // 2026-12-07：終止處理 → 前置處理和辨識一起停；前置處理做完、只剩辨識時也可以終止
  if (msg.action === 'stop' && JOB && JOB.prepDone && JOB.run && !/running|paused/.test(RunControl.state)) {
    log('⏹ 按了終止（辨識中，從批次簽核頁按的）');
    JOB.run.stopped = true;
    stopHwr(HwrLive.jobId).then(() => poll());
    sendResponse({ ok: true, state: 'stopped' });
    return;
  }
  if (!/running|paused/.test(RunControl.state)) { sendResponse({ ok: false, done: true }); return; }
  if (msg.action === 'pause') RunControl.pause();
  else if (msg.action === 'resume') { RunControl.resume(); log('▶ 繼續執行（從批次簽核頁按的）'); }
  else if (msg.action === 'stop') { log('⏹ 按了終止' + (msg.from ? `（${msg.from}）` : '（從批次簽核頁按的）')); RunControl.stop(); stopHwr(HwrLive.jobId); }
  sendResponse({ ok: true, state: RunControl.state });
}

RunControl.onChange = (s) => { if (s === 'paused') log('⏸ 已暫停（目前這一步做完後停住）'); };
