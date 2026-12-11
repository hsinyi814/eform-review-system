# -*- coding: utf-8 -*-
"""
make_template.py — 表單改版時重新製作範本（不用改程式）

用法（在有螢幕的電腦上執行，會跳出視窗讓你框欄位）
  python make_template.py 新版同意書.pdf --name consent --from ..\\templates\\consent\\template.json
  python make_template.py 新版保密同意書.png --name confidential --from ..\\templates\\confidential\\template.json

  --from    沿用舊範本的欄位清單（代碼、中文名稱、類型），只重新框位置；沒給就只能框「遮蔽區」
  --page    用第幾頁（預設 1）
  --keep-color  不要自動清除彩色筆跡（預設會清掉藍色、紅色等彩色手寫）

操作
  每個欄位會跳一次視窗（視窗標題是欄位代碼，終端機會顯示中文名稱）：
    用滑鼠拖出框 → 按 Enter 或空白鍵確認；按 c 跳過（沿用舊座標，依頁面大小等比例換算）
  欄位框完後，會再問「遮蔽區」（不辨識、只塗白的地方，例如其他人的簽章、身分證字號）：
    框一個按 Enter，框完按 Esc 結束

重要
  - 最好用「空白、沒有填寫」的表單掃描檔或 PDF 來做範本；如果用填好的樣本，
    請確認手寫是彩色筆（會被自動清掉），黑筆填寫的內容要用遮蔽區或欄位框蓋掉
  - 範本存成 150 DPI；欄位框要包含整段可能書寫的空白（簽名常會超出底線，往上多框一點）
  - 日期欄位請把印刷的「年 月 日」一起框進去（辨識時要靠這幾個字分出年月日）
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import convert  # noqa: E402

DPI = 150


def load_page(path: str, page: int) -> np.ndarray:
    with open(path, "rb") as fp:
        data = fp.read()
    pdf, _ = convert.to_pdf(data, os.path.basename(path))
    imgs = convert.render_pages(pdf, dpi=DPI, max_pages=page)
    if len(imgs) < page:
        sys.exit(f"檔案只有 {len(imgs)} 頁")
    return imgs[page - 1]


def remove_color(bgr: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    colored = ((hsv[:, :, 1] > 70) & (hsv[:, :, 2] > 90)).astype(np.uint8)
    colored = cv2.dilate(colored, np.ones((5, 5), np.uint8)) > 0
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    g[colored] = 255
    return g


def select(img, title):
    h, w = img.shape[:2]
    s = min(1.0, 1500 / w, 950 / h)          # 視窗放得下
    view = cv2.resize(img, None, fx=s, fy=s) if s < 1 else img
    x, y, bw, bh = cv2.selectROI(title, view, showCrosshair=True, fromCenter=False)
    cv2.destroyWindow(title)
    if bw == 0 or bh == 0:
        return None
    return [int(x / s), int(y / s), int((x + bw) / s), int((y + bh) / s)]


def main():
    ap = argparse.ArgumentParser(description="製作表單範本")
    ap.add_argument("file")
    ap.add_argument("--name", required=True, help="範本代碼，例如 consent / confidential")
    ap.add_argument("--title", help="表單名稱（中文）")
    ap.add_argument("--role", help="consent 或 confidential（對應系統附件欄位）")
    ap.add_argument("--from", dest="src", help="沿用的舊 template.json")
    ap.add_argument("--page", type=int, default=1)
    ap.add_argument("--keep-color", action="store_true")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(HERE), "templates"))
    a = ap.parse_args()

    bgr = load_page(a.file, a.page)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if a.keep_color else remove_color(bgr)
    old = {}
    if a.src:
        with open(a.src, encoding="utf-8") as fp:
            old = json.load(fp)
    sx = gray.shape[1] / old["size"][0] if old.get("size") else 1.0
    sy = gray.shape[0] / old["size"][1] if old.get("size") else 1.0

    disp = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    fields = []
    for f in old.get("fields", []):
        print(f"\n請框：{f['label']}（{f['key']}，類型 {f['kind']}）  Enter=確認  c=沿用舊位置")
        box = select(disp, f"field: {f['key']}")
        if box is None:
            x0, y0, x1, y1 = f["bbox"]
            box = [int(x0 * sx), int(y0 * sy), int(x1 * sx), int(y1 * sy)]
            print("  → 沿用舊位置", box)
        nf = dict(f, bbox=box)
        fields.append(nf)
        cv2.rectangle(disp, tuple(box[:2]), tuple(box[2:]), (0, 0, 255), 2)

    print("\n接著框「遮蔽區」（只塗白、不辨識）。每框一個按 Enter；全部框完按 Esc。")
    masks = []
    while True:
        box = select(disp, "mask (Esc = done)")
        if box is None:
            break
        masks.append(box)
        cv2.rectangle(disp, tuple(box[:2]), tuple(box[2:]), (255, 0, 0), 2)
    for x0, y0, x1, y1 in masks:
        gray[y0:y1, x0:x1] = 255

    out_dir = os.path.join(a.out, a.name)
    os.makedirs(out_dir, exist_ok=True)
    cv2.imwrite(os.path.join(out_dir, "template.png"), gray)
    spec = {
        "name": a.name,
        "title": a.title or old.get("title", a.name),
        "role": a.role or old.get("role", a.name),
        "page_no": old.get("page_no", 1),
        "fields": fields,
        "masks": masks,
        "source": f"make_template.py 由 {os.path.basename(a.file)} 產生，{DPI} DPI",
        "size": [gray.shape[1], gray.shape[0]],
    }
    with open(os.path.join(out_dir, "template.json"), "w", encoding="utf-8") as fp:
        json.dump(spec, fp, ensure_ascii=False, indent=1)
    cv2.imwrite(os.path.join(out_dir, "check.png"), disp)
    print(f"\n已存到 {out_dir}（check.png 是框線預覽，可以刪掉）。重新啟動 start_prep_server.bat 後生效。")


if __name__ == "__main__":
    main()
