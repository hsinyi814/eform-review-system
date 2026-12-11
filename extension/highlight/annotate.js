// 在批次簽核頁（或 demo 頁）上即時標示審核進度與結果（v9：前置處理＋手寫辨識合併成一套）
//   狀態名稱、顏色、等級以 eform-hwr v8 為準；hwr 有結果就顯示 hwr 的判斷（合併規則見 hwrlink.js）
//   - 姓名 highlight（依結果上色）＋ 旁邊的懸浮標籤（排版沿用名單比對插件的 notes.js，自動避開文字）
//   - 滑鼠移到姓名上：顯示該員的退件／需人工核對項目
//   - 點姓名：切到結果分頁並展開該員明細
//   - 右上角小面板：進度、各結果人數（點人數可跳到下一位）
// 由 runner / popup 用 chrome.scripting 注入；需先注入 matcher.js、notes.js
//   插件更新（重新載入）後再注入：自動換成新版、清掉舊版畫的標示，不用手動重新整理頁面
//   self.__eftBuild：注入前由 marks.js 設定，每次重新載入插件都不同
(function () {
  const BUILD = self.__eftBuild || '';
  const prev = self.__eftHL;
  if (prev && prev.build === BUILD && prev.alive && prev.alive()) return;   // 同一版已經在這頁
  if (prev) { try { (prev.retire || prev.clear)(); } catch (e) {} }

  // 這一頁目前由哪一份標示程式負責：舊版（或另一份）看到不是自己就停手
  const TOKEN = Math.random().toString(36).slice(2);
  const ROOT = document.documentElement;
  ROOT.dataset.eftOwner = TOKEN;
  const mine = () => ROOT.dataset.eftOwner === TOKEN;

  // 清掉舊版留下的標示（包括 v9 更新前的版本：元素 id 不同）
  for (const id of ['eft-hl-style', 'eft-hl-layer', 'eft-hl-panel', 'eft-hl-card', 'eft-hl-toast', 'eft-style', 'eft-layer', 'eft-panel', 'eft-card', 'eft-toast']) {
    for (const e of document.querySelectorAll('#' + id)) e.remove();
  }
  for (const m of document.querySelectorAll('.eft-hl-mark')) {
    if (m.tagName === 'MARK') { const pa = m.parentNode; pa.replaceChild(document.createTextNode(m.textContent), m); pa.normalize(); }
    else { m.classList.remove('eft-hl-mark'); delete m.dataset.eftNo; delete m.dataset.status; delete m.dataset.note; }
  }
  for (const r of document.querySelectorAll('tr[data-eft-status]')) delete r.dataset.eftStatus;

  const LABEL = {
    PENDING: '等待辨識', RUNNING: '辨識中…', NO_ANOMALY_FOUND: '通過', NEEDS_MANUAL_REVIEW: '需人工核對',
    PROCESSING_FAILED: '前置處理失敗', HWR_FAILED: '辨識失敗', SKIPPED: '未辨識', RETURN: '退件',
    PREP_PENDING: '等待前置處理', PREP_RUNNING: '前置處理中…',
  };
  const ORDER = ['RETURN', 'PROCESSING_FAILED', 'HWR_FAILED', 'NEEDS_MANUAL_REVIEW', 'NO_ANOMALY_FOUND', 'SKIPPED', 'RUNNING', 'PENDING', 'PREP_RUNNING', 'PREP_PENDING'];
  // 2026-12-06：顯示用的階段（姓名顏色仍照 status）
  //   還沒前置處理（排隊）＝等待前置處理；前置處理做到這位＝前置處理中；前置處理做完、等辨識＝等待辨識；辨識服務正在做＝辨識中
  const stageOf = (d) => (d.status === 'PENDING' && !d.prepDone && d.stage !== 'hwr' ? 'PREP_PENDING'
    : d.status === 'RUNNING' && !d.prepDone && d.stage !== 'hwr' ? 'PREP_RUNNING' : d.status);
  const ITEM = { RETURN: '退件', ANOMALY: '退件', NEEDS_REVIEW: '需人工核對', FIELD: '欄位檢查', ERROR: '注意', SKIPPED: '未辨識', INFO: '說明' };
  const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEXTAREA', 'INPUT', 'SELECT', 'OPTION']);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  // 顏色和結果頁（eform-hwr 的 viewer.css）一致：[標籤文字, 標籤底色, 外框／線條, 姓名與整列的淡底色]
  const COLORS = {
    RETURN: ['#b42318', '#fde8e8', '#b42318', '#fde8e8'],   // 2026-12-03：疑似異常併入退件，用原本疑似異常的顏色
    PROCESSING_FAILED: ['#444', '#ececec', '#6b7280', '#ececec'], HWR_FAILED: ['#444', '#ececec', '#6b7280', '#ececec'], NEEDS_MANUAL_REVIEW: ['#8a5a00', '#fff4d6', '#d4a017', '#fff4d6'],
    NO_ANOMALY_FOUND: ['#1e7a3a', '#e6f4ea', '#2f9e58', '#e6f4ea'], SKIPPED: ['#444', '#ececec', '#9ca3af', '#ececec'],
    RUNNING: ['#1d4ed8', '#dbeafe', '#3b82f6', '#dbeafe'], PENDING: ['#6b7280', '#f1f3f5', '#adb5bd', '#f1f3f5'],
    PREP_RUNNING: ['#1d4ed8', '#dbeafe', '#3b82f6', '#dbeafe'], PREP_PENDING: ['#6b7280', '#f1f3f5', '#adb5bd', '#f1f3f5'],
  };
  const STYLE_TEXT = `
.eft-hl-mark{cursor:pointer;border-radius:3px;outline:2px solid var(--c);background:var(--tint)!important;color:#1a1a1a!important;padding:0 2px}
td.eft-hl-mark{outline-offset:-2px}
${Object.entries(COLORS).map(([k, [t, bg, c, tint]]) => `.eft-hl-mark[data-status="${k}"],#eft-layer .eft-hl-bubble.st-${k},#eft-layer .eft-hl-leader.st-${k},#eft-layer .eft-hl-dot.st-${k},#eft-panel .st-${k},#eft-card .st-${k}{--t:${t};--bg:${bg};--c:${c};--tint:${tint}}
#eft-layer .eft-seg.st-${k}{--t:${t};--bg:${bg};--c:${c}}
tr[data-eft-status="${k}"]>td{box-shadow:inset 0 0 0 9999px ${tint}88}
tr[data-eft-status="${k}"]>td:first-child{box-shadow:inset 4px 0 0 ${c},inset 0 0 0 9999px ${tint}88}`).join('\n')}
.eft-hl-mark[data-status="RUNNING"]{animation:eft-pulse 1s ease-in-out infinite alternate}
@keyframes eft-pulse{from{outline-color:#1971c2}to{outline-color:#a5d8ff}}
.eft-hl-mark.eft-flash{animation:eft-flash .5s ease-in-out 4 alternate}
@keyframes eft-flash{to{outline-width:5px;outline-offset:2px}}
#eft-layer{position:absolute;left:0;top:0;width:0;height:0;z-index:2147483646;pointer-events:none}
#eft-layer .eft-hl-bubble,#eft-layer .eft-hl-leader,#eft-layer .eft-hl-dot{position:absolute;display:none;box-sizing:border-box;margin:0;--c:#c92a2a}
#eft-layer .eft-hl-bubble{width:max-content;max-width:14em;background:var(--bg);color:var(--t);border:1px solid var(--c);font:600 12px/1.35 system-ui,"Microsoft JhengHei",sans-serif;letter-spacing:normal;text-align:left;padding:2px 7px;border-radius:4px;white-space:normal;box-shadow:0 2px 6px rgba(0,0,0,.25)}
#eft-layer[data-mode="measure"] .eft-hl-bubble{display:block;visibility:hidden;left:0;top:0}
#eft-layer[data-mode="always"] .eft-hl-bubble.fits,#eft-layer[data-mode="always"] .eft-hl-leader.fits,#eft-layer[data-mode="always"] .eft-hl-dot,#eft-layer .eft-hl-bubble.show,#eft-layer .eft-hl-leader.show{display:block}
#eft-layer .eft-hl-bubble.show{z-index:1}
#eft-layer .eft-hl-bubble::before{content:"";position:absolute;border:5px solid transparent}
#eft-layer .eft-hl-bubble.pos-top::before{top:100%;left:var(--ax);margin-left:-5px;border-top-color:var(--c);border-bottom-width:0}
#eft-layer .eft-hl-bubble.pos-bottom::before{bottom:100%;left:var(--ax);margin-left:-5px;border-bottom-color:var(--c);border-top-width:0}
#eft-layer .eft-hl-bubble.pos-right::before{right:100%;top:var(--ay);margin-top:-5px;border-right-color:var(--c);border-left-width:0}
#eft-layer .eft-hl-bubble.pos-left::before{left:100%;top:var(--ay);margin-top:-5px;border-left-color:var(--c);border-right-width:0}
#eft-layer .eft-hl-bubble.pos-far::before{display:none}
#eft-layer .eft-hl-leader{height:0;border-top:1.5px dashed var(--c);transform-origin:0 0}
#eft-layer .eft-hl-dot{width:10px;height:10px;border-radius:50%;background:var(--c);border:2px solid #fff;box-shadow:0 1px 3px rgba(0,0,0,.35)}
#eft-card,#eft-panel,#eft-toast{position:fixed;z-index:2147483647;font:13px/1.5 system-ui,"Microsoft JhengHei",sans-serif;color:#1f2328;background:#fff;border:1px solid #d0d7de;border-radius:10px;box-shadow:0 8px 24px rgba(0,0,0,.18);text-align:left}
#eft-card{pointer-events:auto;max-width:380px;padding:10px 12px;display:none;overflow-y:auto;overscroll-behavior:contain;box-sizing:border-box}
#eft-card h4{margin:0 0 4px;font-size:14.5px}
#eft-card ul{margin:6px 0 4px;padding-left:18px}
#eft-card li{margin:1px 0}
#eft-card .muted,#eft-panel .muted{color:#6e7781;font-size:12px}
#eft-panel .notice{color:#b42318;font-weight:600;font-size:12.5px;margin:2px 0 4px}
#eft-panel .keep{color:#b42318;font-size:12px;margin:2px 0}
.eft-pill{display:inline-block;border-radius:999px;padding:0 8px;font-size:12px;font-weight:600;color:var(--t);background:var(--bg);white-space:nowrap}
#eft-card.has-crops{max-width:460px}
#eft-card .crops{margin:6px 0 2px;border-top:1px solid #eaeef2;padding-top:6px}
#eft-card .sys{font-size:12px;color:#1f2328;margin-bottom:4px}
#eft-card .crop{margin:5px 0}
#eft-card .crop .lb{font-size:12px;color:#57606a}
#eft-card .crop img{display:block;max-width:100%;max-height:140px;min-height:24px;border:1px solid #d0d7de;border-radius:4px;background:#fafafa;margin-top:2px;cursor:zoom-in}
#eft-card .crop.page img{max-height:300px}
#eft-card .crop img.big{max-height:none;cursor:zoom-out}
#eft-zoom{position:fixed;inset:0;z-index:2147483647;background:rgba(15,18,22,.78);display:none;flex-direction:column;font:13px/1.5 system-ui,"Microsoft JhengHei",sans-serif}
#eft-zoom .bar{display:flex;align-items:center;gap:6px;padding:8px 12px;background:#fff;border-bottom:1px solid #d0d7de;color:#1f2328}
#eft-zoom .bar .cap{flex:1;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#eft-zoom .bar button{font:inherit;padding:2px 10px;border:1px solid #d0d7de;border-radius:6px;background:#f6f8fa;cursor:pointer}
#eft-zoom .bar .pct{min-width:48px;text-align:center;color:#57606a}
#eft-zoom .view{flex:1;overflow:auto;text-align:center;padding:12px}
#eft-zoom .view img{display:inline-block;max-width:none;max-height:none;background:#fff;box-shadow:0 4px 18px rgba(0,0,0,.35);cursor:zoom-in}
#eft-card .crop .err{font-size:12px;color:#b42318}
#eft-card .hint{font-size:11.5px;color:#8c959f;margin-top:4px}
#eft-card .it-RETURN,#eft-card .it-ANOMALY{color:#b42318;font-weight:700}#eft-card .it-NEEDS_REVIEW{color:#8a5a00}#eft-card .it-ERROR{color:#444}#eft-card .it-INFO{color:#57606a}
#eft-panel{top:12px;right:12px;padding:8px 10px;min-width:230px}
#eft-panel .hd{display:flex;align-items:center;gap:6px;font-weight:700}
#eft-panel .hd span{flex:1}
#eft-panel button{font:12px system-ui,"Microsoft JhengHei",sans-serif;border:1px solid #d0d7de;background:#f6f8fa;border-radius:6px;padding:2px 7px;cursor:pointer}
#eft-panel .bar{height:5px;background:#eaeef2;border-radius:3px;margin:6px 0;overflow:hidden}
#eft-panel .bar i{display:block;height:100%;background:#1971c2;transition:width .3s}
#eft-panel .cnt{display:flex;flex-wrap:wrap;gap:4px;margin:4px 0 6px}
#eft-panel .cnt .eft-pill{cursor:pointer}
#eft-panel .ft{display:flex;gap:4px;flex-wrap:wrap}
#eft-panel button.stop{color:#b42318;border-color:#f1b5b0;background:#fff5f4}
#eft-panel.min .bd{display:none}
#eft-toast{left:50%;bottom:24px;transform:translateX(-50%);padding:8px 14px;display:none}
`;

  const people = new Map(); // pointNo → { pointNo, name, category, status, short, items }
  let noteMode = 'always';  // always：一直顯示標籤；hover：只在滑鼠移上去時顯示懸浮卡（不畫小標籤）
  // 記住承辦人選的模式（存在插件裡，換頁、重新整理、下次執行都沿用）
  try {
    chrome.storage.local.get('eftNoteMode', (r) => {
      if (chrome.runtime.lastError || !r || !/^(always|hover)$/.test(r.eftNoteMode || '') || r.eftNoteMode === noteMode) return;
      noteMode = r.eftNoteMode;
      if (mine() && people.size) { renderPanel(); scheduleLayout(0); }
    });
  } catch (e) {}
  const saveMode = () => { try { chrome.storage.local.set({ eftNoteMode: noteMode }); } catch (e) {} };
  let finished = false, runState = null;   // runState：running / paused / stopped / prepDone / ended（v17：服務被關掉）（由背景執行的那一頁推過來；只有 running、paused 時顯示暫停／終止）
  let notice = '';                          // 面板上的紅字提醒（服務沒開、啟動失敗）
  let observer = null;

  // 標籤層、懸浮卡、面板都放在 <body> 外，不影響頁面排版，也不會被頁面的 MutationObserver 誤判
  function ensureStyle() {
    if (document.getElementById('eft-style')) return;
    const s = document.createElement('style');
    s.id = 'eft-style';
    s.textContent = STYLE_TEXT;
    document.documentElement.appendChild(s);
  }
  function el(id, tag = 'div') {
    let e = document.getElementById(id);
    if (!e) { e = document.createElement(tag); e.id = id; document.documentElement.appendChild(e); }
    return e;
  }

  // ---------- 找列、包姓名 ----------
  const sel = (no) => `.eft-hl-mark[data-eft-no="${CSS.escape(String(no))}"]`;
  function findRow(no) {
    return document.getElementById('tr' + no)
      || document.querySelector(`input[type="checkbox"][value="${CSS.escape(String(no))}"]`)?.closest('tr') || null;
  }

  function wrapName(root, name, no, firstOnly) {
    const m = NameMatcher.buildMatcher(new Map([[name, '']]));
    if (!m) return [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: (n) => {
        const p = n.parentElement;
        if (!p || !n.nodeValue.trim() || SKIP_TAGS.has(p.tagName) || p.isContentEditable || p.closest('.eft-hl-mark')) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    const out = [];
    for (const node of nodes) {
      const text = node.nodeValue;
      m.re.lastIndex = 0;
      let hit, last = 0;
      const frag = document.createDocumentFragment();
      while ((hit = m.re.exec(text))) {
        if (hit.index > last) frag.appendChild(document.createTextNode(text.slice(last, hit.index)));
        const mark = document.createElement('mark');
        mark.className = 'eft-hl-mark';
        mark.dataset.eftNo = no;
        mark.textContent = hit[0];
        frag.appendChild(mark);
        out.push(mark);
        last = hit.index + hit[0].length;
        if (firstOnly) break;
      }
      if (!out.length || last === 0) continue;
      if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
      node.parentNode.replaceChild(frag, node);
      if (firstOnly) break;
    }
    return out;
  }

  function ensureMarks(d) {
    let ms = [...document.querySelectorAll(sel(d.pointNo))];
    if (ms.length) return ms;
    const row = findRow(d.pointNo);
    if (row) {
      if (d.name) ms = wrapName(row, d.name, d.pointNo, true);
      if (!ms.length) { // 讀不到姓名（例如頁面讀取失敗的列）→ 標在該列第一個有字的格子
        const td = [...row.cells].find((c) => c.textContent.trim());
        if (td) { td.classList.add('eft-hl-mark'); td.dataset.eftNo = d.pointNo; ms = [td]; }
      }
    } else if (d.name && document.body) {
      ms = wrapName(document.body, d.name, d.pointNo, false); // 不是批次簽核頁：依姓名在整頁比對（名單比對插件的做法）
    }
    return ms;
  }

  // 結果沒變時不重畫標籤（辨識中每 3 秒更新一次，重畫會讓滑鼠停著的標籤閃掉）
  let lastSig = '';
  // 「標籤：一直顯示」只畫這兩種的小標籤；其他狀態（退件、處理失敗、待辨識、通過…）看姓名顏色，滑鼠移上去看懸浮卡
  //   2026-12-03：疑似異常併入退件 → 原本放標籤的疑似異常現在是退件，改成退件、需人工核對放標籤
  const ALWAYS_NOTE = new Set(['NEEDS_MANUAL_REVIEW', 'RETURN']);
  //   2026-12-03：拿掉「和上次結果比對」，標籤只寫這一次的結果
  function noteOf(d) {
    return ALWAYS_NOTE.has(d.status) ? d.short : null;
  }
  function paintAll(force) {
    if (!document.body || !mine()) return;
    if (observer) observer.disconnect();
    let sig = noteMode;
    for (const d of people.values()) {
      const ms = ensureMarks(d);
      for (const m of ms) {
        m.dataset.status = d.status;
        const note = noteOf(d);
        if (note) m.dataset.note = note; else delete m.dataset.note;
      }
      sig += `|${d.pointNo}:${d.status}:${d.short}:${ms.length}`;
      const row = findRow(d.pointNo);
      if (row) row.dataset.eftStatus = d.status;
    }
    watch();
    renderPanel();
    if (force || sig !== lastSig) { lastSig = sig; scheduleLayout(); }
  }

  // 頁面自己重畫表格（例如 demo 頁「重新產生」）時，重新標示
  function watch() {
    if (!document.body) return;
    observer = observer || new MutationObserver(() => { clearTimeout(watch.t); watch.t = setTimeout(() => paintAll(true), 300); });
    observer.observe(document.body, { childList: true, subtree: true });
  }

  // ---------- 懸浮標籤排版（notes.js）----------
  let layoutTimer = null;
  function scheduleLayout(delay = 120) {
    clearTimeout(layoutTimer);
    // 「滑鼠移上才顯示」：不畫小標籤，滑鼠移到姓名上只出現懸浮卡
    layoutTimer = setTimeout(() => { if (mine()) EftNotes.layout(people.size && noteMode === 'always' ? 'always' : 'off'); }, delay);
  }
  let watchingLayout = false, resizeObs = null;
  const onResize = () => scheduleLayout();
  function onScroll(e) {
    if (!mine() || e.target === document) return; // 整頁捲動不用重排（標籤層跟著頁面捲動）
    if (e.target && e.target.id === 'eft-card') return;   // 2026-12-06：在懸浮卡裡往下捲，不收起
    EftNotes.hide();
    scheduleLayout(150);
  }
  function watchLayout() {
    if (watchingLayout || !document.body) return;
    watchingLayout = true;
    resizeObs = new ResizeObserver(() => scheduleLayout());
    resizeObs.observe(document.body);
    addEventListener('resize', onResize);
    document.addEventListener('scroll', onScroll, true);
  }

  // ---------- 滑鼠移到姓名：懸浮卡 ----------
  const pill = (st) => `<span class="eft-pill st-${esc(st)}">${esc(LABEL[st] || st)}</span>`;
  // 2026-12-06：還在等的人（等待前置處理／前置處理中／等待辨識／辨識中），下載失敗、轉檔失敗這類項目只當「說明」，不寫「處理失敗」
  const waiting = (d) => /^(PENDING|RUNNING)$/.test(d.status);
  const itemCls = (it, d) => (it.result === 'ERROR' && waiting(d) ? 'INFO' : it.result);
  const itemLi = (it) => `<li class="it-${esc(it.result)}"><b>${esc(ITEM[it.result] || it.result)}</b>｜${esc(it.text)}</li>`;
  function cardHtml(d) {
    const items = d.items || [];
    const list = items.length
      ? `<ul>${items.map((it) => { const c = itemCls(it, d); return `<li class="it-${esc(c)}"><b>${esc(ITEM[c] || c)}</b>｜${esc(it.text)}</li>`; }).join('')}</ul>`
      : `<div class="muted" style="margin:6px 0">${{ NO_ANOMALY_FOUND: '所有規則皆通過', PREP_PENDING: '排隊中，等待前置處理', PREP_RUNNING: '前置處理中（下載附件、對齊表單）…', PENDING: '前置處理完成，等待辨識', RUNNING: '辨識文字中…' }[stageOf(d)] || '—'}</div>`;
    return `<h4>${esc(d.name || '（讀不到姓名）')} ${pill(stageOf(d))}</h4>
      <div class="muted">${esc(d.pointNo)}${d.category ? '｜' + esc(d.category) : ''}</div>${list}
      ${d.cachedAt ? `<div class="muted">附件沒有更動，沿用 ${esc(new Date(d.cachedAt).toLocaleString())} 的檢查結果</div>` : ''}
${cropsHtml(d)}
      <div class="muted">${d.stage === 'hwr' && !/PENDING|RUNNING|SKIPPED/.test(d.status) ? '點姓名：開啟結果頁的完整明細' : ''}</div>`;
  }
  // 2026-12-06：退件／需人工核對的人 → 手寫裁切圖，旁邊附系統資料，不用點進結果頁就能對
  // v17：系統資料只留姓名、系統起訖日、經費流水號；只放辨識有問題的欄位截圖（含流水號），每張只寫來源文件，不寫辨識文字
  function cropsHtml(d) {
    const h = d.hover;
    if (!h || !(h.crops || []).length || !d.jobId) {
      // 2026-12-06：沒有截圖時說明原因，不讓人以為壞掉
      if (!/^(RETURN|NEEDS_MANUAL_REVIEW|PROCESSING_FAILED|HWR_FAILED)$/.test(d.status)) return '';
      return `<div class="hint">${d.stage === 'hwr' ? '沒有需要核對的截圖（問題不在手寫欄位，或附件未附、轉不出圖）' : '辨識完成後會顯示有問題的手寫截圖'}</div>`;
    }
    const sys = [`系統姓名「${esc(h.name || '—')}」`, h.period ? `系統起訖 ${esc(h.period)}` : '', h.serial ? `經費流水號 ${esc(h.serial)}` : ''].filter(Boolean).join('｜');
    return `<div class="crops"><div class="sys">${sys}</div>${h.crops.map((c, i) => `<div class="crop${c.kind === 'page' ? ' page' : ''}">
        <div class="lb">${esc(String(c.label || '').replace(/^學習與勞僱型態同意書/, '型態同意書'))}</div>
        <img alt="" data-eft-crop="${i}"></div>`).join('')}
      <div class="hint">${h.crops.some((c) => c.kind === 'page') ? '點整頁圖會開大的檢視框（可以放大縮小，按 Esc 關閉）；' : ''}點截圖可以放大／縮小；滑鼠可以移進這個框裡往下捲</div></div>`;
  }
  const cropCache = new Map();
  // 2026-12-06：圖片取不到時寫出原因（原本只放在 alt，畫面上看起來像沒有圖）
  function failImg(img, why) {
    if (!img.isConnected) return;
    const t = document.createElement('div');
    t.className = 'err';
    t.textContent = '（截圖載入失敗：' + (why || '辨識服務沒有開啟或已關閉，請按一鍵處理重新啟動服務') + '）';
    img.replaceWith(t);
  }
  function fillCrops(card, d, m) {
    const h = d.hover;
    if (!h) return;
    for (const img of card.querySelectorAll('img[data-eft-crop]')) {
      const c = h.crops[+img.dataset.eftCrop];
      if (!c) continue;
      const key = `${d.jobId}/${d.pointNo}/${c.src}`;
      const put = (data) => {
        if (!data || !img.isConnected) return;
        img.onload = () => { if (cardFor === m) placeCard(card, m); };
        img.src = data;
      };
      if (cropCache.has(key)) { put(cropCache.get(key)); continue; }
      try {
        chrome.runtime.sendMessage({ type: 'eft-img', jobId: d.jobId, pointNo: d.pointNo, src: c.src }, (r) => {
          if (chrome.runtime.lastError || !r || !r.ok) { failImg(img); return; }   // 失敗的不記住：下次移上來會再取一次
          cropCache.set(key, r.data);
          put(r.data);
        });
      } catch (e) { failImg(img, '插件已更新，請重新整理頁面'); }
    }
  }
  let cardFor = null;
  function placeCard(card, m) {
    const r = m.getBoundingClientRect();
    const below = innerHeight - r.bottom - 16, above = r.top - 16;
    card.style.maxHeight = 'none';
    const cw = card.offsetWidth, full = card.scrollHeight;
    // 2026-12-07：優先放在姓名右邊 —— 姓名是同一欄上下排的，框放在下面的話，滑鼠往下移會先碰到下一位的姓名，框就換人、跑掉
    if (r.right + 12 + cw <= innerWidth - 8) {
      const hh = Math.min(full, innerHeight - 16);
      card.style.maxHeight = hh + 'px';
      card.style.left = (r.right + 12) + 'px';
      card.style.top = Math.max(8, Math.min(r.top - 12, innerHeight - hh - 8)) + 'px';
      return;
    }
    let y, h;
    if (full <= below || below >= above) { h = Math.min(full, Math.max(below, 120)); y = r.bottom + 8; }
    else { h = Math.min(full, above); y = r.top - 8 - h; }
    card.style.maxHeight = h + 'px';
    const x = Math.max(8, Math.min(r.left, innerWidth - cw - 8));
    card.style.left = x + 'px';
    card.style.top = Math.max(8, Math.min(y, innerHeight - h - 8)) + 'px';
  }
  let hideTimer = null;
  function showCard(m) {
    const d = people.get(m.dataset.eftNo);
    if (!d) return;
    clearTimeout(hideTimer);
    const card = el('eft-card');
    const sig = `${d.pointNo}|${d.status}|${d.short}|${d.prepDone}|${d.stage}|${(d.items || []).length}|${d.hover ? 1 : 0}`;
    if (cardFor === m && card.style.display === 'block' && card.dataset.sig === sig) return;   // 同一位、內容沒變：不重畫（不會把捲動位置、放大的圖片洗掉）
    card.dataset.sig = sig;
    if (!card.dataset.eftBound) {
      card.dataset.eftBound = '1';
      card.addEventListener('mouseenter', () => { clearTimeout(hideTimer); clearTimeout(switchTimer); });
      card.addEventListener('mouseleave', (e) => { if (!(e.relatedTarget && cardFor && cardFor.contains(e.relatedTarget))) laterHide(); });
      card.addEventListener('click', (e) => {
        const img = e.target.closest('img[data-eft-crop]');
        if (!img) return;
        const wrap = img.closest('.crop');
        // v20：整頁圖（前置處理失敗、身分證）→ 開大的檢視框，可以放大縮小；欄位截圖照舊在框裡切換大小
        if (wrap && wrap.classList.contains('page') && img.src) openZoom(img.src, (wrap.querySelector('.lb') || {}).textContent || '');
        else img.classList.toggle('big');
      });
    }
    card.innerHTML = cardHtml(d);
    card.classList.toggle('has-crops', !!card.querySelector('.crops'));
    card.style.display = 'block';
    cardFor = m;
    placeCard(card, m);
    fillCrops(card, d, m);
  }
  const hideCard = () => { clearTimeout(hideTimer); clearTimeout(switchTimer); cardFor = null; const c = document.getElementById('eft-card'); if (c) { c.style.display = 'none'; c.dataset.sig = ''; } };
  const zoomOpen = () => { const z = document.getElementById('eft-zoom'); return !!z && z.style.display === 'flex'; };
  const laterHide = () => { clearTimeout(hideTimer); if (zoomOpen()) return; hideTimer = setTimeout(hideCard, 350); };   // 給一點時間把滑鼠移進懸浮卡；v20：檢視框開著時不收

  // ---------- v20：整頁圖的檢視框（放大／縮小／符合視窗；點旁邊空白處、按 Esc 或 ✕ 關閉） ----------
  const ZOOM_STEPS = [0.1, 0.15, 0.2, 0.25, 0.33, 0.5, 0.67, 0.8, 1, 1.25, 1.5, 2, 3, 4];
  let zoomScale = 1, zoomFit = 1;
  function zoomApply() {
    const z = document.getElementById('eft-zoom');
    if (!z) return;
    const img = z.querySelector('.view img');
    if (!img.naturalWidth) return;
    img.style.width = Math.round(img.naturalWidth * zoomScale) + 'px';
    img.style.height = Math.round(img.naturalHeight * zoomScale) + 'px';
    z.querySelector('.pct').textContent = Math.round(zoomScale * 100) + '%';
  }
  function zoomFitScale() {
    const z = document.getElementById('eft-zoom');
    const img = z.querySelector('.view img'), v = z.querySelector('.view');
    if (!img.naturalWidth) return 1;
    return Math.min(1, (v.clientWidth - 24) / img.naturalWidth, (v.clientHeight - 24) / img.naturalHeight);
  }
  function zoomStep(dir) {
    const cur = zoomScale;
    // 每按一次至少變大／變小約 10%（符合視窗是 78% 時，下一格跳到 100%，不會只到 80%）
    const next = dir > 0 ? ZOOM_STEPS.find((s) => s > cur * 1.1) : [...ZOOM_STEPS].reverse().find((s) => s < cur / 1.1);
    zoomScale = next || cur;
    zoomApply();
  }
  function closeZoom() {
    const z = document.getElementById('eft-zoom');
    if (!z || z.style.display !== 'flex') return;
    z.style.display = 'none';
    z.querySelector('.view img').removeAttribute('src');
    laterHide();   // 滑鼠不在懸浮卡上 → 懸浮卡也收起來；在懸浮卡上 → mouseenter 會取消
  }
  function openZoom(src, cap) {
    const z = el('eft-zoom');
    if (!z.dataset.eftBound) {
      z.dataset.eftBound = '1';
      z.innerHTML = '<div class="bar"><span class="cap"></span><button data-z="-" title="縮小">－</button><span class="pct"></span>'
        + '<button data-z="+" title="放大">＋</button><button data-z="fit">符合視窗</button><button data-z="1">原始大小</button>'
        + '<button data-z="x" title="關閉（Esc）">✕ 關閉</button></div><div class="view"><img alt=""></div>';
      z.addEventListener('click', (e) => {
        const b = e.target.closest('button[data-z]');
        if (b) {
          const a = b.dataset.z;
          if (a === 'x') closeZoom();
          else if (a === '+') zoomStep(1);
          else if (a === '-') zoomStep(-1);
          else if (a === 'fit') { zoomScale = zoomFit = zoomFitScale(); zoomApply(); }
          else if (a === '1') { zoomScale = 1; zoomApply(); }
          return;
        }
        if (e.target.tagName === 'IMG') { zoomScale = zoomScale > zoomFit + 1e-3 ? zoomFit : Math.max(1, zoomFit * 2); zoomApply(); return; }   // 點圖：符合視窗 ↔ 放大
        if (e.target.classList.contains('view')) closeZoom();   // 點旁邊空白處
      });
      document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && zoomOpen()) { e.stopPropagation(); closeZoom(); } }, true);
      z.querySelector('.view img').addEventListener('load', () => { zoomScale = zoomFit = zoomFitScale(); zoomApply(); });
    }
    clearTimeout(hideTimer);
    z.querySelector('.cap').textContent = cap || '附件';
    z.style.display = 'flex';
    const img = z.querySelector('.view img');
    img.style.width = img.style.height = '';
    img.src = src;
  }
  const markOf = (e) => (e.target && e.target.closest ? e.target.closest('.eft-hl-mark') : null);
  // 2026-12-07：框開著時滑過別人的姓名，等一下才換人（滑鼠正要移進框裡，路上碰到別的姓名不會把框換掉）
  let switchTimer = null;
  function onOver(e) {
    if (!mine()) return;
    const m = markOf(e);
    if (!m) return;
    clearTimeout(switchTimer);
    const card = document.getElementById('eft-card');
    const open = card && card.style.display === 'block' && cardFor && cardFor !== m && cardFor.isConnected;
    if (open) { clearTimeout(hideTimer); switchTimer = setTimeout(() => showCard(m), 300); }
    else showCard(m);
  }
  function onOut(e) {
    if (!mine()) return;
    const m = markOf(e);
    if (!m || (e.relatedTarget && m.contains(e.relatedTarget))) return;
    if (m !== cardFor) { clearTimeout(switchTimer); laterHide(); return; }   // 只是路過的姓名：不換人
    const card = document.getElementById('eft-card');
    if (card && e.relatedTarget && card.contains(e.relatedTarget)) return;   // 移進懸浮卡：不收起
    laterHide();
  }

  function toast(msg) {
    const t = el('eft-toast');
    t.textContent = msg;
    t.style.display = 'block';
    clearTimeout(toast.t);
    toast.t = setTimeout(() => (t.style.display = 'none'), 3500);
  }

  function openResult(no) {
    try {
      const d = people.get(String(no));
      chrome.runtime.sendMessage({ type: 'eft-open', pointNo: String(no), stage: d ? d.stage : null, jobId: d ? d.jobId : null }, (res) => {
        if (chrome.runtime.lastError || !res || !res.ok) {
          toast(d && /PENDING|RUNNING/.test(d.status) ? '這位還沒處理完成，完成後再點一次' : (res && res.error) || '無法開啟結果頁，請點插件圖示再試一次');
        }
      });
    } catch { toast('插件已重新載入，請重新執行'); }
  }

  function openPage(type) {
    try {
      chrome.runtime.sendMessage({ type }, (res) => { if (chrome.runtime.lastError || !res || !res.ok) toast((res && res.error) || '無法開啟，請點插件圖示再試一次'); });
    } catch { toast('插件已重新載入，請重新執行'); }
  }

  // 暫停／繼續／終止：直接問背景執行的那一頁（真正的控制在那裡）
  //   它不在了（插件重新載入、已經結束並關掉）或回覆已經做完 → 提示並把按鈕收起來
  let stopArmed = 0;
  function control(action) {
    try {
      chrome.runtime.sendMessage({ type: 'eft-control', action }, (res) => {
        const gone = chrome.runtime.lastError || !res;
        if (res && res.ok) return;
        if (res && res.ended) { toast(res.error); runState = 'ended'; finished = true; notice = res.error; renderPanel(); return; }   // v17：服務被關掉了
        if (gone) {   // v17：背景執行頁已經不在：再問一次服務還在不在，服務被關掉就直接寫「服務結束」
          try {
            chrome.runtime.sendMessage({ type: 'eft-services' }, (s) => {
              const down = chrome.runtime.lastError || !s ? '' : !s.hwr ? '手寫辨識服務' : !s.engine ? '模型服務' : !s.prep ? '前置處理服務' : '';
              if (down) { notice = `${down}已關閉，服務結束`; toast(notice); runState = 'ended'; finished = true; renderPanel(); return; }
              toast('目前沒有正在執行的任務（可能已經執行完畢）');
              if (/running|paused|prepDone/.test(runState || '')) { runState = null; renderPanel(); }
            });
          } catch { toast('插件已重新載入，請重新執行'); }
          return;
        }
        toast(action === 'stop' ? '已經全部處理完成，不用終止' : '前置處理已經執行完畢，不用暫停');
        if (/running|paused/.test(runState || '')) { runState = 'prepDone'; renderPanel(); }
      });
    } catch { toast('插件已重新載入，請重新執行'); }
  }
  function onClick(e) {
    if (!mine()) return;
    const m = markOf(e);
    if (!m || !people.has(m.dataset.eftNo)) return;
    e.preventDefault();
    e.stopPropagation();
    openResult(m.dataset.eftNo);
  }

  // ---------- 右上角面板 ----------
  function renderPanel() {
    const p = el('eft-panel');
    if (!people.size && !notice) { p.remove(); return; }
    if (!people.size) {   // 還沒有人員（例如服務沒開，連頁面都還沒讀）：只顯示提醒
      p.innerHTML = `<div class="hd"><span>審核結果</span><button data-a="clear" title="關閉">✕</button></div><div class="bd"><div class="notice">${esc(notice)}</div></div>`;
      return;
    }
    const all = [...people.values()];
    // 前置處理完成＝前置處理做完；處理完成＝辨識也做完（有 hwr 的結果，或處理失敗、不會再有辨識結果）
    //   前置處理做完只能寫「前置處理完成」，要等辨識也做完才能寫「處理完成」
    const n = all.length;
    const prepped = all.filter((d) => d.prepDone || d.stage === 'hwr').length;
    const done = all.filter((d) => (d.stage === 'hwr' && !d.stopped) || /^(PROCESSING_FAILED|HWR_FAILED)$/.test(d.status)).length;   // 2026-12-07：已終止、沒辨識的不算
    const running = all.find((d) => d.status === 'RUNNING' && !d.prepDone && d.stage !== 'hwr');   // 前置處理中的那位
    const prepOver = finished || /prepDone|stopped|failed|ended/.test(runState || '');
    const recognizing = prepOver && (done > 0 || all.some((d) => d.status === 'RUNNING' && d.prepDone));
    const cnt = {};
    all.forEach((d) => { const k = stageOf(d); cnt[k] = (cnt[k] || 0) + 1; });
    const min = p.classList.contains('min');
    const active = !finished && /running|paused/.test(runState || '');   // 背景真的在跑前置處理才顯示暫停／終止（重新標示、辨識中都不顯示）
    const recog = !finished && runState === 'prepDone';                  // 2026-12-07：前置處理做完、辨識中 → 只顯示「終止處理」（辨識不能暫停）
    p.innerHTML = `<div class="hd"><span>審核結果</span><button data-a="min" title="縮小／展開">${min ? '＋' : '－'}</button><button data-a="clear" title="清除頁面標示">✕</button></div>
      <div class="bd">
        ${notice ? `<div class="notice">${esc(notice)}</div>` : ''}
        <div class="muted">${runState === 'failed' ? `⚠ 執行中斷：前置處理完成 ${prepped}／${n} 人`
          : runState === 'ended' ? `⏹ 服務結束：前置處理完成 ${prepped}／${n} 人，處理完成 ${done}／${n} 人`
          : runState === 'stopped' ? `⏹ 已終止：前置處理完成 ${prepped}／${n} 人，處理完成 ${done}／${n} 人`
          : done === n ? `全部處理完成 ${n}／${n} 人`
          : runState === 'paused' ? `⏸ 已暫停（前置處理完成 ${prepped}／${n} 人）`
          : !prepOver ? (running ? `前置處理中：${esc(running.name)}（前置處理完成 ${prepped}／${n} 人）` : `前置處理中（前置處理完成 ${prepped}／${n} 人）`)
          : recognizing ? `前置處理完成，辨識中（處理完成 ${done}／${n} 人）`
          : `前置處理完成，等待辨識（處理完成 ${done}／${n} 人）`}</div>
        ${active ? '<div class="keep">執行中請不要關閉或離開批次簽核頁</div>' : runState === 'stopped' ? '<div class="keep">目前已終止處理</div>' : runState === 'ended' ? '<div class="keep">服務已結束，要繼續請重新按一鍵處理</div>' : ''}
        <div class="bar"><i style="width:${Math.round(((prepOver ? done : prepped) / n) * 100)}%"></i></div>
        <div class="cnt">${ORDER.filter((s) => cnt[s]).map((s) => `<span class="eft-pill st-${s}" data-st="${s}" title="跳到下一位">${LABEL[s]} ${cnt[s]}</span>`).join('')}</div>
        <div class="ft"><button data-a="notes" title="點一下改成${noteMode === 'always' ? '滑鼠移上才顯示' : '一直顯示'}">標籤：${noteMode === 'always' ? '一直顯示' : '滑鼠移上才顯示'}</button><button data-a="results">開啟結果頁</button>${active ? `<button data-a="pause">${runState === 'paused' ? '繼續處理' : '暫停處理'}</button>` : ''}${active || recog ? `<button data-a="stop" class="stop">${Date.now() - stopArmed < 3000 ? '再按一次確認終止' : '終止處理'}</button>` : ''}</div>
      </div>`;
  }
  const jumpIdx = {};
  function onPanel(e) {
    if (!mine()) return;
    const p = document.getElementById('eft-panel');
    if (!p || !p.contains(e.target)) return;
    const a = e.target.closest('[data-a]')?.dataset.a;
    const st = e.target.closest('[data-st]')?.dataset.st;
    if (a === 'min') { p.classList.toggle('min'); renderPanel(); }
    else if (a === 'clear') { api.clear(); self.__eftUserCleared = true; }
    else if (a === 'notes') { noteMode = noteMode === 'always' ? 'hover' : 'always'; saveMode(); hideCard(); renderPanel(); scheduleLayout(0); }
    else if (a === 'results') openPage('eft-results');
    else if (a === 'pause') control(runState === 'paused' ? 'resume' : 'pause');
    else if (a === 'stop') {   // 和進度頁面一樣：3 秒內按兩次才終止，避免誤按
      if (Date.now() - stopArmed < 3000) { stopArmed = 0; control('stop'); }
      else { stopArmed = Date.now(); setTimeout(renderPanel, 3100); }
      renderPanel();
    }
    else if (st) {
      const ms = [...people.values()].filter((d) => stageOf(d) === st).map((d) => document.querySelector(sel(d.pointNo))).filter(Boolean);
      if (!ms.length) return;
      const m = ms[(jumpIdx[st] = ((jumpIdx[st] ?? -1) + 1) % ms.length)];
      m.scrollIntoView({ block: 'center', inline: 'center', behavior: 'smooth' });
      m.classList.remove('eft-flash'); void m.offsetWidth; m.classList.add('eft-flash');
      setTimeout(() => showCard(m), 450);
    }
  }

  let listening = false;
  function listen() {
    if (listening) return;
    listening = true;
    document.addEventListener('mouseover', onOver, true);
    document.addEventListener('mouseout', onOut, true);
    document.addEventListener('click', onClick, true);
    document.addEventListener('click', onPanel, true);
  }

  // 被新版取代時：停掉所有監聽、清掉自己畫的東西
  function retire() {
    try { api.clear(); } catch (e) {}
    document.removeEventListener('mouseover', onOver, true);
    document.removeEventListener('mouseout', onOut, true);
    document.removeEventListener('click', onClick, true);
    document.removeEventListener('click', onPanel, true);
    removeEventListener('resize', onResize);
    document.removeEventListener('scroll', onScroll, true);
    if (resizeObs) resizeObs.disconnect();
    clearTimeout(layoutTimer);
    for (const id of ['eft-style', 'eft-card', 'eft-toast']) document.getElementById(id)?.remove();
    if (self.__eftHL === api) self.__eftHL = null;
  }

  const api = {
    build: BUILD,
    // 這一份還能用：這頁仍由它負責，而且插件沒有被重新載入
    alive() { try { return mine() && !!chrome.runtime.id; } catch (e) { return false; } },
    retire,
    // list：全部人員的最新狀態（每次都給完整清單，頁面重新整理後也能補回）
    apply(list, opts = {}) {
      if (!mine()) return false;
      ensureStyle();
      listen();
      watchLayout();
      if (opts.soft && self.__eftUserCleared) return true;   // 承辦人按了清除：之後的自動更新不再標
      if (opts.reset) { api.clear(); self.__eftUserCleared = false; }
      if (opts.finished != null) finished = !!opts.finished;
      if (opts.runState !== undefined) runState = opts.runState;
      if (opts.notice !== undefined) notice = opts.notice || '';
      for (const d of list) people.set(String(d.pointNo), { ...d, pointNo: String(d.pointNo) });
      paintAll();
      return true;
    },
    clear() {
      self.__eftPollStop = true;   // 清除標示 → 停止自動更新
      if (observer) observer.disconnect();
      for (const m of document.querySelectorAll('.eft-hl-mark')) {
        if (m.tagName === 'MARK') {
          const parent = m.parentNode;
          parent.replaceChild(document.createTextNode(m.textContent), m);
          parent.normalize();
        } else {
          m.classList.remove('eft-hl-mark');
          delete m.dataset.eftNo; delete m.dataset.status; delete m.dataset.note;
        }
      }
      for (const r of document.querySelectorAll('tr[data-eft-status]')) delete r.dataset.eftStatus;
      people.clear();
      lastSig = '';
      finished = false; runState = null; notice = '';
      EftNotes.clear();
      hideCard();
      document.getElementById('eft-panel')?.remove();
      return true;
    },
  };
  self.__eftHL = api;
})();
