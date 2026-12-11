// 背景頁（offscreen.html）專用：Chrome 規定背景頁只能用 chrome.runtime，
// 所以讀頁面、下載附件、另存檔案、在批次簽核頁標示、存取插件的儲存空間，都請背景程式（background.js）代做
function offApi(op, ...args) {
  return new Promise((resolve) => {
    try {
      chrome.runtime.sendMessage({ type: 'off-api', op, args }, (r) => {
        if (chrome.runtime.lastError) resolve({ ok: false, error: chrome.runtime.lastError.message });
        else resolve(r || { ok: false, error: '背景程式沒有回應' });
      });
    } catch (e) { resolve({ ok: false, error: String(e && e.message || e) }); }
  });
}

// chrome.runtime.getManifest 的替身：背景頁的 chrome.runtime 只有傳訊息的功能，沒有 getManifest
//   插件版本由背景程式在「開始」時一起傳過來（resume.js 算處理紀錄的指紋要用）
if (typeof chrome.runtime.getManifest !== 'function') chrome.runtime.getManifest = () => self.__eftManifest || { version: '' };

// chrome.storage 的替身（resume.js、runner.js 照原本的寫法呼叫）
(() => {
  const area = (name) => ({
    async get(k) { const r = await offApi('storage', name, 'get', k === undefined ? null : k); if (!r.ok) throw new Error(r.error); return r.result || {}; },
    async set(o) { const r = await offApi('storage', name, 'set', o); if (!r.ok) throw new Error(r.error); },
    async remove(k) { const r = await offApi('storage', name, 'remove', k); if (!r.ok) throw new Error(r.error); },
  });
  chrome.storage = { local: area('local'), session: area('session') };
})();
