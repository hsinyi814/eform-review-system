#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_template_auto.py — 沒有空白表單時，用「多份已填寫的真實樣本」自動合成空白範本

  python make_template_auto.py 範例1.pdf 範例2.pdf 範例3.jpg ... --out ..\\templates\\confidential_pims12 ^
         --name confidential_pims12 --title 員工個人資料保密同意書 --version "PIMS-D-001 版次 1.2" --role confidential

作法
  1. 第一個檔案當基準，其他樣本用 SIFT ＋ ECC 對齊到基準
  2. 每個像素看「有幾成樣本是暗的」：印刷字每份都有、手寫只有少數幾份有 → 只留下印刷內容
  3. 連通元件再過濾一次：多數像素不是「每份都暗」的元件（手寫殘影）整塊清掉
  4. 輸出 template.png（150 DPI 空白表單）與 template.json（欄位框先留空，或用 --fields 帶入）

建議
  - 至少 5 份、最好 8 份以上，盡量用掃描檔（手機照片可以加，但不要當第一個基準檔）
  - 產生後一定要打開 template.png 檢查：不能留下任何人的手寫或個資
  - 欄位框：用 --fields 帶入 JSON（欄位清單與座標，範本像素），或之後用 make_template.py --from 重新框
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


def load_gray(path: str, dpi: int) -> np.ndarray:
    with open(path, "rb") as fp:
        data = fp.read()
    pdf, _ = convert.to_pdf(data, os.path.basename(path))
    bgr = convert.render_pages(pdf, dpi=dpi, max_pages=1)[0]
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    bg = cv2.medianBlur(cv2.dilate(g, np.ones((7, 7), np.uint8)), 31)          # 紙張亮度校正
    g = np.clip(g.astype(np.float32) / np.maximum(bg, 1) * 255, 0, 255).astype(np.uint8)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)                                  # 彩色筆跡直接清掉
    colored = ((hsv[:, :, 1] > 60) & (hsv[:, :, 2] > 60)).astype(np.uint8)
    g[cv2.dilate(colored, np.ones((5, 5), np.uint8)) > 0] = 255
    return g


def align(img: np.ndarray, ref: np.ndarray):
    sift = cv2.SIFT_create(nfeatures=8000)
    k1, d1 = sift.detectAndCompute(img, None)
    k2, d2 = sift.detectAndCompute(ref, None)
    pairs = cv2.BFMatcher().knnMatch(d1, d2, k=2)
    good = [a for a, *b in pairs if b and a.distance < 0.75 * b[0].distance]
    if len(good) < 30:
        return None, 0
    src = np.float32([k1[g.queryIdx].pt for g in good])
    dst = np.float32([k2[g.trainIdx].pt for g in good])
    H, inl = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
    if H is None or inl.sum() < 100:
        return None, int(inl.sum()) if inl is not None else 0
    size = (ref.shape[1], ref.shape[0])
    w = cv2.warpPerspective(img, H, size, flags=cv2.INTER_LINEAR, borderValue=255)
    try:  # ECC 微調（次像素對齊，讓細的印刷線在每份樣本上重合）
        warp = np.eye(3, dtype=np.float32)
        _, warp = cv2.findTransformECC(ref.astype(np.float32), w.astype(np.float32), warp, cv2.MOTION_HOMOGRAPHY,
                                       (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 80, 1e-5), None, 5)
        w = cv2.warpPerspective(w, warp, size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderValue=255)
    except cv2.error:
        pass
    return w, int(inl.sum())


def composite(stack: np.ndarray) -> np.ndarray:
    med = np.median(stack, axis=0).astype(np.uint8)
    frac = (stack < 170).mean(0)                       # 每個像素有幾成樣本是暗的
    keep = cv2.dilate((frac >= 0.5).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    q = np.where(keep, np.minimum(med, np.percentile(stack, 40, axis=0)), 255).astype(np.uint8)
    dk = (q < 200).astype(np.uint8)
    n, lab, _, _ = cv2.connectedComponentsWithStats(cv2.dilate(dk, np.ones((3, 3), np.uint8)), 8)
    strong = (frac >= 0.75) & (dk > 0)
    ratio = np.bincount(lab.ravel(), weights=strong.ravel(), minlength=n) / \
        np.maximum(np.bincount(lab.ravel(), weights=dk.ravel(), minlength=n), 1)
    bad = ratio < 0.45
    bad[0] = False
    q[bad[lab] & (dk > 0)] = 255
    q[q > 190] = 255
    return q


def main():
    ap = argparse.ArgumentParser(description="用多份已填寫樣本合成空白範本")
    ap.add_argument("samples", nargs="+", help="同一版本表單的多份樣本（第一個當對齊基準）")
    ap.add_argument("--out", required=True, help="輸出的範本資料夾")
    ap.add_argument("--name", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--version", default="")
    ap.add_argument("--role", required=True, choices=["consent", "confidential"])
    ap.add_argument("--page-no", type=int, default=None)
    ap.add_argument("--fields", help="欄位清單 JSON（{fields:[...], masks:[...]}，範本像素座標）")
    a = ap.parse_args()
    if len(a.samples) < 3:
        sys.exit("至少需要 3 份樣本（建議 8 份以上），手寫才能被清乾淨")

    ref = load_gray(a.samples[0], DPI)
    stack = [ref]
    for p in a.samples[1:]:
        w, n = align(load_gray(p, 200), ref)
        print(f"  {os.path.basename(p)}：" + (f"吻合點 {n}" if w is not None else f"對不上（{n}），略過"))
        if w is not None:
            stack.append(w)
    if len(stack) < 3:
        sys.exit("能對齊的樣本不到 3 份，無法合成")
    tpl = composite(np.stack(stack))
    os.makedirs(a.out, exist_ok=True)
    cv2.imwrite(os.path.join(a.out, "template.png"), tpl)
    spec = {"name": a.name, "title": a.title, "version": a.version, "role": a.role,
            "page_no": a.page_no or (1 if a.role == "consent" else 2), "fields": [], "masks": [],
            "source": f"由 {len(stack)} 份真實樣本自動合成的空白表單（make_template_auto.py），{DPI} DPI",
            "size": [int(tpl.shape[1]), int(tpl.shape[0])]}
    if a.fields:
        with open(a.fields, encoding="utf-8") as fp:
            extra = json.load(fp)
        spec["fields"], spec["masks"] = extra.get("fields", []), extra.get("masks", [])
    with open(os.path.join(a.out, "template.json"), "w", encoding="utf-8") as fp:
        json.dump(spec, fp, ensure_ascii=False, indent=1)
    print(f"\n已輸出 {a.out}（用了 {len(stack)} 份樣本）。請打開 template.png 確認沒有殘留手寫或個資"
          + ("" if a.fields else "；欄位框還是空的，請用 make_template.py --from 框欄位"))


if __name__ == "__main__":
    main()
