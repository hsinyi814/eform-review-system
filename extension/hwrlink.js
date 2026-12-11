// v9：把「前置處理的標示」和「手寫辨識（eform-hwr）的結果」合成一份頁面標示
//   背景執行頁（offscreen.html）、背景程式（background.js）共用
//   會被重複注入：包在函式裡，避免 const 重複宣告的錯誤
//
// 合併規則（以 hwr v8 為準）
//   1. hwr 已經有結果（通過／需人工核對／退件／處理失敗／未辨識）→ 用 hwr 的結果（舊批次的疑似異常一律當退件）
//   2. hwr 還沒有結果：
//      - 前置處理還沒做到這位（待辨識／辨識中）→ 用前置處理的狀態
//      - 前置處理已經看出確定的問題（缺件、簽名欄空白＝退件；高風險；整位處理失敗）→ 先顯示前置處理的結果，等 hwr 做完再換
//      - 其他（沒問題，或只是可能要人工核對，marks.js 已經標成待辨識）→ 顯示 hwr 的「待辨識」「辨識中…」，問題留在懸浮卡
(function () {
  // 只有純函式：每次注入都直接換成最新版（插件更新後不用重新整理頁面）
  const HWR_URL = self.EftCfg.HWR_URL;   // config.js 要先載入
  const LABEL = {
    PENDING: '等待辨識', RUNNING: '辨識中…', NO_ANOMALY_FOUND: '通過', NEEDS_MANUAL_REVIEW: '需人工核對',
    PROCESSING_FAILED: '前置處理失敗', HWR_FAILED: '辨識失敗', SKIPPED: '未辨識', RETURN: '退件',
  };
  const shortOf = (status, items) => {
    const n = (items || []).filter((i) => i.result !== 'SKIPPED').length;
    return LABEL[status] + (n && !/PENDING|RUNNING/.test(status) ? `・${n} 項` : '');
  };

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
      if (/檢查碼不對/.test(d)) return '身分證｜字號看不清楚（讀到的字號不像真的字號）';   // v19
      if (/不同/.test(d)) return '身分證｜字號和系統不同';
      if (/找不到身分證正面/.test(d)) return '身分證｜找不到身分證正面和字號（影像不清或只有背面）';   // v19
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

  // hwr /api/jobs/<jobId> 的 entries 一筆 → 頁面標示（沿用 hwr v8 marker-extension 的 marks.js）
  function markOfHwr(e) {
    const state = e.state === 'RUNNING' ? 'RUNNING' : (e.state === 'PENDING' || e.state === 'QUEUED') ? 'PENDING' : null;
    const st0 = e.ocr && e.ocr.overall_status === 'SUSPECTED_ANOMALY' ? 'RETURN' : e.ocr && e.ocr.overall_status;   // 舊批次的疑似異常 → 退件
    const status = state || (e.ocr ? (st0 === 'SKIPPED' ? 'SKIPPED' : st0) : e.skipped ? 'SKIPPED' : e.prepError ? 'PROCESSING_FAILED' : e.error ? 'HWR_FAILED' : 'PENDING');   // v17：前置處理失敗和辨識失敗分開
    const items = [];
    if (e.ocr && !state) {
      for (const c of e.ocr.checks || []) {
        if ((c.result === 'RETURN' || c.result === 'ANOMALY' || c.result === 'NEEDS_REVIEW') && c.rule !== '流水號') items.push({ result: c.result === 'ANOMALY' ? 'RETURN' : c.result, text: issueText(c) + (c.why ? `（${c.why}）` : '') });
      }
      const RANK = { RETURN: 0 };
      items.sort((a, b) => (RANK[a.result] ?? 2) - (RANK[b.result] ?? 2));
      if (e.ocr.overall_status === 'PROCESSING_FAILED' && !items.some((i) => i.result === 'RETURN')) {
        // v17：寫出是哪一份、為什麼前置處理失敗，並說明其他文件照常辨識
        const doc = (t) => (/保密/.test(t || '') ? '保密同意書' : '型態同意書');
        const bad = Object.values(e.ocr.forms || {}).filter((f) => f.uploaded && !f.found);
        const list = bad.length ? bad.map((f) => `${doc(f.title)}：前置處理失敗（${f.prepError || '對不上範本，版面不符或掃描品質差'}），這份沒有辨識；其他文件照常辨識`)
          : ['型態同意書／保密同意書：前置處理失敗（找不到簽名欄位），這份沒有辨識；其他文件照常辨識'];
        for (const t of list.reverse()) items.unshift({ result: 'ERROR', text: t });
      }
    }
    if (e.prepError && !state) items.push({ result: 'ERROR', text: '前置處理失敗：' + e.prepError + '（這位沒有進手寫辨識，請人工審核，或關閉服務後重新處理）' });
    if (e.error && !state) items.push({ result: 'ERROR', text: '辨識失敗：' + e.error + '（前置處理已完成，是手寫辨識出錯；可以在結果頁按「重新辨識」）' });
    if (e.skipped && !state) items.push({ result: 'SKIPPED', text: e.skipped });
    // 缺件已轉成退件項目；國科會計畫聘中國大陸人士 hwr v8 也有自己的規則 → 有結果時這兩種欄位提醒不重複列
    for (const w of e.欄位提醒 || []) if (!(e.ocr && /：缺件|高風險/.test(w))) items.push({ result: 'FIELD', text: w });
    const hover = !state ? (e.hover || null) : null;   // 2026-12-06：懸浮卡的手寫裁切圖（退件／需人工核對／處理失敗才有）；v19：整位前置處理失敗也有（附件整頁圖）
    return { pointNo: String(e.pointNo), name: e.姓名, category: e.類別, status, items, short: shortOf(status, items), final: !state, hover, prepDone: e.state !== 'PENDING',
      stopped: e.state === 'STOPPED' };   // 2026-12-07：按了終止處理，沒有辨識   // hwr 的 PENDING＝還沒有 prep.json（等待前置處理）
  }

  // prepList：前置處理的標示（marks.js）；view：hwr 的批次內容（沒開 hwr 時是 null）
  function merge(prepList, view) {
    const hw = new Map(((view && view.entries) || []).map((e) => [String(e.pointNo), markOfHwr(e)]));
    const out = [];
    const seen = new Set();
    for (const p of prepList || []) {
      seen.add(p.pointNo);
      const h = hw.get(p.pointNo);
      if (!h) { out.push(p); continue; }
      if (h.final && !p.prepDone && /^(PENDING|RUNNING)$/.test(p.status)) { out.push(p); continue; }   // 2026-12-06：這一批還沒前置處理到這位 → 不會已經有這一批的辨識結果
      if (h.final) { out.push({ ...h, name: h.name || p.name, category: h.category || p.category, cachedAt: p.cachedAt, stage: 'hwr', jobId: view.jobId }); continue; }
      if (!p.prepDone || p.status !== 'PENDING') { out.push(p); continue; }   // 還沒輪到／已終止／前置處理已看出問題：先顯示，等 hwr 做完再換
      out.push({ ...p, status: h.status, short: shortOf(h.status, p.items) });
    }
    // 沒有前置處理紀錄（例如在別台電腦做的）→ 只用 hwr 的結果
    if (!(prepList || []).length) for (const [no, h] of hw) if (!seen.has(no)) out.push(h.final ? { ...h, stage: 'hwr', jobId: view.jobId } : h);
    return out;
  }

  // 還有沒有人在等 hwr（已前置處理、還沒辨識完）
  const busy = (view) => !!view && ((!view.prepFinished && !view.stopped) || (view.entries || []).some((e) => e.state === 'QUEUED' || e.state === 'RUNNING'));
  const resultsUrl = (jobId, pointNo) => HWR_URL + '/' + (jobId ? '#' + encodeURIComponent(jobId) + (pointNo ? '/' + encodeURIComponent(pointNo) : '') : '');

  self.EftHwr = { HWR_URL, LABEL, markOfHwr, merge, busy, resultsUrl };
})();
