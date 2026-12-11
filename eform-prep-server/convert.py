# -*- coding: utf-8 -*-
"""
convert.py — 附件格式統一：PDF / PNG / JPG / TIFF / BMP / WEBP / GIF / DOC / DOCX → PDF，再轉成頁面影像

  sniff(data)              依檔頭判斷真正的格式（不相信副檔名，系統上常有 .pdf 其實是 .jpg 的情況）
  to_pdf(data, filename)   轉成 PDF bytes
  render_pages(pdf, dpi)   PDF → 每頁 BGR 影像（numpy），給對齊與裁切使用

Word 轉 PDF 的順序：
  1. Windows 上有安裝 Microsoft Word → 用 Word 本身轉（版面最準，需要 pywin32）
  2. 有安裝 LibreOffice → soffice --headless --convert-to pdf
  3. 都沒有 → 丟出 ConvertError，說明要安裝哪一個
  注意：LibreOffice 排版和 Word 不一定相同（換頁位置可能不同），範本對齊可能因此失敗 → 會標成需人工核對。
"""
from __future__ import annotations

import glob
import io
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

import cv2
import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageOps, ImageSequence

IMAGE_PDF_DPI = 200          # 圖片轉 PDF 時寫入的解析度（render 回來時尺寸不變）
MAX_PAGES = 10               # 每個附件最多處理幾頁（避免有人上傳整本手冊）
WORD_TIMEOUT = 180           # Word / LibreOffice 轉檔逾時（秒）


class ConvertError(Exception):
    pass


# ════════════════════════════════════════════════════════════════
# 格式判斷
# ════════════════════════════════════════════════════════════════
def sniff(data: bytes) -> str:
    """回傳 pdf / png / jpg / gif / bmp / tiff / webp / doc / docx / html / unknown"""
    head = data[:16]
    if data[:1024].lstrip().startswith(b"%PDF") or b"%PDF-" in data[:1024]:
        return "pdf"
    if head.startswith(b"\x89PNG"):
        return "png"
    if head.startswith(b"\xff\xd8"):
        return "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head.startswith(b"BM"):
        return "bmp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if head[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "doc"           # OLE 複合文件（.doc；理論上也可能是 .xls，轉檔時會失敗並回報）
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = z.namelist()
            if any(n.startswith("word/") for n in names):
                return "docx"
        except zipfile.BadZipFile:
            pass
        return "unknown"
    low = data[:2048].lower()
    if b"<html" in low or b"<!doctype html" in low:
        return "html"
    return "unknown"


KIND_LABEL = {"pdf": "PDF", "png": "PNG 圖片", "jpg": "JPG 圖片", "gif": "GIF 圖片", "bmp": "BMP 圖片",
              "tiff": "TIFF 圖片", "webp": "WEBP 圖片", "doc": "Word（.doc）", "docx": "Word（.docx）",
              "html": "網頁", "unknown": "無法判斷"}


# ════════════════════════════════════════════════════════════════
# 轉 PDF
# ════════════════════════════════════════════════════════════════
def to_pdf(data: bytes, filename: str = "") -> tuple[bytes, str]:
    """回傳 (pdf_bytes, 原始格式)；失敗丟 ConvertError（訊息是給行政人員看的中文）"""
    kind = sniff(data)
    if kind == "pdf":
        try:
            doc = pdfium.PdfDocument(data)
            n = len(doc)
        except Exception as e:  # noqa
            raise ConvertError(f"PDF 檔案損毀，無法開啟（{type(e).__name__}）")
        if n == 0:
            raise ConvertError("PDF 沒有任何頁面")
        return data, kind
    if kind in ("png", "jpg", "gif", "bmp", "tiff", "webp"):
        return image_to_pdf(data), kind
    if kind in ("doc", "docx"):
        return word_to_pdf(data, kind), kind
    if kind == "html":
        raise ConvertError("下載到的是網頁而不是檔案（可能是登入逾時或沒有權限），請重新登入後再執行")
    raise ConvertError(f"無法判斷檔案格式（檔名：{filename or '未知'}），請人工開啟確認")


def image_to_pdf(data: bytes) -> bytes:
    """圖片 → PDF。會先依 EXIF 轉正（手機直拍的照片常常是躺著存的），多頁 TIFF 每頁一頁"""
    try:
        im = Image.open(io.BytesIO(data))
        frames = []
        for i, fr in enumerate(ImageSequence.Iterator(im)):
            if i >= MAX_PAGES:
                break
            fr = ImageOps.exif_transpose(fr.copy())
            if fr.mode in ("RGBA", "LA", "P"):
                fr = fr.convert("RGBA")
                bg = Image.new("RGB", fr.size, "white")
                bg.paste(fr, mask=fr.split()[-1])
                fr = bg
            else:
                fr = fr.convert("RGB")
            frames.append(fr)
    except Exception as e:  # noqa
        raise ConvertError(f"圖片無法開啟（{type(e).__name__}: {e}）")
    if not frames:
        raise ConvertError("圖片沒有內容")
    buf = io.BytesIO()
    frames[0].save(buf, format="PDF", save_all=True, append_images=frames[1:], resolution=IMAGE_PDF_DPI)
    return buf.getvalue()


def _find_soffice() -> str | None:
    p = shutil.which("soffice") or shutil.which("libreoffice")
    if p:
        return p
    for pat in (r"C:\Program Files\LibreOffice\program\soffice.exe",
                r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
                "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
        for hit in glob.glob(pat):
            return hit
    return None


def _word_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import win32com.client  # noqa: F401  (pywin32)
        return True
    except ImportError:
        return False


def word_converter_name() -> str | None:
    """給 /health 顯示：目前能用哪個工具轉 Word"""
    if _word_available():
        return "Microsoft Word"
    if _find_soffice():
        return "LibreOffice"
    return None


def _word_com(src: str, dst: str):
    import pythoncom  # noqa
    import win32com.client  # noqa
    pythoncom.CoInitialize()
    word = None
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(src, ReadOnly=True, AddToRecentFiles=False, ConfirmConversions=False)
        try:
            doc.SaveAs2(dst, FileFormat=17)   # 17 = wdFormatPDF
        finally:
            doc.Close(SaveChanges=0)
    finally:
        if word is not None:
            word.Quit()
        pythoncom.CoUninitialize()


def word_to_pdf(data: bytes, kind: str) -> bytes:
    tmp = tempfile.mkdtemp(prefix="eform_word_")
    try:
        src = os.path.join(tmp, f"input.{kind}")
        with open(src, "wb") as fp:
            fp.write(data)
        dst = os.path.join(tmp, "input.pdf")
        errors = []
        if _word_available():
            try:
                _word_com(src, dst)
            except Exception as e:  # noqa
                errors.append(f"Word：{type(e).__name__}: {e}")
        if not os.path.exists(dst):
            soffice = _find_soffice()
            if soffice:
                profile = "file:///" + os.path.join(tmp, "lo_profile").replace("\\", "/").lstrip("/")
                try:
                    subprocess.run([soffice, f"-env:UserInstallation={profile}", "--headless",
                                    "--convert-to", "pdf", "--outdir", tmp, src],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=WORD_TIMEOUT, check=False)
                except subprocess.TimeoutExpired:
                    errors.append("LibreOffice：轉檔逾時")
        if not os.path.exists(dst):
            if not errors and not _find_soffice():
                raise ConvertError("Word 檔需要轉成 PDF，但這台電腦沒有 Microsoft Word（含 pywin32）也沒有 LibreOffice。"
                                   "請安裝其中一個，或請申請人改上傳 PDF")
            raise ConvertError("Word 轉 PDF 失敗" + (f"（{'；'.join(errors)}）" if errors else ""))
        with open(dst, "rb") as fp:
            return fp.read()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ════════════════════════════════════════════════════════════════
# PDF → 影像
# ════════════════════════════════════════════════════════════════
def render_pages(pdf: bytes, dpi: int = 200, max_pages: int = MAX_PAGES) -> list[np.ndarray]:
    doc = pdfium.PdfDocument(pdf)
    out = []
    for i in range(min(len(doc), max_pages)):
        page = doc[i]
        w, h = page.get_size()
        # 超大頁面（例如掃描器設定錯誤）限制在 4000 px 內
        scale = min(dpi / 72.0, 4000.0 / max(w, h))
        img = page.render(scale=scale).to_numpy()     # pypdfium2 預設輸出 BGR(A)，和 OpenCV 相同
        if img.ndim == 2:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        else:
            img = img[:, :, :3]
        out.append(np.ascontiguousarray(img))
    return out


def page_count(pdf: bytes) -> int:
    return len(pdfium.PdfDocument(pdf))
