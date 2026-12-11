#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_real_mock.py — 把「一鍵下載」存下來的真實案件（fields.json＋附件）植入 demo/mock-batchSign.html

  python tools/build_real_mock.py --plan tools/real15_plan.json --out demo/mock-batchSign.html

  plan.json：[{ "dir": "下載/eform-test/<批次>/<類別>/<姓名_編號>", "files": {"SecurityImage": "替換用檔案路徑", ...} }, ...]
    files 不寫 → 用資料夾裡的原始附件；寫了 → 用指定檔案（例如轉成 PNG／TIFF／DOCX 的測試版本）
    資料夾裡沒有的附件 → 該欄顯示「無檔案」（不會補空白 PDF）
  產生的頁面：工具列多一個「真實樣本」按鈕，網址加 ?mode=real 直接顯示

⚠ 產生的 HTML 內含真實個資（姓名、身分證字號、簽名），只能在本機測試，不要上傳或分享。
"""
import argparse, base64, json, mimetypes, os, re, sys

COL = {"學習型態同意書": "RelationshipImage", "保密同意書": "SecurityImage", "身份證影像檔": "IdentityCardImageOS",
       "學生證/在職證明": "OutProofImage", "居留證": "IdentityCardImage", "護照影像檔": "PassportImage", "工作許可證": "WorkPermitImage"}
PREFIX = {"學習型態同意書": "學習型態同意書", "保密同意書": "保密同意書", "身份證影像檔": "身份證影像檔",
          "學生證/在職證明": "學生證_在職證明", "居留證": "居留證", "護照影像檔": "護照影像檔", "工作許可證": "工作許可證"}
TYPE = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".tif": "image/tiff",
        ".tiff": "image/tiff", ".doc": "application/msword",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def schedule(s):
    rows = s.get("rows") or []
    if s.get("type") == "期間":
        out = []
        for r in rows:
            a, b = [x.strip() for x in r[0].split("-")]
            out.append([a, b, int(r[1] or 0), float(r[2] or 0)])
        return {"type": "period", "rows": out}
    if s.get("type") == "年月":
        return {"type": "month", "rows": [[r[0], int(r[2] or 0), float(r[3] or 0)] for r in rows]}
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    plan = json.load(open(a.plan, encoding="utf-8"))
    base = os.path.dirname(os.path.abspath(a.plan))
    people, blobs, report = [], [], []
    for item in plan:
        d = item["dir"] if os.path.isabs(item["dir"]) else os.path.join(base, item["dir"])
        f = json.load(open(os.path.join(d, "fields.json"), encoding="utf-8"))
        s = f["系統欄位"]
        p = {"pointNo": int(f["pointNo"]), "FundNo": s.get("經費流水號", ""), "PersonalNo": s.get("身份證字號", ""),
             "Cname": s.get("中文姓名", ""), "Birthday": s.get("出生日期", ""), "IsSpecial": "否",
             "TypeNoName": s.get("身份別/職稱", ""), "StartDate": s.get("僱用起日", ""), "EndDate": s.get("僱用訖日", ""),
             "JobAttendTypeName": s.get("工時類別", ""), "IsPhDPay": "否",
             "Nationality1": s.get("國籍", ""), "PassportNo": s.get("護照號碼", "")}
        sch = schedule(s.get("工時設定") or {})
        if sch:
            p["AppointmentDate"] = sch
        names = sorted(x for x in os.listdir(d) if not x.endswith(".json"))
        got = []
        for label, col in COL.items():
            st = s.get(label)
            if not isinstance(st, dict) or not st.get("present"):
                continue
            if not st.get("uploaded"):
                p[col] = "none" if st.get("note") != "空白" else False
                continue
            path = (item.get("files") or {}).get(col)
            if path and not os.path.isabs(path):
                path = os.path.join(base, path)
            if not path:
                hit = [x for x in names if x.startswith(PREFIX[label] + "_")]
                path = os.path.join(d, hit[0]) if hit else None
            if not path:                       # 資料夾裡沒有這個附件 → 顯示「無檔案」，不給模擬檔
                p[col] = "none"
                got.append(f"{label}=無檔案")
                continue
            p[col] = True
            ext = os.path.splitext(path)[1].lower()
            fname = f"{p['Cname']}_{label.replace('/', '_')}{ext}"
            b64 = base64.b64encode(open(path, "rb").read()).decode()
            blobs.append(f'<script type="text/plain" data-mock-file="{p["pointNo"]}:{col}" data-filename="{fname}" '
                         f'data-type="{TYPE.get(ext, "application/octet-stream")}">{b64}</script>')
            got.append(f"{label}={ext[1:].upper()}")
        people.append(p)
        report.append(f"{p['Cname']}（{p['pointNo']}）{p['TypeNoName']}：" + "、".join(got))

    html = open(a.out, encoding="utf-8").read()
    # 移除前一次植入的內容
    html = re.sub(r"\n?<!-- REAL-SAMPLES-BEGIN -->.*?<!-- REAL-SAMPLES-END -->\n?", "\n", html, flags=re.S)
    js = json.dumps(people, ensure_ascii=False)
    block = ("<!-- REAL-SAMPLES-BEGIN -->\n<!-- ⚠ 以下為真實案件（含個資），僅供本機測試，請勿上傳或分享 -->\n"
             f'<script type="application/json" id="real-samples">{js}</script>\n' + "\n".join(blobs) + "\n<!-- REAL-SAMPLES-END -->\n")
    html = html.replace('<div id="ocr-modal"', block + '<div id="ocr-modal"', 1)
    open(a.out, "w", encoding="utf-8").write(html)
    print("\n".join(report))
    print(f"\n已植入 {len(people)} 人、{len(blobs)} 個附件 → {a.out}（{os.path.getsize(a.out) / 1e6:.1f} MB）")


if __name__ == "__main__":
    main()
