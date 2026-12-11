// 名單解析與比對邏輯（content script 與測試共用）
(function (root) {
  // 沒有狀態、沒有監聽：每次注入都直接換成最新版（插件更新後不用重新整理頁面）
  // 常見異體字：任一寫法都視為相同
  const VARIANTS = [
    ["台", "臺"], ["范", "範"], ["游", "遊"], ["峰", "峯"],
    ["群", "羣"], ["裡", "裏"], ["鄭", "郑"], ["陳", "陈"],
  ];
  const variantMap = new Map();
  for (const group of VARIANTS) {
    const cls = "[" + group.join("") + "]";
    for (const ch of group) variantMap.set(ch, cls);
  }

  // 全形英數轉半形、去頭尾空白
  function normalize(s) {
    return String(s)
      .replace(/[！-～]/g, (c) => String.fromCharCode(c.charCodeAt(0) - 0xfee0))
      .replace(/　/g, " ")
      .trim();
  }

  function escapeRe(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  const isCJK = (ch) => /[㐀-鿿豈-﫿]/.test(ch);

  // 一個名字 → 正規表示式片段
  // 中文名：字與字之間允許空白（例如「王 小 明」），並套用異體字
  // 英文名：空白可為任意空白，不分大小寫（由旗標處理）
  function namePattern(name) {
    const chars = [...name];
    if (chars.some(isCJK)) {
      return chars
        .filter((c) => c.trim())
        .map((c) => variantMap.get(c) || escapeRe(c))
        .join("\\s*");
    }
    return escapeRe(name).replace(/\s+/g, "\\s+");
  }

  // 解析 CSV / 貼上文字：每行「姓名,備註」，備註可省略；# 開頭為註解
  function parseList(text) {
    const entries = new Map();
    for (const raw of String(text).split(/\r?\n/)) {
      const line = normalize(raw);
      if (!line || line.startsWith("#")) continue;
      const idx = line.search(/[,\t，]/);
      const name = normalize(idx === -1 ? line : line.slice(0, idx));
      const note = idx === -1 ? "" : normalize(line.slice(idx + 1));
      if (!name || name === "姓名" || name.toLowerCase() === "name") continue;
      if (!entries.has(name)) entries.set(name, note);
    }
    return entries; // Map<name, note>
  }

  // 用來把比對到的字串對回名單中的名字
  function keyOf(s) {
    let out = normalize(s).replace(/\s+/g, "");
    for (const group of VARIANTS) {
      for (const ch of group.slice(1)) out = out.split(ch).join(group[0]);
    }
    return out.toLowerCase();
  }

  function buildMatcher(entries) {
    const names = [...entries.keys()].sort((a, b) => b.length - a.length);
    if (!names.length) return null;
    const lookup = new Map();
    for (const n of names) lookup.set(keyOf(n), { name: n, note: entries.get(n) });
    const re = new RegExp("(" + names.map(namePattern).join("|") + ")", "giu");
    return {
      re,
      resolve: (matched) => lookup.get(keyOf(matched)) || null,
    };
  }

  root.NameMatcher = { parseList, buildMatcher, normalize };
  if (typeof module !== "undefined") module.exports = root.NameMatcher;
})(typeof self !== "undefined" ? self : globalThis);
