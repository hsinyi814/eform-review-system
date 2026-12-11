/**
 * 工讀生審核自動化系統 — 【批次簽核】聘用人員擷取（content script）
 *
 * 適用頁面：https://example.org/Eform/personal/batchSign*
 *
 * 流程（不預設 table 裡有哪些人、幾筆、欄位順序）：
 *   1. 在頁面上找出聘用人員資料表（表頭含「身份別/職稱」的那張 table）
 *   2. 依表頭文字建立「欄位 → 欄號」對照（欄位順序或數量變動都能對上）
 *   3. 逐列讀取每位聘用人員，先依「身份別/職稱」判斷聘用類別
 *   4. 再依類別（及推定的身分：本校生／外校生／校外人士／本校職員）
 *      套用 CATEGORY_RULES，只擷取該類別要核對的資料
 *
 * 規則來源：需求文件 v0.4 第 5 節、表單欄位說明.xlsx（工作表1 (2)，紅字=必檢查、黑字=有上傳才檢查）
 * 本程式只讀取畫面，不點擊、不送出、不下載。
 */
(function (root) {
  'use strict';

  // ===================================================================
  // 1. 欄位定義：用表頭文字辨識欄位（aliases 依序比對，先完全相符再包含）
  //    code 對應頁面 hidden input「fields」的代碼，表頭找不到時才用它補位
  // ===================================================================
  const FIELD_DEFS = [
    { key: '經費流水號', code: 'FundNo', aliases: ['經費流水號'] },
    { key: '身份證字號', code: 'PersonalNo', aliases: ['身份證字號/統一證號', '身分證字號/統一證號', '身份證字號', '身分證字號'] },
    { key: '中文姓名', code: 'Cname', aliases: ['中文姓名', '姓名'] },
    { key: '出生日期', code: 'Birthday', aliases: ['出生日期'] },
    { key: '學習型態同意書', code: 'RelationshipImage', aliases: ['學習與勞僱型態同意書', '學習型態同意書'], file: true },
    { key: '身份別/職稱', code: 'TypeNoName', aliases: ['身份別/職稱', '身分別/職稱'] },
    { key: '本職類型', code: null, aliases: ['本職類型'] },
    { key: '僱用起日', code: 'StartDate', aliases: ['僱用起日'] },
    { key: '僱用訖日', code: 'EndDate', aliases: ['僱用訖日', '僱用迄日'] },
    { key: '工時類別', code: 'JobAttendTypeName', aliases: ['工時類別'] },
    { key: '工時設定', code: 'AppointmentDate', aliases: ['工時設定'], schedule: true },
    { key: '身份證影像檔', code: 'IdentityCardImageOS', aliases: ['身份證影像檔', '身分證影像檔'], file: true },
    { key: '學生證/在職證明', code: 'OutProofImage', aliases: ['學生證/在職證明電子檔', '學生證/在職證明'], file: true },
    { key: '保密同意書', code: 'SecurityImage', aliases: ['保密同意書上傳', '保密同意書'], file: true },
    { key: '國籍', code: 'Nationality1', aliases: ['國籍'] },
    { key: '護照號碼', code: 'PassportNo', aliases: ['護照號碼'] },
    { key: '工作許可證', code: 'WorkPermitImage', aliases: ['工作許可證影像檔上傳', '工作許可證影像檔'], file: true },
    { key: '護照影像檔', code: 'PassportImage', aliases: ['護照影像檔上傳', '護照影像檔'], file: true },
    { key: '居留證', code: 'IdentityCardImage', aliases: ['居留證/統一證號基資表/入台許可證影像檔', '居留證'], file: true },
  ];

  // ===================================================================
  // 2. 聘用類別判斷（依「身份別/職稱」文字，不綁定特定代碼）
  // ===================================================================
  const CATEGORIES = [
    { id: '學習研究獎助生', group: '學習型', test: (t) => /研究獎助生|學習型/.test(t) },
    { id: '勞僱型臨時工', group: '勞僱型', test: (t) => /臨時工/.test(t) },
    { id: '勞僱型工讀生', group: '勞僱型', test: (t) => /工讀生/.test(t) },
    { id: '勞僱型兼任研究人員（本校專任人員）', group: '勞僱型', test: (t) => /兼任研究人員|兼任助理/.test(t) && /本校專任|專任人員/.test(t) },
    { id: '勞僱型兼任研究人員（校內外學生及外校人士）', group: '勞僱型', test: (t) => /兼任研究人員|兼任助理/.test(t) },
  ];

  function classifyHire(text) {
    const t = clean(text);
    const m = t.match(/^(\d{4,6})\s*(.*)$/);
    const code = m ? m[1] : '';
    const name = m ? m[2] : t;
    const hit = CATEGORIES.find((c) => c.test(name));
    if (hit) return { raw: t, code, name, category: hit.id, group: hit.group };
    // 文字對不上時才退回代碼前綴（301=學習型、302=勞僱型）
    const group = /^301/.test(code) ? '學習型' : /^302/.test(code) ? '勞僱型' : '未知';
    return { raw: t, code, name, category: '無法判斷', group };
  }

  // ===================================================================
  // 3. 各類別要擷取／核對的資料（表單欄位說明.xlsx 工作表1 (2)）
  //    each: 欄位 key、要比對的附件、check = 必檢查 | 有上傳才檢查
  //    who:  適用身分（本校生／外校生／校外人士／本校職員），省略=該類別全部
  // ===================================================================
  const A = (side) => `學習型態同意書（${side}）`;
  const RULES_STUDENT_LABOR = [ // 臨時工、工讀生、兼任研究人員（校內外）共用
    { field: '經費流水號', compareWith: [A('右')], check: '必檢查', who: ['本校生', '外校生'], rule: '5.1' },
    { field: '中文姓名', compareWith: [A('右'), '居留證'], check: '有上傳才檢查', who: ['本校生', '外校生'], rule: '5.2/5.6' },
    { field: '學習型態同意書', compareWith: [], check: '必檢查', who: ['本校生', '外校生'], rule: '5.2', note: '檢查是否填寫右欄（勞務型）；左右皆填視為符合；同意區塊簽名、指定代理人簽名或蓋章（5.4）' },
    { field: '學習型態同意書', compareWith: [], check: '有上傳才檢查', who: ['校外人士'], rule: '5.2', note: '校外人士有上傳才檢查：不檢查流水號；起訖日與系統比對（學習／僱用期間）' },
    { field: '僱用起日', compareWith: [A('右'), '居留證'], check: '有上傳才檢查', who: ['本校生', '外校生'], rule: '5.3' },
    { field: '僱用訖日', compareWith: [A('右'), '居留證'], check: '有上傳才檢查', who: ['本校生', '外校生'], rule: '5.3' },
    { field: '身份證影像檔', compareWith: [], check: '必檢查', who: ['外校生', '校外人士'], rule: '5.7', note: '核對姓名、身分證字號與系統是否一致（其他身分別有附才比對，由 OCR 處理）' },
    { field: '學生證/在職證明', compareWith: [], check: '有上傳才檢查', who: ['外校生', '校外人士'], rule: '欄位說明', note: '核對姓名與系統是否一致' },
  ];

  const CATEGORY_RULES = {
    '學習研究獎助生': [
      { field: '經費流水號', compareWith: [A('左')], check: '必檢查', rule: '5.1' },
      { field: '中文姓名', compareWith: [A('左'), '居留證'], check: '有上傳才檢查', rule: '5.2/5.6' },
      { field: '學習型態同意書', compareWith: [], check: '必檢查', rule: '5.2', note: '檢查是否填寫左欄（學習獎助金）；左右皆填視為符合；研究成果歸屬有勾選或自行寫明；同意區塊簽名、指定代理人簽名或蓋章（5.4）' },
      { field: '僱用起日', compareWith: [A('左')], check: '必檢查', rule: '5.3' },
      { field: '僱用訖日', compareWith: [A('左')], check: '必檢查', rule: '5.3' },
      { field: '身份證影像檔', compareWith: [], check: '有上傳才檢查', who: ['外校生'], rule: '5.7' },
      { field: '學生證/在職證明', compareWith: [], check: '有上傳才檢查', who: ['外校生'], rule: '欄位說明' },
    ],
    // v19：臨時工不一定需要型態同意書 → 型態同意書（和要拿它比對的經費流水號）改成「有上傳才檢查」，沒附不算缺件
    '勞僱型臨時工': RULES_STUDENT_LABOR.map((r) => (r.check === '必檢查' && (r.field === '學習型態同意書' || r.field === '經費流水號')
      ? { ...r, check: '有上傳才檢查', note: (r.note ? r.note + '；' : '') + '臨時工不一定需要型態同意書，有上傳才檢查' } : r)),
    '勞僱型工讀生': RULES_STUDENT_LABOR.filter((r) => !(r.who || []).every((w) => w === '校外人士')),
    '勞僱型兼任研究人員（校內外學生及外校人士）': RULES_STUDENT_LABOR,
    '勞僱型兼任研究人員（本校專任人員）': [
      { field: '身份證影像檔', compareWith: [], check: '必檢查', rule: '5.7', note: '核對姓名、身分證字號與系統是否一致' },
      { field: '學生證/在職證明', compareWith: [], check: '必檢查', rule: '欄位說明', note: '在職證明，核對姓名' },
    ],
  };

  // 所有類別共通的規則（需求文件第 5 節）
  const COMMON_RULES = [
    { field: '保密同意書', compareWith: ['中文姓名'], check: '必檢查', rule: '5.5', note: '各欄位是否填寫、姓名與系統一致、簽名欄已簽署' },
  ];
  const FOREIGN_RULES = [ // 國籍欄有值（非本國籍）才套用
    { field: '國籍', compareWith: ['居留證'], check: '必檢查', rule: '5.6' },
    { field: '居留證', compareWith: [], check: '必檢查', rule: '5.6', note: '效期須晚於審核日期；永久居留證無效期直接通過；無法辨識→需人工核對' },
    { field: '護照影像檔', compareWith: ['護照號碼'], check: '有上傳才檢查', rule: '5.6' },
  ];

  // ===================================================================
  // 工具
  // ===================================================================
  function clean(s) { return (s || '').replace(/\s+/g, ' ').trim(); }
  function norm(s) { return clean(s).replace(/[\s　]/g, ''); }

  function rocToIso(s) {
    const m = clean(s).match(/^(\d{2,3})(\d{2})(\d{2})$/);
    return m ? `${Number(m[1]) + 1911}-${m[2]}-${m[3]}` : null;
  }

  function maskId(id) {
    if (!id) return '';
    return id.length < 6 ? '***' : id.slice(0, 2) + '*'.repeat(id.length - 6) + id.slice(-4);
  }

  // ===================================================================
  // 找表格、建立欄位對照
  // ===================================================================
  function findStaffTable(doc) {
    const tables = [...doc.querySelectorAll('table')];
    return tables.find((t) => {
      const heads = [...t.querySelectorAll(':scope > thead th, :scope > tbody > tr:first-child > th')].map((th) => norm(th.textContent));
      return heads.some((h) => /身[份分]別\/職稱/.test(h));
    }) || null;
  }

  function buildColumnMap(table, doc) {
    const ths = [...table.querySelectorAll(':scope > thead > tr > th')];
    const heads = ths.map((th) => norm(th.textContent));
    const map = {};
    for (const def of FIELD_DEFS) {
      const aliases = def.aliases.map(norm);
      let idx = heads.findIndex((h) => aliases.includes(h));
      if (idx < 0) idx = heads.findIndex((h) => aliases.some((a) => h.includes(a)));
      if (idx >= 0) map[def.key] = idx;
    }
    // 表頭對不到的欄位，用 hidden fields 代碼位置補（資料欄起點 = 「經費流水號」或第一個代碼欄）
    const fieldsInput = doc.querySelector('input[name="fields"]');
    if (fieldsInput) {
      try {
        const codes = JSON.parse(fieldsInput.value);
        const anchorKey = Object.keys(map).find((k) => FIELD_DEFS.find((d) => d.key === k)?.code);
        if (anchorKey) {
          const anchorCode = FIELD_DEFS.find((d) => d.key === anchorKey).code;
          const offset = map[anchorKey] - codes.indexOf(anchorCode);
          for (const def of FIELD_DEFS) {
            if (map[def.key] == null && def.code && codes.includes(def.code)) map[def.key] = offset + codes.indexOf(def.code);
          }
        }
      } catch (_) { /* 忽略，僅用表頭 */ }
    }
    const unmapped = FIELD_DEFS.filter((d) => map[d.key] == null).map((d) => d.key);
    return { map, heads, unmapped };
  }

  // ===================================================================
  // 讀儲存格
  // ===================================================================
  function readFile(td) {
    if (!td) return { present: false, uploaded: false, url: null, note: '此頁無此欄' };
    const a = td.querySelector('a[href]');
    if (a && /download|file/i.test(a.getAttribute('href'))) return { present: true, uploaded: true, url: a.href };
    return { present: true, uploaded: false, url: null, note: /無檔案/.test(td.textContent) ? '無檔案' : '空白' };
  }

  function readSchedule(td) {
    const t = td && td.querySelector('table');
    if (!t) return { type: null, rows: [], periodStart: null, periodEnd: null };
    const trs = [...t.querySelectorAll('tr')];
    const header = [...trs[0].querySelectorAll('th')].map((th) => clean(th.textContent));
    const rows = trs.slice(1).map((tr) => [...tr.querySelectorAll('td')].map((c) => clean(c.textContent)));
    let periodStart = null, periodEnd = null;
    const pIdx = header.findIndex((h) => h === '期間');
    if (pIdx >= 0) {
      for (const r of rows) {
        const m = (r[pIdx] || '').match(/(\d{7})\s*-\s*(\d{7})/);
        if (!m) continue;
        if (!periodStart || m[1] < periodStart) periodStart = m[1];
        if (!periodEnd || m[2] > periodEnd) periodEnd = m[2];
      }
    }
    return { type: pIdx >= 0 ? '期間' : (header.includes('年月') ? '年月' : '其他'), header, rows, periodStart, periodEnd };
  }

  function readRow(tr, colMap) {
    const tds = [...tr.children];
    const raw = {};
    for (const def of FIELD_DEFS) {
      const idx = colMap.map[def.key];
      const td = idx != null ? tds[idx] : null;
      if (def.file) raw[def.key] = readFile(td);
      else if (def.schedule) raw[def.key] = readSchedule(td);
      else raw[def.key] = td ? clean(td.textContent) : null; // null = 頁面沒有這欄
    }
    return raw;
  }

  // ===================================================================
  // 身分推定（本校生／外校生／校外人士／本校職員）
  //   有「本職類型」欄位就直接用；批次頁通常沒有，只能依上傳檔案推定
  // ===================================================================
  function resolveIdentity(raw, hire) {
    if (hire.category === '勞僱型兼任研究人員（本校專任人員）') return { value: ['本校職員'], basis: '類別即為本校專任人員', confirmed: true };
    const job = raw['本職類型'];
    if (job) {
      if (/本校.*生/.test(job)) return { value: ['本校生'], basis: `本職類型：${job}`, confirmed: true };
      if (/外校/.test(job)) return { value: ['外校生'], basis: `本職類型：${job}`, confirmed: true };
      if (/校外|社會/.test(job)) return { value: ['校外人士'], basis: `本職類型：${job}`, confirmed: true };
    }
    const nonNcu = raw['身份證影像檔'].uploaded || raw['學生證/在職證明'].uploaded;
    if (nonNcu) {
      const opts = hire.category === '勞僱型工讀生' || hire.category === '學習研究獎助生' ? ['外校生'] : ['外校生', '校外人士'];
      return { value: opts, basis: '有上傳身分證或學生證/在職證明（非本校生才需上傳）', confirmed: false };
    }
    return { value: ['本校生'], basis: '未上傳身分證、學生證/在職證明', confirmed: false };
  }

  // ===================================================================
  // 依類別擷取資料
  // ===================================================================
  function systemValue(raw, field) {
    const v = raw[field];
    if (field === '身份證字號') return v ? { 遮罩: maskId(v), 原值: v } : v;
    if (field === '僱用起日' || field === '僱用訖日') {
      let val = v;
      let source = '系統欄位';
      if (!val) { // 短期工時常把日期放在工時設定
        const s = raw['工時設定'];
        val = field === '僱用起日' ? s.periodStart : s.periodEnd;
        source = val ? '工時設定期間（系統欄位空白）' : '無';
      }
      return { 民國: val || '', 西元: rocToIso(val), 來源: source };
    }
    return v;
  }

  function applyRules(raw, hire, identity) {
    const ruleSet = [
      ...(CATEGORY_RULES[hire.category] || []),
      ...COMMON_RULES,
      ...(raw['國籍'] ? FOREIGN_RULES : []),
    ];
    const items = [];
    for (const r of ruleSet) {
      const whoHit = !r.who || r.who.some((w) => identity.value.includes(w));
      if (!whoHit) continue;
      const def = FIELD_DEFS.find((d) => d.key === r.field);
      const item = { rule: r.rule, 欄位: r.field, 檢查: r.check, 比對對象: r.compareWith, note: r.note || '' };
      if (r.who && !identity.confirmed && !r.who.every((w) => identity.value.includes(w)) && identity.value.length > 1) {
        item.note = (item.note ? item.note + '；' : '') + `僅適用 ${r.who.join('/')}，身分未確定`;
      }
      if (def && def.file) {
        const f = raw[r.field];
        item.附件 = f;
        if (!f.present) item.狀態 = '頁面無此欄';
        else if (f.uploaded) item.狀態 = '待附件核對';
        else if (r.check !== '必檢查') item.狀態 = '未上傳，免檢查';
        else {
          // 只有「可能的身分中有人不適用這條規則」時，才因身分未確定而降為人工核對
          const uncertain = !identity.confirmed && r.who && identity.value.some((w) => !r.who.includes(w));
          item.狀態 = uncertain ? '需人工核對：缺件（身分未確定）' : '退件：缺件';
        }
      } else {
        item.系統值 = systemValue(raw, r.field);
        // 比對對象如果是附件，帶上連結
        item.附件 = r.compareWith
          .map((c) => c.replace(/（.*）/, ''))
          .filter((k) => raw[k] && raw[k].url)
          .map((k) => ({ 名稱: k, url: raw[k].url }));
        const missingSys = item.系統值 == null || item.系統值 === '' || (typeof item.系統值 === 'object' && '民國' in item.系統值 && !item.系統值.民國);
        item.狀態 = missingSys ? '需人工核對：系統值空白或頁面無此欄' : (item.附件.length ? '待附件核對' : '附件未上傳');
      }
      items.push(item);
    }
    // 5.8 國科會計畫（流水號第 4 碼為 2）× 中國大陸居留證
    const fund = raw['經費流水號'] || '';
    if (fund.charAt(3) === '2') {
      items.push({
        rule: '5.8', 欄位: '經費流水號', 檢查: '必檢查', 比對對象: ['居留證'], 系統值: fund,
        附件: raw['居留證'].url ? [{ 名稱: '居留證', url: raw['居留證'].url }] : [],
        狀態: raw['國籍'] ? (/中國|大陸/.test(raw['國籍']) ? '高風險：國科會計畫不得聘任中國大陸人民' : '待附件核對') : '本國籍，免檢查',
        note: '國科會計畫案件；若居留證為中國大陸居留證須擋下',
      });
    }
    return items;
  }

  // 依類別規則，整理出這個人「需要開來核對」的附件（去重）
  function collectDownloads(items, raw) {
    const seen = new Map();
    const add = (name, url) => {
      if (!url || seen.has(url)) return;
      let code = '';
      try { code = new URL(url, location.href).searchParams.get('column') || ''; } catch (_) {}
      seen.set(url, { 欄位: name, columnCode: code, url, 用途: [] });
    };
    for (const it of items) {
      if (it.附件 && it.附件.url) { add(it.欄位, it.附件.url); seen.get(it.附件.url)?.用途.push(`${it.rule} ${it.欄位}`); }
      if (Array.isArray(it.附件)) for (const a of it.附件) { add(a.名稱, a.url); seen.get(a.url)?.用途.push(`${it.rule} ${it.欄位}`); }
    }
    for (const v of seen.values()) v.用途 = [...new Set(v.用途)];
    return [...seen.values()];
  }

  // ===================================================================
  // 主程式
  // ===================================================================
  function extractBatchSign(doc, opts = {}) {
    const reviewDate = (opts.reviewDate || new Date()).toISOString().slice(0, 10);
    const table = findStaffTable(doc);
    if (!table) throw new Error('找不到聘用人員資料表（表頭需含「身份別/職稱」）');
    const colMap = buildColumnMap(table, doc);

    const people = [];
    const failures = [];
    const rows = [...table.querySelectorAll(':scope > tbody > tr')].filter((tr) => tr.querySelector(':scope > td'));
    rows.forEach((tr, i) => {
      const pointNo = tr.querySelector('input[type="checkbox"]')?.value || tr.id.replace(/^tr/, '') || `row${i + 1}`;
      try {
        const raw = readRow(tr, colMap);
        if (!raw['身份別/職稱']) throw new Error('身份別/職稱為空，無法判斷類別');
        const hire = classifyHire(raw['身份別/職稱']);
        const identity = resolveIdentity(raw, hire);
        const items = applyRules(raw, hire, identity);
        people.push({
          pointNo,
          row: i + 1,
          姓名: raw['中文姓名'],
          身份別職稱: hire.raw,
          類別: hire.category,
          型態: hire.group,
          同意書應填: hire.group === '學習型' ? '左（學習獎助金）' : hire.group === '勞僱型' ? '右（勞務型）' : '無法判斷',
          身分推定: identity,
          非本國籍: !!raw['國籍'],
          單筆審核: tr.querySelector('a[href*="/todo/"]')?.href || null,
          擷取資料: items,
          需下載附件: collectDownloads(items, raw),
          系統欄位: raw,
          ...(hire.category === '無法判斷' ? { 警示: '類別無法判斷，請人工確認規則' } : {}),
        });
      } catch (e) {
        failures.push({ pointNo, row: i + 1, error: String(e.message || e) }); // 7.4 處理失敗不可視為正常
      }
    });

    return {
      extractedAt: new Date().toISOString(),
      reviewDate,
      欄位對照: { 對到: colMap.map, 此頁沒有的欄位: colMap.unmapped },
      人數: people.length,
      類別統計: people.reduce((m, p) => ((m[p.類別] = (m[p.類別] || 0) + 1), m), {}),
      people,
      failures,
    };
  }

  root.extractBatchSign = extractBatchSign;
  root.EformBatch = { extractBatchSign, classifyHire, CATEGORY_RULES, FIELD_DEFS };
})(typeof window !== 'undefined' ? window : globalThis);
