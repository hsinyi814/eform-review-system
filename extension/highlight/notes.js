// 理由標籤的動態排版：找一個不會擋到文字、圖片或其他標籤的位置
(function (root) {
  // 取自「批次名單比對標示」插件。插件更新後再注入時，換成新版（舊版的監聽停用），不用手動重新整理頁面
  //   對外名稱用 EftNotes（舊版叫 NoteLayer，留給舊版自己用，避免舊程式呼叫到新版而把新標籤清掉）
  if (root.EftNotes && root.EftNotes.retire) { try { root.EftNotes.retire(); } catch (e) {} }
  const LAYER_ID = "eft-layer";
  const CELL = 64;      // 空間索引格子大小（px）
  const GAP = 7;        // 標籤與名字的距離（含箭頭）
  const PAD = 2;        // 與障礙物至少保持的距離
  const SEARCH = 120;   // 鄰近位置都被佔用時，往外找空位的範圍（px）
  const STEP = 8;
  const MAX_MARKS = 300;

  let layer = null;
  let linked = new Map(); // mark → { bubble, leader }

  function getLayer() {
    if (!layer || !layer.isConnected) {
      layer = document.createElement("div");
      layer.id = LAYER_ID;
      document.documentElement.appendChild(layer); // 放在 body 外，不影響頁面排版
    }
    return layer;
  }

  function clear() {
    linked = new Map();
    if (layer) layer.replaceChildren();
  }

  function hide() {
    if (layer) layer.style.visibility = "hidden";
  }

  // ---- 幾何工具 ----
  const R = (l, t, w, h) => ({ l, t, r: l + w, b: t + h });
  const inflate = (a, p) => ({ l: a.l - p, t: a.t - p, r: a.r + p, b: a.b + p });
  const inter = (a, b) =>
    Math.max(0, Math.min(a.r, b.r) - Math.max(a.l, b.l)) *
    Math.max(0, Math.min(a.b, b.b) - Math.max(a.t, b.t));
  const gapBetween = (a, b) =>
    Math.hypot(Math.max(0, a.l - b.r, b.l - a.r), Math.max(0, a.t - b.b, b.t - a.b));
  function toPage(cr) {
    return R(cr.left + scrollX, cr.top + scrollY, cr.width, cr.height);
  }

  class Grid {
    constructor() { this.cells = new Map(); this.items = []; }
    *keys(r) {
      for (let x = Math.floor(r.l / CELL); x <= Math.floor(r.r / CELL); x++)
        for (let y = Math.floor(r.t / CELL); y <= Math.floor(r.b / CELL); y++) yield x + "," + y;
    }
    add(r) {
      const i = this.items.push(r) - 1;
      for (const k of this.keys(r)) {
        let c = this.cells.get(k);
        if (!c) this.cells.set(k, (c = []));
        c.push(i);
      }
    }
    overlap(r) {
      let area = 0;
      const seen = new Set();
      for (const k of this.keys(r)) {
        const c = this.cells.get(k);
        if (!c) continue;
        for (const i of c) {
          if (seen.has(i)) continue;
          seen.add(i);
          area += inter(r, this.items[i]);
        }
      }
      return area;
    }
  }

  // 頁面本體＋所有開放的 Shadow DOM
  function roots() {
    const out = [];
    if (!document.body) return out;
    const stack = [document.body];
    while (stack.length) {
      const r = stack.pop();
      out.push(r);
      for (const el of r.querySelectorAll("*")) if (el.shadowRoot) stack.push(el.shadowRoot);
    }
    return out;
  }

  const TARGETS = ".eft-hl-mark[data-note]";
  const noteOf = (el) => el.dataset.note || "";
  const stOf = (el) => (el.dataset.status ? " st-" + el.dataset.status : "");  // 依審核結果上色

  // 把頁面上每一行文字、圖片、表單元件都當成障礙物
  function collectObstacles(grid, rs) {
    const range = document.createRange();
    let count = 0;
    for (const rt of rs) {
      const walker = document.createTreeWalker(rt, NodeFilter.SHOW_TEXT, {
        acceptNode: (n) => (n.nodeValue.trim() && n.parentElement && n.parentElement.tagName !== "STYLE" && n.parentElement.tagName !== "SCRIPT"
          ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT),
      });
      while (walker.nextNode() && count++ < 30000) {
        range.selectNodeContents(walker.currentNode);
        for (const cr of range.getClientRects()) {
          // 文字的外框含行距留白，上下各扣掉一點，只算字本身：表格列比較擠時，標籤才放得進名字上方
          const trim = cr.height * 0.18;
          if (cr.width > 0 && cr.height > 0) grid.add(R(cr.left + scrollX, cr.top + scrollY + trim, cr.width, cr.height - trim * 2));
        }
      }
      for (const el of rt.querySelectorAll("img,input,button,select,textarea,svg,canvas,video,iframe")) {
        const cr = el.getBoundingClientRect();
        if (cr.width > 0 && cr.height > 0) grid.add(toPage(cr));
      }
    }
  }

  // 往上找父元素，遇到 Shadow DOM 邊界時跳到它的宿主元素
  const up = (a) => a.parentElement || (a.getRootNode() instanceof ShadowRoot ? a.getRootNode().host : null);

  // 名字被收合、隱藏或捲出容器外時不顯示標籤
  function isHidden(el, cr) {
    if (cr.width === 0 || cr.height === 0) return true;
    if (el.checkVisibility && !el.checkVisibility({ visibilityProperty: true })) return true;
    for (let a = up(el); a && a !== document.body; a = up(a)) {
      const cs = getComputedStyle(a);
      if (cs.overflowX !== "visible" || cs.overflowY !== "visible") {
        const ar = a.getBoundingClientRect();
        if (cr.right <= ar.left || cr.left >= ar.right || cr.bottom <= ar.top || cr.top >= ar.bottom) return true;
      }
    }
    return false;
  }

  // 連接線：名字邊緣 → 標籤邊緣
  function leaderPoints(r, b) {
    const cx = (r.l + r.r) / 2, cy = (r.t + r.b) / 2;
    const p1 = { x: Math.min(Math.max((b.l + b.r) / 2, r.l), r.r), y: Math.min(Math.max((b.t + b.b) / 2, r.t), r.b) };
    const p2 = { x: Math.min(Math.max(cx, b.l), b.r), y: Math.min(Math.max(cy, b.t), b.b) };
    return [p1, p2];
  }

  // 連接線會穿過幾個文字點（每 4px 取樣）
  function leaderHits(r, b, grid) {
    const [p1, p2] = leaderPoints(r, b);
    const len = Math.hypot(p2.x - p1.x, p2.y - p1.y);
    const own = inflate(r, 3);
    let hits = 0;
    for (let d = 0; d <= len; d += 4) {
      const x = p1.x + ((p2.x - p1.x) * d) / len;
      const y = p1.y + ((p2.y - p1.y) * d) / len;
      if (x > own.l && x < own.r && y > own.t && y < own.b) continue;
      if (grid.overlap(R(x - 0.5, y - 0.5, 1, 1)) > 0) hits++;
    }
    return hits;
  }

  function place(mark, bubble, bw, bh, grid, maxX, mode) {
    const r = toPage(mark.getBoundingClientRect());
    const cx = (r.l + r.r) / 2;
    const cy = (r.t + r.b) / 2;
    const inBounds = (x, y) => x >= 0 && y >= 0 && x + bw <= maxX;
    const cost = (x, y) => (inBounds(x, y) ? grid.overlap(inflate(R(x, y, bw, bh), PAD)) : Infinity);

    // 1. 緊貼名字的位置（附箭頭）：優先放在名字正上方，擋到別的字才依序改放其他位置
    const adjacent = [
      ["top", cx - bw / 2, r.t - GAP - bh],
      ["top", r.l, r.t - GAP - bh],
      ["top", r.r - bw, r.t - GAP - bh],
      ["right", r.r + GAP, cy - bh / 2],
      ["bottom", cx - bw / 2, r.b + GAP],
      ["bottom", r.l, r.b + GAP],
      ["bottom", r.r - bw, r.b + GAP],
      ["left", r.l - GAP - bw, cy - bh / 2],
    ];
    let best = null;
    for (const [side, x, y] of adjacent) {
      const c = cost(x, y);
      if (!best || c < best.c) best = { side, x, y, c };
      if (c === 0) break;
    }

    // 2. 附近找最近的空位（用虛線連回名字）
    if (best.c > 0) {
      const cands = [];
      for (let x = r.l - SEARCH - bw; x <= r.r + SEARCH; x += STEP) {
        for (let y = r.t - SEARCH - bh; y <= r.b + SEARCH; y += STEP) {
          const d = gapBetween(r, R(x, y, bw, bh));
          if (d >= GAP) cands.push([d, x, y]);
        }
      }
      cands.sort((a, b) => a[0] - b[0]);
      // 在前幾個空位中，挑連接線穿過最少文字的那個
      let pick = null, tried = 0;
      for (const [, x, y] of cands) {
        if (cost(x, y) !== 0) continue;
        const hits = leaderHits(r, R(x, y, bw, bh), grid);
        if (!pick || hits < pick.hits) pick = { x, y, hits };
        if (hits === 0 || ++tried >= 60) break;
      }
      if (pick) best = { side: "far", x: pick.x, y: pick.y, c: 0 };
    }

    const fits = best.c === 0;
    bubble.style.left = best.x + "px";
    bubble.style.top = best.y + "px";
    bubble.classList.add("pos-" + best.side);
    if (fits) bubble.classList.add("fits");
    if (best.side === "top" || best.side === "bottom") {
      bubble.style.setProperty("--ax", Math.min(bw - 8, Math.max(8, cx - best.x)) + "px");
    } else {
      bubble.style.setProperty("--ay", Math.min(bh - 6, Math.max(6, cy - best.y)) + "px");
    }

    const L = getLayer();
    const parts = { bubble, leader: null };

    if (best.side === "far") {
      const [p1, p2] = leaderPoints(r, R(best.x, best.y, bw, bh));
      const leader = document.createElement("div");
      leader.className = "eft-hl-leader" + stOf(mark) + (fits ? " fits" : "");
      leader.style.left = p1.x + "px";
      leader.style.top = p1.y + "px";
      leader.style.width = Math.hypot(p2.x - p1.x, p2.y - p1.y) + "px";
      leader.style.transform = `rotate(${Math.atan2(p2.y - p1.y, p2.x - p1.x)}rad)`;
      L.appendChild(leader);
      parts.leader = leader;
    }

    if (fits) {
      grid.add(R(best.x, best.y, bw, bh));
    } else if (mode === "always") {
      // 3. 真的沒有空位：只在名字右上角放小紅點，滑鼠移上去才展開
      const dot = document.createElement("div");
      dot.className = "eft-hl-dot" + stOf(mark);
      dot.style.left = r.r - 5 + "px";
      dot.style.top = r.t - 5 + "px";
      L.appendChild(dot);
    }
    linked.set(mark, parts);
  }

  function layout(mode) {
    const L = getLayer();
    clear();
    L.dataset.mode = mode;
    L.style.visibility = "visible";
    if (mode === "off" || !document.body) return;

    const items = [];
    const rs = roots();
    for (const rt of rs) {
      for (const m of rt.querySelectorAll(TARGETS)) {
        if (items.length >= MAX_MARKS) break;
        const cr = m.getBoundingClientRect();
        if (!isHidden(m, cr)) items.push({ m, top: cr.top, left: cr.left });
      }
    }
    if (!items.length) return;
    items.sort((a, b) => a.top - b.top || a.left - b.left);

    const grid = new Grid();
    collectObstacles(grid, rs);
    const maxX = Math.max(document.documentElement.clientWidth, document.body.scrollWidth);

    // 先全部建立並量尺寸（一次讀取，避免反覆重排）
    L.dataset.mode = "measure";
    const bubbles = items.map(({ m }) => {
      const b = document.createElement("div");
      b.className = "eft-hl-bubble" + stOf(m);
      b.textContent = noteOf(m);
      L.appendChild(b);
      return b;
    });
    const sizes = bubbles.map((b) => [b.offsetWidth, b.offsetHeight]);

    items.forEach(({ m }, i) => place(m, bubbles[i], sizes[i][0], sizes[i][1], grid, maxX, mode));
    L.dataset.mode = mode;
  }

  // 滑鼠移到名字上：顯示完整標籤
  function onHover(e, show) {
    if (root.EftNotes !== api) return;   // 已被新版取代
    const t = e.composedPath ? e.composedPath()[0] : e.target; // 穿過 Shadow DOM 找到真正的元素
    const m = t && t.closest && t.closest(TARGETS);
    const p = m && linked.get(m);
    if (!p) return;
    p.bubble.classList.toggle("show", show);
    if (p.leader) p.leader.classList.toggle("show", show);
  }
  const over = (e) => onHover(e, true), out = (e) => onHover(e, false);
  document.addEventListener("mouseover", over, true);
  document.addEventListener("mouseout", out, true);

  function retire() {
    document.removeEventListener("mouseover", over, true);
    document.removeEventListener("mouseout", out, true);
    clear();
    if (layer) layer.remove();
    layer = null;
  }
  const api = { layout, clear, hide, roots, retire };
  root.EftNotes = api;
})(self);
