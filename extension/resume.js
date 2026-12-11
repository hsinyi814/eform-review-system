// 暫停／終止＋沿用之前的結果（2026-11-25）
//
// 1. RunControl：批次簽核頁面板的「暫停」「繼續」「終止」（實際在背景執行頁 offscreen.html 裡控制）
//    - 暫停：做完目前這一步（下載一個附件、轉一個檔、分析一位人員）就停住，按「繼續」接著做
//    - 終止：立刻中斷（分析中也會取消等待）；處理到一半的那位不算完成，下次會從他開始重新讀全部附件
// 2. 處理紀錄（chrome.storage.local，鍵 rc:<人員編號>）
//    - 每完成一位就存一次：中途終止、關掉分頁、電腦當機，已完成的人都不會白做
//    - 下次執行時先下載這位的附件、算指紋；指紋相同（附件內容、系統欄位、插件與服務版本都沒變）
//      → 請前置處理服務把上次的資料夾複製到這一批（不重新轉檔、對齊、裁切），並顯示上次的結果
//    - 上次的批次已被服務刪除（超過保存天數）時，自動改成重新處理
//    - 紀錄只存在本機，超過 KEEP_DAYS 天自動刪除（和服務的 --keep-days 預設相同）；popup 可一鍵清除
const KEEP_DAYS = 1;   // v11.2：和前置處理資料夾、附件備份一樣保存 1 天
const RC = 'rc:';

// ---------------- 暫停／終止 ----------------
class StopError extends Error { constructor() { super('使用者終止'); this.name = 'StopError'; } }

const RunControl = {
  state: 'idle',            // idle / running / paused / stopped
  abort: null,              // 進行中的分析請求，終止時取消
  _wake: null,
  onChange: null,
  _subs: [],
  subscribe(f) { this._subs.push(f); },   // runner 用來同步頁面標示的「已暫停／已終止」
  set(s) { this.state = s; if (this._wake) { this._wake(); this._wake = null; } if (this.onChange) this.onChange(s); this._subs.forEach((f) => f(s)); },
  start() { this.set('running'); },
  pause() { if (this.state === 'running') this.set('paused'); },
  resume() { if (this.state === 'paused') this.set('running'); },
  stop() { if (this.abort) this.abort.abort(); this.set('stopped'); },
  // 每一步之前呼叫：暫停中就等，終止就丟出 StopError
  async gate() {
    while (this.state === 'paused') await new Promise((r) => (this._wake = r));
    if (this.state === 'stopped') throw new StopError();
  },
  signal() { this.abort = new AbortController(); return this.abort.signal; },
};

// ---------------- 處理紀錄 ----------------
async function sha256(text) {
  const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

// 指紋：送前置處理的附件（角色＋內容）＋影響判斷的系統欄位＋插件版本＋服務版本
//   有居留證時，效期是跟「審核日」比，所以換一天要重新處理
async function fingerprint(files, person, prepVersion) {
  const fs = [];
  for (const f of files) fs.push([f.role, await sha256(f.b64)]);
  fs.sort((a, b) => (a[0] + a[1]).localeCompare(b[0] + b[1]));
  const sys = { name: person.name, hireType: person.hireType, serial: person.serial, personalNo: person.personalNo,
    nationality: person.nationality, startDate: person.startDate, endDate: person.endDate, 類別: person.類別 };
  if (files.some((f) => f.role === 'arc')) sys.reviewDate = person.reviewDate;
  const version = chrome.runtime.getManifest().version;
  return sha256(JSON.stringify({ version, prepVersion, sys, fs }));
}

const ReviewCache = {
  async get(pointNo) {
    const k = RC + pointNo;
    return (await chrome.storage.local.get(k))[k] || null;
  },
  async put(pointNo, rec) {
    await chrome.storage.local.set({ [RC + pointNo]: { ...rec, at: new Date().toISOString() } });
  },
  async all() {
    const all = await chrome.storage.local.get(null);
    return Object.entries(all).filter(([k]) => k.startsWith(RC)).map(([k, v]) => ({ pointNo: k.slice(RC.length), ...v }));
  },
  async prune() {
    const old = Date.now() - KEEP_DAYS * 864e5;
    const keys = (await this.all()).filter((r) => !r.at || Date.parse(r.at) < old).map((r) => RC + r.pointNo);
    if (keys.length) await chrome.storage.local.remove(keys);
    return keys.length;
  },
  async clear() {
    const keys = (await this.all()).map((r) => RC + r.pointNo);
    if (keys.length) await chrome.storage.local.remove(keys);
    return keys.length;
  },
};

const fmtTime = (iso) => { const d = new Date(iso); return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; };

// ---------------- 欄位提醒 →「文件｜問題」（只改畫面顯示；送給服務與 eform-hwr 的仍是原本的字串） ----------------
const FIELD_NAME = { 身份證影像檔: '身分證', '學生證/在職證明': '學生證／在職證明', 學習型態同意書: '型態同意書', 保密同意書: '保密同意書', 居留證: '居留證' };
function issueText(w) {
  const m = String(w).match(/^\[.+?\] (.+?)：(.+)$/);
  if (!m) return String(w);
  const f = FIELD_NAME[m[1]] || m[1], s = m[2];
  if (/^(退件|疑似異常)：缺件/.test(s)) return `${f}｜缺件（此類別必附）`;
  if (/缺件（身分未確定）/.test(s)) return `${f}｜非本校生缺件（身分未確定：有附身分證等推定非本校生，外校生必附、校外人士免附）`;
  if (/系統值空白/.test(s)) return `系統資料｜${f}空白（或頁面沒有這個欄位，無法比對）`;
  return `${f}｜${s.replace(/^(高風險|退件|疑似異常|需人工核對)：/, '')}`;
}
