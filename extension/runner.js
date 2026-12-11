// runner：在看不到的背景頁（offscreen.html）中跑整批工作（v10 起不再開處理進度頁面）
//   背景頁只能用 chrome.runtime，所以讀頁面、下載附件、存檔、標示都請背景程式代做（offscreen.js 的 offApi）
//   擷取所有聘用人員 → 判斷類別 → 一鍵下載需核對的附件（另存到「下載」資料夾）
//   → 每個附件送到本機前置處理服務（轉 PDF）→ 每位人員送出「分析」（範本對齊、欄位裁切、有沒有簽）
//   手寫辨識不在這裡做：前置處理完成的案件，eform-hwr 服務會從資料夾自動接手
const { PREP_URL, HWR_URL, health } = EftCfg;   // config.js（offscreen.js 也用這三個）
// v9：背景頁每 3 秒向 hwr 取這一批的結果（offscreen.js），標示時和前置處理的結果合併（hwrlink.js）
self.HwrLive = self.HwrLive || { jobId: null, view: null, repush: null };
// 執行紀錄：不顯示在畫面上，存成那一批資料夾裡的「執行紀錄.txt」（offscreen.js 定時送給前置處理服務），給維護的人查問題用
self.RunLog = self.RunLog || { lines: [], onLine: null };
const log = (m) => { RunLog.lines.push(String(m)); if (RunLog.onLine) RunLog.onLine(); };
const safeName = (s) => String(s).replace(/[\\/:*?"<>|\x00-\x1f]/g, '_').replace(/\s+/g, ' ').trim().slice(0, 100) || 'file';

// 附件欄位代碼 → 前置處理的角色
const ROLE_OF = { RelationshipImage: 'consent', SecurityImage: 'confidential', IdentityCardImageOS: 'idCard', IdentityCardImage: 'arc' };
const ROLE_FIELD = { consent: '學習型態同意書', confidential: '保密同意書', idCard: '身份證影像檔', arc: '居留證' };
const ROLE_LABEL = { consent: '學習與勞僱型態同意書', confidential: '保密同意書', idCard: '身分證影像檔', arc: '居留證影像檔', other: '其他附件' };

// 從回應標頭取原始檔名；取不到就依檔案類型猜副檔名
function originalName(disposition, contentType) {
  let m = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(disposition || '');
  if (m) { try { return decodeURIComponent(m[1]); } catch {} }
  m = /filename\s*=\s*"?([^";]+)"?/i.exec(disposition || '');
  if (m) { try { return decodeURIComponent(escape(m[1])); } catch { return m[1]; } }
  const ext = {
    'application/pdf': '.pdf', 'image/jpeg': '.jpg', 'image/png': '.png',
    'application/msword': '.doc',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
  }[(contentType || '').split(';')[0].trim()] || '.bin';
  return 'file' + ext;
}

// 附件備份：交給前置處理服務另存到 桌面\eform-test\<path>（v11.2 起不再用 Chrome 下載到「下載」資料夾）
//   承辦人打開桌面就找得到；和前置處理資料夾一樣，超過保存天數（1 天）自動刪除
async function saveBackup(b64, path) {
  await post('/backup/save', { path, b64 });
}

const shortCat = (c) => ({
  '學習研究獎助生': '學習研究獎助生', '勞僱型臨時工': '臨時工', '勞僱型工讀生': '工讀生',
  '勞僱型兼任研究人員（校內外學生及外校人士）': '兼任研究人員_校內外',
  '勞僱型兼任研究人員（本校專任人員）': '兼任研究人員_本校專任',
}[c] || '無法判斷');

// 擷取階段就發現的欄位問題（類別規則檢查）
const fieldWarnings = (p) => (p.擷取資料 || []).filter((it) => /異常|人工|高風險/.test(it.狀態))
  .map((it) => `[${it.rule}] ${it.欄位}：${it.狀態}`);

// ---------- 本機服務 ----------
async function post(path, body, signal) {
  const res = await fetch(PREP_URL + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal });
  const r = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
  if (!r.ok) throw new Error(r.error || `HTTP ${res.status}`);
  return r;
}

// 在頁面中下載單一附件（沿用行政人員的登入狀態；模擬頁會改給內嵌檔或空白 PDF）
async function fetchInPage(tabId, url) {
  const r = await offApi('fetchFile', tabId, url);
  return (r && r.result) || { ok: false, error: (r && r.error) || '無回傳' };
}

// 這位人員要處理的附件：依類別規則要下載的（一鍵下載）＋ 要辨識的四種（同意書、保密同意書、身分證、居留證）
function filesOf(p) {
  const list = new Map();
  for (const f of p.需下載附件 || []) list.set(f.url, { 欄位: f.欄位, url: f.url, role: ROLE_OF[f.columnCode] || 'other', columnCode: f.columnCode, rule: true });
  const sys = p.系統欄位 || {};
  for (const [role, key] of Object.entries(ROLE_FIELD)) {
    if (role === 'arc' && !sys['國籍']) continue;          // 居留證只有非本國籍才需要
    const url = sys[key]?.url;
    if (url && !list.has(url)) list.set(url, { 欄位: ROLE_LABEL[role], url, role, rule: false });
    else if (url) list.get(url).role = role;
  }
  return [...list.values()];
}

async function runJob(tabId, doSave, doPrep, onUpdate, fresh = false) {
  const d = new Date(), pad = (n) => String(n).padStart(2, '0');   // 用本機時間當批次編號
  const stamp = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}-${pad(d.getMinutes())}-${pad(d.getSeconds())}`;
  const jobId = stamp.replace('T', '_');
  const root = stamp;                                  // 附件備份：桌面\eform-test\<執行時間>\…
  const run = { jobId, startedAt: new Date().toISOString(), people: [], failures: [], folder: doSave ? root : null };
  Object.assign(HwrLive, { jobId, view: null });

  try {
    // 0. 前置處理服務（v10：一鍵處理時才由啟動器開，開好需要幾秒；第一次會安裝套件，等比較久）
    if (doPrep) {
      let h = await health(PREP_URL);
      if (!h) {
        log('⏳ 等待前置處理服務啟動…');
        for (let i = 0; i < 90 && !h; i++) { await new Promise((r) => setTimeout(r, 2000)); h = await health(PREP_URL); }
      }
      if (!h) { log('❌ 前置處理服務沒有啟動（等了 3 分鐘），這次不執行'); return { error: 'prep-down' }; }
      log(`前置處理服務已連線（範本：${h.templates.map((t) => t.title).join('、')}；Word 轉檔：${h.wordConverter || '無'}）`);
      if (h) { run.prepVersion = h.version; run.canReuse = (h.features || []).includes('reuse'); }
      if (h && !run.canReuse) log('ℹ️ 前置處理服務是舊版，不支援沿用之前的結果（請更新 eform-prep-server 資料夾，按小視窗的「關閉服務」後再執行一次）');
    }
    run.prep = doPrep;

    // 1. 載入擷取程式並讀取所有聘用人員
    const ex = await offApi('extract', tabId);
    if (!ex || !ex.ok) { log('❌ 無法讀取此頁面：' + ((ex && ex.error) || '無回傳')); return { error: 'page', message: (ex && ex.error) || '' }; }
    const data = ex.result;
    if (!data || data.error) { log('❌ ' + (data ? data.error : '無回傳')); return { error: 'page', message: (data && data.error) || '' }; }

    if (data.isMock) log('🧪 模擬頁：附件改用內嵌測試檔或空白 PDF');
    log(`流程：${data.meta['流程名稱'] || '?'}／簽核點：${data.meta['簽核點名稱'] || '?'}`);
    log(`共 ${data.人數} 位聘用人員` + (data.failures.length ? `，${data.failures.length} 筆無法處理` : ''));
    for (const [cat, n] of Object.entries(data.類別統計)) log(`  • ${cat}：${n}`);
    for (const f of data.failures) log(`  ❌ 第 ${f.row} 列（${f.pointNo}）：${f.error}`);
    Object.assign(run, { meta: data.meta, isMock: data.isMock, failures: data.failures, pageUrl: data.url, total: data.people.length });

    // 批次簽核頁即時標示：全部先標「待處理」，輪到誰就改「處理中」，做完馬上換成結果
    const marks = new Map(data.people.map((p) => [String(p.pointNo), markOf({ pointNo: p.pointNo, 姓名: p.姓名, 類別: p.類別 }, 'PENDING')]));
    for (const f of data.failures) marks.set(String(f.pointNo), failMark(f));
    // 每次都帶上「執行中／已暫停／已終止」（終止後不會被改回執行中）：批次簽核頁重新整理後，面板一樣會顯示暫停／終止
    const pushAll = (opts) => pushMarks(tabId, EftHwr.merge([...marks.values()], HwrLive.view), Object.assign({ runState: /paused|stopped/.test(RunControl.state) ? RunControl.state : 'running' }, opts));
    HwrLive.repush = () => pushAll();     // hwr 有新結果時由 offscreen.js 呼叫
    HwrLive.prepMarks = () => [...marks.values()];
    if (!(await pushAll({ reset: true, finished: false, runState: 'running' }))) log('ℹ️ 無法在這個頁面上標示（沒有權限；本機 demo 頁請在擴充套件詳細資料開啟「允許存取檔案網址」），前置處理照常進行');
    if (!RunControl._hooked) {
      RunControl._hooked = true;
      RunControl.subscribe((st) => { if (st === 'paused' || st === 'running') pushMarks(tabId, [], { runState: st }); });
    }

    const reviewDate = new Date().toLocaleDateString('sv-SE');
    if (doPrep) {
      await post('/job/start', {
        jobId, meta: data.meta, pageUrl: data.url, isMock: data.isMock, reviewDate, failures: data.failures,
        people: data.people.map((p) => ({ pointNo: p.pointNo, 姓名: p.姓名, 類別: p.類別, 型態: p.型態, 身份別職稱: p.身份別職稱, 欄位提醒: fieldWarnings(p) })),
      });
      log(`🗂 批次編號 ${jobId}`);
      RunLog.jobId = jobId;   // 批次資料夾建好了，執行紀錄可以開始寫進去
    }

    // 2. 逐人（每一步之前檢查暫停／終止；每完成一人就存紀錄，終止後下次可接著做）
    const pruned = await ReviewCache.prune();
    if (pruned) log(`🧹 已刪除 ${pruned} 筆超過 ${KEEP_DAYS} 天的處理紀錄`);
    if (fresh) log('♻️ 這次忽略之前的處理紀錄，全部重新處理');
    RunControl.start();
    let reused = 0, current = null;
    const saveRun = () => chrome.storage.local.set({ prepRun: run });   // 每人完成就存，關掉分頁也不會全丟

    try {
      for (const p of data.people) {
        await RunControl.gate();
        current = p;
        const dir = `${root}/${shortCat(p.類別)}/${safeName(p.姓名)}_${p.pointNo}`;
        const ident = p.身分推定.value.join('/') + (p.身分推定.confirmed ? '' : '（推定）');
        log(`\n▸ ${p.姓名}（${p.pointNo}）｜${p.類別}｜${ident}`);
        marks.set(String(p.pointNo), markOf({ pointNo: p.pointNo, 姓名: p.姓名, 類別: p.類別 }, 'RUNNING'));
        await pushAll();
        const entry = { pointNo: p.pointNo, 姓名: p.姓名, 類別: p.類別, 型態: p.型態, 欄位提醒: fieldWarnings(p), files: [], summary: null, error: null };
        for (const w of entry.欄位提醒) log(`  ⚠️ ${issueText(w)}`);

        const sys = p.系統欄位 || {};
        const person = {
          name: p.姓名, hireType: p.型態 === '學習型' || p.型態 === '勞僱型' ? p.型態 : 'auto',
          serial: sys['經費流水號'] || '', personalNo: sys['身份證字號'] || '', nationality: sys['國籍'] || '',
          startDate: sys['僱用起日'] || sys['工時設定']?.periodStart || '',
          endDate: sys['僱用訖日'] || sys['工時設定']?.periodEnd || '',
          reviewDate, 類別: p.類別, 身份別職稱: p.身份別職稱, 型態: p.型態, 身分推定: p.身分推定, 欄位提醒: entry.欄位提醒,
        };

        // 2a. 下載這位的附件（先全部取得，才能判斷和上次是否相同）
        const got = [];
        for (const f of filesOf(p)) {
          if (!doSave && (!doPrep || f.role === 'other')) continue;
          await RunControl.gate();
          got.push({ f, r: await fetchInPage(tabId, f.url) });
        }

        // 2b. 附件和系統欄位都沒變 → 沿用上次的結果
        let fp = null, rec = null;
        if (doPrep) {
          const forPrep = got.filter(({ r }) => r.b64).map(({ f, r }) => ({ role: f.role, b64: r.b64 }));   // 送進服務的附件全部算進去
          fp = await fingerprint(forPrep, person, run.prepVersion);
          rec = fresh ? null : await ReviewCache.get(p.pointNo);
          if (rec && rec.fp !== fp) { log(`  🔄 附件或系統欄位和 ${fmtTime(rec.at)} 的紀錄不同，重新處理`); rec = null; }
        }
        if (rec && run.canReuse) {
          await RunControl.gate();
          try {
            const res = await post('/job/reuse', { jobId, pointNo: p.pointNo, fromJob: rec.jobId, person }, RunControl.signal());
            Object.assign(entry, { summary: res.summary, files: rec.files || [], reused: { at: rec.at, jobId: rec.jobId, folder: rec.folder } });
            reused++;
            log(`  📋 附件未變更，沿用 ${fmtTime(rec.at)}（批次 ${rec.jobId}）的前置處理結果，不重新轉檔、對齊`
              + (rec.folder ? `\n     附件備份在 桌面\\eform-test\\${String(rec.folder).replace(/^eform-test\//, '').replace(/\//g, '\\')}` : ''));
            for (const [, f] of Object.entries(res.summary.forms)) log(`  ${f.found ? '📐' : '❌'} ${f.title}：` + (f.found ? '對齊成功' : `對不上範本（${f.reason || ''}）`));
            await ReviewCache.put(p.pointNo, { ...rec, jobId, folder: rec.folder });   // 指向最新的批次，舊批次被刪掉也能接著用
          } catch (e) {
            if (RunControl.state === 'stopped') throw new StopError();
            log(`  ℹ️ 無法沿用上次的結果（${e.message || e}），改成重新處理`);
          } finally { RunControl.abort = null; }
        }

        if (!entry.reused) {
          // 2c. 另存到「下載」＋送前置處理（轉 PDF）
          for (const { f, r } of got) {
            await RunControl.gate();
            const fr = { 欄位: f.欄位, role: f.role, size: r.size, contentType: r.contentType };
            entry.files.push(fr);
            if (!r.b64) { fr.error = r.error || `HTTP ${r.status}`; log(`  ❌ ${f.欄位}：${fr.error}`); continue; }
            const orig = originalName(r.disposition, r.contentType);
            fr.originalName = orig;
            if (doSave && (f.rule || f.role !== 'other')) {
              let fileName = safeName(`${f.欄位}_${orig}`);
              if (/text\/html/i.test(r.contentType)) { fileName += '.html'; fr.warning = '回傳的是網頁，可能是登入逾時或無權限'; }
              try {   // 單一附件存檔失敗（檔名不合法、磁碟空間不足…）只記錄，不中斷整批
                await saveBackup(r.b64, `${dir}/${fileName}`);
                fr.savedAs = `${dir}/${fileName}`;
              } catch (e) { fr.warning = `附件備份失敗：${e.message || e}`; }
            }
            if (doPrep) {
              try {
                const res = await post('/job/file', { jobId, pointNo: p.pointNo, role: f.role, field: f.欄位, filename: orig, contentType: r.contentType, b64: r.b64 });
                Object.assign(fr, { kind: res.file.kindLabel, pages: res.file.pages, converted: res.file.converted, prepError: res.file.error });
              } catch (e) { fr.prepError = String(e.message || e); }
            }
            log(`  ${fr.prepError || fr.warning ? '⚠️' : '✅'} ${f.欄位}（${Math.max(1, Math.round((r.size || 0) / 1024))} KB）`
              + (fr.kind ? `｜${fr.kind}${fr.converted ? ' → PDF' : ''}，${fr.pages} 頁` : '')
              + (fr.prepError ? `｜${fr.prepError}` : '') + (fr.warning ? `｜${fr.warning}` : ''));
          }

          // 2d. 分析（範本對齊、欄位裁切、有沒有簽）
          if (doPrep) {
            await RunControl.gate();
            try {
              const res = await post('/job/person', { jobId, pointNo: p.pointNo, person }, RunControl.signal());
              entry.summary = res.summary;
              for (const [, f] of Object.entries(res.summary.forms)) {
                log(`  ${f.found ? '📐' : '❌'} ${f.title}：` + (f.found ? `對齊成功${f.rotation ? `（已轉正 ${f.rotation}°）` : ''}` : `對不上範本（${f.reason || ''}）`));
              }
              for (const n of res.summary.notes) log(`  ℹ️ ${n}`);
              // 附件都順利收到、分析成功才存紀錄（失敗的下次要重跑）
              if (!entry.files.some((x) => x.error || x.prepError)) {
                await ReviewCache.put(p.pointNo, { fp, jobId, folder: doSave ? dir : null, files: entry.files.map(({ savedAs, ...x }) => x) });
              }
            } catch (e) {
              if (RunControl.state === 'stopped') throw new StopError();
              entry.error = String(e.message || e);
              log('  ❌ 前置處理失敗：' + entry.error);
            } finally { RunControl.abort = null; }
          }
          if (doSave) {
            const u8 = new TextEncoder().encode(JSON.stringify(p, null, 2));
            let bin = ''; for (let i = 0; i < u8.length; i += 0x8000) bin += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000));
            try { await saveBackup(btoa(bin), `${dir}/fields.json`); }
            catch (e) { log(`  ⚠️ fields.json 另存失敗：${e.message || e}`); }
          }
        }

        run.people.push(entry);
        current = null;
        marks.set(String(p.pointNo), markOf(entry));
        await pushAll();
        if (onUpdate) onUpdate(run);
        await saveRun();
      }
    } catch (e) {
      if (!(e instanceof StopError)) throw e;
      // 終止：處理到一半的那位不算完成（沒有存紀錄，也沒有 prep.json，手寫辨識端不會去讀），其餘標成未處理
      const done = new Set(run.people.map((x) => x.pointNo));
      const left = data.people.filter((x) => !done.has(x.pointNo));
      log(`\n⏹ 已終止：完成 ${run.people.length} 位，剩 ${left.length} 位未處理`
        + (current ? `（${current.姓名} 處理到一半，下次會重新讀他的全部附件）` : ''));
      log('   下次在同一頁再執行一次：已完成且附件沒變的人會直接沿用這次的結果，只處理剩下的人');
      if (doPrep && current) { try { await post('/job/reset', { jobId, pointNo: current.pointNo }); } catch {} }
      for (const x of left) {
        marks.set(String(x.pointNo), markOf({ pointNo: x.pointNo, 姓名: x.姓名, 類別: x.類別, stopped: x === current ? '任務終止時處理到一半，下次執行會從這位重新開始' : '任務已終止，尚未處理' }));
        run.people.push({ pointNo: x.pointNo, 姓名: x.姓名, 類別: x.類別, 型態: x.型態, 欄位提醒: fieldWarnings(x), files: [], summary: null, error: null,
          stopped: x === current ? '任務終止時處理到一半，下次執行會從這位重新開始' : '任務已終止，尚未處理' });
      }
      run.stopped = true;
    }

    if (doPrep) {
      try {
        await post('/job/finish', run.stopped
          ? { jobId, stopped: true, done: run.people.filter((x) => !x.stopped).map((x) => x.pointNo), remaining: run.people.filter((x) => x.stopped).map((x) => x.pointNo) }
          : { jobId });
      } catch (e) { log('⚠️ 無法通知服務批次結束：' + (e.message || e)); }
    }
    run.finishedAt = new Date().toISOString();
    // v9：前置處理做完了，但 hwr 可能還在辨識 → 面板不顯示「完成」也不顯示暫停／終止（之後由 offscreen.js 接著更新）
    await pushAll({ finished: !(doPrep && EftHwr.busy(HwrLive.view)), runState: run.stopped ? 'stopped' : 'prepDone' });
    if (reused) log(`\n📋 共 ${reused} 位附件未變更，沿用之前的前置處理結果`);
    log(`\n${run.stopped ? '已終止。' : '完成。'}` + (doSave ? `附件備份在：桌面\\eform-test\\${root}\\` : '') + (doPrep ? `\n前置處理結果：批次 ${jobId}（手寫辨識服務會自動接手）` : ''));
    await saveRun();
    RunControl.set('idle');
    return run;
  } catch (e) {
    log('❌ 執行中斷：' + (e.message || e));
    RunControl.set('idle');
    return { error: 'crash', message: String(e.message || e), jobId };
  }
}
