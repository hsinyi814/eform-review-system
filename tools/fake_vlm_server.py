#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fake_vlm_server.py — 測試用的「假模型」，只用來在沒有 llama.cpp 的電腦上試跑整個流程與結果頁

  .venv\\Scripts\\python tools\\fake_vlm_server.py   （在 eform-v11 資料夾執行）佔用 127.0.0.1:8080（和 start_llama.bat 同一個 port，兩者擇一）

  它不會真的讀圖：每次都回固定文字「測試」（信心 50），所以結果幾乎都會是「需人工核對」。
  正式使用請改執行 eform-hwr\\server\\start_llama.bat。
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class H(BaseHTTPRequestHandler):
    def _json(self, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self._json({"data": [{"id": "fake-model（測試用，不會真的辨識）"}]})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._json({"choices": [{"message": {"content": "測試"},
                                 "logprobs": {"content": [{"token": "測試", "logprob": -0.69}]}}]})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print("假模型服務：http://127.0.0.1:8080（只供測試流程，不會真的辨識）")
    ThreadingHTTPServer(("127.0.0.1", 8080), H).serve_forever()
