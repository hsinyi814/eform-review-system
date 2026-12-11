# -*- coding: utf-8 -*-
"""
vlm.py — 呼叫本機的視覺語言模型（VLM）讀手寫字

預設是 llama.cpp 的 llama-server 執行 PaddleOCR-VL-1.5（GGUF），只聽 127.0.0.1:8080，
走 OpenAI 相容的 /v1/chat/completions，所以之後想換模型（例如 GLM-OCR、Qwen3-VL）只要改 config.json，
不用改程式。

  PaddleOCR-VL 是「任務提示」模型：提示詞固定用 "OCR:"，不能叫它「請讀出日期」。
  所以日期欄位在前置處理時就把印刷的「年 月 日」一起切進來，讀成「115年9月9日」後再用規則解析。

信心值：向 llama-server 要 logprobs，取每個輸出 token 機率的幾何平均 × 100。
        日期／期間欄位（v3）改用 digit_confidence：只算含數字的 token。
        伺服器不支援 logprobs 時信心值為 None，規則端會改成「和系統資料完全相同才通過，否則需人工核對」。

v8.2 加快辨識（不改變辨識結果）：
  - 讀過的圖記下結果（eform-data/ocr_cache/）：一模一樣的圖、一樣的設定再讀時直接沿用，不再呼叫模型。
    模型設定每次都挑最可能的字（temperature 0），同一張圖本來就會讀出一樣的字。
    「整批重新辨識」、退件補件只換了部分附件時最有效；規則判斷仍然每次全部重跑。14 天沒用到的紀錄自動刪除。
  - 整張證件邊讀邊檢查（stop_on_repeat）：一開始一直重複同一個字就叫模型停下來，不用寫到字數上限。
    重複的部分本來就會被切掉（id_docs.strip_repeats），所以結果一樣。
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from typing import Optional

import cv2
import numpy as np

FULLWIDTH = str.maketrans("０１２３４５６７８９／．－～：（）　", "0123456789/.-~:() ")

# 邊讀邊檢查用：同一段 1～4 個字連續重複 12 次以上 → 模型已經卡住，叫它停下來
#   （比 id_docs.strip_repeats 的 6 次寬鬆，正常文字不會被提早打斷；停下後一樣由 strip_repeats 切掉重複的部分）
STOP_REPEAT_RE = re.compile(r"(.{1,4}?)\1{11,}")
CACHE_KEEP_DAYS = 14
CACHE_FORMAT = 1


class VLMError(Exception):
    pass


class VLMClient:
    def __init__(self, cfg: dict):
        self.url = cfg.get("vlm_url", "http://127.0.0.1:8080").rstrip("/")
        self.model = cfg.get("model") or ""
        self.prompt = cfg.get("prompt", "OCR:")
        self.timeout = float(cfg.get("timeout", 180))
        self.max_tokens = int(cfg.get("max_tokens", 96))
        self.doc_max_tokens = int(cfg.get("doc_max_tokens", 600))
        self.min_height = int(cfg.get("min_height", 64))
        self.max_side = int(cfg.get("max_side", 1280))
        self.want_logprobs = bool(cfg.get("logprobs", True))
        self.label = cfg.get("engine_label", "PaddleOCR-VL-1.5")
        self._model_id = None
        # 讀過的圖記下結果（config.json 的 ocr_cache 設成 false 可關閉）
        self.cache_dir = None
        if cfg.get("ocr_cache", True):
            root = os.environ.get("EFORM_DATA") or os.path.join(os.path.expanduser("~"), "eform-data")
            self.cache_dir = os.path.join(root, "ocr_cache")
            try:
                os.makedirs(self.cache_dir, exist_ok=True)
                self._prune_cache()
            except OSError:
                self.cache_dir = None
        self.cache_hits = 0

    # ---- 讀過的圖：快取 ----
    def _prune_cache(self):
        limit = time.time() - CACHE_KEEP_DAYS * 86400
        for fn in os.listdir(self.cache_dir):
            fp = os.path.join(self.cache_dir, fn)
            try:
                if fn.endswith(".json") and os.path.getmtime(fp) < limit:
                    os.remove(fp)
            except OSError:
                pass

    def _cache_path(self, b64: str, opts: dict) -> str:
        key = json.dumps({"f": CACHE_FORMAT, "model": self._model_id or self.model or self.label, "prompt": self.prompt,
                          "logprobs": self.want_logprobs, **opts}, sort_keys=True, ensure_ascii=False)
        h = hashlib.sha256((key + "\n" + b64).encode("utf-8")).hexdigest()
        return os.path.join(self.cache_dir, h + ".json")

    def _cache_get(self, path: str) -> Optional[dict]:
        try:
            with open(path, encoding="utf-8") as fp:
                out = json.load(fp)
            os.utime(path, None)                          # 有用到就延後刪除
            return out
        except (OSError, ValueError):
            return None

    def _cache_put(self, path: str, out: dict):
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fp:
                json.dump(out, fp, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError:
            pass

    # ---- 狀態 ----
    def health(self) -> Optional[str]:
        """回傳模型名稱；連不上回傳 None"""
        try:
            with urllib.request.urlopen(self.url + "/v1/models", timeout=3) as r:
                js = json.loads(r.read().decode("utf-8"))
            ids = [m.get("id") for m in js.get("data", []) if m.get("id")]
            self._model_id = self.model or (ids[0] if ids else "")
            return self._model_id or self.label
        except Exception:  # noqa
            return None

    @property
    def name(self) -> str:
        mid = self._model_id or self.model
        short = re.sub(r"\.gguf$", "", (mid or "").split("/")[-1].split("\\")[-1])
        return f"{self.label}（{short}）" if short and short.lower() not in self.label.lower() else self.label

    # ---- 影像前處理 ----
    def _encode(self, img: np.ndarray, max_side: Optional[int] = None) -> str:
        h, w = img.shape[:2]
        if h < self.min_height:                       # 太小的裁切圖放大，VLM 對很小的字讀不好
            s = self.min_height / h
            img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
        ms = max_side or self.max_side
        h, w = img.shape[:2]
        if max(h, w) > ms:
            s = ms / max(h, w)
            img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            raise VLMError("影像編碼失敗")
        return base64.b64encode(buf.tobytes()).decode("ascii")

    # ---- 辨識 ----
    def ocr(self, img: np.ndarray, max_tokens: Optional[int] = None, max_side: Optional[int] = None,
            repeat_penalty: Optional[float] = None, stop_on_repeat: bool = False) -> dict:
        """回傳 {text, confidence(0~100 或 None), seconds, cached, looped}
        repeat_penalty：整張證件讀到一直重複同一個字時，重讀用（llama-server 的取樣參數，>1 越不容易重複）
        stop_on_repeat：邊讀邊檢查，一直重複同一個字就停（整張證件用）"""
        b64 = self._encode(img, max_side)
        opts = {"max_tokens": max_tokens or self.max_tokens, "repeat_penalty": repeat_penalty, "stop_on_repeat": bool(stop_on_repeat)}
        cpath = self._cache_path(b64, opts) if self.cache_dir else None
        if cpath:
            hit = self._cache_get(cpath)
            if hit is not None:
                self.cache_hits += 1
                return {**hit, "seconds": 0.0, "cached": True}
        out = self._call(b64, max_tokens, repeat_penalty, stop_on_repeat)
        if cpath:
            self._cache_put(cpath, {k: v for k, v in out.items() if k not in ("seconds", "cached")})
        return out

    def _call(self, b64: str, max_tokens: Optional[int], repeat_penalty: Optional[float], stop_on_repeat: bool) -> dict:
        body = {
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                {"type": "text", "text": self.prompt},
            ]}],
            "temperature": 0,
            "max_tokens": max_tokens or self.max_tokens,
            "stream": bool(stop_on_repeat),
        }
        if self.model:
            body["model"] = self.model
        if repeat_penalty:
            body["repeat_penalty"] = repeat_penalty
            body["repeat_last_n"] = 64
        if self.want_logprobs:
            body["logprobs"] = True
            body["top_logprobs"] = 1
        t0 = time.time()
        req = urllib.request.Request(self.url + "/v1/chat/completions", data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        looped = False
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                if stop_on_repeat:
                    raw, lp, looped = self._read_stream(r)
                else:
                    js = json.loads(r.read().decode("utf-8"))
                    choice = (js.get("choices") or [{}])[0]
                    raw = (choice.get("message") or {}).get("content") or ""
                    lp = (choice.get("logprobs") or {}).get("content") if isinstance(choice.get("logprobs"), dict) else None
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            if self.want_logprobs and e.code in (400, 500) and "logprob" in detail.lower():
                self.want_logprobs = False            # 舊版 llama-server 不支援 logprobs：關掉再試一次
                return self._call(b64, max_tokens, repeat_penalty, stop_on_repeat)
            raise VLMError(f"模型服務回應錯誤 HTTP {e.code}：{detail}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise VLMError(f"連不上模型服務 {self.url}（{e}）")
        text = clean_text(raw)
        conf = digit_conf = None
        if lp:
            vals = [t.get("logprob") for t in lp if isinstance(t.get("logprob"), (int, float))]
            if vals:
                conf = round(100 * math.exp(sum(vals) / len(vals)), 1)
            # v3：數字信心只算「含數字的 token」，不讓印刷的年／月／日、亂碼把平均拉高或拉低
            dvals = [t.get("logprob") for t in lp if isinstance(t.get("logprob"), (int, float))
                     and any(ch.isdigit() for ch in str(t.get("token", "")).translate(FULLWIDTH))]
            if dvals:
                digit_conf = round(100 * math.exp(sum(dvals) / len(dvals)), 1)
        return {"text": text, "confidence": conf, "digit_confidence": digit_conf, "seconds": round(time.time() - t0, 2),
                "cached": False, "looped": looped}

    @staticmethod
    def _read_stream(r):
        """逐段接收模型輸出（SSE）；一直重複同一段字就中斷連線，llama-server 會跟著停止產生"""
        parts, lp, looped = [], [], False
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                js = json.loads(data)
            except ValueError:
                continue
            ch = (js.get("choices") or [{}])[0]
            piece = (ch.get("delta") or {}).get("content") or ""
            if piece:
                parts.append(piece)
            lpc = (ch.get("logprobs") or {}).get("content") if isinstance(ch.get("logprobs"), dict) else None
            if lpc:
                lp += lpc
            if piece and STOP_REPEAT_RE.search("".join(parts)[-200:]):
                looped = True
                break                                     # 離開 with 區塊時連線關閉 → 模型停止
            if ch.get("finish_reason"):
                break
        return "".join(parts), lp, looped


def clean_text(t: str) -> str:
    """去掉模型偶爾加上的 markdown 標記、特殊 token；全形數字標點轉半形"""
    t = re.sub(r"<\|[^|>]*\|>", "", t)
    t = re.sub(r"^```[a-z]*\s*|\s*```$", "", t.strip())
    t = t.replace("$", "").replace("\\", "")
    return t.translate(FULLWIDTH).strip()
