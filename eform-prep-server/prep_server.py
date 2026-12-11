#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
prep_server.py — 本機前置處理服務（給「一鍵下載」擴充套件呼叫）  http://127.0.0.1:8777

  - 只綁定 127.0.0.1，別台電腦連不進來；只接受 Chrome 擴充套件的請求（其他網站的網頁會被拒絕）
  - 不做手寫辨識：只負責「格式統一 → 範本對齊（轉正、判斷表單）→ 欄位裁切 → 有沒有簽」
  - 結果寫到資料夾（預設 使用者資料夾\\eform-data\\jobs），手寫辨識服務（eform-hwr）會自動接手

API
  GET  /health
  POST /job/start   {jobId, meta, pageUrl, isMock, reviewDate, people:[...], failures:[...]}
  POST /job/file    {jobId, pointNo, role, field, filename, contentType, b64}
                    role：consent / confidential / idCard / arc / other
  POST /job/person  {jobId, pointNo, person:{name, hireType, serial, personalNo, startDate, endDate, ...}}
                    → 對齊、裁切，寫入 prep.json，回傳摘要
  POST /job/reuse   {jobId, pointNo, fromJob, person}
                    → 附件和系統欄位都沒變時，複製上次的結果到這一批（不重新轉檔、對齊），回傳摘要
  POST /job/reset   {jobId, pointNo}   清掉這一批某位人員處理到一半的檔案
  POST /job/finish  {jobId, stopped?, done?, remaining?}
  POST /backup/save {path, b64}    附件備份：另存到 桌面\\eform-test\\<path>（給人工翻閱；超過保存天數自動刪除）
  POST /job/log     {jobId, text}   插件的執行紀錄，接在這一批資料夾的「執行紀錄.txt」後面（給維護的人查問題；和這一批一起過期刪除）

用法
  python prep_server.py                    # 預設 port 8777、資料保存 14 天
  python prep_server.py --keep-days 30
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    import convert  # noqa: E402
    import prep  # noqa: E402
except ModuleNotFoundError as e:
    sys.exit(f"[錯誤] {e}\n  請確認 convert.py、forms.py、prep.py 和 prep_server.py 在同一個資料夾，"
             f"並已執行 install_env.bat 安裝套件")

MAX_BODY = 60 * 1024 * 1024      # 單次請求上限 60 MB（一次只送一個附件）


class Handler(BaseHTTPRequestHandler):
    server_version = "EformPrep/" + prep.VERSION

    def _allowed(self) -> bool:
        """只接受本機（Host）與 Chrome 擴充套件（Origin）的請求：其他網站的網頁不能把檔案丟進來或讀結果"""
        host = (self.headers.get("Host") or "").split(":")[0]
        origin = self.headers.get("Origin")
        return host in ("127.0.0.1", "localhost") and (not origin or origin.startswith("chrome-extension://"))

    def _cors(self):
        origin = self.headers.get("Origin") or ""
        if origin.startswith("chrome-extension://"):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Private-Network", "true")

    def _json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        if not self._allowed():
            return self._json(403, {"ok": False, "error": "forbidden"})
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        if not self._allowed():
            return self._json(403, {"ok": False, "error": "只接受本機擴充套件的請求"})
        if self.path.startswith("/health"):
            return self._json(200, {
                "ok": True, "service": "prep", "version": prep.VERSION,
                "templates": [{"name": t.name, "title": t.title} for t in prep.templates()],
                "wordConverter": convert.word_converter_name(),
                "dataDir": prep.data_dir(),
                "features": ["reuse", "reset", "log", "backup"],
                "backupDir": prep.backup_dir(),
            })
        self._json(404, {"ok": False, "error": "not found"})

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            raise ValueError(f"請求大小不符（{n} bytes，上限 {MAX_BODY // 1024 // 1024} MB）")
        return json.loads(self.rfile.read(n).decode("utf-8"))

    def do_POST(self):
        if not self._allowed():
            return self._json(403, {"ok": False, "error": "只接受本機擴充套件的請求"})
        try:
            req = self._body()
            if self.path.startswith("/job/start"):
                job = prep.start_job(req["jobId"], req)
                return self._json(200, {"ok": True, "jobId": job["jobId"], "dir": prep.job_dir(job["jobId"])})
            if self.path.startswith("/job/file"):
                data = base64.b64decode(req.get("b64") or "")
                if not data:
                    raise ValueError("檔案是空的")
                rec = prep.save_file(req["jobId"], req["pointNo"], req.get("role") or "other",
                                     req.get("field") or "", req.get("filename") or "", data)
                return self._json(200, {"ok": True, "file": rec})
            if self.path.startswith("/job/person"):
                try:
                    out = prep.analyze_person(req["jobId"], req["pointNo"], req.get("person") or {})
                except Exception as e:  # noqa  v17：整位失敗也留紀錄，結果頁才會顯示「前置處理失敗」，不會一直等待
                    prep.record_failure(req["jobId"], req["pointNo"], f"{type(e).__name__}: {e}")
                    raise
                s = prep.summary(out)
                print(f"[前置] {req['jobId']} / {req['pointNo']}：{len(out['files'])} 個附件，"
                      f"{sum(1 for f in out['forms'].values() if f['found'])} 份表單對齊成功（{out['elapsedSec']} 秒）")
                return self._json(200, {"ok": True, "summary": s})
            if self.path.startswith("/job/reuse"):
                out = prep.reuse_person(req["jobId"], req["pointNo"], req["fromJob"], req.get("person"))
                print(f"[前置] {req['jobId']} / {req['pointNo']}：附件未變更，沿用批次 {req['fromJob']} 的結果")
                return self._json(200, {"ok": True, "summary": prep.summary(out)})
            if self.path.startswith("/job/reset"):
                prep.reset_person(req["jobId"], req["pointNo"])
                return self._json(200, {"ok": True})
            if self.path.startswith("/backup/save"):
                data = base64.b64decode(req.get("b64") or "")
                if not data:
                    raise ValueError("檔案是空的")
                return self._json(200, {"ok": True, "path": prep.save_backup(req.get("path"), data)})
            if self.path.startswith("/job/log"):
                d = prep.job_dir(req["jobId"])
                if not os.path.isdir(d):
                    raise FileNotFoundError("找不到這一批的資料夾")
                with open(os.path.join(d, "執行紀錄.txt"), "a", encoding="utf-8") as fp:
                    fp.write(str(req.get("text") or ""))
                return self._json(200, {"ok": True})
            if self.path.startswith("/job/finish"):
                prep.finish_job(req["jobId"], {k: v for k, v in req.items() if k not in ("jobId",)})
                return self._json(200, {"ok": True})
            return self._json(404, {"ok": False, "error": "not found"})
        except (ValueError, KeyError, FileNotFoundError) as e:
            return self._json(400, {"ok": False, "error": f"{type(e).__name__}: {e}"})
        except Exception as e:  # noqa
            traceback.print_exc()
            return self._json(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})

    def log_message(self, fmt, *args):  # 不把請求內容寫進日誌（個資）
        pass


def main():
    ap = argparse.ArgumentParser(description="本機前置處理服務")
    ap.add_argument("--port", type=int, default=8777)
    ap.add_argument("--keep-days", type=int, default=1, help="資料保存天數，超過自動刪除（0 = 不刪）；前置處理資料夾和桌面的附件備份都適用")
    a = ap.parse_args()
    print("載入表單範本中…")
    try:
        tpls = prep.templates()
    except Exception as e:  # noqa
        sys.exit(f"無法載入範本（{type(e).__name__}: {e}）")
    n = prep.cleanup_old(a.keep_days)
    nb = prep.cleanup_backups(a.keep_days)
    print(f"範本：{'、'.join(t.title for t in tpls)}")
    print(f"Word 轉檔：{convert.word_converter_name() or '（沒有 Word 也沒有 LibreOffice，Word 附件會轉檔失敗）'}")
    print(f"資料夾：{prep.data_dir()}" + (f"（已刪除 {n} 個超過 {a.keep_days} 天的批次）" if n else ""))
    print(f"附件備份：{prep.backup_dir()}" + (f"（已刪除 {nb} 次超過 {a.keep_days} 天的備份）" if nb else ""))

    # 服務一直開著也會照時間刪：每小時檢查一次（以前只在服務啟動時刪）
    def hourly():
        while True:
            time.sleep(3600)
            try:
                n1, n2 = prep.cleanup_old(a.keep_days), prep.cleanup_backups(a.keep_days)
                if n1 or n2:
                    print(f"[清理] 已刪除超過 {a.keep_days} 天的資料：批次 {n1} 個、附件備份 {n2} 次")
            except Exception as e:  # noqa
                print(f"[清理] 失敗：{type(e).__name__}: {e}")
    if a.keep_days > 0:
        threading.Thread(target=hourly, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"前置處理服務已啟動：http://127.0.0.1:{a.port}  （按 Ctrl+C 結束）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
