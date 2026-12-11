# -*- coding: utf-8 -*-
"""
worker.py — 從資料夾接手前置處理完成的案件，逐一做手寫辨識與規則驗證

  輸入（eform-prep 寫的）：jobs/<jobId>/<pointNo>/prep.json、person.json、crops/、docs/
  輸出：jobs/<jobId>/<pointNo>/result.json

  只有 prep.json 存在、result.json 不存在的案件才會處理；要重跑就刪掉 result.json（結果頁有「重新辨識」按鈕）。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import threading
import time
import traceback

import cv2
import numpy as np

import id_docs
import rules
from vlm import VLMClient, VLMError

VERSION = "8.7.0"   # v21：學習／僱用期間和系統不同一律需人工核對（不判退件）；結果頁加回到最上面按鈕


def data_dir() -> str:
    d = os.environ.get("EFORM_DATA") or os.path.join(os.path.expanduser("~"), "eform-data")
    os.makedirs(os.path.join(d, "jobs"), exist_ok=True)
    return d


def jobs_root() -> str:
    return os.path.join(data_dir(), "jobs")


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(obj, fp, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


# ════════════════════════════════════════════════════════════════
# 單一人員
# ════════════════════════════════════════════════════════════════
def process_person(pdir: str, vlm: VLMClient, cfg: dict, progress=None) -> dict:
    t0 = time.time()
    hits0 = vlm.cache_hits
    prep = read_json(os.path.join(pdir, "prep.json"))
    person = read_json(os.path.join(pdir, "person.json"), {}) or {}
    if not prep:
        raise RuntimeError("找不到 prep.json（前置處理尚未完成）")
    review = dt.date.fromisoformat(person["reviewDate"]) if person.get("reviewDate") else dt.date.today()
    read_info = bool(cfg.get("read_info_fields", True))
    notes = list(prep.get("notes") or [])
    F: dict[str, dict] = {}
    forms_out = {}
    has = {}
    calls = 0

    for name, fm in prep["forms"].items():
        role = fm["role"]
        has[role] = bool(fm["uploaded"] or fm["found"])
        forms_out[name] = {k: fm.get(k) for k in ("title", "found", "uploaded", "template", "version", "rotation", "inliers", "reason", "prepError",
                                                  "preview", "aligned", "sourceField", "sourceFile", "sourceKind",
                                                  "sourcePage", "inputOrientation", "pageNo", "pageImages")}
        for fd in fm["fields"]:
            r = {"field": fd["key"], "label": fd["label"], "kind": fd["kind"], "audit": fd["audit"],
                 "page": fm.get("pageNo", 1), "form": name, "status": "ERROR", "value": None, "raw_text": None,
                 "confidence": None, "has_ink": fd.get("has_ink"), "ink_ratio": fd.get("ink_ratio"),
                 "crop": fd.get("crop"), "ink_crop": fd.get("ink_crop"), "notes": list(fd.get("notes") or [])}
            F[fd["key"]] = r
    # 範本沒對上（或沒上傳）的表單：prep.json 裡沒有欄位 → 依 TEMPLATE_FIELDS 補上，狀態標成對不上範本／未附
    for name, fm in prep["forms"].items():
        if fm["found"]:
            continue
        for key, label, kind, audit in TEMPLATE_FIELDS.get(name, []):
            F[key] = {"field": key, "label": label, "kind": kind, "audit": audit, "page": fm.get("pageNo", 1),
                      "form": name, "status": "ALIGN_FAILED" if fm["uploaded"] else "NOT_UPLOADED",
                      "value": None, "raw_text": None, "confidence": None, "has_ink": None, "ink_ratio": None,
                      "crop": None, "ink_crop": None,
                      "notes": ([f"前置處理失敗（{fm['prepError']}），這份沒有辨識 → 人工核對"] if fm.get("prepError")
                                else ["檔案對不上範本，無法定位欄位 → 人工核對"]) if fm["uploaded"] else []}

    # ---- 逐欄位辨識 ----
    for key, r in F.items():
        if r["status"] in ("ALIGN_FAILED", "NOT_UPLOADED"):
            continue
        if r["kind"] == "checkbox":
            r["status"] = "OK" if r["has_ink"] is not None else "ERROR"
            r["value"] = "有勾" if r["has_ink"] else "沒勾"
            continue
        if not r["has_ink"]:
            r["status"] = "MISSING"
            continue
        if not r["audit"] and not read_info and r["kind"] != "date":
            r["status"] = "SKIPPED"
            r["notes"].append("不審核的欄位，設定為不辨識（config.json 的 read_info_fields）")
            continue
        img = cv2.imread(os.path.join(pdir, r["crop"])) if r["crop"] else None
        if r["kind"] == "signature":
            # v6：簽名改讀「只留手寫」的圖（<欄位>_ink.png）；沒有這張圖或裡面沒有筆跡時才讀原圖
            ink_img = load_ink_tight(pdir, r)
            if ink_img is not None:
                img = ink_img
                r["ocr_source"] = "ink"
            else:
                r["ocr_source"] = "crop"
                r["notes"].append("找不到只留手寫的圖（_ink.png）或圖中沒有筆跡，改讀原圖")
        if img is None:
            r["status"] = "ERROR"
            r["notes"].append("找不到裁切圖")
            continue
        if progress:
            progress(f"辨識 {r['label']}")
        try:
            out = vlm.ocr(img)
            calls += 0 if out.get("cached") else 1
        except VLMError:
            raise
        except Exception as e:  # noqa
            r["status"] = "ERROR"
            r["notes"].append(f"{type(e).__name__}: {e}")
            continue
        text = out["text"].replace("\n", " ").strip()
        r["raw_text"] = text
        r["confidence"] = out["confidence"]
        if r["kind"] in ("signature", "text"):
            r["value"] = rules.to_trad(text.replace(" ", "")) or None
        else:
            r["value"] = text or None
        thr = rules.CONF_OK_DIGIT if r["kind"] in ("date", "period", "serial") else rules.CONF_OK_TEXT
        if r["kind"] in ("date", "period"):
            # v3：信心只算數字；v4：只有同意書的期間會再用「擦除印刷字」的圖讀第二次，兩次互相驗證（規則在 rules._check_period）
            r["confidence"] = out.get("digit_confidence")
            r["reads"] = [{"variant": "原圖", "text": text, "confidence": r["confidence"]}]
            # v17 加速：原圖讀到的期間已經和系統起訖日相符（或涵蓋系統聘期）→ 結果一定是通過，不用再讀擦除印刷字的圖
            #   （規則是「任一張相符就通過」，第二張讀什麼都不會改變結果；只有原圖對不上時才讀第二張）
            first_ok = needs_clean(r) and period_ok(text, person)
            if first_ok:
                r["notes"].append("原圖讀到的期間已和系統起訖日相符，不再讀擦除印刷字的圖")
            clean = make_clean_crop(pdir, r) if needs_clean(r) and not first_ok else None
            if clean is not None:
                try:
                    out2 = vlm.ocr(clean)
                    calls += 0 if out2.get("cached") else 1
                    t2 = out2["text"].replace("\n", " ").strip()
                    r["reads"].append({"variant": "擦除印刷字", "text": t2, "confidence": out2.get("digit_confidence")})
                except VLMError:
                    raise
                except Exception as e:  # noqa
                    r["notes"].append(f"擦除印刷字的裁切圖辨識失敗（{type(e).__name__}: {e}）")
            texted = [x for x in r["reads"] if x["text"]]
            if texted and not text:                      # 原圖讀不到、第二張讀得到：顯示第二張的
                r["value"], r["confidence"] = texted[0]["text"], texted[0]["confidence"]
                text = texted[0]["text"]
            confs = [x["confidence"] for x in texted if x["confidence"] is not None]
            if confs:
                r["confidence"] = max(confs)
        if not text:
            r["status"] = "NEEDS_REVIEW"
            r["notes"].append("有筆跡但讀不出文字")
        elif r["confidence"] is not None and r["confidence"] < thr:
            r["status"] = "NEEDS_REVIEW"
            r["notes"].append(f"辨識信心 {r['confidence']:.0f} < 門檻 {thr}")
        else:
            r["status"] = "OK"
        if r["kind"] == "signature":
            r["notes"].insert(0, "簽名欄以有沒有筆跡判定是否已簽；文字辨識僅供比對參考，不驗證筆跡真偽")

    has_consent = has.get("consent", False)
    has_conf = has.get("confidential", False)
    # 前置處理依類別／身分規則判斷的「應附未附」（欄位提醒）
    warnings = person.get("欄位提醒")
    if warnings is None:
        job = read_json(os.path.join(os.path.dirname(pdir), "job.json"), {}) or {}
        warnings = next((p.get("欄位提醒") for p in job.get("people", []) if str(p.get("pointNo")) == str(prep["pointNo"])), [])
    missing = rules.missing_docs(warnings)
    checks = []
    form_status = None
    if has_consent or has_conf:
        checks += rules.validate_forms(F, person, has_consent, has_conf, missing)
        # 2026-12-03：表單版面被修改過、放錯欄位 → 這份表單辨識出來有問題的項目改成需人工核對（辨識正確就不顯示）
        caution = {}
        for name, fm in prep["forms"].items():
            why = [w for w, hit in (("表單版面被修改過，欄位可能讀錯", fm.get("layoutWarning")),
                                    ("放錯欄位", fm.get("found") and fm.get("sourceRole") and fm.get("sourceRole") != fm.get("role"))) if hit]
            if fm.get("found") and why:
                caution[name] = "、".join(why)
        checks = rules.soften_for_caution(checks, caution)
        form_status = rules.overall_status(F, checks, has_consent, has_conf)
    else:
        checks.append({"rule": "同意書／保密同意書", "result": "INFO", "detail": "都沒有附"})
    # 同意書、保密同意書的缺件已在 validate_forms 處理（有任一份才會跑）；其他文件（身分證、學生證、居留證…）在這裡
    skip = ("同意書",) if (has_consent or has_conf) else ()
    checks += rules.missing_doc_checks(missing, skip=skip)
    checks += rules.nstc_mainland_checks(person)          # v8：國科會計畫不得聘用中國大陸人士
    if not (has_consent or has_conf) and not any("保密同意書" in n for n in missing):
        checks.append({"rule": "保密同意書｜應附未附（缺件）", "result": "RETURN",
                       "detail": "保密同意書所有類別都必須附（規則 5.5），但沒有上傳 → 退件（請通知申請人補件）"})

    # ---- 身分證／居留證 ----
    #   居留證：v17 先找卡片位置、直接裁正面的「居留期限」讀（id_docs.located_expiry_crops）
    #           找不到卡片才找整頁的紅字欄位標籤（含「居留期限」），連同下方日期裁成小圖讀；讀到居留期限就不用整張讀
    #           找不到（例如永久居留證沒有居留期限欄）才整張讀
    #   身分證：v20 三段式（見 read_id_card）：框出正面讀紅字字號 → 整頁找紅字字號 → 最初的整頁讀法；字號要通過檢查碼
    #   整張讀到一直重複同一個字（被防偽底紋干擾）→ 切掉重複的部分，並加上 repeat_penalty 再讀一次，取讀到較多字的那次
    def whole_read(img) -> list[str]:
        nonlocal calls
        # v8.2：整張讀時邊讀邊檢查，一直重複同一個字就停，不用寫到字數上限
        out = vlm.ocr(img, max_tokens=vlm.doc_max_tokens, max_side=vlm.max_side, stop_on_repeat=True)
        calls += 0 if out.get("cached") else 1
        got, looped = id_docs.strip_repeats([l.strip() for l in out["text"].splitlines() if l.strip()])
        if looped or out.get("looped"):
            out2 = vlm.ocr(img, max_tokens=vlm.doc_max_tokens, max_side=vlm.max_side, repeat_penalty=1.3, stop_on_repeat=True)
            calls += 0 if out2.get("cached") else 1
            got2, _ = id_docs.strip_repeats([l.strip() for l in out2["text"].splitlines() if l.strip()])
            if sum(map(len, got2)) > sum(map(len, got)):
                got = got2
        return got

    def read_id_number(variants) -> tuple[list[str], list[str], int]:
        """依序讀每張小圖，讀到檢查碼正確的字號就停 →（正確的, 檢查碼不對的, 讀到的是第幾張）"""
        nonlocal calls
        bad = []
        for i, im in enumerate(variants):
            o = vlm.ocr(im, max_tokens=48, max_side=max(vlm.max_side, max(im.shape[:2])))
            calls += 0 if o.get("cached") else 1
            ok, b = id_docs.ids_in(" ".join(id_docs.strip_repeats([o["text"]])[0]))
            bad += b
            if ok:
                return ok, sorted(set(bad)), i
        return [], sorted(set(bad)), -1

    def read_id_card(items) -> dict:
        """v20：身分證字號三段式，前一段失敗才往下走
          (1) 框出正面、轉正 → 讀紅字字號小圖（原圖 → 只留紅字 → 轉 180°）
          (2) 整頁找像字號的紅字行 → 疊成一張讀一次
          (3) 最初的整頁讀法（從整頁讀到的文字找字號）
        「成功」＝讀到檢查碼正確的字號。姓名：第 (1) 段成功讀轉正後的正面，否則讀整頁（第 (2)、(3) 段共用這次整頁讀，不會多讀）"""
        nonlocal calls
        pages = []
        for it in items:
            if it.get("blank"):
                continue
            img = cv2.imread(os.path.join(pdir, it["image"]))
            if img is not None:
                pages.append(img)
        ok_ids, bad_ids, stage, views = [], [], 0, []
        # (1) 框出正面＋紅字字號
        fronts = [f for img in pages for f in id_docs.id_fronts(img)]
        name_cards = []
        for f in fronts:
            if progress:
                progress("辨識 身分證字號")
            crop = f["crop"]
            ok, bad, i = read_id_number([crop, id_docs.red_only(crop), cv2.rotate(crop, cv2.ROTATE_180)])
            bad_ids += bad
            if ok:
                ok_ids += ok
                name_cards.append(cv2.rotate(f["card"], cv2.ROTATE_180) if i == 2 else f["card"])   # 轉 180° 才讀到 → 卡片也轉
        lines = []
        if ok_ids:
            stage = 1
            views = name_cards
            for card in name_cards:
                if progress:
                    progress("辨識 身分證")
                lines += whole_read(card)
        else:
            # (2) 整頁找紅字字號
            for img in pages:
                if ok_ids:
                    break
                crops = id_docs.id_page_crops(img)
                if not crops:
                    continue
                if progress:
                    progress("辨識 身分證字號")
                st = id_docs.stack_crops(crops)
                o = vlm.ocr(st, max_tokens=min(400, 48 * len(crops)), max_side=max(vlm.max_side, max(st.shape[:2])),
                            stop_on_repeat=True)
                calls += 0 if o.get("cached") else 1
                ok, bad = id_docs.ids_in(" ".join(id_docs.strip_repeats([o["text"]])[0]))
                ok_ids += ok
                bad_ids += bad
            stage = 2 if ok_ids else 3
            # 姓名（第 (2) 段）／字號＋姓名（第 (3) 段）：最初的整頁讀法
            for img in pages:
                if progress:
                    progress("辨識 身分證")
                lines += whole_read(img)
        return {"lines": lines, "ok": sorted(set(ok_ids)), "bad": sorted(set(bad_ids)), "stage": stage,
                "fronts": len(fronts), "views": views}

    docs = []
    for role, items in (prep.get("docs") or {}).items():
        if role == "idCard":
            got = read_id_card(items)
            r = id_docs.check_id_card(got["lines"], person.get("personalNo"), person.get("name"), rules.normalize_name,
                                      focus_ids=got["ok"], focus_bad=got["bad"], located=got["fronts"] > 0,
                                      page_ids=got["stage"] == 3)
            r["stage"] = got["stage"]
            notes.append({1: "身分證：框出正面、轉正後讀紅字字號",
                          2: "身分證：" + ("找到正面但紅字字號讀不出來" if got["fronts"] else "找不到身分證正面") + "，改用整頁找紅字字號",
                          3: "身分證：" + ("找到正面但紅字字號讀不出來" if got["fronts"] else "找不到身分證正面")
                             + "，整頁也找不到紅字字號，改用整頁辨識"}[got["stage"]])
            r["images"] = [it["image"] for it in items]
            # 懸浮卡顯示用：第 (1) 段成功 → 轉正後的正面（只在字號／姓名有問題時才會顯示）
            r["views"] = []
            for k, card in enumerate(got["views"][:2], 1):
                rel = f"docs/idCard_front_{k}.jpg"
                try:
                    cv2.imwrite(os.path.join(pdir, rel), card, [cv2.IMWRITE_JPEG_QUALITY, 88])
                    r["views"].append(rel)
                except Exception:  # noqa  存圖失敗只少一張懸浮卡的圖
                    pass
            checks += r["checks"]
            docs.append(r)
            continue
        lines, focus = [], []
        for it in items:
            if it.get("blank"):
                continue
            img = cv2.imread(os.path.join(pdir, it["image"]))
            if img is None:
                continue
            if progress:
                progress("辨識 居留證")
            if not focus:
                # v17：先找出卡片位置（正反面同一頁、轉 90°、只有正面都可以），直接裁正面的「居留期限」那一格讀
                for crop in id_docs.located_expiry_crops(img):
                    o = vlm.ocr(crop, max_tokens=64, max_side=vlm.max_side)
                    calls += 0 if o.get("cached") else 1
                    t = " ".join(l.strip() for l in o["text"].splitlines() if l.strip())
                    seg = id_docs.expiry_from_text(" ".join(id_docs.strip_repeats([t])[0]))
                    if seg:
                        focus.append(seg)
                        break
                if focus:
                    continue          # 已讀到居留期限：這一頁不用再找紅字、也不用整張讀
            if not focus:
                crops = id_docs.expiry_crops(img)
                # v8.2：先把所有紅字小圖疊成一張讀一次；讀不到居留期限才照原本一張一張讀
                if len(crops) > 1:
                    st = id_docs.stack_crops(crops)
                    o = vlm.ocr(st, max_tokens=min(400, 48 * len(crops)), max_side=max(vlm.max_side, max(st.shape[:2])),
                                stop_on_repeat=True)
                    calls += 0 if o.get("cached") else 1
                    t = "\n".join(id_docs.strip_repeats([l.strip() for l in o["text"].splitlines() if l.strip()])[0])
                    seg = id_docs.expiry_from_text(t)
                    if seg:
                        focus.append(seg)
                if not focus:
                    for crop in crops:
                        o = vlm.ocr(crop, max_tokens=48, max_side=vlm.max_side)
                        calls += 0 if o.get("cached") else 1
                        t = " ".join(l.strip() for l in o["text"].splitlines() if l.strip())
                        t = " ".join(id_docs.strip_repeats([t])[0])
                        seg = id_docs.expiry_from_text(t)
                        if seg:
                            focus.append(seg)
                            break
                if focus:
                    continue          # 已讀到居留期限：這一頁不用整張讀
            lines += whole_read(img)
        r = id_docs.check_arc(lines, review, focus)
        r["images"] = [it["image"] for it in items]
        checks += r["checks"]
        docs.append(r)

    if not has_consent and not has_conf and not docs and not any(c["result"] in ("RETURN", "NEEDS_REVIEW") for c in checks):
        status = "SKIPPED"
    else:
        status = rules.combine_status(form_status, checks)

    return {
        "ok": True, "pointNo": prep["pointNo"], "name": person.get("name"), "hireType": person.get("hireType"),
        "serial": person.get("serial"), "review_date": review.isoformat(), "processed_at": now(),
        "engine": vlm.name, "hwrVersion": VERSION, "vlmCalls": calls, "cacheHits": vlm.cache_hits - hits0,
        "thresholds": {"conf_text": rules.CONF_OK_TEXT, "conf_digit": rules.CONF_OK_DIGIT},
        "overall_status": status, "notes": notes, "forms": forms_out,
        "fields": list(F.values()), "checks": checks, "docs": docs,
        "files": prep.get("files", []),
        "elapsed_sec": round(time.time() - t0, 1),
    }


def load_ink_tight(pdir: str, r: dict):
    """
    v6：讀前置處理存的「只留手寫」黑白圖（<欄位>_ink.png，已扣掉範本上的印刷字與表格線），
    裁到只剩筆跡的範圍（這張圖的白底通常比字大很多，不裁的話字在圖中太小），四周留白後回傳彩色格式。
    只去掉極小的雜點，不加粗、不修補筆畫。沒有檔案或沒有筆跡時回傳 None。
    """
    if not r.get("ink_crop"):
        return None
    ink = cv2.imread(os.path.join(pdir, r["ink_crop"]), cv2.IMREAD_GRAYSCALE)
    if ink is None:
        return None
    hand = (ink < 128).astype(np.uint8)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(hand, 8)
    keep = [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] >= 3]
    if not keep:
        return None
    mask = np.isin(lab, keep)
    ys, xs = np.where(mask)
    m = 8
    y0, y1 = max(0, ys.min() - m), min(ink.shape[0], ys.max() + m + 1)
    x0, x1 = max(0, xs.min() - m), min(ink.shape[1], xs.max() + m + 1)
    out = np.where(mask, 0, 255).astype(np.uint8)[y0:y1, x0:x1]
    out = cv2.copyMakeBorder(out, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
    return cv2.cvtColor(out, cv2.COLOR_GRAY2BGR)


CLEAN_DIR = "hwr_clean_crops"     # v4：擦除印刷字的圖集中放在 jobs/<批次>/hwr_clean_crops/，不放進每個人的 crops
CLEAN_MIN_SCORE = 0.5            # 對準的比對分數門檻
CLEAN_MIN_COVER = 0.85           # 對準後，手寫筆跡落在原圖深色像素上的比例門檻


def period_ok(text: str, person: dict) -> bool:
    """v17：這段期間文字是否已經和系統起訖日相符（rules._check_period 會判通過的情況）"""
    s0, s1 = rules.roc_to_date(person.get("startDate")), rules.roc_to_date(person.get("endDate"))
    if not (text and s0 and s1):
        return False
    p = rules.parse_period(text)
    return bool(p.get("ok")) and (rules.period_matches(p, s0, s1) or rules.period_within(p, s0, s1))


def needs_clean(r: dict) -> bool:
    """v4：只有學習與勞僱型態同意書上的期間（左欄學習期間、右欄僱用期間）用兩張圖互相驗證；其他日期照原本讀一次"""
    return r.get("form") == "consent" and r.get("kind") == "period"


def _register(crop, ink):
    """
    在原始裁切圖（crop）裡找出只留手寫圖（ink）筆跡的位置與縮放比例。
    兩張圖大小不一定相同（ink 通常放在比較大的白底上），不能直接疊，要先對準。
    回傳 (比對分數, 2x3 仿射矩陣：ink 座標 → crop 座標)
    """
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    dark = cv2.GaussianBlur((g < 170).astype(np.float32), (5, 5), 0)
    hand = (ink < 128).astype(np.uint8)
    ys, xs = np.where(hand > 0)
    x0, y0, x1, y1 = xs.min(), ys.min(), xs.max() + 1, ys.max() + 1
    tmpl0 = hand[y0:y1, x0:x1].astype(np.float32)
    best_score, best = -1.0, None
    for s in np.arange(0.40, 1.80, 0.01):
        t = cv2.resize(tmpl0, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        if t.shape[0] >= dark.shape[0] or t.shape[1] >= dark.shape[1] or min(t.shape) < 5:
            continue
        res = cv2.matchTemplate(dark, cv2.GaussianBlur(t, (5, 5), 0), cv2.TM_CCOEFF_NORMED)
        _, mv, _, ml = cv2.minMaxLoc(res)
        if mv > best_score:
            best_score, best = mv, (s, ml)
    if best is None:
        return -1.0, None
    s, (tx, ty) = best
    return float(best_score), np.float32([[s, 0, tx - x0 * s], [0, s, ty - y0 * s]])


def make_clean_crop(pdir: str, r: dict):
    """
    v4：「保留原圖、只擦掉印刷字」的期間裁切圖
      1. 讀前置處理存的原始裁切圖（crop）與只留手寫的黑白圖（ink_crop）
      2. 先把兩張圖對準（_register），再檢查對準品質：比對分數、筆跡落在原圖筆跡上的比例都要夠高
         → 對不準就不產生，只讀原圖一次（不會拿錯位的圖給模型讀）
      3. 只保留手寫筆跡附近的原圖像素（保住粗細、深淺、顏色），其餘塗白，裁到只剩筆跡
      4. 存到 jobs/<批次>/hwr_clean_crops/<人員編號>_<表單>_<欄位>.png
    """
    if not r.get("crop") or not r.get("ink_crop"):
        return None
    crop = cv2.imread(os.path.join(pdir, r["crop"]))
    ink = cv2.imread(os.path.join(pdir, r["ink_crop"]), cv2.IMREAD_GRAYSCALE)
    if crop is None or ink is None:
        return None
    hand = (ink < 128).astype(np.uint8)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(hand, 8)
    keep_ids = [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] >= 3]      # 只去掉極小的雜點（保留手寫的小數點）
    if not keep_ids:
        return None
    ink = np.where(np.isin(lab, keep_ids), 0, 255).astype(np.uint8)
    score, M = _register(crop, ink)
    if M is None:
        r["notes"].append("擦除印刷字：無法對準原圖與手寫圖，只讀原圖")
        return None
    mapped = cv2.warpAffine((ink < 128).astype(np.uint8), M, (crop.shape[1], crop.shape[0]), flags=cv2.INTER_NEAREST)
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    dark = cv2.dilate((g < 170).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    cover = float(((mapped > 0) & dark).sum() / max(1, (mapped > 0).sum()))
    r["clean_align"] = {"score": round(score, 2), "scale": round(float(M[0, 0]), 2), "cover": round(cover, 2)}
    if score < CLEAN_MIN_SCORE or cover < CLEAN_MIN_COVER or not mapped.any():
        r["notes"].append(f"擦除印刷字：對準品質不足（分數 {score:.2f}、重合 {cover:.0%}），只讀原圖")
        return None
    near = cv2.dilate(mapped, np.ones((3, 3), np.uint8), iterations=2) > 0
    out = np.full_like(crop, 255)
    out[near] = crop[near]
    ys, xs = np.where(mapped > 0)
    m = 8
    y0, y1 = max(0, ys.min() - m), min(out.shape[0], ys.max() + m + 1)
    x0, x1 = max(0, xs.min() - m), min(out.shape[1], xs.max() + m + 1)
    out = cv2.copyMakeBorder(out[y0:y1, x0:x1], 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    job_dir = os.path.dirname(os.path.normpath(pdir))
    os.makedirs(os.path.join(job_dir, CLEAN_DIR), exist_ok=True)
    name = f"{os.path.basename(os.path.normpath(pdir))}_{r.get('form')}_{r['field'].replace('.', '_')}.png"
    cv2.imwrite(os.path.join(job_dir, CLEAN_DIR, name), out)
    r["clean_crop"] = f"{CLEAN_DIR}/{name}"          # 相對於批次資料夾（結果頁用 /jobfiles/ 讀取）
    return out


# 範本對不上時，仍要列出應有的欄位（讓規則知道「找不到」而不是「沒有這個欄位」）
TEMPLATE_FIELDS = {
    "consent": [
        ("p1s.check", "學習與勞僱型態同意書｜勾選「獎助生」", "checkbox", False),
        ("p1.check", "學習與勞僱型態同意書｜勾選「學生兼任助理」", "checkbox", False),
        ("p1s.serial", "學習與勞僱型態同意書｜左欄經費流水號", "serial", True),
        ("p1s.period", "學習與勞僱型態同意書｜左欄學習期間", "period", True),
        ("p1.serial", "學習與勞僱型態同意書｜右欄經費流水號", "serial", True),
        ("p1.period", "學習與勞僱型態同意書｜右欄僱用期間", "period", True),
        ("p1s.scholar_signature", "學習與勞僱型態同意書｜左欄獎助生簽名", "signature", True),
        ("p1s.date", "學習與勞僱型態同意書｜左欄簽名日期（不審核）", "date", False),
        ("p1.assistant_signature", "學習與勞僱型態同意書｜右欄兼任助理簽名", "signature", True),
        ("p1.date", "學習與勞僱型態同意書｜右欄簽名日期（不審核）", "date", False),
        # v17：研究成果歸屬的 5 個勾選框（只檢查學習型，見 rules.check_research）
        ("p1s.res_copyright_1", "學習與勞僱型態同意書｜研究成果歸屬｜著作權：指導教授僅為觀念指導", "checkbox", False),
        ("p1s.res_copyright_2", "學習與勞僱型態同意書｜研究成果歸屬｜著作權：指導教授亦參與內容表達、共同享有", "checkbox", False),
        ("p1s.res_patent_1", "學習與勞僱型態同意書｜研究成果歸屬｜專利權：學生自身為發明人", "checkbox", False),
        ("p1s.res_patent_2", "學習與勞僱型態同意書｜研究成果歸屬｜專利權：學生自身非發明人", "checkbox", False),
        ("p1s.res_patent_3", "學習與勞僱型態同意書｜研究成果歸屬｜專利權：指導教授列為共同發明人", "checkbox", False),
    ],
    "confidential": [
        ("p2.signer_name_body", "保密同意書｜立同意書人(本文)", "signature", True),
        ("p2.signer_signature", "保密同意書｜立同意書人(簽章)", "signature", True),
        ("p2.service_unit", "保密同意書｜服務單位（不審核）", "text", False),
        ("p2.date", "保密同意書｜日期（不審核）", "date", False),
    ],
}


# ════════════════════════════════════════════════════════════════
# 背景佇列
# ════════════════════════════════════════════════════════════════
class Cancelled(Exception):
    """2026-12-07：這一批在結果頁被刪除，或在批次簽核頁按了終止處理 → 辨識到一半的這位直接中止"""


# 2026-12-07：批次簽核頁按「終止處理」→ 這一批連辨識也停
#   前置處理中按終止：前置處理服務在 job.json 寫 stopped（/job/finish）
#   前置處理做完、辨識中按終止：插件呼叫 /api/jobs/<jobId>/stop，寫 hwrStoppedAt
#   結果頁「整批重新辨識」會寫 hwrResumedAt，解除終止；單人「重新辨識」只放行那一位（force.json）
FORCE = "force.json"


def job_stopped(job: dict) -> bool:
    if not job:
        return False
    return bool(job.get("hwrStoppedAt")) or (bool(job.get("stopped")) and not job.get("hwrResumedAt"))


def job_stopped_id(job_id: str) -> bool:
    return job_stopped(read_json(os.path.join(jobs_root(), job_id, "job.json"), {}) or {})


class Worker(threading.Thread):
    def __init__(self, vlm: VLMClient, cfg: dict):
        super().__init__(daemon=True)
        self.vlm, self.cfg = vlm, cfg
        self.current = None           # {"jobId", "pointNo", "step", "since"}
        self.engine_ok = False
        self.last_error = None
        self.wake = threading.Event()
        self.cancelled = set()        # 2026-12-07：結果頁刪掉的批次（辨識到一半也能刪：這位做到下一步就停，結果不寫回）

    def pending(self):
        """依批次建立時間、人員順序列出待辨識案件"""
        out = []
        root = jobs_root()
        jobs = []
        for jid in os.listdir(root):
            jd = os.path.join(root, jid)
            if not os.path.isdir(jd):
                continue
            job = read_json(os.path.join(jd, "job.json"), {}) or {}
            jobs.append((job.get("createdAt", ""), jid, job))
        for _, jid, job in sorted(jobs):
            if jid in self.cancelled:
                continue
            jd = os.path.join(root, jid)
            order = [p.get("pointNo") for p in job.get("people", [])]
            dirs = [d for d in os.listdir(jd) if os.path.isdir(os.path.join(jd, d)) and d != CLEAN_DIR]
            dirs.sort(key=lambda d: (order.index(d) if d in order else 1e9, d))
            stopped = job_stopped(job)
            for d in dirs:
                pd = os.path.join(jd, d)
                if stopped and not os.path.exists(os.path.join(pd, FORCE)):   # 已終止：只做結果頁按了「重新辨識」的那幾位
                    continue
                if os.path.exists(os.path.join(pd, "prep.json")) and not os.path.exists(os.path.join(pd, "result.json")):
                    out.append((jid, d, pd))
        return out

    def run(self):
        while True:
            try:
                todo = self.pending()
                if not todo:
                    self.wake.wait(2.0)
                    self.wake.clear()
                    continue
                self.engine_ok = bool(self.vlm.health())
                if not self.engine_ok:
                    self.last_error = f"連不上模型服務（{self.vlm.url}），請確認 start_llama.bat 已啟動"
                    time.sleep(5)
                    continue
                jid, pno, pd = todo[0]
                self.current = {"jobId": jid, "pointNo": pno, "step": "開始", "since": time.time()}
                print(f"[辨識] {jid} / {pno} …", flush=True)
                try:
                    def step(s, jid=jid, pd=pd):
                        if jid in self.cancelled:
                            raise Cancelled()
                        if job_stopped_id(jid) and not os.path.exists(os.path.join(pd, FORCE)):   # 按了終止處理
                            raise Cancelled()
                        self.current.update(step=s)
                    res = process_person(pd, self.vlm, self.cfg, progress=step)
                    self.last_error = None
                except Cancelled:
                    self.current = None
                    if jid in self.cancelled:
                        print(f"  ⏹ 批次 {jid} 已在結果頁刪除，中止辨識", flush=True)
                        delete_job(jid)          # 刪除時檔案還在使用、沒刪乾淨的，這裡補刪
                    else:
                        print(f"  ⏹ 批次 {jid} 已終止處理，停止辨識", flush=True)
                    continue
                except VLMError as e:
                    self.last_error = str(e)
                    print(f"  ⚠ {e}（稍後重試）", flush=True)
                    self.current = None
                    time.sleep(5)
                    continue
                except Exception as e:  # noqa
                    traceback.print_exc()
                    res = {"ok": False, "pointNo": pno, "overall_status": "PROCESSING_FAILED",
                           "error": f"{type(e).__name__}: {e}", "processed_at": now(), "checks": [], "fields": []}
                if jid in self.cancelled or not os.path.isdir(pd):   # 最後一步做完時剛好被刪：結果不寫回
                    self.current = None
                    delete_job(jid)
                    continue
                write_json(os.path.join(pd, "result.json"), res)
                try:
                    os.remove(os.path.join(pd, FORCE))
                except OSError:
                    pass
                print(f"  → {res.get('overall_status')}（{res.get('elapsed_sec', '-')} 秒，呼叫模型 {res.get('vlmCalls', 0)} 次）", flush=True)
                self.current = None
            except Exception:  # noqa
                traceback.print_exc()
                time.sleep(3)


def delete_job(job_id: str):
    p = os.path.join(jobs_root(), job_id)
    if os.path.isdir(p):
        shutil.rmtree(p, ignore_errors=True)
