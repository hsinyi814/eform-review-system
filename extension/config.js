// 共用設定：本機服務網址、檢查服務狀態
//   插件小視窗（popup.html）、背景執行頁（offscreen.html）、背景程式（background.js）、批次簽核頁（注入）共用
//   會被重複注入頁面：掛在 self 上，不用頂層 const，避免重複宣告的錯誤
self.EftCfg = {
  // 公開版使用示範站台，請依部署環境修改。
  SITE_ORIGIN: 'https://example.org',
  SITE_PATH_PREFIX: '/Eform/',
  PREP_URL: 'http://127.0.0.1:8777',   // 前置處理服務 prep_server.py（只聽本機）
  HWR_URL: 'http://127.0.0.1:8778',    // 手寫辨識服務 eform-hwr 的 hwr_server.py
  // 服務有開回傳 /health 的內容，沒開回傳 null
  async health(url) {
    try {
      const r = await (await fetch(url + '/health', { cache: 'no-store' })).json();
      return r.ok ? r : null;
    } catch { return null; }
  },
};
