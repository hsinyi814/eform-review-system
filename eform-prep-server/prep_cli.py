#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
prep_cli.py — 不用擴充套件，直接拿本機檔案做前置處理（測試、補跑單一案件用）

  python prep_cli.py --consent 同意書.pdf --confidential 保密同意書.png --name 王小明 ^
                     --hire 勞僱型 --start 1151001 --end 1151231 --serial 115X0000-1

  檔案可以是 PDF、PNG、JPG、DOC、DOCX。結果寫到資料夾 jobs/<job>/<point>/，
  手寫辨識服務（eform-hwr）啟動中的話會自動接手辨識。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import prep  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="前置處理（本機檔案）")
    ap.add_argument("--consent", help="學習與勞僱型態同意書")
    ap.add_argument("--confidential", help="保密同意書")
    ap.add_argument("--idcard", help="身分證影像檔")
    ap.add_argument("--arc", help="居留證影像檔")
    ap.add_argument("--other", nargs="*", default=[], help="其他附件（只轉 PDF）")
    ap.add_argument("--name", help="系統中文姓名")
    ap.add_argument("--hire", choices=["學習型", "勞僱型", "auto"], default="auto")
    ap.add_argument("--serial", default="")
    ap.add_argument("--personal-no", default="")
    ap.add_argument("--start", default="", help="系統僱用起日，例如 1151001")
    ap.add_argument("--end", default="", help="系統僱用訖日")
    ap.add_argument("--review-date", default=dt.date.today().isoformat())
    ap.add_argument("--job", default="cli-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    ap.add_argument("--point", default="0000001")
    a = ap.parse_args()

    files = [("consent", a.consent), ("confidential", a.confidential), ("idCard", a.idcard), ("arc", a.arc)]
    files += [("other", p) for p in a.other]
    files = [(r, p) for r, p in files if p]
    if not files:
        sys.exit("請至少指定一個檔案（--consent / --confidential / --idcard / --arc）")

    person = {"pointNo": a.point, "姓名": a.name or "", "類別": "", "型態": a.hire, "欄位提醒": []}
    prep.start_job(a.job, {"meta": {"流程名稱": "本機測試（prep_cli）"}, "pageUrl": "", "isMock": False,
                           "reviewDate": a.review_date, "people": [person], "failures": [], "source": "cli"})
    for role, p in files:
        with open(p, "rb") as fp:
            rec = prep.save_file(a.job, a.point, role, prep.ROLE_LABEL[role], os.path.basename(p), fp.read())
        print(f"{prep.ROLE_LABEL[role]}：{rec['kindLabel']} → " + (rec["error"] or f"PDF {rec['pages']} 頁"))
    out = prep.analyze_person(a.job, a.point, {
        "name": a.name or "", "hireType": a.hire, "serial": a.serial, "personalNo": a.personal_no,
        "startDate": a.start, "endDate": a.end, "reviewDate": a.review_date})
    prep.finish_job(a.job)
    print(json.dumps(prep.summary(out), ensure_ascii=False, indent=1))
    print(f"\n結果資料夾：{prep.person_dir(a.job, a.point)}")


if __name__ == "__main__":
    main()
