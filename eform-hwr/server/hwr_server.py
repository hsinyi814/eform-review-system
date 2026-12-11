#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hwr_server.py — 本機手寫辨識服務＋結果頁  http://127.0.0.1:8778

  - 背景自動接手 eform-prep 前置處理完成的案件（同一個資料夾，預設 使用者資料夾\\eform-data）
  - 手寫辨識呼叫本機 llama-server（PaddleOCR-VL-1.5），只聽 127.0.0.1，資料不出這台電腦
  - 瀏覽器開 http://127.0.0.1:8778 就是結果頁；eform 擴充套件也從這裡取結果（標示在批次簽核頁上）

API
  GET  /health
  GET  /api/jobs                       批次清單
  GET  /api/jobs/<jobId>               批次內容（每位人員的狀態與辨識結果）
  GET  /api/marks?url=<頁面網址>        給標示擴充套件：找這個頁面最近一次的批次
  GET  /files/<jobId>/<pointNo>/<路徑>  裁切圖、對齊預覽（只限 .png/.jpg）
  GET  /jobfiles/<jobId>/hwr_clean_crops/<檔名>.png   v4：擦除印刷字的期間圖
  POST /api/jobs/<jobId>/<pointNo>/rerun   重新辨識一位
  POST /api/jobs/<jobId>/rerun             整批重新辨識
  POST /api/jobs/<jobId>/delete            刪除這一批的所有資料（含個資）
  POST /api/jobs/<jobId>/stop              終止處理：這一批不再辨識（2026-12-07，批次簽核頁的「終止處理」）

安全
  - 只綁定 127.0.0.1；只接受 Host 是 127.0.0.1 / localhost 的請求（防 DNS rebinding）
  - 其他網站的網頁（Origin 不是本服務或 Chrome 擴充套件）一律拒絕，避免被讀走個資
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    import worker as W  # noqa: E402
    from vlm import VLMClient  # noqa: E402
except ModuleNotFoundError as e:
    sys.exit(f"[錯誤] {e}\n  請確認 vlm.py、rules.py、id_docs.py、worker.py 和 hwr_server.py 在同一個資料夾，並已執行 eform-v11\\eform-prep-server\\install_env.bat（前置處理和手寫辨識共用 eform-v11\\.venv）")

VIEWER = os.path.join(os.path.dirname(HERE), "viewer")
SAFE = re.compile(r"^[A-Za-z0-9_\-]{1,80}$")
CFG: dict = {}
VLM: VLMClient = None
WORKER: W.Worker = None
PORT = 8778


def load_config() -> dict:
    path = os.path.join(HERE, "config.json")
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except FileNotFoundError:
        return {}


# ════════════════════════════════════════════════════════════════
# 批次資料
# ════════════════════════════════════════════════════════════════
# ── 批次簽核頁懸浮卡的手寫裁切圖 ──
#   2026-12-06：退件／需人工核對／處理失敗的人：附上同意書與保密同意書的簽名、期間裁切圖（插件透過背景程式向 /files/ 取圖）
#   v17（2026-12-07）：
#     - 只放「辨識有問題」的欄位（對應的規則結果是退件／需人工核對），通過的欄位不放
#     - 加入經費流水號的截圖
#     - 每張圖只附來源文件與欄位名稱，不附辨識出來的文字
#     - 卡片上方的系統資料只留：姓名、系統起訖日、經費流水號
#   v19（2026-12-09）：
#     - 前置處理失敗（出錯、對不上範本）的表單、整位前置處理失敗的附件 → 整頁圖放進懸浮卡
#     - 身分證字號／姓名有問題 → 身分證整頁圖放進懸浮卡
HOVER_STATUS = ("RETURN", "NEEDS_MANUAL_REVIEW", "PROCESSING_FAILED", "SUSPECTED_ANOMALY")
BAD = ("RETURN", "ANOMALY", "NEEDS_REVIEW")
SIGN_COL_RULE = "學習與勞僱型態同意書｜簽在應簽欄位"
SERIAL_RULE = "學習與勞僱型態同意書｜經費流水號與系統一致"
PERIOD_RULE = {"p1s": "學習期間｜與系統起訖日一致", "p1": "僱用期間｜與系統起訖日一致"}
SIG_KEY = {"p1s": "p1s.scholar_signature", "p1": "p1.assistant_signature"}


def _roc_text(v) -> str:
    d = re.sub(r"\D", "", str(v or ""))
    if len(d) in (6, 7):
        return f"{int(d[:-4])}/{int(d[-4:-2])}/{int(d[-2:])}"
    return str(v or "")


def hover_crops(res: dict, person: dict) -> dict | None:
    if not res or res.get("overall_status") not in HOVER_STATUS:
        return None
    F = {f.get("field"): f for f in res.get("fields") or []}
    checks = res.get("checks") or []
    bad = {c.get("rule") for c in checks if c.get("result") in BAD}

    def bad_for(label: str) -> bool:   # 這個欄位的規則（已簽署、與系統姓名一致）有沒有退件／需人工核對
        return any(r == f"{label} 已簽署" or r == f"{label}｜與系統姓名一致" for r in bad)

    # 同意書審核的是哪一欄：看期間規則的名稱（學習期間＝左欄、僱用期間＝右欄）
    rules = {c.get("rule") for c in checks}
    col = "p1s" if PERIOD_RULE["p1s"] in rules else "p1" if PERIOD_RULE["p1"] in rules else None
    keys = []
    for c in ("p1s", "p1"):
        sf = F.get(SIG_KEY[c]) or {}
        if bad_for(sf.get("label") or "") or (SIGN_COL_RULE in bad and (c == col or sf.get("has_ink"))):
            keys.append(SIG_KEY[c])   # 簽錯欄、沒簽：審核那一欄和有簽的那一欄都放，承辦人員看得出簽在哪
    if col:
        if SERIAL_RULE in bad:
            keys.append(f"{col}.serial")
        if PERIOD_RULE[col] in bad:
            keys.append(f"{col}.period")
    for k in ("p2.signer_name_body", "p2.signer_signature"):
        if bad_for((F.get(k) or {}).get("label") or ""):
            keys.append(k)
    out = []
    for k in keys:
        f = F.get(k)
        if not f or not f.get("crop"):
            continue
        out.append({"key": k, "label": f.get("label") or k, "src": f["crop"], "kind": f.get("kind")})
    # v19：前置處理失敗（出錯、對不上範本）的表單沒有欄位截圖 → 整頁放上來
    for name, fm in (res.get("forms") or {}).items():
        if fm.get("uploaded") and not fm.get("found"):
            out += page_crops(fm.get("pageImages"), f"{fm.get('title') or name}（前置處理失敗，整頁）", name)
    # v19：身分證字號或姓名有問題（退件／需人工核對）→ 身分證整頁放上來，承辦人員直接看
    for d in res.get("docs") or []:
        if d.get("doc") == "身分證" and any(c.get("result") in BAD for c in d.get("checks") or []):
            if d.get("views"):   # v20：紅字字號是從正面讀到的 → 放轉正後的正面
                out += page_crops([{"image": p} for p in d["views"]], "身分證（正面，已轉正）", "idCard")
            else:
                why = "整頁" if d.get("located") else "找不到身分證正面，整頁"
                out += page_crops([{"image": p} for p in d.get("images") or []], f"身分證（{why}）", "idCard")
    if not out:
        return None
    return hover_head(person, res, out)


def hover_head(person: dict, res: dict | None, crops: list) -> dict:
    s0, s1 = person.get("startDate"), person.get("endDate")
    return {"name": person.get("name") or (res or {}).get("name") or "",
            "period": f"{_roc_text(s0)}～{_roc_text(s1)}" if (s0 or s1) else "",
            "serial": person.get("serial") or (res or {}).get("serial") or "", "crops": crops}


def page_crops(pages, label: str, key: str, by_field: bool = False) -> list:
    """v19：整頁圖 → 懸浮卡的一張張圖（kind=page，插件會顯示得比欄位截圖大一點）
    by_field：標題用上傳欄位名稱（整位前置處理失敗時，每頁可能來自不同欄位）"""
    pages = [p for p in (pages or []) if p.get("image")]
    out = []
    for i, p in enumerate(pages, 1):
        lb = f"{p.get('field') or '附件'}（前置處理失敗，整頁，第 {p.get('page', 1)} 頁）" if by_field else \
            label + (f"（第 {i} 張）" if len(pages) > 1 else "")
        out.append({"key": f"{key}.page{i}", "label": lb, "src": p["image"], "kind": "page"})
    return out


def person_entry(jid: str, p: dict, pd: str, stopped: bool = False) -> dict:
    e = {"pointNo": p.get("pointNo"), "姓名": p.get("姓名"), "類別": p.get("類別"), "型態": p.get("型態"),
         "身份別職稱": p.get("身份別職稱"), "欄位提醒": p.get("欄位提醒") or []}
    prep = W.read_json(os.path.join(pd, "prep.json"))
    res = W.read_json(os.path.join(pd, "result.json"))
    cur = WORKER.current if WORKER else None
    if res:
        e["state"] = "DONE"
        if res.get("ok"):
            e["ocr"] = res
            try:
                e["hover"] = hover_crops(res, W.read_json(os.path.join(pd, "person.json"), {}) or {})
            except Exception:  # noqa  懸浮卡的圖只是輔助，出錯不影響結果
                e["hover"] = None
            if res.get("overall_status") == "SKIPPED":
                e["skipped"] = "沒有同意書、保密同意書、身分證或居留證，未辨識"
        else:
            e["error"] = res.get("error") or "辨識失敗"
    elif cur and cur["jobId"] == jid and cur["pointNo"] == p.get("pointNo"):
        e["state"], e["step"] = "RUNNING", cur.get("step")
    elif stopped and not os.path.exists(os.path.join(pd, W.FORCE)):   # 2026-12-07：按了終止處理，不會再辨識
        e["state"] = "STOPPED"
        e["skipped"] = "已終止處理，沒有辨識" if prep else "已終止處理，沒有前置處理"
    elif prep:
        e["state"] = "QUEUED"
    elif os.path.exists(os.path.join(pd, "prep_error.json")):   # v17：前置處理失敗（沒有 prep.json，不會進手寫辨識）
        e["state"] = "DONE"
        pe = W.read_json(os.path.join(pd, "prep_error.json"), {}) or {}
        e["prepError"] = pe.get("error") or "原因不明"
        try:   # v19：整位前置處理失敗 → 已轉出來的附件整頁放進懸浮卡
            crops = page_crops(pe.get("pageImages"), "", "failed", by_field=True)
            e["hover"] = hover_head(W.read_json(os.path.join(pd, "person.json"), {}) or {}, None, crops) if crops else None
        except Exception:  # noqa  懸浮卡的圖只是輔助，出錯不影響結果
            e["hover"] = None
    else:
        e["state"] = "PENDING"
    if prep and not res:
        e["prepNotes"] = prep.get("notes", [])
    return e


# ── 結果頁上方的服務狀態列（v10）──
#   前置處理服務：問 127.0.0.1:8777/health；模型服務：直接問模型服務（WORKER.engine_ok 只在有待辨識案件時才更新，會過時）
#   啟動中／啟動失敗：看插件的啟動器在 eform-v11\launcher\state\ 留下的標記檔
#     <服務>-<時間>.started  啟動器開這個服務時建立
#     <服務>-<時間>.exited   這個服務結束時建立
#   只看「檔案有沒有存在」，不打開檔案；標記檔建立後也不會再被改寫或蓋掉
#   （以前讀 services.json，啟動器每 2 秒改名蓋掉它，Windows 上剛好撞在一起會「存取被拒」，讓啟動器當掉）
LAUNCHER_STATE = os.path.join(os.path.dirname(os.path.dirname(HERE)), "launcher", "state")
_SVC_CACHE = {"t": 0.0, "v": None}


def launcher_state(key: str):
    """這個服務最近一次由啟動器開的狀態：running（開了、還沒結束）、exited（已經結束）、None（不是啟動器開的）"""
    try:
        names = os.listdir(LAUNCHER_STATE)
    except OSError:
        return None
    runs = sorted(n[:-len(".started")] for n in names if n.startswith(key + "-") and n.endswith(".started"))
    if not runs:
        return None
    return "exited" if runs[-1] + ".exited" in names else "running"


def services_state() -> dict:
    import time
    import urllib.request
    now = time.time()
    if _SVC_CACHE["v"] and now - _SVC_CACHE["t"] < 4:
        return _SVC_CACHE["v"]
    try:
        with urllib.request.urlopen("http://127.0.0.1:8777/health", timeout=0.6) as r:
            prep_ok = bool(json.loads(r.read().decode("utf-8")).get("ok"))
    except Exception:  # noqa
        prep_ok = False
    try:
        engine_ok = bool(VLM.health()) if VLM else False
    except Exception:  # noqa
        engine_ok = False

    def state(key, ok):
        if ok:
            return "ok"
        s = launcher_state(key)
        return "starting" if s == "running" else "failed" if s == "exited" else "down"
    v = {"prep": state("prep", prep_ok), "engine": state("engine", engine_ok)}
    _SVC_CACHE.update(t=now, v=v)
    return v


def job_view(jid: str, lite: bool = False) -> dict:
    jd = os.path.join(W.jobs_root(), jid)
    job = W.read_json(os.path.join(jd, "job.json"), {}) or {"jobId": jid}
    people = list(job.get("people") or [])
    known = {p.get("pointNo") for p in people}
    for d in sorted(os.listdir(jd)):                     # 資料夾裡有、清單沒有的（例如 prep_cli 補跑的）
        if os.path.isdir(os.path.join(jd, d)) and d != W.CLEAN_DIR and d not in known:
            per = W.read_json(os.path.join(jd, d, "person.json"), {}) or {}
            people.append({"pointNo": d, "姓名": per.get("name") or per.get("姓名"), "類別": per.get("類別", ""),
                           "型態": per.get("hireType"), "欄位提醒": per.get("欄位提醒") or []})
    entries = []
    for p in people:
        pd = os.path.join(jd, str(p.get("pointNo")))
        e = person_entry(jid, p, pd, W.job_stopped(job))
        if lite and e.get("ocr"):                        # 標示用：不需要欄位與證件文字
            r = e["ocr"]
            e["ocr"] = {k: r.get(k) for k in ("overall_status", "checks", "engine", "elapsed_sec")}
        entries.append(e)
    busy = any(e["state"] in ("PENDING", "QUEUED", "RUNNING") for e in entries)
    return {"jobId": jid, "createdAt": job.get("createdAt"), "meta": job.get("meta") or {}, "pageUrl": job.get("pageUrl"),
            "isMock": job.get("isMock"), "reviewDate": job.get("reviewDate"), "failures": job.get("failures") or [],
            "prepFinished": bool(job.get("prepFinishedAt")), "stopped": W.job_stopped(job), "finished": bool(job.get("prepFinishedAt")) and not busy,
            "entries": entries, "engine": VLM.name, "engineOk": WORKER.engine_ok if WORKER else None,
            "engineError": WORKER.last_error if WORKER else None, "services": services_state()}


def job_list() -> list:
    out = []
    root = W.jobs_root()
    for jid in os.listdir(root):
        jd = os.path.join(root, jid)
        if not (os.path.isdir(jd) and SAFE.match(jid)):
            continue
        job = W.read_json(os.path.join(jd, "job.json"), {}) or {}
        dirs = [d for d in os.listdir(jd) if os.path.isdir(os.path.join(jd, d)) and d != W.CLEAN_DIR]
        done = sum(1 for d in dirs if os.path.exists(os.path.join(jd, d, "result.json")))
        out.append({"jobId": jid, "createdAt": job.get("createdAt") or "", "meta": job.get("meta") or {},
                    "people": max(len(job.get("people") or []), len(dirs)), "prepared": sum(
                        1 for d in dirs if os.path.exists(os.path.join(jd, d, "prep.json"))), "done": done,
                    "isMock": job.get("isMock"), "pageUrl": job.get("pageUrl")})
    out.sort(key=lambda j: j["createdAt"], reverse=True)
    return out


def norm_url(u: str) -> str:
    return (u or "").split("#")[0].rstrip("/")


# ════════════════════════════════════════════════════════════════
# HTTP
# ════════════════════════════════════════════════════════════════
class Handler(BaseHTTPRequestHandler):
    server_version = "EformHWR/" + W.VERSION

    def _allowed(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False
        origin = self.headers.get("Origin")
        if origin and not (origin.startswith("chrome-extension://") or origin in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}")):
            return False
        return True

    def _cors(self):
        origin = self.headers.get("Origin") or ""
        if origin.startswith("chrome-extension://"):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send(self, code, body: bytes, ctype: str):
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_OPTIONS(self):
        if not self._allowed():
            return self._send(403, b"forbidden", "text/plain")
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        if not self._allowed():
            return self._send(403, "只接受本機結果頁與擴充套件的請求".encode("utf-8"), "text/plain; charset=utf-8")
        u = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(u.path)
        try:
            if path == "/health":
                ok = bool(VLM.health())
                return self._json(200, {"ok": True, "service": "hwr", "version": W.VERSION, "engine": VLM.name,
                                        "engineOk": ok, "engineUrl": VLM.url, "dataDir": W.data_dir(),
                                        "current": WORKER.current, "lastError": WORKER.last_error})
            if path == "/api/jobs":
                return self._json(200, {"ok": True, "jobs": job_list()})
            m = re.fullmatch(r"/api/jobs/([A-Za-z0-9_\-]+)", path)
            if m:
                if not os.path.isdir(os.path.join(W.jobs_root(), m.group(1))):
                    return self._json(404, {"ok": False, "error": "找不到這個批次（可能已刪除）"})
                return self._json(200, {"ok": True, **job_view(m.group(1))})
            if path == "/api/marks":
                q = urllib.parse.parse_qs(u.query)
                url = norm_url((q.get("url") or [""])[0])
                jobs = job_list()
                hit = next((j for j in jobs if url and norm_url(j.get("pageUrl")) == url), None)
                if not hit and jobs:
                    hit = jobs[0]
                if not hit:
                    return self._json(200, {"ok": False, "error": "還沒有任何辨識批次"})
                v = job_view(hit["jobId"], lite=True)
                v["matchedUrl"] = bool(url and norm_url(v.get("pageUrl")) == url)
                return self._json(200, {"ok": True, **v})
            m = re.fullmatch(r"/jobfiles/([A-Za-z0-9_\-]+)/hwr_clean_crops/([A-Za-z0-9_\-]+\.png)", path)
            if m:                                        # v4：批次層級的擦除印刷字圖（jobs/<批次>/hwr_clean_crops/）
                fp = os.path.join(W.jobs_root(), m.group(1), W.CLEAN_DIR, m.group(2))
                if os.path.isfile(fp):
                    with open(fp, "rb") as f:
                        return self._send(200, f.read(), "image/png")
                return self._json(404, {"ok": False, "error": "not found"})
            m = re.fullmatch(r"/files/([A-Za-z0-9_\-]+)/([A-Za-z0-9_\-]+)/(.+)", path)
            if m:
                return self._file(*m.groups())
            # 結果頁靜態檔
            name = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
            if re.fullmatch(r"[a-z0-9_\-]+\.(html|js|css|svg)", name):
                fp = os.path.join(VIEWER, name)
                if os.path.isfile(fp):
                    ctype = {"html": "text/html", "js": "text/javascript", "css": "text/css", "svg": "image/svg+xml"}[name.rsplit(".", 1)[1]]
                    with open(fp, "rb") as f:
                        return self._send(200, f.read(), ctype + "; charset=utf-8")
            return self._json(404, {"ok": False, "error": "not found"})
        except Exception as e:  # noqa
            traceback.print_exc()
            return self._json(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})

    def _file(self, jid, pno, rel):
        base = os.path.realpath(os.path.join(W.jobs_root(), jid, pno))
        fp = os.path.realpath(os.path.join(base, rel))
        if not fp.startswith(base + os.sep) or not re.search(r"\.(png|jpe?g)$", fp, re.I) or not os.path.isfile(fp):
            return self._json(404, {"ok": False, "error": "not found"})
        with open(fp, "rb") as f:
            return self._send(200, f.read(), mimetypes.guess_type(fp)[0] or "application/octet-stream")

    def do_POST(self):
        if not self._allowed():
            return self._send(403, b"forbidden", "text/plain")
        path = urllib.parse.urlparse(self.path).path
        try:
            m = re.fullmatch(r"/api/jobs/([A-Za-z0-9_\-]+)/([A-Za-z0-9_\-]+)/rerun", path)
            if m:
                rp = os.path.join(W.jobs_root(), m.group(1), m.group(2), "result.json")
                if os.path.exists(rp):
                    os.remove(rp)
                if W.job_stopped_id(m.group(1)):                 # 2026-12-07：已終止的批次只放行這一位
                    W.write_json(os.path.join(W.jobs_root(), m.group(1), m.group(2), W.FORCE), {"at": W.now()})
                WORKER.wake.set()
                return self._json(200, {"ok": True})
            m = re.fullmatch(r"/api/jobs/([A-Za-z0-9_\-]+)/rerun", path)
            if m:
                jd = os.path.join(W.jobs_root(), m.group(1))
                jp = os.path.join(jd, "job.json")               # 2026-12-07：整批重新辨識＝解除終止
                job = W.read_json(jp, {}) or {}
                if W.job_stopped(job):
                    job.pop("hwrStoppedAt", None)
                    job["hwrResumedAt"] = W.now()
                    W.write_json(jp, job)
                for d in os.listdir(jd):
                    rp = os.path.join(jd, d, "result.json")
                    if os.path.exists(rp):
                        os.remove(rp)
                WORKER.wake.set()
                return self._json(200, {"ok": True})
            m = re.fullmatch(r"/api/jobs/([A-Za-z0-9_\-]+)/stop", path)
            if m:                                        # 2026-12-07：批次簽核頁的「終止處理」—— 這一批不再辨識
                jp = os.path.join(W.jobs_root(), m.group(1), "job.json")
                if not os.path.isfile(jp):
                    return self._json(404, {"ok": False, "error": "找不到這一批"})
                job = W.read_json(jp, {}) or {}
                job["hwrStoppedAt"] = W.now()
                job.pop("hwrResumedAt", None)
                for d in os.listdir(os.path.dirname(jp)):         # 之前單人放行的也一起停
                    fp = os.path.join(os.path.dirname(jp), d, W.FORCE)
                    if os.path.isfile(fp):
                        os.remove(fp)
                W.write_json(jp, job)
                WORKER.wake.set()
                return self._json(200, {"ok": True})
            m = re.fullmatch(r"/api/jobs/([A-Za-z0-9_\-]+)/delete", path)
            if m:
                # 2026-12-07：辨識中也可以刪 —— 先標成已刪除（辨識到一半的那位做到下一步就停、結果不寫回），再刪資料夾
                WORKER.cancelled.add(m.group(1))
                W.delete_job(m.group(1))
                return self._json(200, {"ok": True})
            return self._json(404, {"ok": False, "error": "not found"})
        except Exception as e:  # noqa
            traceback.print_exc()
            return self._json(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})

    def log_message(self, fmt, *args):
        pass


def main():
    global CFG, VLM, WORKER, PORT
    ap = argparse.ArgumentParser(description="本機手寫辨識服務＋結果頁")
    ap.add_argument("--port", type=int, default=8778)
    a = ap.parse_args()
    PORT = a.port
    CFG = load_config()
    VLM = VLMClient(CFG)
    import rules
    rules.CONF_OK_TEXT = int(CFG.get("conf_text", rules.CONF_OK_TEXT))
    rules.CONF_OK_DIGIT = int(CFG.get("conf_digit", rules.CONF_OK_DIGIT))
    rules.NAME_SIM_OK = float(CFG.get("name_similarity", rules.NAME_SIM_OK))
    print(f"資料夾：{W.data_dir()}")
    m = VLM.health()
    print(f"模型服務：{VLM.url} → " + (f"🟢 {VLM.name}" if m else "🔴 連不上（請先執行 start_llama.bat；啟動後會自動開始辨識）"))
    if rules._S2T is None:
        print("⚠ 沒有安裝 opencc-python-reimplemented：模型輸出簡體字時不會轉回繁體，姓名比對可能誤判")
    WORKER = W.Worker(VLM, CFG)
    WORKER.start()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"手寫辨識服務已啟動，結果頁：http://127.0.0.1:{a.port}  （按 Ctrl+C 結束）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
