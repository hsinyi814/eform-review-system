# -*- coding: utf-8 -*-
"""
prep.py — 前置處理主流程（給 prep_server.py 與 prep_cli.py 共用）

資料夾結構（預設在 使用者資料夾\\eform-data，可用環境變數 EFORM_DATA 改；手寫辨識端讀同一個資料夾）
  jobs/<jobId>/job.json                     這一批的資訊（流程名稱、頁面網址、人員清單、擷取階段發現的欄位問題）
  jobs/<jobId>/<pointNo>/person.json        系統欄位（姓名、聘用型態、起訖日、身分證字號…）
  jobs/<jobId>/<pointNo>/files.json         收到的附件清單與轉檔結果
  jobs/<jobId>/<pointNo>/source/            原始附件
  jobs/<jobId>/<pointNo>/normalized/        統一轉成的 PDF
  jobs/<jobId>/<pointNo>/aligned/           拉正後的表單（.jpg）與欄位框預覽（_preview.jpg）
  jobs/<jobId>/<pointNo>/pages/             v19：前置處理失敗時的整頁圖（懸浮卡顯示）
  jobs/<jobId>/<pointNo>/crops/<表單>/       各欄位裁切圖（給手寫辨識）
  jobs/<jobId>/<pointNo>/docs/              身分證／居留證頁面影像（給手寫辨識端整頁讀取）
  jobs/<jobId>/<pointNo>/prep.json          前置處理結果（最後才寫入；手寫辨識端看到這個檔才會開始）

※ 這些資料夾含個資，只存在本機；超過保存天數（預設 14 天）的批次會在啟動時自動刪除。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import threading
import time
from dataclasses import asdict

import cv2

import convert
import forms

VERSION = "1.6.0"   # v20：前置處理失敗的整頁圖先轉正（版本變了，插件會自動重新處理舊批次）
FORM_DPI = 200           # 表單頁面轉影像的解析度
DOC_DPI = 150            # 身分證／居留證
DOC_MAX_SIDE = 1600

ROLE_LABEL = {
    "consent": "學習與勞僱型態同意書",
    "confidential": "保密同意書",
    "idCard": "身分證影像檔",
    "arc": "居留證影像檔",
    "other": "其他附件",
}
SAFE_ID = re.compile(r"^[A-Za-z0-9_\-]{1,80}$")

_LOCK = threading.Lock()
_TEMPLATES = None


def data_dir() -> str:
    d = os.environ.get("EFORM_DATA") or os.path.join(os.path.expanduser("~"), "eform-data")
    os.makedirs(os.path.join(d, "jobs"), exist_ok=True)
    return d


def templates():
    global _TEMPLATES
    if _TEMPLATES is None:
        _TEMPLATES = forms.load_templates()
    return _TEMPLATES


def check_id(s: str, what: str) -> str:
    s = str(s or "")
    if not SAFE_ID.match(s):
        raise ValueError(f"{what} 格式不正確：{s!r}")
    return s


def job_dir(job_id: str) -> str:
    return os.path.join(data_dir(), "jobs", check_id(job_id, "jobId"))


def person_dir(job_id: str, point_no: str) -> str:
    return os.path.join(job_dir(job_id), check_id(point_no, "pointNo"))


def write_json(path: str, obj):
    """先寫暫存檔再改名：另一個程式（手寫辨識端）不會讀到寫一半的檔案"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(obj, fp, ensure_ascii=False, indent=1, default=_json_default)
    os.replace(tmp, path)


def _json_default(o):
    """v17：numpy 的數字、陣列也能寫進 JSON（以前遇到 numpy 整數，整位前置處理失敗）"""
    if hasattr(o, "item") and getattr(o, "ndim", 0) == 0:
        return o.item()
    if hasattr(o, "tolist"):
        return o.tolist()
    raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")


PREP_ERROR = "prep_error.json"


PAGE_MAX_SIDE = 1600      # v19：懸浮卡顯示的整頁圖（前置處理失敗時）
PAGE_MAX_COUNT = 4


def save_page_images(pd: str, pages: list, prefix: str) -> list:
    """v19：把頁面存成 .jpg（縮到長邊 PAGE_MAX_SIDE）→ [{"image": 相對路徑, "field": 上傳欄位, "page": 第幾頁}]
    pages：[{"img": 影像, "file": files.json 的一筆, "page": 頁碼}]；存圖出錯只少這幾張圖，不影響其他處理"""
    out = []
    try:
        os.makedirs(os.path.join(pd, os.path.dirname(prefix) or "."), exist_ok=True)
        for k, p in enumerate(pages[:PAGE_MAX_COUNT], 1):
            img = p["img"]
            s = min(1.0, PAGE_MAX_SIDE / max(img.shape[:2]))
            if s < 1:
                img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            rel = f"{prefix}_{k:02d}.jpg"
            cv2.imwrite(os.path.join(pd, rel), img, [cv2.IMWRITE_JPEG_QUALITY, 85])
            out.append({"image": rel, "field": (p.get("file") or {}).get("field") or "", "page": p.get("page", 1),
                        "upright": p.get("upright") or ""})
    except Exception:  # noqa
        pass
    return out


def upright_pages(pages: list, tpls: list) -> list:
    """v20：前置處理失敗的頁面轉正（只給懸浮卡顯示，不影響辨識）；轉正出錯 → 照原樣"""
    out = []
    for p in pages:
        try:
            ms = [(p.get("matches") or {}).get(t.name) for t in tpls]
            img, how = forms.upright_page(p["img"], ms, tpls)
        except Exception as e:  # noqa
            img, how = p["img"], f"轉正時出錯（{type(e).__name__}），未轉"
        out.append(dict(p, img=img, upright=how))
    return out


def record_failure(job_id: str, point_no: str, error: str):
    """v17：整位前置處理失敗時留下紀錄（不寫 prep.json，手寫辨識端就不會去辨識），結果頁才能顯示「前置處理失敗」而不是一直等待
    v19：已經轉成 PDF 的附件整頁轉成圖檔一起記下來，批次簽核頁的懸浮卡直接顯示（轉不出來的就沒有圖）"""
    pd = person_dir(job_id, point_no)
    images = []
    try:
        pages = []
        for f in read_json(os.path.join(pd, "files.json"), []) or []:
            if not f.get("pdf") or len(pages) >= PAGE_MAX_COUNT:
                continue
            try:
                with open(os.path.join(pd, f["pdf"]), "rb") as fp:
                    imgs = convert.render_pages(fp.read(), dpi=DOC_DPI, max_pages=2)
            except Exception:  # noqa  這份轉不出來就跳過
                continue
            got = [{"img": im, "file": f, "page": i} for i, im in enumerate(imgs, 1)]
            if f.get("role") in ("consent", "confidential"):   # v20：表單先轉正（證件沒有範本可比，照原樣）
                try:
                    got = upright_pages(got, [t for t in templates() if t.role == f["role"]])
                except Exception:  # noqa
                    pass
            pages += got
        images = save_page_images(pd, pages, "pages/failed")
    except Exception:  # noqa
        images = []
    try:
        write_json(os.path.join(pd, PREP_ERROR),
                   {"jobId": job_id, "pointNo": point_no, "error": error, "createdAt": now(), "pageImages": images})
    except Exception:  # noqa  紀錄失敗不能再蓋掉原本的錯誤
        pass


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except FileNotFoundError:
        return default


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


# ════════════════════════════════════════════════════════════════
# 批次
# ════════════════════════════════════════════════════════════════
def start_job(job_id: str, info: dict) -> dict:
    d = job_dir(job_id)
    os.makedirs(d, exist_ok=True)
    job = read_json(os.path.join(d, "job.json"), {}) or {}
    job.update({k: v for k, v in info.items() if k != "jobId"})
    job["jobId"] = job_id
    job.setdefault("createdAt", now())
    job["prepVersion"] = VERSION
    write_json(os.path.join(d, "job.json"), job)
    return job


def finish_job(job_id: str, info: dict | None = None) -> dict:
    d = job_dir(job_id)
    job = read_json(os.path.join(d, "job.json"), {}) or {"jobId": job_id}
    job.update(info or {})
    job["prepFinishedAt"] = now()
    write_json(os.path.join(d, "job.json"), job)
    return job


def desktop_dir() -> str:
    """Windows 的「桌面」實際位置（桌面被 OneDrive 同步時也找得到）；找不到就用 使用者資料夾\\Desktop"""
    if os.name == "nt":
        try:
            import ctypes
            import uuid

            class GUID(ctypes.Structure):
                _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]
            g = GUID()
            ctypes.memmove(ctypes.byref(g), uuid.UUID("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}").bytes_le, 16)   # FOLDERID_Desktop
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0:
                path = p.value
                ctypes.windll.ole32.CoTaskMemFree(p)
                if path:
                    return path
        except Exception:  # noqa
            pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def backup_dir() -> str:
    """附件備份（給人工翻閱）：桌面\\eform-test（可用環境變數 EFORM_BACKUP 改）"""
    d = os.environ.get("EFORM_BACKUP") or os.path.join(desktop_dir(), "eform-test")
    os.makedirs(d, exist_ok=True)
    return d


def save_backup(rel: str, data: bytes) -> str:
    """把一個附件另存到 桌面\\eform-test\\<rel>；rel＝<執行時間>/<聘用類別>/<姓名>_<人員編號>/<檔名>
    同名檔案已存在就加 (1)、(2)…；回傳實際存的位置"""
    parts = [x for x in str(rel or "").replace("\\", "/").split("/") if x]
    if not parts or any(x in (".", "..") or ":" in x for x in parts):
        raise ValueError(f"備份路徑不正確：{rel!r}")
    base = backup_dir()
    path = os.path.join(base, *parts)
    if not os.path.abspath(path).startswith(os.path.abspath(base) + os.sep):
        raise ValueError(f"備份路徑不正確：{rel!r}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stem, ext = os.path.splitext(path)
    i = 1
    while os.path.exists(path):
        path = f"{stem} ({i}){ext}"
        i += 1
    with open(path, "wb") as fp:
        fp.write(data)
    return path


def cleanup_backups(days: int) -> int:
    """刪除超過保存天數的附件備份（桌面\\eform-test 底下每次執行一個資料夾）"""
    if days <= 0:
        return 0
    root = backup_dir()
    limit = time.time() - days * 86400
    n = 0
    for name in os.listdir(root):
        p = os.path.join(root, name)
        if os.path.isdir(p) and os.path.getmtime(p) < limit:
            shutil.rmtree(p, ignore_errors=True)
            n += 1
    return n


def cleanup_old(days: int) -> int:
    """刪除超過保存天數的批次（含個資）"""
    if days <= 0:
        return 0
    root = os.path.join(data_dir(), "jobs")
    limit = time.time() - days * 86400
    n = 0
    for name in os.listdir(root):
        p = os.path.join(root, name)
        if os.path.isdir(p) and os.path.getmtime(p) < limit:
            shutil.rmtree(p, ignore_errors=True)
            n += 1
    return n


# ════════════════════════════════════════════════════════════════
# 沿用之前的結果（2026-11-25）
#   擴充套件比對過「附件內容＋系統欄位」都和上次一樣時，直接把上次那位人員的資料夾複製到這一批，
#   不重新轉檔、對齊、裁切；手寫辨識端的結果檔如果也在那個資料夾裡，會一起帶過來。
# ════════════════════════════════════════════════════════════════
def reuse_person(job_id: str, point_no: str, from_job: str, person: dict | None = None) -> dict:
    src = person_dir(from_job, point_no)
    if not os.path.isfile(os.path.join(src, "prep.json")):
        raise FileNotFoundError(f"找不到批次 {from_job} 的前置處理結果（可能已超過保存天數被刪除）")
    dst = person_dir(job_id, point_no)
    if os.path.abspath(src) == os.path.abspath(dst):
        return read_json(os.path.join(dst, "prep.json"))
    if os.path.isdir(dst):
        shutil.rmtree(dst, ignore_errors=True)     # 這一批之前處理到一半的殘留
    os.makedirs(job_dir(job_id), exist_ok=True)
    # prep.json 最後才寫：手寫辨識端看到 prep.json 才開始，避免讀到複製到一半的資料夾
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("prep.json"))
    if person:
        write_json(os.path.join(dst, "person.json"), dict(person, pointNo=point_no))
    out = read_json(os.path.join(src, "prep.json"))
    out.update({"jobId": job_id, "reusedFrom": {"jobId": from_job, "createdAt": out.get("createdAt")}, "createdAt": now()})
    write_json(os.path.join(dst, "prep.json"), out)
    return out


def reset_person(job_id: str, point_no: str):
    """同一批重新處理某位人員前，清掉上次處理到一半的檔案（避免附件編號重複）"""
    pd = person_dir(job_id, point_no)
    if os.path.isdir(pd):
        shutil.rmtree(pd, ignore_errors=True)


# ════════════════════════════════════════════════════════════════
# 單一附件：存原檔 → 轉 PDF
# ════════════════════════════════════════════════════════════════
def save_file(job_id: str, point_no: str, role: str, field_label: str, filename: str, data: bytes) -> dict:
    if role not in ROLE_LABEL:
        role = "other"
    pd = person_dir(job_id, point_no)
    os.makedirs(os.path.join(pd, "source"), exist_ok=True)
    os.makedirs(os.path.join(pd, "normalized"), exist_ok=True)
    files = read_json(os.path.join(pd, "files.json"), []) or []
    idx = len(files) + 1
    kind = convert.sniff(data)
    ext = {"jpg": "jpg", "unknown": "bin"}.get(kind, kind)
    src = f"source/{idx:02d}_{role}.{ext}"
    with open(os.path.join(pd, src), "wb") as fp:
        fp.write(data)
    rec = {"idx": idx, "role": role, "roleLabel": ROLE_LABEL[role], "field": field_label or ROLE_LABEL[role],
           "filename": filename or "", "kind": kind, "kindLabel": convert.KIND_LABEL.get(kind, kind),
           "size": len(data), "source": src, "pdf": None, "pages": 0, "error": None, "receivedAt": now()}
    try:
        pdf, _ = convert.to_pdf(data, filename)
        rel = f"normalized/{idx:02d}_{role}.pdf"
        with open(os.path.join(pd, rel), "wb") as fp:
            fp.write(pdf)
        rec["pdf"] = rel
        rec["pages"] = convert.page_count(pdf)
        rec["converted"] = kind != "pdf"
    except convert.ConvertError as e:
        rec["error"] = str(e)
    except Exception as e:  # noqa
        rec["error"] = f"轉檔失敗（{type(e).__name__}: {e}）"
    files.append(rec)
    write_json(os.path.join(pd, "files.json"), files)
    return rec


# ════════════════════════════════════════════════════════════════
# 單一人員：表單對齊、欄位裁切、證件頁面影像
# ════════════════════════════════════════════════════════════════
def analyze_person(job_id: str, point_no: str, person: dict) -> dict:
    t0 = time.time()
    pd = person_dir(job_id, point_no)
    os.makedirs(pd, exist_ok=True)
    person = dict(person or {}, pointNo=point_no)
    write_json(os.path.join(pd, "person.json"), person)
    files = read_json(os.path.join(pd, "files.json"), []) or []
    notes: list[str] = []
    out = {"jobId": job_id, "pointNo": point_no, "prepVersion": VERSION, "createdAt": now(),
           "files": files, "forms": {}, "docs": {}, "notes": notes, "status": "READY"}

    for f in files:
        if f.get("error"):
            notes.append(f"{f['field']}：{f['error']}")

    # ---- 1. 同意書／保密同意書：所有頁面一起和範本比對 ----
    form_roles = ("consent", "confidential")
    pages = []
    failed: dict[str, str] = {}   # v17：前置處理途中出錯的表單 {role: 原因}；只有這一份算失敗，其他文件照常進手寫辨識
    for f in files:
        if f["role"] in form_roles and f.get("pdf"):
            try:
                with open(os.path.join(pd, f["pdf"]), "rb") as fp:
                    imgs = convert.render_pages(fp.read(), dpi=FORM_DPI)
            except Exception as e:  # noqa
                failed[f["role"]] = f"讀取 PDF 頁面時出錯：{type(e).__name__}: {e}"
                continue
            for i, img in enumerate(imgs, 1):
                pages.append({"img": img, "role": f["role"], "file": f, "page": i})
    tpls = templates()
    try:
        with _LOCK:
            assigned = forms.best_assignment(pages, tpls) if pages else {}
    except Exception as e:  # noqa
        assigned = {}
        for p in pages:
            failed.setdefault(p["role"], f"和範本比對時出錯：{type(e).__name__}: {e}")

    uploaded_roles = {f["role"] for f in files if f["role"] in form_roles}
    for role in form_roles:
        role_tpls = [t for t in tpls if t.role == role]
        if not role_tpls:
            continue
        rec = {"role": role, "title": role_tpls[0].title, "pageNo": role_tpls[0].page_no,
               "uploaded": role in uploaded_roles, "found": False, "fields": []}
        if role in assigned:
          try:
            pg, m, tpl = assigned[role]
            aligned = forms.warp_to_template(pg["img"], m, tpl)
            crop_dir = os.path.join(pd, "crops", role)
            fields = forms.extract_fields(aligned, tpl, crop_dir, f"crops/{role}")
            os.makedirs(os.path.join(pd, "aligned"), exist_ok=True)
            cv2.imwrite(os.path.join(pd, "aligned", f"{role}.jpg"), aligned, [cv2.IMWRITE_JPEG_QUALITY, 88])
            forms.preview(aligned, tpl, fields, os.path.join(pd, "aligned", f"{role}_preview.jpg"))
            h, w = pg["img"].shape[:2]
            rec.update({
                "found": True, "template": tpl.name, "version": tpl.version, "title": tpl.title,
                "sourceRole": pg["role"], "sourceField": pg["file"]["field"], "sourceFile": pg["file"]["filename"],
                "sourceKind": pg["file"]["kindLabel"], "sourcePage": pg["page"],
                "inliers": m.inliers, "good": m.good, "rotation": m.rotation, "coverage": m.coverage,
                "inputOrientation": "橫式" if w > h else "直式",
                "aligned": f"aligned/{role}.jpg", "preview": f"aligned/{role}_preview.jpg",
                "fields": [asdict(x) for x in fields],
            })
            if getattr(m, "by_anchor", False):   # v11.7：多一行／少一行的改版，每格都依同一行的印刷字找到位置
                rec["layoutWarning"] = True
                rec["byAnchor"] = True
                notes.append(f"{tpl.title}：版面和範本「{tpl.version}」行數不同（印刷內容只對上 {m.coverage:.0%}，"
                             f"可能多一行或少一行），各欄位已依同一行的印刷字重新定位；辨識有問題時 → 需人工核對")
            elif m.coverage is not None and m.coverage < forms.LAYOUT_WARN_COVERAGE:
                rec["layoutWarning"] = True
                notes.append(f"{tpl.title}：版面和範本「{tpl.version}」有差異（印刷內容只對上 {m.coverage:.0%}，"
                             f"可能是自行重新排版的版本），欄位位置可能不準 → 需人工核對")
            # 欄位局部校正：大範圍校正過的欄位只記錄；校正後附近印刷字仍對不上的審核欄位 → 需人工核對
            moved = [x.label.split("｜")[-1] for x in fields if x.shift_mode == "wide"]
            if moved:
                notes.append(f"{tpl.title}：{'、'.join(moved)} 的位置和範本有落差（常見於學生用 Word 填寫、字型或換行不同），"
                             f"已依旁邊的印刷字重新校正")
            lost = [x.label.split("｜")[-1] for x in fields if x.audit and not x.pos_ok]
            if lost:
                rec["layoutWarning"] = True
                notes.append(f"{tpl.title}：{'、'.join(lost)} 附近的印刷字和範本對不上，欄位位置可能不準 → 需人工核對")
            if m.rotation:
                notes.append(f"{tpl.title}：原始檔案轉了約 {m.rotation}°，已自動轉正")
            if pg["role"] != role:
                notes.append(f"「{ROLE_LABEL[pg['role']]}」欄位上傳的檔案裡有{tpl.title}（放錯欄位，已自動辨識並使用）")
          except Exception as e:  # noqa  v17：這一份出錯 → 只有這一份標前置處理失敗
            failed[role] = f"對齊或裁切欄位時出錯：{type(e).__name__}: {e}"
            rec = {"role": role, "title": rec["title"], "pageNo": rec["pageNo"], "uploaded": rec["uploaded"], "found": False, "fields": []}
        if role in failed:
            rec.update(found=False, fields=[], prepError=failed[role], reason=f"前置處理失敗：{failed[role]}")
            notes.append(f"{rec['title']}：前置處理失敗（{failed[role]}），這份沒有辨識；其他文件照常辨識")
        elif not rec["found"]:
            tries = sorted(((p["matches"][t.name].inliers, p["matches"][t.name].reason, t.name, p)
                            for p in pages if p["role"] == role for t in role_tpls), key=lambda x: -x[0])
            rec["reason"] = tries[0][1] if tries else ""
            rec["tried"] = [{"field": p["file"]["field"], "page": p["page"], "template": n, **forms.match_summary(p["matches"][n])}
                            for p in pages for n in [t.name for t in role_tpls] if n in p["matches"]]   # v17：沒比對過的組合不列
            if role in uploaded_roles:
                notes.append(f"{rec['title']}：檔案對不上範本（{rec['reason'] or '原因不明'}）。可能不是這份表單、表單改版（請用 "
                             f"make_template.py 新增這個版本的範本）、掃描品質太差，或 Word 轉檔後版面不同 → 需人工核對")
        if rec["uploaded"] and not rec["found"]:
            # v19：前置處理失敗（出錯或對不上範本）→ 整頁存成圖檔，批次簽核頁的懸浮卡直接顯示整頁，承辦人員不用另外開附件
            # v20：存之前先轉正（比整頁版面和範本像不像），懸浮卡上才不會是橫的或倒的
            rec["pageImages"] = save_page_images(pd, upright_pages([p for p in pages if p["role"] == role], role_tpls),
                                                 f"pages/{role}")
        out["forms"][role] = rec

    # ---- 2. 身分證／居留證：存成頁面影像（證件沒有固定版面，手寫辨識端整頁讀） ----
    for role in ("idCard", "arc"):
        recs = [f for f in files if f["role"] == role and f.get("pdf")]
        if not recs:
            continue
        items = []
        os.makedirs(os.path.join(pd, "docs"), exist_ok=True)
        for f in recs:
            try:
                with open(os.path.join(pd, f["pdf"]), "rb") as fp:
                    imgs = convert.render_pages(fp.read(), dpi=DOC_DPI, max_pages=4)
            except Exception as e:  # noqa  v17：證件轉圖出錯 → 只有這份證件沒辨識
                notes.append(f"{f['field']}：前置處理失敗（讀取 PDF 頁面時出錯：{type(e).__name__}: {e}），這份沒有辨識；其他文件照常辨識")
                continue
            for i, img in enumerate(imgs, 1):
                s = min(1.0, DOC_MAX_SIDE / max(img.shape[:2]))
                if s < 1:
                    img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
                blank = float((cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) < 160).mean()) < 0.002
                rel = f"docs/{role}_{f['idx']:02d}_p{i}.jpg"
                cv2.imwrite(os.path.join(pd, rel), img, [cv2.IMWRITE_JPEG_QUALITY, 90])
                items.append({"image": rel, "page": i, "blank": blank, "field": f["field"]})
        out["docs"][role] = items

    out["elapsedSec"] = round(time.time() - t0, 2)
    write_json(os.path.join(pd, "prep.json"), out)
    try:
        os.remove(os.path.join(pd, PREP_ERROR))   # 這次成功：清掉上次失敗的紀錄
    except OSError:
        pass
    return out


def summary(prep: dict) -> dict:
    """回給擴充套件顯示的精簡結果"""
    forms_s = {}
    for name, f in prep["forms"].items():
        if not f["uploaded"] and not f["found"]:
            continue
        forms_s[name] = {
            "title": f["title"], "found": f["found"], "version": f.get("version"), "rotation": f.get("rotation"),
            "inliers": f.get("inliers"), "reason": f.get("reason"), "coverage": f.get("coverage"),
            "layoutWarning": bool(f.get("layoutWarning")),
            "ink": {x["key"]: x["has_ink"] for x in f["fields"]},
        }
    return {"pointNo": prep["pointNo"], "forms": forms_s,
            "docs": {k: len(v) for k, v in prep["docs"].items()},
            "files": [{"field": f["field"], "kind": f["kindLabel"], "pages": f["pages"], "converted": f.get("converted"),
                       "error": f["error"]} for f in prep["files"]],
            "notes": prep["notes"], "elapsedSec": prep["elapsedSec"]}
