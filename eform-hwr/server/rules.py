# -*- coding: utf-8 -*-
"""
rules.py — 規則驗證（對應需求文件 5.2～5.7；沿用 eform-review v0.5.0 的判斷原則）

  - 任何低信心、讀不到、對不上範本 → 需人工核對；不能因辨識失敗就當成正常（需求文件 7.4）
  - 簽名欄以「有沒有筆跡」判定是否已簽（前置處理做的，這一步很可靠）；文字辨識只拿來和系統姓名比對
  - 姓名比對只有「讀不到任何文字」會判退件；字不同只會需人工核對（OCR 讀錯一兩個字不代表簽錯人）
  - 同意書日期、服務單位：只記錄，不審核
  - 2026-12-07：保密同意書兩處簽名有一處和系統姓名相符即通過（check_names_any）
  - 2026-12-07：經費流水號和系統比對（不同 → 需人工核對；校外人士不檢查）；系統起訖日落在同意書期間之內也算通過
  - 依類別／身分規則「應附」的文件卻沒有附 → 退件（v2）
  - 日期／期間：兩種裁切圖互相驗證、只看數字序列、訖日自動沿用起日年月、信心只算數字（v3）
  - 期間：兩種裁切圖任一張和系統相同就通過（v5）
  - 姓名：直接比相似度（≥ 50% 通過、< 50% 需人工核對、讀不到文字 → 退件、英文有讀到就通過），不再使用信心（v6）
  - 簽名欄改讀「只留手寫」的圖（<欄位>_ink.png）再和系統姓名比對（v6）
  - 2026-12-06：恢復姓名比對（check_names）：同意書應簽欄、保密同意書兩處簽名都和系統姓名比對 —— 抓人員誤傳別人的檔案
  - v9（eform v11.3）：簽名只要「有簽」就通過（有筆跡即可），不再和系統姓名比對；
    期間只寫到月份（115.6~115.7、115.6~7）一律視為 起月月初～訖月月底（115/6/1～115/7/31），再和系統起訖日逐日比對
  ※ 最高原則：系統不會按任何「審核通過／退件」按鈕；「退件」只是顯示在結果頁與批次簽核頁上的建議，由承辦人員決定
"""
from __future__ import annotations

import calendar
import datetime as dt
import difflib
import re
from typing import Optional

CONF_OK_TEXT = 65     # 文字欄位信心門檻（0~100；v2 由 70 調降為 65）
CONF_OK_DIGIT = 60    # 數字／日期欄位信心門檻

try:
    from opencc import OpenCC  # pip install opencc-python-reimplemented
    _S2T = OpenCC("s2t")
except Exception:  # noqa
    _S2T = None


# ════════════════════════════════════════════════════════════════
# 文字處理
# ════════════════════════════════════════════════════════════════
def to_trad(s: Optional[str]) -> str:
    """模型偶爾把繁體字輸出成簡體（例如 張→张），統一轉回繁體"""
    if not s:
        return ""
    return _S2T.convert(s) if _S2T else s


def normalize_name(s: Optional[str]) -> str:
    if not s:
        return ""
    s = re.sub(r"[\s\W_\d]", "", s)
    return to_trad(s)


def similarity(a, b):
    if not a or not b:
        return None
    return round(difflib.SequenceMatcher(None, a, b).ratio(), 2)


def is_latin_name(s: Optional[str]) -> bool:
    if not s:
        return False
    latin = len(re.findall(r"[A-Za-z]", s))
    cjk = len(re.findall(r"[一-鿿]", s))
    return latin >= 2 and latin > cjk


CN_DIGIT = str.maketrans("〇零一二三四五六七八九", "00123456789")


def _nums(s: str) -> str:
    return (s or "").translate(CN_DIGIT)


_DATE_RE = re.compile(r"(\d{2,4})\s*[./\-年]\s*(\d{1,2})\s*[./\-月]\s*(\d{1,2})\s*日?|(?<!\d)(\d{3})(\d{2})(\d{2})(?!\d)")


def parse_dates(text: Optional[str]) -> list[dt.date]:
    """民國 115/12/01、115.12.1、1151201、115年12月1日，或西元 2026/12/01"""
    out = []
    for m in _DATE_RE.finditer(_nums(text)):
        y, mo, d = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(4), m.group(5), m.group(6))
        y, mo, d = int(y), int(mo), int(d)
        if y < 1000:
            y += 1911
        try:
            out.append(dt.date(y, mo, d))
        except ValueError:
            pass
    return out


def roc_to_date(s: Optional[str]) -> Optional[dt.date]:
    ds = parse_dates(s)
    return ds[0] if ds else None


# ════════════════════════════════════════════════════════════════
# 手寫日期解析（v3）：只看數字序列，不靠分隔符號
#   手寫的「.」「/」「~」很小，模型常讀成「、」或漏掉，所以只把數字依序抓出來，
#   再依「數字個數＋合理範圍」（年 100～199 或 1900～2100、月 1～12、日 1～31）套結構。
#   訖日沒寫年或年月時，自動沿用起日的年月（例如 115/10/4~6 → 115/10/4～115/10/6）。
# ════════════════════════════════════════════════════════════════
def digit_tokens(text: Optional[str]) -> list[int]:
    """把文字裡的數字依序抓出來；連寫的 1151201（民國）、20261201（西元）拆成年月日"""
    out = []
    for tok in re.findall(r"\d+", _nums(text or "")):
        if len(tok) == 7 and tok[0] == "1":
            out += [int(tok[:3]), int(tok[3:5]), int(tok[5:])]
        elif len(tok) == 8 and tok[:2] in ("19", "20"):
            out += [int(tok[:4]), int(tok[4:6]), int(tok[6:])]
        else:
            out.append(int(tok))
    return out


def _year(v: int) -> Optional[int]:
    """民國 100～199 或西元 1900～2100 → 西元年；其他不是年份"""
    if 100 <= v <= 199:
        return v + 1911
    if 1900 <= v <= 2100:
        return v
    return None


def _is_m(v): return 1 <= v <= 12
def _is_d(v): return 1 <= v <= 31


def _mk(y, m, d):
    try:
        return dt.date(y, m, d)
    except (ValueError, TypeError):
        return None


def fmt_roc(d: dt.date, prec: str = "day") -> str:
    return f"{d.year - 1911}/{d.month}" + (f"/{d.day}" if prec == "day" else "")


def parse_sign_date(text: Optional[str]) -> Optional[dt.date]:
    """簽名日期：數字依序為 年 月 日（例如「115 9 9」「115年9月9日」）"""
    t = digit_tokens(text)
    if len(t) >= 3 and _year(t[0]) and _is_m(t[1]) and _is_d(t[2]):
        return _mk(_year(t[0]), t[1], t[2])
    return None


def parse_period(text: Optional[str]) -> dict:
    """
    學習／僱用期間 → {ok, start, end, prec("day"/"month"), noyear, notes, tokens, reason}
      6 個數字  年 月 日 年 月 日           115.12.1~115.12.31
      5 個數字  年 月 日 月 日（訖日沿用年）  115.12.1~1.31（跨年自動 +1 年）
      4 個數字  年 月 日 日（沿用年月）       115.10.4~6
                年 月 年 月（月份範圍）       115.10~115.12（第 3 個數字是年份時）→ v9：視為 115/10/1～115/12/31
      3 個數字  年 月 月（月份範圍）          115年10-12月、115.6~7（只有第 2、3 個數字之間是「-」「~」「至」才這樣解讀）
                                              → v9：視為 起月月初～訖月月底
      沒寫年份  月 日 月 日 / 月 日 日         10/1~12/31（只比對月日）
    """
    raw = _nums(text or "")
    # 僅期間欄位：連寫的民國年月拆開；不影響簽名日期或居留證。
    raw = re.sub(r"(?<!\d)(1\d{2})(0[1-9]|1[0-2])(?!\d)", r"\1.\2", raw)
    tokens = digit_tokens(raw)
    correction = []
    # 明確起訖區間，且後方有完整三位民國年，才補前方漏掉的 1。
    parts = re.split(r"[~～至到–—]", raw)
    if len(parts) == 1:
        # 連寫日期以短橫線分隔，或兩個斜線／點號日期以短橫線分隔。
        parts = re.split(r"\s*-\s*", raw) if raw.count("-") == 1 else parts
    if len(parts) == 2:
        left, right = parts
        rt = digit_tokens(right)
        if len(rt) in (2, 3) and 100 <= rt[0] <= 199 and _is_m(rt[1]):
            fixed = re.sub(r"^(\s*)(\d{2})(?=\D|$)", r"\g<1>1\2", left, count=1)
            if fixed == left:
                fixed = re.sub(r"^(\s*)(\d{4}|\d{6})(?!\d)", r"\g<1>1\2", left, count=1)
            if fixed != left:
                fixed = re.sub(r"(?<!\d)(1\d{2})(0[1-9]|1[0-2])(?!\d)", r"\1.\2", fixed)
                lt = digit_tokens(fixed)
                if len(lt) == len(rt) and 100 <= lt[0] <= 199 and _is_m(lt[1]):
                    raw = fixed + "~" + right
                    tokens = digit_tokens(raw)
                    correction.append("起日年份少一位，依訖日三位民國年補上 1")
    first = _parse_tokens(tokens, raw)
    first["notes"] += correction
    if first["ok"]:
        return first
    # 明確區間不能因截掉一端而被誤判成單日。
    if re.search(r"[~～至到–—]", raw):
        # v20：只略過「~」左邊、第一個像年份的數字之前多讀的數字（例如上一行印刷字的「九」讀成 9）
        #   ~ 兩邊的日期一個數字都不動：起日從那個年份開始、訖日整段保留，兩邊都要解析成功才算
        #   （避免把讀錯的訖日切掉一段、湊出一個錯的期間而誤判退件）
        sides = re.split(r"[~～至到–—]", raw)
        if len(sides) == 2:
            lt, rt = digit_tokens(sides[0]), digit_tokens(sides[1])
            i = next((k for k, v in enumerate(lt) if _year(v)), None)
            if i and len(lt) - i >= 2 and rt:
                p = _parse_tokens(lt[i:] + rt, raw)
                if p["ok"]:
                    p["notes"] = correction + p["notes"] + [f"略過起日前面多讀的數字（{' '.join(map(str, lt[:i]))}）"]
                    p["tokens"] = tokens
                    return p
        return first
    # 模型有時會把上一行的印刷字讀成亂碼（例如「九」變成 9），或多讀一個括號：
    # 從第一個「像年份」的數字開始，往後取最長、而且解析得出來的一段
    n = len(tokens)
    for i in range(n):
        if not _year(tokens[i]):
            continue
        for j in range(n, i + 2, -1):
            if (i, j) == (0, n):
                continue
            p = _parse_tokens(tokens[i:j], raw)
            if p["ok"] and not (p["start"] == p["end"] and len(tokens[i:j]) == 3):
                dropped = tokens[:i] + tokens[j:]
                p["notes"].append(f"略過前後多讀的數字（{' '.join(map(str, dropped))}）")
                p["tokens"] = tokens
                return p
    return first


def _month_note(s: dt.date, e: dt.date) -> str:
    return f"只寫到月份，依預設視為 {fmt_roc(s)}～{fmt_roc(e)}（起月月初～訖月月底）"


def _parse_tokens(t: list, raw: str) -> dict:
    res = {"ok": False, "start": None, "end": None, "prec": None, "noyear": False, "notes": [], "tokens": t, "reason": ""}
    n = len(t)

    def done(s, e, prec, notes=()):
        if not s or not e:
            res["reason"] = "日期不合理（月份或日期超出範圍）"
            return res
        res.update(ok=True, start=s, end=e, prec=prec)
        res["notes"] += list(notes)
        return res

    y0 = _year(t[0]) if n else None
    if y0:
        if n == 6 and _year(t[3]) and _is_m(t[1]) and _is_m(t[4]):
            return done(_mk(y0, t[1], t[2]), _mk(_year(t[3]), t[4], t[5]), "day")
        if n == 5 and _is_m(t[1]) and _is_m(t[3]) and not _year(t[3]):
            s, e = _mk(y0, t[1], t[2]), _mk(y0, t[3], t[4])
            notes = [f"訖日只寫「{t[3]}/{t[4]}」，已自動沿用起日的年份"]
            if s and e and e < s:
                e = _mk(y0 + 1, t[3], t[4])
                notes.append("補上年份後訖日早於起日，判定為跨年（年份 +1）")
            return done(s, e, "day", notes)
        if n == 4 and _is_m(t[1]) and _year(t[2]) and _is_m(t[3]):
            # v9：只寫到月份（115.6~115.7）→ 起月月初～訖月月底（115/6/1～115/7/31），逐日比對
            y1 = _year(t[2])
            s, e = _mk(y0, t[1], 1), _mk(y1, t[3], calendar.monthrange(y1, t[3])[1])
            return done(s, e, "day", [_month_note(s, e)] if s and e else [])
        if n == 4 and _is_m(t[1]) and _is_d(t[2]) and _is_d(t[3]):
            s, e = _mk(y0, t[1], t[2]), _mk(y0, t[1], t[3])
            notes = [f"訖日只寫「{t[3]}」，已自動沿用起日的年月"]
            if s and e and e < s:
                res["reason"] = f"訖日只寫「{t[3]}」，沿用起日年月後早於起日"
                return res
            return done(s, e, "day", notes)
        if n == 3 and _is_m(t[1]) and _is_d(t[2]):
            # 3 個數字：可能是一個日期（115.10.12），也可能是月份範圍（115年10-12月）→ 看第 2、3 個數字之間的符號
            m = re.search(r"\d+(\D*?)\d+\s*月?\s*([-~～至到])\s*\d+", raw)   # v9：「115年6月~7月」的「月」可以夾在中間
            if m and _is_m(t[2]) and m.group(1).strip() != m.group(2) and t[2] >= t[1]:
                # v9：115.6~7 → 訖月沿用起日年份，再視為 115/6/1～115/7/31
                s, e = _mk(y0, t[1], 1), _mk(y0, t[2], calendar.monthrange(y0, t[2])[1])
                return done(s, e, "day", ["訖月只寫「%d」，已沿用起日的年份" % t[2]] + ([_month_note(s, e)] if s and e else []))
            if not re.search(r"[~～至到–—]", raw) and (not m or m.group(1).strip() == m.group(2)):
                d = _mk(y0, t[1], t[2])
                return done(d, d, "day", ["只填寫一個日期，起訖日相同"])
            res["reason"] = "只讀到 3 個數字，分不出是一個日期還是月份範圍"
            return res
    else:
        # 沒寫年份：只比對月日
        if n == 4 and _is_m(t[0]) and _is_d(t[1]) and _is_m(t[2]) and _is_d(t[3]):
            res["noyear"] = True
            return done((t[0], t[1]), (t[2], t[3]), "day", ["沒有寫年份，只比對月日"])
        if n == 3 and _is_m(t[0]) and _is_d(t[1]) and _is_d(t[2]):
            res["noyear"] = True
            return done((t[0], t[1]), (t[0], t[2]), "day", ["沒有寫年份，只比對月日；訖日沿用起日的月份"])
    res["reason"] = f"讀到 {n} 個數字（{' '.join(map(str, t)) or '無'}），對不上任何日期寫法"
    return res


def period_matches(p: dict, s0: dt.date, s1: dt.date) -> bool:
    if p["noyear"]:
        return (p["start"], p["end"]) == ((s0.month, s0.day), (s1.month, s1.day))
    if p["prec"] == "month":
        return (p["start"].year, p["start"].month, p["end"].year, p["end"].month) == (s0.year, s0.month, s1.year, s1.month)
    return (p["start"], p["end"]) == (s0, s1)


def period_within(p: dict, s0: dt.date, s1: dt.date) -> bool:
    """2026-12-07：系統的起訖日落在同意書的期間之內（同意書涵蓋系統聘期）也算通過
      例：同意書 115/12/5～115/12/24、系統 115/12/7～115/12/24 → 通過
      同意書比系統短（系統有幾天不在同意書期間內，例如同意書 115/12/7～115/12/24、系統 115/12/5～115/12/24）→ 照原本的規則
      只寫一個日期（起訖同一天）不適用：那不是一段期間，照原本的規則
      沒寫年份：系統起訖在同一年才比月日，跨年照原本的規則"""
    if p["start"] == p["end"]:
        return False
    if p["noyear"]:
        return s0.year == s1.year and p["start"] <= (s0.month, s0.day) <= (s1.month, s1.day) <= p["end"]
    return p["start"] <= s0 <= s1 <= p["end"]


def period_text(p: dict) -> str:
    if p["noyear"]:
        return f"{p['start'][0]}/{p['start'][1]}～{p['end'][0]}/{p['end'][1]}（未寫年份）"
    if p["prec"] == "month":
        return f"{fmt_roc(p['start'], 'month')}～{fmt_roc(p['end'], 'month')}（只寫到月份）"
    return f"{fmt_roc(p['start'])}～{fmt_roc(p['end'])}"


def field_reads(f: dict) -> list:
    """欄位的辨識結果：v3 起日期／期間會讀兩種裁切圖（原圖、擦除印刷字）"""
    return f.get("reads") or [{"variant": "原圖", "text": f.get("value"), "confidence": f.get("confidence")}]


def _conf(c):
    return "—" if c is None else c


# ════════════════════════════════════════════════════════════════
# 規則
# ════════════════════════════════════════════════════════════════
class Checks:
    def __init__(self):
        self.items = []

    def add(self, rule, ok, detail, level="RETURN"):   # 2026-12-03：不再分「疑似異常」，不符一律退件
        self.items.append({"rule": rule, "result": "PASS" if ok is True else ("NEEDS_REVIEW" if ok is None else level),
                           "detail": detail})

    def ret(self, rule, detail):
        """應附未附 → 退件（只是顯示，不會實際操作系統）"""
        self.items.append({"rule": rule, "result": "RETURN", "detail": detail})

    def info(self, rule, detail):
        self.items.append({"rule": rule, "result": "INFO", "detail": detail})


NAME_SIM_OK = 0.5     # v7：姓名相似度門檻（0~1，v6 為 0.6）。3 個字錯 1 個字約 0.67、2 個字錯 1 個字 0.5 → 通過；3 個字錯 2 個字約 0.33 → 需人工核對


def check_signed(F: dict, C: Checks, keys):
    """
    v9：簽名只要有簽就好 → 有筆跡即通過，不比對系統姓名（辨識文字只附在說明欄供參考）
      有筆跡                   → 通過
      空白                     → 退件（表單版面被修改過／放錯欄位時改成需人工核對，見 soften_for_caution）
      無法判斷（對不上範本等） → 需人工核對
    規則名稱沿用「<欄位> 已簽署」，結果頁與批次簽核頁的顯示不用改
    """
    for k in keys:
        f = F.get(k)
        if not f:
            continue
        if f["has_ink"] is None:
            C.add(f"{f['label']} 已簽署", None, STATUS_LABEL.get(f["status"], f["status"]))
            continue
        lang = "（英文）" if is_latin_name(f["value"]) else ""
        C.add(f"{f['label']} 已簽署", f["has_ink"], ("偵測到簽名" + lang) if f["has_ink"] else "空白")


def check_names(F: dict, expected_name: Optional[str], C: Checks, keys):
    """2026-12-06 恢復呼叫：同意書應簽欄、保密同意書兩處簽名，每一處都和系統姓名比對（v9～v11.5 曾改成有簽就好）"""
    """
    姓名比對（v6）：辨識文字直接和系統姓名比相似度，不再使用辨識信心
      和系統姓名完全相同      → 通過
      英文簽名、有讀到文字    → 通過（英文和中文姓名無法比相似度，只檢查有簽）
      相似度 ≥ 50%（v7）      → 通過，說明欄註明讀到什麼、相似度多少
      相似度 < 50%            → 需人工核對（可能只是模型讀錯，不判退件）
      讀不到任何文字          → 退件（欄位空白，或有筆跡但模型讀不出任何字）
      找不到欄位（對不上範本）→ 需人工核對
    相似度 = difflib.SequenceMatcher：2 × 相同字數 ÷ 兩邊字數加總（去掉空白、標點、數字，簡體轉繁體後再算）
    """
    if not expected_name:
        vals = {k: normalize_name(F[k]["value"]) for k in keys if k in F}
        C.add("簽名姓名", None, f"辨識文字={ {k: F[k]['value'] for k in vals} }；系統沒有姓名，請人工比對")
        return
    exp = normalize_name(expected_name)
    for k in keys:
        f = F.get(k)
        if not f:
            continue
        rule = f"{f['label']}｜與系統姓名一致"
        if f["status"] in ("ALIGN_FAILED", "ERROR", "NOT_UPLOADED", "SKIPPED"):
            C.add(rule, None, f"無法比對（欄位狀態：{STATUS_LABEL.get(f['status'], f['status'])}）")
            continue
        text = (f["value"] or "").strip()
        if f["status"] == "MISSING" or not text:
            why = "簽名欄空白" if f["status"] == "MISSING" else "有筆跡，但辨識不出任何文字"
            C.add(rule, False, f"讀不到任何文字（{why}）；系統姓名「{expected_name}」")
            continue
        if is_latin_name(text):
            C.add(rule, True, f"英文簽名「{text}」：有讀到文字即通過，不比對中文姓名")
            continue
        got = normalize_name(text)
        sim = similarity(got, exp) or 0.0
        detail = f"名字「{expected_name}」 vs 辨識：「{text}」"   # 相似度數字不寫出來，承辦人員只要知道像不像
        if got == exp:
            C.add(rule, True, detail + "（相同）")
        elif sim >= NAME_SIM_OK:
            C.add(rule, True, detail + "（相似，視為通過）")
        else:
            C.add(rule, None, detail + "（不明確）")


def check_names_any(F: dict, expected_name: Optional[str], C: Checks, keys):
    """
    2026-12-07：保密同意書的兩處簽名（本文姓名、簽章）：其中一處和系統姓名相符就通過，不用兩處都相符
      先照 check_names 逐處比對；有一處通過 → 另一處（不明確、讀不出字）也改成通過，說明欄註明是因為另一處已通過
      兩處都沒通過 → 照 check_names 原本的結果
      「○○ 已簽署」（有沒有簽）不受影響：其中一處空白，check_signed 照樣判退件
    """
    tmp = Checks()
    check_names(F, expected_name, tmp, keys)
    if any(c["result"] == "PASS" for c in tmp.items):
        ok = next(c["rule"].split("｜")[-2] for c in tmp.items if c["result"] == "PASS")
        for c in tmp.items:
            if c["result"] != "PASS":
                c["result"] = "PASS"
                c["detail"] = f"{c['detail']}；{ok}已和系統姓名相符，保密同意書兩處簽名有一處相符即通過"
    C.items += tmp.items


# ════════════════════════════════════════════════════════════════
# 缺件（應附未附）→ 退件
# ════════════════════════════════════════════════════════════════
# 前置處理（擴充套件）依「表單欄位說明」的類別／身分規則判斷每位人員應附哪些文件，
# 應附卻沒上傳的會寫進「欄位提醒」，格式：[5.2] 學習型態同意書：退件：缺件
#                                          [5.2] 學習型態同意書：需人工核對：缺件（身分未確定）
_MISSING_RE = re.compile(r"^\[([^\]]+)\]\s*(.+?)：(退件|疑似異常|需人工核對)：缺件")


def missing_docs(warnings) -> dict:
    """回傳 {文件名稱: (規則編號, "RETURN" 或 "NEEDS_REVIEW")}"""
    out = {}
    for w in warnings or []:
        m = _MISSING_RE.match(str(w).strip())
        if m:
            out[m.group(2).strip()] = (m.group(1), "RETURN" if m.group(3) in ("退件", "疑似異常") else "NEEDS_REVIEW")
    return out


def missing_doc_checks(missing: dict, skip=()) -> list:
    """缺件 → 退件；身分未確定（不確定是否應附）→ 需人工核對"""
    out = []
    for name, (rule_no, level) in missing.items():
        if any(k in name for k in skip):
            continue
        if level == "RETURN":
            out.append({"rule": f"{name}｜應附未附（缺件）", "result": "RETURN",
                        "detail": f"依規則 {rule_no}，這位人員的類別／身分應附「{name}」，但系統上沒有上傳 → 退件（請通知申請人補件）"})
        else:
            out.append({"rule": f"{name}｜非本校生缺件（身分未確定）", "result": "NEEDS_REVIEW",
                        "detail": f"依規則 {rule_no}，有上傳身分證或學生證／在職證明，推定為非本校生；外校生必附「{name}」、校外人士免附，"
                                  f"系統上沒有上傳，無法確定是哪一種 → 請人工確認身分"})
    return out


STATUS_LABEL = {"OK": "可辨識", "NEEDS_REVIEW": "需人工核對", "MISSING": "空白", "ALIGN_FAILED": "對不上範本",
                "NOT_UPLOADED": "未附", "ERROR": "錯誤", "SKIPPED": "未辨識"}


def validate_forms(F: dict, person: dict, has_consent: bool, has_conf: bool, missing: dict | None = None) -> list:
    """F：{欄位代碼: 欄位結果}（見 worker.py）；missing：missing_docs() 的結果"""
    missing = missing or {}
    consent_req = next((lv for n, (_, lv) in missing.items() if "同意書" in n and "保密" not in n), None)
    C = Checks()
    expected_name = person.get("name") or None
    hire = person.get("hireType") or "auto"
    expected_type = {"學習型": "scholar", "勞僱型": "assistant"}.get(hire)

    if has_consent:
        _validate_consent(F, person, expected_type, expected_name, C)
    else:
        if consent_req == "RETURN":
            C.ret("學習與勞僱型態同意書｜應附未附（缺件）", "依類別／身分規則應附學習與勞僱型態同意書，但沒有上傳 → 退件（請通知申請人補件）")
        elif consent_req == "NEEDS_REVIEW":
            C.add("學習與勞僱型態同意書｜非本校生缺件（身分未確定）", None,
                  "有上傳身分證或學生證／在職證明，推定為非本校生；外校生必附學習與勞僱型態同意書、校外人士免附，"
                  "系統上沒有上傳，無法確定是哪一種 → 請人工確認身分")
        else:
            C.info("學習與勞僱型態同意書", "未附；依類別／身分規則此人不須附（只審核保密同意書）")

    if not has_conf:
        C.ret("保密同意書｜應附未附（缺件）", "保密同意書所有類別都必須附（規則 5.5），但沒有上傳 → 退件（請通知申請人補件）")
    else:
        check_signed(F, C, ("p2.signer_name_body", "p2.signer_signature"))
        check_names_any(F, expected_name, C, ("p2.signer_name_body", "p2.signer_signature"))   # 2026-12-07：兩處有一處和系統姓名相符即可
        su = F["p2.service_unit"]
        C.info("保密同意書｜服務單位（不審核）", f"{su['value']}（信心 {su['confidence']}）" if su["has_ink"] else "未填")
        C.info("保密同意書｜日期（不審核）", _sign_date_info(F["p2.date"]))

    if has_consent:
        unreadable_signature_review(C)
    if person.get("serial"):
        C.info("流水號", f"系統經費流水號 {person['serial']}")
    return C.items


def unreadable_signature_review(C: Checks):
    """
    v17：型態同意書的簽名有筆跡、但辨識不出任何文字（常見於外國人的英文花式簽名）→ 不直接退件，改成需人工核對
      讀不懂不代表沒簽；承辦人員看懸浮卡的簽名截圖確認是簽名就好（也避免把塗改、勾選當成有簽而直接通過）
      偵測不到簽名（空白）照舊退件；不看保密同意書（保密同意書相符不能證明型態同意書那一格是簽名）
      需求 5.4 不判斷筆跡是否為本人，所以也不比對兩份簽名像不像
    """
    for c in C.items:
        if (c["rule"].startswith("學習與勞僱型態同意書｜") and c["rule"].endswith("｜與系統姓名一致")
                and c["result"] in ("RETURN", "ANOMALY") and "有筆跡，但辨識不出任何文字" in c["detail"]):
            c["result"] = "NEEDS_REVIEW"
            c["detail"] += "；有簽名但字跡辨識不清，請確認有簽名"


def _validate_consent(F, person, expected_type, expected_name, C: Checks):
    a, sch = F["p1.assistant_signature"], F["p1s.scholar_signature"]
    side = {"scholar": "左欄（獎助生／學習型）", "assistant": "右欄（兼任助理／勞僱型）"}
    signed = {"scholar": bool(sch["has_ink"]), "assistant": bool(a["has_ink"])}
    ink = f"左欄{'有' if signed['scholar'] else '無'}簽名、右欄{'有' if signed['assistant'] else '無'}簽名"
    rule = "學習與勞僱型態同意書｜簽在應簽欄位"
    if a["has_ink"] is None and sch["has_ink"] is None:
        C.add(rule, None, f"兩欄皆無法判斷（{STATUS_LABEL.get(sch['status'])}／{STATUS_LABEL.get(a['status'])}）")
        col = expected_type or "assistant"
    elif expected_type:
        other = "assistant" if expected_type == "scholar" else "scholar"
        col = expected_type
        if signed[expected_type] and signed[other]:
            C.add(rule, True, f"聘用類別應簽{side[expected_type]}；兩欄都有簽，依 5.2 視為符合")
        elif signed[expected_type]:
            C.add(rule, True, f"聘用類別應簽{side[expected_type]}，{ink}")
        elif signed[other]:
            C.add(rule, False, f"聘用類別應簽{side[expected_type]}，卻簽在{side[other]}（{ink}）")
        else:
            C.add(rule, False, f"聘用類別應簽{side[expected_type]}，但兩欄皆空白")
    else:
        col = "scholar" if signed["scholar"] and not signed["assistant"] else "assistant"
        if not (signed["scholar"] or signed["assistant"]):
            C.add(rule, False, "兩欄皆空白")
        else:
            C.add(rule, None, f"{ink}；未提供聘用類別，無法判斷是否簽對欄位")
    prefix = "p1s" if col == "scholar" else "p1"
    sig_key = "p1s.scholar_signature" if col == "scholar" else "p1.assistant_signature"

    # 勾選框（僅記錄）
    cs, ca = F.get("p1s.check"), F.get("p1.check")
    if cs and ca and cs["has_ink"] is not None:
        picked = [n for n, f in (("獎助生", cs), ("學生兼任助理", ca)) if f["has_ink"]]
        C.info("學習與勞僱型態同意書｜勾選的型態（不審核）", "、".join(picked) if picked else "沒有勾選")

    # 簽名日期：只記錄
    df = F[f"{prefix}.date"]
    C.info("學習與勞僱型態同意書｜簽名日期（不審核）", _sign_date_info(df))

    # 經費流水號：2026-12-07 起和系統比對（需求 5.1；校外人士不檢查）
    check_serial(F.get(f"{prefix}.serial"), person, C)

    # 學習／僱用期間 vs 系統起訖日（5.3）
    pf = F[f"{prefix}.period"]
    s0, s1 = roc_to_date(person.get("startDate")), roc_to_date(person.get("endDate"))
    prule = f"{'學習' if prefix == 'p1s' else '僱用'}期間｜與系統起訖日一致"
    if pf["status"] in ("ALIGN_FAILED", "ERROR"):
        C.add(prule, None, f"找不到期間欄位（{STATUS_LABEL.get(pf['status'])}）")
    elif not (s0 and s1):
        C.add(prule, None, f"系統起訖日不完整（{person.get('startDate') or '—'}～{person.get('endDate') or '—'}），無法比對")
    elif not pf["has_ink"]:
        C.add(prule, None, f"同意書未填寫期間；系統為 {s0}～{s1}")
    else:
        _check_period(pf, s0, s1, prule, C)

    check_names(F, expected_name, C, (sig_key,))   # 2026-12-06：恢復姓名比對（空白／讀不到字 → 退件）

    if col == "scholar":   # v17：研究成果歸屬只有左欄（學習型）有
        check_research(F, C)


RESEARCH_GROUPS = (("著作權", ("p1s.res_copyright_1", "p1s.res_copyright_2")),
                   ("專利權", ("p1s.res_patent_1", "p1s.res_patent_2", "p1s.res_patent_3")))


def check_research(F: dict, C: Checks):
    """
    v17：型態同意書左欄的「研究成果歸屬」（只檢查學習型，也就是應簽左欄的人）
      著作權 2 格、專利權 3 格：每一組至少要有一格「有動作」（打勾，或在框裡寫字都算）
      有一組完全沒有動作                → 需人工核對（勾選框很小，可能是沒偵測到，不直接判退件）
      找不到勾選框（對不上範本等）      → 需人工核對
      舊的前置處理結果沒有這 5 格       → 不檢查（重新處理後才會有）
    """
    for name, keys in RESEARCH_GROUPS:
        fs = [F.get(k) for k in keys]
        if not any(fs):
            continue
        rule = f"學習與勞僱型態同意書｜研究成果歸屬（{name}）有勾選"
        if any(f is None or f.get("has_ink") is None for f in fs):
            C.add(rule, None, f"找不到{name}的勾選框（{STATUS_LABEL.get(next((f or {}).get('status') for f in fs if not f or f.get('has_ink') is None), '對不上範本')}），請人工核對")
        elif any(f["has_ink"] for f in fs):
            picked = [f["label"].split("｜")[-1].split("：", 1)[-1] for f in fs if f["has_ink"]]
            C.add(rule, True, "已勾選：" + "、".join(picked))
        else:
            C.add(rule, None, f"{name} {len(fs)} 格都沒有勾選或填寫")


SERIAL_RULE = "學習與勞僱型態同意書｜經費流水號與系統一致"
_SERIAL_FIX = str.maketrans({"O": "0", "I": "1"})


def norm_serial(s: Optional[str]) -> str:
    """只留英文字母和數字、轉大寫；手寫最容易混淆的 O/0、I/1 視為相同（兩邊用同一個規則）"""
    return re.sub(r"[^0-9A-Z]", "", str(s or "").upper().translate(FULLWIDTH_SERIAL)).translate(_SERIAL_FIX)


FULLWIDTH_SERIAL = str.maketrans("０１２３４５６７８９－", "0123456789-")


def _only_outsider(person: dict) -> bool:
    """身分推定確定是校外人士（需求 5.1／5.2：校外人士不檢查流水號）；推定不確定（外校生或校外人士）照樣檢查"""
    v = (person.get("身分推定") or {}).get("value") if isinstance(person.get("身分推定"), dict) else None
    return bool(v) and list(v) == ["校外人士"]


def check_serial(sf: Optional[dict], person: dict, C: Checks):
    """
    2026-12-07：同意書上的經費流水號和系統比對（應簽那一欄的流水號）
      相同（只比英文字母和數字，O/0、I/1 視為相同） → 通過
      不同                                         → 需人工核對（只讀一次，可能是讀錯）
      沒填、讀不出字、找不到欄位、系統沒有流水號   → 需人工核對
      確定是校外人士                               → 不檢查（只記錄）
    """
    sysv = person.get("serial") or ""
    got = (sf or {}).get("value") or ""
    if _only_outsider(person):
        C.info("學習與勞僱型態同意書｜經費流水號（校外人士不檢查）", f"同意書「{got or '未填'}」，系統 {sysv or '—'}")
        return
    if not sf or sf["status"] in ("ALIGN_FAILED", "ERROR", "NOT_UPLOADED"):
        C.add(SERIAL_RULE, None, f"找不到流水號欄位（{STATUS_LABEL.get((sf or {}).get('status'), '對不上範本')}）")
    elif not sysv.strip():
        C.add(SERIAL_RULE, None, "系統沒有經費流水號，無法比對")
    elif not sf["has_ink"]:
        C.add(SERIAL_RULE, None, f"同意書未填寫流水號；系統為 {sysv}")
    elif not got.strip():
        C.add(SERIAL_RULE, None, f"有筆跡，但辨識不出流水號；系統為 {sysv}")
    elif norm_serial(got) == norm_serial(sysv):
        C.add(SERIAL_RULE, True, f"同意書「{got}」＝系統 {sysv}")
    else:
        C.add(SERIAL_RULE, None, f"同意書「{got}」≠ 系統 {sysv}（只讀一次，可能是讀錯，請人工核對）")


def _check_period(pf: dict, s0: dt.date, s1: dt.date, prule: str, C: Checks):
    """
    v5：兩種裁切圖（原圖、擦除印刷字）各讀一次，分別和系統起訖日比對
      任一張和系統相同                     → 通過（說明哪一張讀到；沒寫年份的只比對月日，也算通過並註明）
      系統起訖日落在任一張讀到的期間之內（2026-12-07）→ 通過（同意書涵蓋系統聘期，見 period_within）
      兩張都和系統不同：
        兩張讀到相同日期、數字信心夠        → 需人工核對（v21 起日期一律不判退件；以前是退件）
        兩張讀到不同日期／只有一張／信心不足 → 需人工核對
      都解析不出                           → 需人工核對
    """
    reads = field_reads(pf)
    parsed = [(r, parse_period(r.get("text"))) for r in reads]
    good = [(r, p) for r, p in parsed if p["ok"]]
    sysv = f"系統 {fmt_roc(s0)}～{fmt_roc(s1)}"
    seen = "；".join(f"{r['variant']}讀到「{r.get('text') or ''}」（數字信心 {_conf(r.get('confidence'))}）" for r, _ in parsed)
    if not good:
        why = "；".join(f"{r['variant']}：{p['reason']}" for r, p in parsed)
        C.add(prule, None, f"{seen}，無法解析出起訖日期（{why}）")
        return

    def notes_of(items):
        out = []
        for _, p in items:
            for n in p["notes"]:
                if n not in out:
                    out.append(n)
        return ("；" + "；".join(out)) if out else ""

    # 1. 任一張和系統相同 → 通過
    hits = [(r, p) for r, p in good if period_matches(p, s0, s1)]
    # 1b. 2026-12-07：系統起訖日落在任一張讀到的期間之內（同意書涵蓋系統聘期）→ 也通過
    inside = [(r, p) for r, p in good if period_within(p, s0, s1)] if not hits else []
    if inside:
        who = "、".join(r["variant"] for r, _ in inside)
        C.add(prule, True, f"{who}讀到 {period_text(inside[0][1])}，{sysv} 在同意書期間內（同意書涵蓋系統聘期，視為通過）{notes_of(inside)}")
        return
    if hits:
        who = "、".join(r["variant"] for r, _ in hits)
        miss = [(r, p) for r, p in parsed if (r, p) not in hits]
        other = ""
        if miss:
            r2, p2 = miss[0]
            other = f"；{r2['variant']}" + (f"讀到 {period_text(p2)}" if p2["ok"] else "解析不出") + "（不影響結果）"
        C.add(prule, True, f"{who}讀到 {period_text(hits[0][1])}，與{sysv} 相同{other}{notes_of(hits)}")
        return

    # 2. 都和系統不同
    note = notes_of(good)
    if len(good) >= 2:
        (ra, pa), (rb, pb) = good[0], good[1]
        same = (pa["start"], pa["end"], pa["prec"], pa["noyear"]) == (pb["start"], pb["end"], pb["prec"], pb["noyear"])
        if same:
            confs = [r.get("confidence") for r, _ in good if r.get("confidence") is not None]
            conf = max(confs) if confs else None
            if pa["noyear"]:
                C.add(prule, None, f"同意書 {period_text(pa)} ≠ {sysv}（兩種裁切圖讀到相同日期，但未寫年份，請人工核對）{note}")
                return
            sure = conf is not None and conf >= CONF_OK_DIGIT
            # 原因只寫兩邊的日期（讀數、信心等處理細節看下方欄位表）
            # v21（2026-12-09）：日期不判退件 —— 原本兩張讀到相同日期、信心夠會判退件，現在一律需人工核對
            C.add(prule, None,
                  f"同意書 {period_text(pa)} ≠ {sysv}" + ("，請人工核對" if sure else "（數字信心不足，請人工核對）"))
            return
        C.add(prule, None, f"兩種裁切圖讀到的日期都和系統不同：{ra['variant']} {period_text(pa)}／{rb['variant']} {period_text(pb)}（{sysv}）→ 請人工核對{note}")
        return
    r, p = good[0]
    other = [x for x in parsed if not x[1]["ok"]]
    only = f"只有{r['variant']}解析得出" + (f"（{other[0][0]['variant']}：{other[0][1]['reason']}）" if other else "")
    C.add(prule, None, f"同意書 {period_text(p)} ≠ {sysv}（{only}，數字信心 {_conf(r.get('confidence'))}；只有一次讀數，請人工核對）{note}")


def _sign_date_info(f: dict) -> str:
    """簽名日期（不審核）：兩種讀數相同就顯示日期，不同就兩個都列出"""
    if not f["has_ink"]:
        return "未填"
    ds = [(r["variant"], parse_sign_date(r.get("text")), r.get("text")) for r in field_reads(f)]
    vals = {d for _, d, _ in ds if d}
    if len(vals) == 1:
        return fmt_roc(vals.pop())
    if len(vals) > 1:
        return "兩種裁切圖讀到不同日期：" + "／".join(f"{v} {fmt_roc(d)}" for v, d, _ in ds if d)
    return "無法解析「" + "／".join(t or "" for _, _, t in ds) + "」"


# ---------- v8：國科會計畫不得聘用中國大陸人士（需求 5.8） ----------
# 經費流水號第 4 碼是 2 → 國科會計畫。國籍是中國大陸的人：第 4 碼是 2 → 不能聘用，標示退件（只顯示，不觸發退件或送審）；其他字 → 可以聘用
MAINLAND_RE = re.compile(r"中國|大陸|中華人民共和國|China|PRC", re.I)
NSTC_RULE = "國科會計畫不得聘用中國大陸人士"


def is_mainland(nationality) -> bool:
    n = str(nationality or "").strip()
    if not n:
        return False
    if re.search(r"中華人民共和國|People'?s\s*Republic|PRC", n, re.I):
        return True
    if re.search(r"中華民國|臺灣|台灣|Taiwan|Republic\s+of\s+China|R\.?O\.?C", n, re.I):   # 本國，不是中國大陸
        return False
    return bool(MAINLAND_RE.search(n))


def nstc_mainland_checks(person: dict) -> list:
    """國籍空白或不是中國大陸 → 不檢查（不產生項目）"""
    nat = person.get("nationality") or person.get("國籍")
    if not is_mainland(nat):
        return []
    serial = re.sub(r"\s", "", str(person.get("serial") or ""))
    if len(serial) < 4:
        return [{"rule": NSTC_RULE, "result": "NEEDS_REVIEW",
                 "detail": f"國籍「{nat}」，但系統經費流水號「{serial or '空白'}」不足 4 碼，無法判斷是否為國科會計畫 → 請人工核對"}]
    if serial[3] == "2":
        return [{"rule": NSTC_RULE, "result": "RETURN",
                 "detail": f"國籍「{nat}」，經費流水號 {serial} 第 4 碼是 2（國科會計畫）→ 不能聘用（退件，請承辦人員確認）"}]
    return [{"rule": NSTC_RULE, "result": "PASS",
             "detail": f"國籍「{nat}」，經費流水號 {serial} 第 4 碼是「{serial[3]}」，不是國科會計畫 → 可以聘用"}]


def form_of_rule(rule: str):
    """規則屬於哪一份表單：confidential／consent／None（其他文件、系統資料）"""
    if "保密同意書" in rule:
        return "confidential"
    if rule.startswith("學習與勞僱型態同意書") or rule.startswith(("學習期間", "僱用期間")):
        return "consent"
    return None


def soften_for_caution(checks: list, caution: dict) -> list:
    """
    2026-12-03：表單版面被修改過、放錯欄位 → 欄位位置可能讀錯，這份表單「辨識出來有問題」的項目改成需人工核對
      caution：{表單: 原因}，例如 {"confidential": "表單版面被修改過，欄位可能讀錯"}
      辨識結果正確（通過）→ 不動、不顯示原因；退件／需人工核對 → 改成需人工核對，並寫上原因（why）
      缺件（應附未附）不受影響：沒上傳和版面無關
    """
    for c in checks:
        why = caution.get(form_of_rule(str(c.get("rule", ""))))
        if not why or c["result"] not in ("RETURN", "ANOMALY", "NEEDS_REVIEW") or re.search(r"應附未附|缺件", c["rule"]):
            continue
        if c["result"] != "NEEDS_REVIEW":
            c["detail"] = f"{c['detail']}（{why}，不直接判退件 → 需人工核對）"
        c["result"], c["why"] = "NEEDS_REVIEW", why
    return checks


def overall_status(F: dict, checks: list, has_consent: bool, has_conf: bool) -> str:
    if any(c["result"] in ("RETURN", "ANOMALY") for c in checks):   # 退件優先（ANOMALY：舊版的疑似異常，也算退件）
        return "RETURN"
    relevant = set()
    if has_conf:
        relevant |= {"p2.signer_name_body", "p2.signer_signature"}
    if has_consent:
        relevant |= {"p1.assistant_signature", "p1s.scholar_signature"}
    if any(F[k]["status"] in ("ERROR", "ALIGN_FAILED") for k in relevant if k in F):
        return "PROCESSING_FAILED"
    if any(c["result"] == "NEEDS_REVIEW" for c in checks):
        return "NEEDS_MANUAL_REVIEW"
    return "NO_ANOMALY_FOUND"


def combine_status(form_status: Optional[str], checks: list) -> str:
    if any(c["result"] in ("RETURN", "ANOMALY") for c in checks) or form_status in ("RETURN", "SUSPECTED_ANOMALY"):
        return "RETURN"
    if form_status == "PROCESSING_FAILED":
        return "PROCESSING_FAILED"
    if any(c["result"] == "NEEDS_REVIEW" for c in checks):
        return "NEEDS_MANUAL_REVIEW"
    return "NO_ANOMALY_FOUND"
