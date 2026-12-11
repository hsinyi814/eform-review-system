#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hwr_cli.py — 不開服務，直接對某一批（或某一位）做手寫辨識，結果寫入 result.json

  python hwr_cli.py                       列出所有批次與狀態
  python hwr_cli.py <jobId>               辨識這一批所有還沒辨識的人
  python hwr_cli.py <jobId> <pointNo>     只辨識（重跑）這一位
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rules  # noqa: E402
import worker as W  # noqa: E402
from vlm import VLMClient  # noqa: E402


def main():
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as fp:
        cfg = json.load(fp)
    rules.CONF_OK_TEXT = int(cfg.get("conf_text", rules.CONF_OK_TEXT))
    rules.CONF_OK_DIGIT = int(cfg.get("conf_digit", rules.CONF_OK_DIGIT))
    rules.NAME_SIM_OK = float(cfg.get("name_similarity", rules.NAME_SIM_OK))
    root = W.jobs_root()
    if len(sys.argv) < 2:
        for jid in sorted(os.listdir(root)):
            jd = os.path.join(root, jid)
            if os.path.isdir(jd):
                ds = [d for d in os.listdir(jd) if os.path.isdir(os.path.join(jd, d)) and d != W.CLEAN_DIR]
                done = sum(os.path.exists(os.path.join(jd, d, "result.json")) for d in ds)
                print(f"{jid}  {done}/{len(ds)} 人已辨識")
        return
    vlm = VLMClient(cfg)
    if not vlm.health():
        sys.exit(f"連不上模型服務 {vlm.url}，請先執行 start_llama.bat")
    jid = sys.argv[1]
    jd = os.path.join(root, jid)
    targets = [sys.argv[2]] if len(sys.argv) > 2 else sorted(d for d in os.listdir(jd) if os.path.isdir(os.path.join(jd, d)) and d != W.CLEAN_DIR)
    for pno in targets:
        pd = os.path.join(jd, pno)
        if not os.path.exists(os.path.join(pd, "prep.json")):
            print(f"{pno}：還沒有前置處理結果，略過")
            continue
        if len(sys.argv) <= 2 and os.path.exists(os.path.join(pd, "result.json")):
            continue
        res = W.process_person(pd, vlm, cfg, progress=lambda s: print("   ", s))
        W.write_json(os.path.join(pd, "result.json"), res)
        print(f"{pno}：{res['overall_status']}（{res['elapsed_sec']} 秒）")
        for c in res["checks"]:
            if c["result"] in ("RETURN", "ANOMALY", "NEEDS_REVIEW"):
                print(f"    [{c['result']}] {c['rule']} — {c['detail']}")


if __name__ == "__main__":
    main()
