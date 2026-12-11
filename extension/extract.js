// ===================================================================
// 設定
// ===================================================================
const SETTINGS = {
  maxFileMB: 30, // 單一附件大小上限
};

// ===================================================================
// 注入到網頁執行（需先注入 eform-batch-extractor.js）：
//   不指定人員 —— 讀 table 裡現有的所有聘用人員，
//   依「身份別/職稱」判斷類別，再依類別規則擷取要核對的資料。
// ===================================================================
function runExtract() {
  if (typeof extractBatchSign !== 'function') return { error: '擷取程式未載入' };
  try {
    const r = extractBatchSign(document, { reviewDate: new Date() });
    r.url = location.href;
    r.meta = {};
    document.querySelectorAll('.title-data .row').forEach((row) => {
      const k = (row.querySelector('label')?.textContent || '').replace(/[•：:\s]/g, '');
      if (k) r.meta[k] = (row.querySelector('p')?.textContent || '').trim();
    });
    r.isMock = !!document.getElementById('mock-banner');
    return r;
  } catch (e) {
    return { error: String(e.message || e), url: location.href };
  }
}

// ===================================================================
// 注入到網頁執行：用行政人員目前的登入狀態下載單一附件
// （在 目標批次簽核網站 頁面裡發出請求，等同使用者自己點「下載」）
// 在模擬頁（有 #mock-banner）上不連網，直接產生有編號的空白 PDF
// ===================================================================
async function fetchFile(url, maxBytes) {
  const toB64 = (bytes) => {
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  };

  if (document.getElementById('mock-banner')) {
    const u = new URL(url);
    const no = u.searchParams.get('pointNo'), col = u.searchParams.get('column');
    const real = document.querySelector(`script[data-mock-file="${no}:${col}"]`);
    if (real) { // 模擬頁內嵌的真實測試附件
      const b64 = real.textContent.trim();
      const name = real.dataset.filename || `${no}_${col}.pdf`;
      return {
        ok: true, status: 200, contentType: real.dataset.type || 'application/pdf',
        disposition: `attachment; filename*=UTF-8''${encodeURIComponent(name)}`, size: Math.floor(b64.length * 3 / 4), b64, mock: true,
      };
    }
    const lines = [`MOCK FILE  #${no}`, `pointNo: ${no}`, `column: ${col}`, 'This is a blank placeholder PDF for testing.'];
    let y = 780;
    const text = lines.map((l, i) => `BT /F1 ${i === 0 ? 20 : 12} Tf 72 ${(y -= i === 0 ? 0 : 22)} Td (${l.replace(/[\\()]/g, (c) => '\\' + c)}) Tj ET`).join('\n');
    const objs = [
      '<< /Type /Catalog /Pages 2 0 R >>',
      '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
      '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
      '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
      `<< /Length ${text.length} >>\nstream\n${text}\nendstream`,
    ];
    let out = '%PDF-1.4\n';
    const offs = [];
    objs.forEach((o, i) => { offs.push(out.length); out += `${i + 1} 0 obj\n${o}\nendobj\n`; });
    const xref = out.length;
    out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n` + offs.map((o) => `${String(o).padStart(10, '0')} 00000 n \n`).join('');
    out += `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF`;
    const bytes = new TextEncoder().encode(out);
    return {
      ok: true, status: 200, contentType: 'application/pdf',
      disposition: `attachment; filename="${no}_${col}.pdf"`, size: bytes.length, b64: toB64(bytes), mock: true,
    };
  }

  try {
    const r = await fetch(url, { credentials: 'include' });
    const buf = await r.arrayBuffer();
    const info = {
      ok: r.ok,
      status: r.status,
      contentType: r.headers.get('content-type') || '',
      disposition: r.headers.get('content-disposition') || '',
      size: buf.byteLength,
    };
    if (buf.byteLength > maxBytes) return { ...info, error: '超過大小上限，略過' };
    return { ...info, b64: toB64(new Uint8Array(buf)) };
  } catch (e) {
    return { ok: false, error: String(e) };
  }
}
