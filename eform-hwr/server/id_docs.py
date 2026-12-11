# -*- coding: utf-8 -*-
"""
id_docs.py — 身分證／居留證（整頁用 VLM 讀，再用規則比對；沿用 v0.5.0 的判斷）

  check_id_card()  需求文件 5.7：身分證字號、姓名是否與系統一致
  id_fronts()      v19：找出身分證正面、轉正，裁下紅字的身分證字號給模型單獨讀（字號要通過檢查碼）
  check_arc()      需求文件 5.6：外僑永久居留證 → 通過；其他居留證 → 居留期限須晚於審核日
  expiry_crops()   居留證的欄位標籤是紅字：找出每一行紅字，連同下方一行裁成小圖，給模型單獨讀「居留期限」
  strip_repeats()  整張讀到一直重複同一個字時切掉重複的部分
  身分證字號屬敏感個資：結果只顯示遮罩後的字號（前 2 碼＋末 4 碼）。
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Optional

import cv2
import numpy as np

ID_RE = re.compile(r"[A-Z][1289A-D]\d{8}")
_MONTHS = {m: i + 1 for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}


def mask_id(s: Optional[str]) -> str:
    if not s:
        return "—"
    s = s.strip().upper()
    return s[:2] + "*" * max(0, len(s) - 6) + s[-4:] if len(s) > 6 else s


def id_matches(sys_id: str, got: str) -> bool:
    """v17：系統字號可能有遮罩（現場系統畫面是第 3～8 碼打 *，例如 A1******89）→ 只比對沒遮住的字"""
    if "*" not in sys_id:
        return sys_id == got
    return len(sys_id) == len(got) and all(a == "*" or a == b for a, b in zip(sys_id, got))


def _norm(s: str) -> str:
    return re.sub(r"[\s\W_]", "", s or "")


def find_after(lines: list[str], label_re: str) -> Optional[str]:
    """標籤（例如「姓名」）後面的值：同一行標籤後的文字，否則取下一行"""
    for i, ln in enumerate(lines):
        m = re.search(label_re, ln)
        if not m:
            continue
        rest = ln[m.end():].strip(" ：:|")
        if rest:
            return rest
        if i + 1 < len(lines):
            return lines[i + 1].strip(" ：:|")
    return None


def find_dates(text: str) -> list[dt.date]:
    out = []
    t = text.upper()
    for m in re.finditer(r"(\d{2,4})\s*[./\-年]\s*(\d{1,2})\s*[./\-月]\s*(\d{1,2})", t):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y = y + 1911 if y < 1000 else y
        try:
            out.append(dt.date(y, mo, d))
        except ValueError:
            pass
    for m in re.finditer(r"(\d{1,2})\s*(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\.?\s*(\d{4})", t):
        try:
            out.append(dt.date(int(m.group(3)), _MONTHS[m.group(2)], int(m.group(1))))
        except ValueError:
            pass
    return out


def check_id_card(lines: list[str], system_id: Optional[str], system_name: Optional[str], normalize_name,
                  focus_ids: Optional[list[str]] = None, focus_bad: Optional[list[str]] = None, located: bool = False,
                  page_ids: bool = True) -> dict:
    """v19：focus_ids／focus_bad：從紅字字號讀到、檢查碼正確／不對的字號（見 id_fronts）；located：有找到身分證正面
    整頁讀到的字號也要通過檢查碼才採用；檢查碼不對的只當成「讀錯」→ 需人工核對，不判退件
    v20：page_ids=False（紅字字號已經讀到）→ 整頁讀到的文字只用來比姓名，不再從裡面找字號（前一段成功就不往下走）"""
    text = "".join(lines)
    checks = []
    page_ok, page_bad = ids_in(text) if page_ids else ([], [])
    ok_ids = sorted(set(focus_ids or []) | set(page_ok))
    bad_ids = sorted((set(focus_bad or []) | set(page_bad)) - set(ok_ids))
    src = "（紅字字號）" if focus_ids else ""
    sys_id = (system_id or "").strip().upper().replace("＊", "*")
    masked = "*" in sys_id
    rule_id = "身分證｜身分證字號與系統一致"
    if not lines and not ok_ids and not bad_ids:
        checks.append({"rule": rule_id, "result": "NEEDS_REVIEW", "detail": "身分證影像讀不到任何文字（空白或品質不佳），請人工核對"})
    elif not sys_id:
        checks.append({"rule": rule_id, "result": "NEEDS_REVIEW", "detail": "系統沒有身分證字號，無法比對"})
    elif any(id_matches(sys_id, i) for i in ok_ids + bad_ids):   # 和系統相同就一定沒讀錯（遮罩的系統字號只比沒遮住的字）
        hit = "（紅字字號）" if any(id_matches(sys_id, i) for i in (focus_ids or []) + (focus_bad or [])) else ""
        checks.append({"rule": rule_id, "result": "PASS",
                       "detail": f"身分證字號 {mask_id(sys_id)} 一致{hit}" + ("（系統字號有遮罩，只比對沒遮住的字）" if masked else "")})
    elif ok_ids:
        checks.append({"rule": rule_id, "result": "RETURN",
                       "detail": f"身分證上的字號 {', '.join(mask_id(i) for i in ok_ids)} 與系統 {mask_id(sys_id)} 不同{src}"})
    elif bad_ids:
        checks.append({"rule": rule_id, "result": "NEEDS_REVIEW",
                       "detail": f"讀到的字號 {', '.join(mask_id(i) for i in bad_ids)} 檢查碼不對（可能是字看不清楚讀錯），請人工核對"})
    else:
        checks.append({"rule": rule_id, "result": "NEEDS_REVIEW",
                       "detail": "身分證上找不到身分證字號" + ("" if located else "（也找不到身分證正面）") + "，請人工核對"})

    rule_nm = "身分證｜姓名與系統一致"
    name = find_after(lines, r"姓\s*名")
    if not lines:
        pass
    elif not system_name:
        checks.append({"rule": rule_nm, "result": "NEEDS_REVIEW", "detail": "系統沒有中文姓名，無法比對"})
    elif name and normalize_name(name) == normalize_name(system_name):
        checks.append({"rule": rule_nm, "result": "PASS", "detail": f"身分證姓名「{name}」= 系統「{system_name}」"})
    elif normalize_name(system_name) and normalize_name(system_name) in normalize_name(text):
        checks.append({"rule": rule_nm, "result": "PASS", "detail": f"身分證上有「{system_name}」"})
    elif name:
        checks.append({"rule": rule_nm, "result": "NEEDS_REVIEW",
                       "detail": f"身分證姓名讀到「{name}」，系統為「{system_name}」，請人工核對"})
    else:
        checks.append({"rule": rule_nm, "result": "NEEDS_REVIEW", "detail": "身分證上找不到姓名欄，請人工核對"})
    # 結果只保留遮罩後的字號，不存完整證號
    shown = [f"【紅字字號】{mask_id(i)}" for i in (focus_ids or [])] + lines   # 結果頁「讀到的文字」也顯示紅字字號讀到什麼（遮罩）
    safe = [ID_RE.sub(lambda m: mask_id(m.group(0)), ln) for ln in shown]
    return {"doc": "身分證", "lines": safe[:40], "checks": checks, "located": bool(located)}


# ---------------- 居留期限：紅字標籤定位 ----------------
#   整張證件一次給模型讀，常被防偽底紋干擾（例如一直重複同一個字），讀不到居留期限。
#   居留證的欄位標籤（「居留期限 Date of expiry」等）是紅字、日期是黑字印在標籤正下方：
#   找出每一行紅字 → 連同下方一行裁成小圖、放大 → 給模型單獨讀，讀到「居留期限」那一張就用它的日期。
EXPIRY_LABEL_RE = re.compile(r"居\s*留\s*期\s*限|有\s*效\s*期\s*限|DATE\s+OF\s+EXPIRY|EXPIR(?:Y|ATION)\s+DATE", re.I)
# Only allow known label decorations between the label and its date.
_EXPIRY_PREFIX = re.compile(r"[\s|:：()（）\[\]\-]*(?:(?:DATE\s+OF\s+EXPIRY|EXPIR(?:Y|ATION)\s+DATE|居留期限|有效期限|Y\s*/\s*M\s*/\s*D)[\s|:：()（）\[\]\-]*)*", re.I)
_DATE_TOKEN = re.compile(r"(?<!\d)(?:\d{2,4}\s*[./\-年]\s*\d{1,2}\s*[./\-月]\s*\d{1,2}(?!\d)|\d{1,2}\s*(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\.?\s*\d{4}(?!\d))", re.I)


def _label_dates(text: str) -> set[dt.date]:
    dates = set()
    for label in EXPIRY_LABEL_RE.finditer(text):
        tail = text[label.end():]
        prefix = _EXPIRY_PREFIX.match(tail)
        m = _DATE_TOKEN.match(tail, prefix.end())
        if m:
            dates.update(find_dates(m.group()))
    return dates


def _mrz_expiries(text: str, review_date: dt.date) -> set[dt.date]:
    """TD1 line 2: birth/check/sex/expiry/check/nationality. Both checks required.
    No guessing OCR digits; no raw MRZ added to result details.
    """
    compact = re.sub(r"[\s|]+", "", text.upper())
    def valid(value, check):
        return sum(int(c) * (7, 3, 1)[i % 3] for i, c in enumerate(value)) % 10 == int(check)
    out = set()
    for m in re.finditer(r"(\d{6})(\d)[MF<](\d{6})(\d)[A-Z]{3}(?=[A-Z0-9<])", compact):
        birth, bc, expiry, ec = m.groups()
        if not (valid(birth, bc) and valid(expiry, ec)):
            continue
        try:
            by = 2000 + int(birth[:2])
            if by > review_date.year:
                by -= 100
            b = dt.date(by, int(birth[2:4]), int(birth[4:]))
            # Resolve century only within a bounded modern-document window.
            y = (review_date.year // 100) * 100 + int(expiry[:2])
            candidates = [dt.date(yy, int(expiry[2:4]), int(expiry[4:])) for yy in (y-100, y, y+100) if review_date.year-30 <= yy <= review_date.year+30]
            out.update(d for d in candidates if b <= review_date and b < d)
        except ValueError:
            continue
    return out


def _red_label_lines(img) -> list[tuple]:
    """紅色印刷字 → 合成一行一行的外框 (x, y, w, h)，由上到下"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = cv2.bitwise_or(cv2.inRange(hsv, (0, 60, 60), (12, 255, 255)), cv2.inRange(hsv, (165, 60, 60), (180, 255, 255)))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 3)))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    comps = [tuple(int(v) for v in st[i][:4]) for i in range(1, n) if st[i][4] >= 15 and 5 <= st[i][3] <= 60]
    comps.sort(key=lambda c: (c[1], c[0]))
    lines = []
    for x, y, w, h in comps:
        for L in lines:   # 同一行：垂直重疊、水平距離不遠
            lx, ly, lw, lh = L
            if (min(y + h, ly + lh) - max(y, ly) > 0.4 * min(h, lh)
                    and x - (lx + lw) < 3 * max(h, lh) and lx - (x + w) < 3 * max(h, lh)):
                nx, ny = min(x, lx), min(y, ly)
                L[:] = [nx, ny, max(x + w, lx + lw) - nx, max(y + h, ly + lh) - ny]
                break
        else:
            lines.append([x, y, w, h])
    return sorted((tuple(L) for L in lines if L[2] >= 2.5 * L[3]), key=lambda b: (b[1], b[0]))


def stack_crops(crops: list):
    """v8.2：所有紅字小圖由上往下疊成一張（中間留白），模型只要讀一次"""
    if not crops:
        return None
    gap = 28
    W = max(c.shape[1] for c in crops)
    H = sum(c.shape[0] for c in crops) + gap * (len(crops) - 1)
    out = np.full((H, W, 3), 255, np.uint8)
    y = 0
    for c in crops:
        out[y:y + c.shape[0], :c.shape[1]] = c
        y += c.shape[0] + gap
    return out


def expiry_from_text(text: str) -> Optional[str]:
    """只接受與效期標籤明確相連且唯一的日期，供 check_arc 使用。"""
    dates = _label_dates(text or "")
    if len(dates) == 1:
        return "居留期限 Date of expiry " + next(iter(dates)).strftime("%Y/%m/%d")
    return None


def expiry_crops(img, limit: int = 8) -> list:
    """每一行紅字標籤連同下方一行（日期印在標籤正下方）裁成小圖，放大到字夠大給模型讀"""
    H, W = img.shape[:2]
    out = []
    for x, y, w, h in _red_label_lines(img)[:limit]:
        x0, y0 = max(0, x - h), max(0, y - h // 2)
        x1, y1 = min(W, x + max(int(w * 1.4), h * 14)), min(H, y + int(h * 5))
        c = img[y0:y1, x0:x1]
        if c.size == 0:
            continue
        f = max(1.0, 110 / c.shape[0])
        out.append(cv2.resize(c, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC))
    return out


# ---------------- v17：先找出卡片位置，再裁「居留期限」那一格 ----------------
#   附件常是正反面放在同一頁（左右並排、上下排、轉 90°），或只有正面；整頁找紅字會被背面、背景、其他紅字干擾
#   1. find_cards：找出頁面上每一張卡（卡片比例 85.6 × 54 mm）；正反面緊貼在一起時沿長邊切成兩張；整頁就是一張卡也可以
#   2. warp：每張卡拉成標準大小的橫式卡片（斜拍、歪掉、轉 90° 都拉正）
#   3. orient_front：正面中間有一塊綠色台灣地圖（背面只有右上角小徽章）→ 有地圖的是正面；地圖在右半邊 → 卡片倒過來，轉 180°
#   4. located_expiry_crops：轉正後的正面，「居留期限 Date of expiry」固定在左下（依 8 張真實居留證量的位置）
#      → 找這一帶的紅字標籤，從標籤裁到下面那一行日期；紅字太淡找不到 → 固定裁這一塊
#   都找不到（例如舊式居留證、永久居留證）→ 照原本的 expiry_crops（整頁找紅字）
CARD_W, CARD_H = 1000, 631
EXP_LABEL_Y = 0.68                    # 標籤中心（卡片高度的比例；實測 0.66～0.72）
EXP_BOX = (0.0, 0.645, 0.34, 0.81)    # 找不到紅字時固定裁的範圍（上緣在出生日期那一行下面）


def _order(pts):
    pts = np.array(pts, np.float32)
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], np.float32)


def _split_quad(q, r):
    """一個框裡是幾張卡：比例像一張卡 → 1 張；正反面緊貼（左右並排約 3.2、上下疊約 1.26）→ 沿長邊切成 2 張"""
    if 1.35 <= r <= 1.85:
        return [q]
    if 2.7 <= r <= 3.6 or 1.12 <= r < 1.35:
        tl, tr, br, bl = q
        if np.linalg.norm(tr - tl) >= np.linalg.norm(bl - tl):
            mt, mb = (tl + tr) / 2, (bl + br) / 2
            return [np.array([tl, mt, mb, bl], np.float32), np.array([mt, tr, br, mb], np.float32)]
        ml, mr = (tl + bl) / 2, (tr + br) / 2
        return [np.array([tl, tr, mr, ml], np.float32), np.array([ml, mr, br, bl], np.float32)]
    return []


def find_cards(img) -> list:
    """頁面上每張卡的 4 個角（左上、右上、右下、左下）"""
    H, W = img.shape[:2]
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    fg = ((hsv[:, :, 1] > 28) | (gray < 200)).astype(np.uint8) * 255   # 卡片有顏色、白紙沒有
    k = max(5, int(min(H, W) * 0.012)) | 1
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8), iterations=2)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    cs, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in sorted(cs, key=cv2.contourArea, reverse=True):
        a = cv2.contourArea(c)
        if a < 0.03 * H * W:
            break
        (cx, cy), (w, h), ang = cv2.minAreaRect(c)
        if min(w, h) < 1 or a / (w * h) <= 0.70:   # 太不像長方形（雷射標籤很淡時邊緣會缺一角，所以不要求太嚴）
            continue
        out += _split_quad(_order(cv2.boxPoints(((cx, cy), (w, h), ang))), max(w, h) / min(w, h))
    if not out:   # 整頁就是卡片（掃描或照片已經裁好）
        out = _split_quad(np.array([[0, 0], [W - 1, 0], [W - 1, H - 1], [0, H - 1]], np.float32), max(H, W) / min(H, W))
    return out


def warp_card(img, quad):
    """拉成橫式的標準卡片（直的先轉成橫的；上下方向由 orient_front 判斷）"""
    tl, tr, br, bl = quad
    if np.linalg.norm(bl - tl) > np.linalg.norm(tr - tl):
        quad = np.array([bl, tl, tr, br], np.float32)
    M = cv2.getPerspectiveTransform(quad, np.float32([[0, 0], [CARD_W, 0], [CARD_W, CARD_H], [0, CARD_H]]))
    return cv2.warpPerspective(img, M, (CARD_W, CARD_H), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))


def orient_front(card):
    """正面 → 轉正後的卡；背面或認不出來 → None
    依據：正面中間的綠色台灣地圖（實測佔卡片 2.4～3.1%，中心 x 約 0.42～0.47；背面的綠色徽章不到 1%）"""
    hsv = cv2.cvtColor(card, cv2.COLOR_BGR2HSV)
    g = cv2.morphologyEx(cv2.inRange(hsv, (30, 70, 90), (85, 255, 255)), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, _, st, cen = cv2.connectedComponentsWithStats(g, 8)
    if n <= 1:
        return None
    k = 1 + int(np.argmax(st[1:, 4]))
    if st[k, 4] / g.size < 0.015:
        return None
    return cv2.rotate(card, cv2.ROTATE_180) if cen[k][0] > card.shape[1] / 2 else card


def located_expiry_crops(img) -> list:
    """每張認得出的正面裁一張「居留期限＋日期」的圖（通常只有一張）；認不出卡片 → 空清單"""
    out = []
    for q in find_cards(img):
        front = orient_front(warp_card(img, q))
        if front is None:
            continue
        H, W = front.shape[:2]
        cands = [(x, y, w, h) for x, y, w, h in _red_label_lines(front)
                 if x < 0.2 * W and x + w < 0.45 * W and 0.55 * H < y + h / 2 < 0.80 * H]
        if cands:
            x, y, w, h = min(cands, key=lambda b: abs(b[1] + b[3] / 2 - EXP_LABEL_Y * H))
            x0, y0, x1, y1 = 0, max(0, y - h // 2), int(0.34 * W), min(H, y + int(h * 4.2))
        else:
            x0, y0, x1, y1 = (int(v * (W if i % 2 == 0 else H)) for i, v in enumerate(EXP_BOX))
        c = front[y0:y1, x0:x1]
        if c.size:
            f = max(1.0, 220 / c.shape[0])
            out.append(cv2.resize(c, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC))
    return out


# ---------------- v19：身分證字號 —— 框出正面、轉正、再裁紅字字號（和居留證的抓法類似） ----------------
#   整張身分證一次給模型讀，字號常被底紋、照片干擾讀錯；身分證正面的統一編號（身分證字號）是紅字
#   1. find_cards／warp_card：找出頁面上每一張卡、拉成標準大小的橫式卡片（和居留證共用）
#   2. id_red_line：卡片上找「像一串身分證字號」的紅字行（寬是高的 4～18 倍、佔卡片寬 10%～55%）→ 找得到的就是正面
#   3. 紅字行在卡片上半部 → 卡片倒過來，先轉 180°；字號讀不到時再把小圖轉 180° 讀一次（讀到了就連卡片一起轉）
#   4. 裁下紅字行、放大給模型讀；讀不到再讀「只留紅字」的版本（底紋、照片全部擦掉）
#   5. 讀到的字號要通過檢查碼才採用（讀錯一個字幾乎都會被檢查碼擋下）→ 不會因為讀錯字就判退件
#   找不到正面（例如照片背景太亂、只有背面）→ 整頁找紅字行（疊成一張讀一次）→ 再不行才照以前整頁讀
_ID_LETTERS = "ABCDEFGHJKLMNPQRSTUVXYWZIO"   # A=10 … H=17, J=18 … V=29, X=30, Y=31, W=32, Z=33, I=34, O=35
_ID_LOOSE = re.compile(r"[A-Z][0-9A-DOILSZB]{9}")
_DIGIT_FIX = str.maketrans({"O": "0", "I": "1", "L": "1", "S": "5", "Z": "2", "B": "8"})


def id_checksum_ok(s: str) -> bool:
    """身分證字號／居留證號的檢查碼（舊式居留證號第 2 碼是英文字母 A～D：取字母代碼的個位數）"""
    s = (s or "").upper()
    if not ID_RE.fullmatch(s):
        return False
    n = _ID_LETTERS.index(s[0]) + 10
    d2 = int(s[1]) if s[1].isdigit() else (_ID_LETTERS.index(s[1]) + 10) % 10
    total = n // 10 + (n % 10) * 9 + d2 * 8 + sum(int(c) * w for c, w in zip(s[2:9], range(7, 0, -1))) + int(s[9])
    return total % 10 == 0


def ids_in(text: str) -> tuple[list[str], list[str]]:
    """從模型讀到的文字找身分證字號 → (檢查碼正確的, 檢查碼不對的)
    第 3～10 碼只能是數字：模型把 0 讀成 O、1 讀成 I 這類常見的混淆先換回數字，再用檢查碼確認"""
    compact = re.sub(r"[\s\-_.·・,，:：|]", "", (text or "").upper())
    ok, bad = [], []
    for m in re.finditer(r"(?=(" + _ID_LOOSE.pattern + r"))", compact):   # 每個起點都試（前面多黏一個字也找得到）
        raw = m.group(1)
        cand = raw[:2] + raw[2:].translate(_DIGIT_FIX)
        if raw[1] not in "ABCD":
            cand = cand[0] + cand[1].translate(_DIGIT_FIX) + cand[2:]
        if not ID_RE.fullmatch(cand):
            continue
        (ok if id_checksum_ok(cand) else bad).append(cand)
    return sorted(set(ok)), sorted(set(bad) - set(ok))


def _id_line_ok(w: int, h: int, W: int) -> bool:
    return 4 <= w / max(h, 1) <= 18 and 0.10 * W <= w <= 0.55 * W


def id_red_line(card) -> Optional[tuple]:
    """標準大小的卡片上「像身分證字號」的紅字行 (x, y, w, h)；沒有 → None（背面或認不出來）"""
    H, W = card.shape[:2]
    cands = [b for b in _red_label_lines(card) if _id_line_ok(b[2], b[3], W) and b[3] >= 0.025 * H]
    return max(cands, key=lambda b: b[2] * b[3]) if cands else None


def _crop_line(img, box, target_h: int = 110):
    H, W = img.shape[:2]
    x, y, w, h = box
    x0, y0 = max(0, x - int(0.6 * h)), max(0, y - h // 2)
    x1, y1 = min(W, x + w + int(0.6 * h)), min(H, y + h + h // 2)
    c = img[y0:y1, x0:x1]
    if c.size == 0:
        return None
    f = max(1.0, target_h / c.shape[0])
    return cv2.resize(c, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)


def red_only(crop):
    """只留紅字：紅色的筆畫變黑、其他（底紋、照片、黑色印刷字）全部變白"""
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    m = cv2.bitwise_or(cv2.inRange(hsv, (0, 50, 50), (12, 255, 255)), cv2.inRange(hsv, (160, 50, 50), (180, 255, 255)))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    out = np.full_like(crop, 255)
    out[m > 0] = (0, 0, 0)
    return out


def edge_cards(img) -> list:
    """用邊緣找卡片（身分證底色很淡，find_cards 用顏色可能會把整張卡當成白紙）：找像卡片比例的長方形外框"""
    H, W = img.shape[:2]
    gray = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    e = cv2.Canny(gray, 30, 90)
    k = max(3, int(min(H, W) * 0.004)) | 1
    e = cv2.morphologyEx(e, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8), iterations=2)
    cs, _ = cv2.findContours(e, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in sorted(cs, key=cv2.contourArea, reverse=True)[:6]:
        (cx, cy), (w, h), ang = cv2.minAreaRect(c)
        if min(w, h) < 1 or w * h < 0.03 * H * W or w * h > 0.97 * H * W:
            continue
        if cv2.contourArea(cv2.convexHull(c)) / (w * h) <= 0.80:
            continue
        out += _split_quad(_order(cv2.boxPoints(((cx, cy), (w, h), ang))), max(w, h) / min(w, h))
    return out


def id_fronts(img) -> list[dict]:
    """頁面上每張認得出的身分證正面：{"card": 轉正後的卡片, "crop": 紅字字號小圖, "flipped": 有沒有先轉 180°}
    先用顏色找卡片（和居留證共用 find_cards），找不到正面再用邊緣找"""
    out = _fronts_in(img, find_cards(img))
    return out or _fronts_in(img, edge_cards(img))


def _fronts_in(img, quads) -> list[dict]:
    out = []
    for q in quads:
        card = warp_card(img, q)
        box = id_red_line(card)
        if box is None:
            continue
        x, y, w, h = box
        flipped = y + h / 2 < CARD_H / 2   # 字號在卡片下半部；在上半部 → 卡片倒過來
        if flipped:
            card = cv2.rotate(card, cv2.ROTATE_180)
            box = (CARD_W - x - w, CARD_H - y - h, w, h)
        crop = _crop_line(card, box)
        if crop is not None:
            out.append({"card": card, "crop": crop, "flipped": flipped})
    return out


def id_page_crops(img, limit: int = 4) -> list:
    """找不到卡片時：整頁找「像身分證字號」的紅字行，裁成小圖（由大到小，最多 limit 張）"""
    H, W = img.shape[:2]
    lines = [b for b in _red_label_lines(img) if 4 <= b[2] / max(b[3], 1) <= 18 and b[2] >= 0.04 * W]
    lines.sort(key=lambda b: -b[2] * b[3])
    out = []
    for b in lines[:limit]:
        c = _crop_line(img, b)
        if c is not None:
            out.append(c)
    return out


# 整張證件讀到一直重複（例如「郵郵郵郵…」）：同一段 1～4 個字連續重複 6 次以上，就從那裡切掉
_REPEAT_RE = re.compile(r"(.{1,4}?)\1{5,}")


def strip_repeats(lines: list[str]) -> tuple[list[str], bool]:
    """回傳（切掉重複後的各行, 有沒有發生重複）"""
    out, looped = [], False
    for ln in lines:
        m = _REPEAT_RE.search(ln)
        if m:
            looped = True
            ln = ln[:m.start()].strip()
        if ln:
            out.append(ln)
    return out, looped


def check_arc(lines: list[str], review_date: dt.date, focus: Optional[list[str]] = None) -> dict:
    """focus：從紅字「居留期限」小圖讀到的文字（見 expiry_crops）；有讀到日期就優先用它"""
    text = "\n".join(lines)
    up = text.upper()
    rule = "居留證｜效期晚於審核日"
    checks = []
    kind = None
    focus_dates = set().union(*(_label_dates(t) for t in (focus or [])))
    label_dates = _label_dates(text)
    mrz_dates = _mrz_expiries(text, review_date)
    printed_dates = set(find_dates(text))
    if not lines and not focus_dates:
        checks.append({"rule": rule, "result": "NEEDS_REVIEW", "detail": "居留證影像讀不到任何文字（空白或品質不佳），請人工核對"})
    elif not focus_dates and re.search(r"外僑永久居留證|ALIEN\s+PERMANENT\s+RESIDENT\s+CERTIFICATE|\bAPRC\b", text, re.I) and not label_dates and not mrz_dates:
        kind = "永久居留證"
        checks.append({"rule": rule, "result": "PASS", "detail": "外僑永久居留證，沒有效期，直接通過"})
    else:
        kind = "居留證"
        confirmed = focus_dates | label_dates | mrz_dates
        expiry = None
        source = ""
        reason = ""
        if len(confirmed) > 1:
            reason = "居留期限候選值不一致，請人工核對"
        elif focus_dates or label_dates:
            expiry = next(iter(confirmed))
            source = "欄位裁切" if focus_dates else "居留期限標籤配對"
            if mrz_dates:
                source += "、MRZ 檢查碼交叉驗證"
        elif len(mrz_dates) == 1 and mrz_dates <= printed_dates and EXPIRY_LABEL_RE.search(text):
            expiry = next(iter(mrz_dates))
            source = "正面日期與 MRZ 出生及效期檢查碼交叉驗證"
        else:
            reason = "無法可靠配對居留期限標籤與日期，請人工核對"
            if mrz_dates:
                reason += "（MRZ 候選：" + ", ".join(map(str, sorted(mrz_dates))) + "；缺少正面佐證）"
            elif printed_dates:
                reason += "（最晚日期候選：" + str(max(printed_dates)) + "；不可直接當作效期）"
        if expiry is None:
            checks.append({"rule": rule, "result": "NEEDS_REVIEW", "detail": reason})
        else:
            valid = expiry > review_date
            checks.append({"rule": rule, "result": "PASS" if valid else "RETURN",
                           "detail": f"居留期限 {expiry} {'晚於' if valid else '早於或等於'}審核日 {review_date}（{source}）"})
    shown = [f"【居留期限欄】{t}" for t in (focus or [])] + lines   # 結果頁「讀到的文字」也顯示居留期限小圖讀到什麼
    safe = [ID_RE.sub(lambda m: mask_id(m.group(0)), ln) for ln in shown]
    return {"doc": "居留證", "kind": kind, "lines": safe[:40], "checks": checks}
