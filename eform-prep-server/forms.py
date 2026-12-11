# -*- coding: utf-8 -*-
"""
forms.py — 範本對齊（template registration）與手寫欄位裁切

作法
  1. 每種表單事先存一張範本（templates/<名稱>/template.png）與欄位框（template.json，範本像素座標）
     同一種表單有不同版本（版次、掃描版／電子檔版）就各放一個範本資料夾，role 相同即可
  2. 收到的每一頁用 OpenCV SIFT 找特徵點、和每個範本比對，RANSAC 算出單應矩陣（homography）
     - SIFT 本身不受旋轉影響：轉 90°／180°／270°、直式橫式、歪斜、縮放、解析度不同都能對上
     - 吻合點最多的範本 = 這一頁是哪一種表單（同時解決「直式／橫式」與「放錯欄位」）
  3. 把這一頁「拉正」成範本的樣子（warpPerspective），欄位直接用範本座標切，不用再找印刷標籤
  4. 用範本扣掉印刷字與表格線，只留下手寫筆跡 → 判斷有沒有寫／簽（這一步不需要 OCR）
  5. 輸出給手寫辨識用的裁切圖：
       簽名／文字：只切有筆跡的範圍（彩色原圖，不遮印刷字，VLM 看得比較自然）
       日期／期間：整段一起切，保留印刷的「年 月 日」，讓 VLM 一次讀成「115年9月9日」再解析，
                   不再把年、月、日分開切（舊版切錯位置的主因）
  6. 流水號／期間（v11.3）：學生常緊貼著冒號寫，範本欄位框的左緣卻畫在冒號後面一段距離，
     前面幾個字的重心落在框外 → 被當成「不屬於這一格」又被塗白（例如「115」只剩「5」）。改成：
       a. 左邊界 = 頁面上印刷標籤（「僱用期間：」）實際的結尾（冒號），不再用範本框的左緣
       b. 只塗白「確定屬於另一個欄位」的字；不屬於任何欄位的字保留
       c. 裁切範圍固定從冒號開始（不靠筆跡範圍），筆跡偵測漏掉一筆，字也還在圖上

範本對齊失敗（吻合點太少）→ 該表單標成 ALIGN_FAILED，後續一律需人工核對，不會當成正常。
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field, asdict, replace
from typing import Optional

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(os.path.dirname(HERE), "templates")

MATCH_SIDE = 1400        # 找特徵點時把影像縮到最長邊 1400 px（速度與準確度的折衷）
RATIO = 0.75             # Lowe ratio test
MIN_INLIERS = 40         # RANSAC 吻合點至少要這麼多才算對齊成功
MIN_INLIER_RATIO = 0.25  # 吻合點 / 好的配對點
OUT_SCALE = 2.0          # 拉正後的影像 = 範本尺寸 × 2（範本 150 DPI → 輸出約 300 DPI）

# 筆跡判斷門檻（300 DPI 下）
INK_RATIO_MIN = 0.004        # ROI 內墨跡像素比例低於此值 → 空白
INK_MIN_COMPONENT_PX = 60    # 最大連通元件面積低於此值 → 雜點
INK_GRAY_MAX = 200           # 灰階低於此值算筆跡（2026-12-07：原本 165，淡色筆／鉛筆的筆畫在 150～190 之間會被漏掉，
                             # 造成流水號、勾選框、簽名被判成空白；用 14 位掃描檔驗證 200 沒有新增誤判）
CHECK_RATIO_MIN = 0.02       # 勾選框：墨跡比例 ≥ 此值 → 有勾（只看框內，不含外框線）
LOCAL_MARGIN = 40            # 欄位局部微調：拿欄位四周多少 px 的印刷內容來比對（輸出解析度）
LOCAL_SEARCH = 28            # 欄位局部微調：最多上下左右各移幾 px（手機照片紙張彎曲、鏡頭變形時，整頁對齊會有局部誤差）
LOCAL_COVER_MIN = 0.70       # 欄位四周的印刷字，移動後至少要有這個比例和頁面對上，否則欄位位置可能不準
WIDE_MX = 160                # 大範圍校正：左右多看幾 px，把欄位旁的印刷標籤（「經費流水號」「學習期間」）帶進來比
WIDE_SEARCH_Y = 120          # 大範圍校正：最多上下移幾 px（輸出解析度 300 DPI，約 2 行字）
WIDE_MIN_SCORE = 0.55        # 大範圍校正：找到的位置相似度至少要這麼高才採用
WIDE_PEAK_GAP = 14           # 大範圍校正：和「第二像的位置」上下至少差這麼多 px 才算不同位置
EXTEND_RIGHT_KINDS = ("period", "date", "serial")   # 常寫不下而往右寫出框的欄位（簽名、服務單位不放寬）
EXTEND_RIGHT_PX = 300        # 上述欄位右邊最多多看幾 px（輸出解析度，約 2.5 cm），不超過同一列下一個欄位框
# 欄位左邊的印刷標籤（「經費流水號：」「學習期間：」「僱用期間：」）：用來決定左邊界（輸出解析度 px）
LABEL_KINDS = ("serial", "period")   # 哪些欄位找左邊的標籤（日期欄左邊是簽名框，裡面的印刷字不是它的標籤，不適用）
LABEL_MAX_GAP = 80           # 標籤結尾離範本欄位框左緣最多幾 px，才算「這一格的標籤」
LABEL_MAX_W = 320            # 標籤最多取幾 px 寬（取最靠近欄位的那幾個字，例如「期間：」）
LABEL_MERGE = 40             # 印刷字間隔小於這個距離算同一段標籤
LABEL_MIN_INK = 150          # 標籤至少要有這麼多印刷像素
LABEL_SEARCH_X = 200         # 在頁面上找標籤：左右最多找幾 px
LABEL_SEARCH_Y = 24          # 在頁面上找標籤：上下最多找幾 px
LABEL_MIN_SCORE = 0.45       # 標籤比對分數至少要這麼高
LABEL_COVER_MIN = 0.75       # 標籤的印刷筆畫至少要有這個比例在頁面上也是暗的（字寫在標籤上只會多出暗點，不影響）
LABEL_PEAK_GAP = 0.02        # 最佳位置要比第二像的位置分數高這麼多，才不算模稜兩可
LABEL_OVERLAP = 12           # 左邊界再往左包含幾 px：字壓在冒號上也算這一格
LABEL_AGREE = 16             # 標籤定位和原本的局部微調差超過這個距離 → 寫進 notes
LAYOUT_WARN_COVERAGE = 0.85  # 低於這個比例（但仍算同一份表單）：版面和範本有差異（例如自行用 Word 重新排版），欄位位置可能不準
MIN_PRINT_COVERAGE = 0.60    # 拉正後，範本上的印刷內容至少要有這個比例在頁面上也看得到，才算「同一份表單」
# 同一行的印刷字當錨點（v11.7）：表單改版常常只是某一段多一行或少一行，那一行以下整片上移／下移，
# 整頁只用一個轉換對不齊。每一格改成「跟著同一行的印刷字走」：在頁面上下大範圍找這一行，找到就移過去
ANCHOR_LEFT = 700            # 錨點：欄位框左邊多取幾 px 的印刷字（輸出解析度；標籤「簽名：」「僱用期間：」在左邊）
ANCHOR_RIGHT = 300           # 錨點：欄位框右邊多取幾 px（例如姓名後面的「hereby understand」「已詳閱」）
ANCHOR_PAD_Y = 6             # 錨點：欄位框上下多取幾 px
ANCHOR_MIN_INK = 400         # 錨點的印刷筆畫至少要有這麼多像素，太少（附近沒有印刷字）就不用錨點
ANCHOR_SEARCH_Y = 360        # 錨點：上下最多找幾 px（約 3 cm，多／少 4～5 行字）
ANCHOR_SEARCH_X = 80         # 錨點：左右最多找幾 px
ANCHOR_COVER = 0.85          # 錨點的印刷筆畫至少要有這個比例在頁面上也是暗的，才算找到
ANCHOR_KEEP = 0.75           # 目前位置的錨點吻合比例低於這個值，才去上下找（正常的表單不會走到這一步）
ANCHOR_PEAK_DY = 24          # 第二像的位置：上下離最佳位置至少這麼遠才算另一個位置
ANCHOR_PEAK_GAP = 0.05       # 最佳位置的相似度要比第二像的位置高這麼多，才不算模稜兩可
ANCHOR_MIN_PAGE = 0.40       # 整頁印刷吻合率不到 MIN_PRINT_COVERAGE 時：至少要有這麼多，而且每個審核欄位都找得到錨點，才當成同一份表單的改版


# ════════════════════════════════════════════════════════════════
# 範本
# ════════════════════════════════════════════════════════════════
@dataclass
class FieldDef:
    key: str
    label: str
    kind: str            # signature / text / date / period / serial / checkbox
    bbox: list           # [x0, y0, x1, y1]（範本像素）
    audit: bool = True   # 是否列入審核（False = 僅記錄）
    read: bool = True    # 是否送手寫辨識（checkbox 不需要）
    inner: float = 0.22  # checkbox：四周各扣掉這個比例，只看框內（v17：研究成果歸屬的小框可以在 template.json 設小一點）
    ink_min: Optional[float] = None   # checkbox：筆跡比例門檻，沒設就用 CHECK_RATIO_MIN（v17：很小的框，打勾大多畫在框外，門檻放低）


class Template:
    def __init__(self, folder: str):
        with open(os.path.join(folder, "template.json"), encoding="utf-8") as fp:
            spec = json.load(fp)
        self.name = spec["name"]
        self.title = spec["title"]
        self.version = spec.get("version", "")
        self.role = spec["role"]                     # consent / confidential（對應系統附件欄位）
        self.page_no = spec.get("page_no", 1)        # 在舊版 2 頁 PDF 中的頁碼（結果顯示用）
        self.fields = [FieldDef(**f) for f in spec["fields"]]
        self.masks = spec.get("masks", [])           # 只遮掉、不辨識的區域（例如其他人的簽章）
        img = cv2.imread(os.path.join(folder, "template.png"), cv2.IMREAD_GRAYSCALE)
        if img is None:
            raise FileNotFoundError(os.path.join(folder, "template.png"))
        # template.png 是「空白表單」：保留所有印刷內容（含欄位框裡的「年 月 日」、勾選框外框），
        # 不能有任何手寫或個資。masks 是額外要塗白的區域（例如其他人的簽章）
        img = img.copy()
        for x0, y0, x1, y1 in self.masks:
            img[y0:y1, x0:x1] = 255
        self.gray = img
        self.h, self.w = img.shape
        self.scale = MATCH_SIDE / max(self.h, self.w)
        small = cv2.resize(img, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA)
        self.kp, self.desc = _sift().detectAndCompute(small, None)
        # 拉正後扣除印刷內容用的遮罩（輸出尺寸）：範本上深色的地方 = 印刷字／表格線
        big = cv2.resize(img, (int(self.w * OUT_SCALE), int(self.h * OUT_SCALE)), interpolation=cv2.INTER_LINEAR)
        self.big = big
        ink = (big < 200).astype(np.uint8) * 255
        self.print_px = ink > 0
        self.print_mask = cv2.dilate(ink, np.ones((3, 3), np.uint8), iterations=2) > 0
        # 印刷字「周圍」：掃描較糊、字比較粗時，印刷字邊緣會殘留在扣除後的圖上（見 drop_print_halo）
        self.print_near = cv2.dilate(ink, np.ones((3, 3), np.uint8), iterations=6) > 0


_SIFT = None


def _sift():
    global _SIFT
    if _SIFT is None:
        _SIFT = cv2.SIFT_create(nfeatures=6000)
    return _SIFT


def load_templates(folder: str = TEMPLATE_DIR) -> list[Template]:
    out = []
    for name in sorted(os.listdir(folder)):
        p = os.path.join(folder, name)
        if os.path.isfile(os.path.join(p, "template.json")):
            out.append(Template(p))
    if not out:
        raise RuntimeError(f"找不到任何範本（{folder}）")
    return out


# ════════════════════════════════════════════════════════════════
# 對齊
# ════════════════════════════════════════════════════════════════
@dataclass
class Match:
    template: str
    inliers: int
    good: int
    H_small: Optional[np.ndarray] = None
    page_scale: float = 1.0
    rotation: int = 0          # 這一頁相對範本大約轉了幾度（0/90/180/270）
    coverage: Optional[float] = None   # 拉正後範本印刷內容的吻合比例（見 print_coverage）
    pairs: Optional[tuple] = None      # 配對點（頁面、範本，縮小後座標）
    strict: bool = False       # v11.7：改用嚴格的對應（refit_strict）
    by_anchor: bool = False    # v11.7：整頁吻合率偏低，但每個審核欄位都依同一行的印刷字找到位置（多一行／少一行的改版）
    ok: bool = False
    reason: str = ""


def page_features(bgr: np.ndarray):
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    s = min(1.0, MATCH_SIDE / max(gray.shape))
    small = cv2.resize(gray, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else gray
    kp, desc = _sift().detectAndCompute(small, None)
    return kp, desc, s, small.shape


def match_template(feat, tpl: Template) -> Match:
    kp, desc, s, shape = feat
    m = Match(template=tpl.name, inliers=0, good=0, page_scale=s)
    if desc is None or len(kp) < 20 or tpl.desc is None:
        m.reason = "影像特徵太少（空白頁或品質太差）"
        return m
    pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(desc, tpl.desc, k=2)
    good = [a for a, *b in pairs if b and a.distance < RATIO * b[0].distance]
    m.good = len(good)
    if len(good) < 12:
        m.reason = f"配對點太少（{len(good)}）"
        return m
    src = np.float32([kp[g.queryIdx].pt for g in good]).reshape(-1, 1, 2)
    dst = np.float32([tpl.kp[g.trainIdx].pt for g in good]).reshape(-1, 1, 2)
    H, inl = cv2.findHomography(src, dst, cv2.RANSAC, 5.0)
    if H is None:
        m.reason = "無法計算對應關係"
        return m
    m.inliers = int(inl.sum())
    m.H_small = H
    m.pairs = (src, dst)                      # v11.7：版面有差異時用來重算更嚴格的對應（見 refit_strict）
    # 頁面四角投影到範本上應該是合理的四邊形（面積比例 0.4～2.5、凸多邊形）
    hh, ww = shape
    corners = np.float32([[0, 0], [ww, 0], [ww, hh], [0, hh]]).reshape(-1, 1, 2)
    proj = cv2.perspectiveTransform(corners, H).reshape(-1, 2)
    area = abs(cv2.contourArea(proj))
    t_area = (tpl.w * tpl.scale) * (tpl.h * tpl.scale)
    ang = math.degrees(math.atan2(H[1, 0], H[0, 0]))
    m.rotation = int(round(ang / 90.0)) * 90 % 360
    if not cv2.isContourConvex(proj.astype(np.float32)) or not 0.4 < area / t_area < 2.5:
        m.reason = "對應關係不合理（可能不是這份表單）"
        return m
    if m.inliers < MIN_INLIERS or m.inliers < MIN_INLIER_RATIO * m.good:
        m.reason = f"吻合點不足（{m.inliers}/{m.good}）"
        return m
    m.ok = True
    return m


STRICT_RANSAC = 2.0          # 嚴格對應的容許誤差（縮小後 px）；一般是 5.0
STRICT_MIN_SHARE = 0.4       # 嚴格對應的吻合點至少要有原本的這個比例


def refit_strict(m: Match) -> Optional[np.ndarray]:
    """多一行／少一行時，那一行上下兩段各自吻合；容許誤差 5 px 的 RANSAC 會算出一個「兩邊都差一點」的折衷轉換
    （頁面被輕微斜切、縮放，下面每一格都對不準）。改用嚴格的容許誤差，只取最大的那一段，另一段交給錨點處理。
    回傳新的轉換；算不出來或吻合點太少 → None"""
    if not m.pairs:
        return None
    src, dst = m.pairs
    H, inl = cv2.findHomography(src, dst, cv2.RANSAC, STRICT_RANSAC)
    if H is None or int(inl.sum()) < max(MIN_INLIERS, STRICT_MIN_SHARE * m.inliers):
        return None
    return H


def warp_to_template(bgr: np.ndarray, m: Match, tpl: Template) -> np.ndarray:
    S_p = np.diag([m.page_scale, m.page_scale, 1.0])
    k = OUT_SCALE / tpl.scale
    S_o = np.diag([k, k, 1.0])
    H = S_o @ m.H_small @ S_p
    size = (int(tpl.w * OUT_SCALE), int(tpl.h * OUT_SCALE))
    return cv2.warpPerspective(bgr, H, size, flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))


# ════════════════════════════════════════════════════════════════
# 筆跡
# ════════════════════════════════════════════════════════════════
def ink_mask(roi_bgr: np.ndarray) -> np.ndarray:
    """深色筆跡，或有顏色的筆跡（橘色、藍色原子筆轉灰階後很淡，要另外用飽和度抓）"""
    gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2HSV)
    dark = gray < INK_GRAY_MAX
    colored = (hsv[:, :, 1] > 70) & (hsv[:, :, 2] < 245)
    return dark | colored


def flatten_light(bgr: np.ndarray) -> np.ndarray:
    """手機照片常有陰影、紙張偏灰：用大範圍的背景估計把紙張拉回白色（掃描檔幾乎不受影響）"""
    small = cv2.resize(bgr, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    bg = cv2.morphologyEx(small, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))   # 去掉文字，只留紙張亮度
    bg = cv2.medianBlur(bg, 21)
    bg = cv2.resize(bg, (bgr.shape[1], bgr.shape[0]), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    out = bgr.astype(np.float32) / np.maximum(bg, 1.0) * 255.0
    return np.clip(out, 0, 255).astype(np.uint8)


def _shift_scores(gray: np.ndarray, tpl: "Template", box, mx: int, my: int, sx: int, sy: int):
    """欄位框外擴 (mx, my) 的範本印刷內容，在頁面上左右 sx、上下 sy 的範圍內滑動比對。
    回傳 (分數圖, 不移動時在分數圖上的位置 (zx, zy))；附近沒有印刷內容 → None"""
    x0, y0, x1, y1 = box
    H, W = tpl.big.shape
    tx0, ty0, tx1, ty1 = max(0, x0 - mx), max(0, y0 - my), min(W, x1 + mx), min(H, y1 + my)
    t = tpl.big[ty0:ty1, tx0:tx1]
    if t.size == 0 or (t < 200).mean() < 0.01:
        return None
    sx0, sy0, sx1, sy1 = max(0, tx0 - sx), max(0, ty0 - sy), min(gray.shape[1], tx1 + sx), min(gray.shape[0], ty1 + sy)
    a = gray[sy0:sy1, sx0:sx1]
    if a.shape[0] < t.shape[0] or a.shape[1] < t.shape[1]:
        return None
    # 只比對「暗的線條」：模糊一點，容忍 1～2 px 的筆畫粗細差異
    tb = cv2.GaussianBlur(255 - t, (5, 5), 0).astype(np.float32)
    ab = cv2.GaussianBlur(255 - a, (5, 5), 0).astype(np.float32)
    return cv2.matchTemplate(ab, tb, cv2.TM_CCOEFF_NORMED), (tx0 - sx0, ty0 - sy0)


def _score_at(r: np.ndarray, x: int, y: int) -> float:
    return float(r[y, x]) if 0 <= y < r.shape[0] and 0 <= x < r.shape[1] else -1.0


def _local_cover(gray: np.ndarray, tpl: "Template", box, dx: int, dy: int, m: int = LOCAL_MARGIN) -> Optional[float]:
    """欄位四周（外擴 m px）範本上的印刷字／表格線，移動 (dx, dy) 後在頁面上有多少比例也是暗的。
    手寫只會「多出」暗的地方、不會讓印刷字消失 → 簽名寫得很大也不影響；位置錯了一行，印刷字就會大量對不上。
    附近印刷內容太少 → None（無法判斷）"""
    x0, y0, x1, y1 = box
    H, W = tpl.big.shape
    tx0, ty0, tx1, ty1 = max(0, x0 - m), max(0, y0 - m), min(W, x1 + m), min(H, y1 + m)
    core = cv2.erode(tpl.print_px[ty0:ty1, tx0:tx1].astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    if core.sum() < 300:
        return None
    px0, py0 = tx0 + dx, ty0 + dy
    if px0 < 0 or py0 < 0 or px0 + core.shape[1] > gray.shape[1] or py0 + core.shape[0] > gray.shape[0]:
        return None
    a = gray[py0:py0 + core.shape[0], px0:px0 + core.shape[1]]
    dark = cv2.dilate((a < 170).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    return round(float(dark[core].mean()), 3)


def local_shift(gray: np.ndarray, tpl: "Template", box) -> tuple[int, int, float, str]:
    """
    欄位附近的印刷字／表格線和範本再比對一次，回傳 (dx, dy, 附近印刷字吻合比例, 方式)。
      方式 near     ：小範圍微調（±LOCAL_SEARCH），一般情況
           wide     ：大範圍校正。整頁只用一個轉換對齊，學生的 Word 字型／換行和範本不同時（例如「定義」那格少一行），
                      表頭和下面條文的間距跟範本不一樣 → 條文對準了，表頭那一列整列偏一行。
                      把左右的印刷標籤（「經費流水號」「學習期間」）一起拿來比，上下最多找 WIDE_SEARCH_Y
           uncertain：移動後附近的印刷字仍有很多對不上（< LOCAL_COVER_MIN）→ 欄位位置可能不準
           none     ：附近沒有印刷內容，不移動
    """
    M, S = LOCAL_MARGIN, LOCAL_SEARCH
    got = _shift_scores(gray, tpl, box, M, M, S, S)
    if got is None:
        return 0, 0, 0.0, "none"
    r, (zx, zy) = got
    _, best, _, (bx, by) = cv2.minMaxLoc(r)
    zero = _score_at(r, zx, zy)
    if best < 0.35 or best - zero < 0.03:
        dx, dy, near = 0, 0, zero
    else:
        dx, dy, near = int(bx - zx), int(by - zy), float(best)
    how = "near"

    # ---- 大範圍校正：連同旁邊的印刷標籤一起比，明顯比小範圍的結果好、而且位置不會模稜兩可才採用 ----
    got = _shift_scores(gray, tpl, box, WIDE_MX, M, S, WIDE_SEARCH_Y)
    if got is not None:
        rw, (wzx, wzy) = got
        _, wbest, _, (wx, wy) = cv2.minMaxLoc(rw)
        wdx, wdy = int(wx - wzx), int(wy - wzy)
        rest = rw.copy()                      # 第二像的位置（上下離最佳位置一段距離）：表格一列一列很像，分數接近就不確定
        rest[max(0, wy - WIDE_PEAK_GAP):wy + WIDE_PEAK_GAP + 1, :] = -1.0
        second = float(rest.max()) if rest.size else -1.0
        wide_near = _score_at(rw, wzx + dx, wzy + dy)          # 小範圍結果在大範圍比對下的分數
        if (abs(wdy - dy) > WIDE_PEAK_GAP and wbest >= WIDE_MIN_SCORE
                and wbest - wide_near >= 0.10 and wbest - second >= 0.05):
            cov_w = _local_cover(gray, tpl, box, wdx, wdy)
            cov_n = _local_cover(gray, tpl, box, dx, dy)
            if cov_w is None or cov_n is None or cov_w > cov_n:
                dx, dy, how = wdx, wdy, "wide"

    cov = _local_cover(gray, tpl, box, dx, dy)
    if cov is not None and cov < LOCAL_COVER_MIN:
        how = "uncertain"
    return dx, dy, (cov if cov is not None else round(near, 3)), how


def print_coverage(aligned_gray: np.ndarray, tpl: "Template") -> float:
    """範本上的印刷內容，有多少比例在拉正後的頁面上也是暗的。
    不是同一份表單（只有部分文字相同，例如另一種保密同意書）時，SIFT 仍可能找到幾百個吻合點，這個比例會明顯偏低"""
    core = cv2.erode(tpl.print_px.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    if core.sum() < 500:
        return 1.0
    dark = cv2.dilate((aligned_gray < 170).astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
    return round(float(dark[core].mean()), 3)


def remove_long_lines(bw: np.ndarray, ref: tuple | None = None) -> np.ndarray:
    """對齊有 1～2 px 誤差時，表格線可能沒被範本遮乾淨：把貫穿欄位的長橫線／直線去掉
    ref：(欄位寬, 欄位高)；看的範圍比欄位大時，長度門檻仍依欄位大小計算"""
    w, h = ref if ref else (bw.shape[1], bw.shape[0])
    out = bw.copy()
    for ksz in [(max(40, int(w * 0.6)), 1), (1, max(40, int(h * 0.85)))]:
        k = cv2.getStructuringElement(cv2.MORPH_RECT, ksz)
        lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, k)
        out[cv2.dilate(lines, np.ones((3, 3), np.uint8)) > 0] = 0
    return out


def drop_print_halo(bw: np.ndarray, near: np.ndarray) -> np.ndarray:
    """扣掉印刷字後剩下的小塊，如果幾乎都貼在印刷字旁邊 → 是印刷字的邊緣殘影（掃描糊、字變粗），不是手寫"""
    n, lab, stats, _ = cv2.connectedComponentsWithStats(bw, 8)
    if n <= 1:
        return bw
    inside = np.bincount(lab.ravel(), weights=near.ravel().astype(np.float32), minlength=n)
    frac = inside / np.maximum(stats[:, cv2.CC_STAT_AREA], 1)
    drop = frac >= 0.85
    drop[0] = False
    out = bw.copy()
    out[drop[lab]] = 0
    return out


def detect_ink(bw: np.ndarray, area: Optional[float] = None):
    """bw：0/255 的筆跡圖。回傳 (有沒有筆跡, 比例, 元件數, bbox)
    area：比例的分母（預設 = bw 的面積）。左邊界改到冒號後範圍變大，用範本框面積計算，門檻才和原本一樣"""
    if bw.size == 0:
        return False, 0.0, 0, None
    bw = cv2.morphologyEx(bw, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    ratio = float((bw > 0).sum()) / float(area if area else bw.size)
    n, _, stats, _ = cv2.connectedComponentsWithStats(bw, 8)
    comps = [s for s in stats[1:] if s[cv2.CC_STAT_AREA] >= 10]
    biggest = max((s[cv2.CC_STAT_AREA] for s in comps), default=0)
    has = bool(ratio >= INK_RATIO_MIN and biggest >= INK_MIN_COMPONENT_PX)
    bbox = None
    if comps:
        xs0 = min(s[cv2.CC_STAT_LEFT] for s in comps)
        ys0 = min(s[cv2.CC_STAT_TOP] for s in comps)
        xs1 = max(s[cv2.CC_STAT_LEFT] + s[cv2.CC_STAT_WIDTH] for s in comps)
        ys1 = max(s[cv2.CC_STAT_TOP] + s[cv2.CC_STAT_HEIGHT] for s in comps)
        bbox = (int(xs0), int(ys0), int(xs1), int(ys1))
    return has, ratio, len(comps), bbox


def pad_white(img: np.ndarray, p: int = 16) -> np.ndarray:
    return cv2.copyMakeBorder(img, p, p, p, p, cv2.BORDER_CONSTANT, value=(255, 255, 255))


# ════════════════════════════════════════════════════════════════
# 整份表單分析
# ════════════════════════════════════════════════════════════════
@dataclass
class FieldOut:
    key: str
    label: str
    kind: str
    audit: bool
    read: bool
    status: str = "ERROR"          # INK / EMPTY / ALIGN_FAILED / ERROR
    has_ink: Optional[bool] = None
    ink_ratio: Optional[float] = None
    ink_components: Optional[int] = None
    bbox: Optional[list] = None    # 範本像素座標
    crop: Optional[str] = None     # 給手寫辨識的裁切圖（相對於人員資料夾）
    ink_crop: Optional[str] = None # 只留筆跡的圖（除錯用）
    shift: Optional[list] = None   # 局部微調的位移 [dx, dy]（輸出解析度 px）
    shift_mode: Optional[str] = None   # near / wide / uncertain / none（見 local_shift）
    shift_score: Optional[float] = None
    pos_ok: bool = True            # False：附近印刷內容對不上範本、也找不到正確位置 → 欄位位置可能不準
    ink_bbox: Optional[list] = None   # 實際屬於這一格的筆跡範圍（範本像素；可能超出欄位框）
    label_bbox: Optional[list] = None # 頁面上找到的左邊印刷標籤（範本像素，未加 shift）；None = 沒找到，沿用範本框左緣
    notes: list = field(default_factory=list)


def _ink_bw(flat: np.ndarray, tpl: "Template", ay0, ay1, ax0, ax1, y0, y1, x0, x1, halo: bool, ref=None) -> np.ndarray:
    """flat[ay0:ay1, ax0:ax1]（頁面座標）對應範本 [y0:y1, x0:x1]：扣掉印刷內容後的筆跡圖（0/255）"""
    bw = ink_mask(flat[ay0:ay1, ax0:ax1])
    bw[tpl.print_mask[y0:y1, x0:x1]] = False          # 扣掉範本上的印刷字、表格線
    bw = remove_long_lines(bw.astype(np.uint8) * 255, ref)
    if halo:
        bw = drop_print_halo(bw, tpl.print_near[y0:y1, x0:x1])
    return bw


def own_strokes(bw: np.ndarray, box, extend_right: bool = False, stop_x: float = 1e9,
                extend_left: bool = False, stop_left: float = -1e9) -> tuple[np.ndarray, int]:
    """
    bw：比欄位框大一圈的筆跡圖；box：欄位框在 bw 裡的位置 (x0, y0, x1, y1)
    字寫得大時會跨到上下一行（例如「服務單位」寫的「某單位名稱」頂到上面的簽章框）。
    先把筆畫依距離聚成「字」，同一行的字再聚成「一行」，看這一行的高度（重心）落在哪：
      在框內 → 這一格的字（超出框的部分也保留，簽名不會被切掉）
      在框外 → 隔壁欄位的字，不算這一格（某個字特別大、頂進別的框，也會跟著它那一行走）
    extend_right：期間、日期、流水號這種往右寫出框的欄位，同一行緊接在後面的字也算這一格（到 stop_x 為止，bw 座標）
    extend_left ：同上、往左：緊貼冒號寫、壓到冒號上的字，和框內的字同一行且接得上，也算這一格（到 stop_left 為止）
    回傳 (這一格的筆跡圖, 排除了幾個隔壁欄位的字)
    """
    if not bw.any():
        return bw, 0
    bx0, by0, bx1, by1 = box
    groups = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(groups, connectivity=8)
    ink = bw > 0
    ys, xs = np.nonzero(ink)
    ids = lab[ys, xs]
    cnt = np.bincount(ids, minlength=n).astype(np.float64)
    cx = np.bincount(ids, weights=xs, minlength=n) / np.maximum(cnt, 1)
    cy = np.bincount(ids, weights=ys, minlength=n) / np.maximum(cnt, 1)
    inside = np.zeros(n)
    sel = (ys >= by0) & (ys < by1) & (xs >= bx0) & (xs < bx1)
    np.add.at(inside, ids[sel], 1)
    # 同一行的字聚在一起（依重心高度）：一個字特別大、往上頂時，仍跟著它那一行走
    valid = [i for i in range(1, n) if cnt[i] > 0]
    tops = stats[:, cv2.CC_STAT_TOP]
    bots = tops + stats[:, cv2.CC_STAT_HEIGHT]
    hs = [stats[i, cv2.CC_STAT_HEIGHT] for i in valid if cnt[i] >= 30]
    thr = 0.5 * (float(np.median(hs)) if hs else 80.0)
    line_y = cy.copy()
    lines = []
    if valid:
        order = sorted(valid, key=lambda i: cy[i])
        cur, wsum, ysum = [order[0]], cnt[order[0]], cnt[order[0]] * cy[order[0]]
        for i in order[1:]:
            if cy[i] - ysum / wsum <= thr:
                cur.append(i); wsum += cnt[i]; ysum += cnt[i] * cy[i]
            else:
                lines.append((cur, ysum / wsum)); cur, wsum, ysum = [i], cnt[i], cnt[i] * cy[i]
        lines.append((cur, ysum / wsum))
        for members, ly in lines:
            for i in members:
                line_y[i] = ly
    keep = (cx >= bx0) & (cx < bx1) & (line_y >= by0) & (line_y < by1) & (cnt > 0)
    keep[0] = False
    lefts = stats[:, cv2.CC_STAT_LEFT]
    rights = lefts + stats[:, cv2.CC_STAT_WIDTH]
    gap = max(40.0, 3.0 * thr)                     # thr = 半個字高 → 約 1.5 個字高
    if extend_left and keep.any():
        # 緊貼冒號寫的字（重心在框左邊）：同一行、接得上框內第一個字的，一個接一個往左收
        reach = int(lefts[keep].min())
        for i in sorted((i for i in valid if not keep[i] and cx[i] < bx0 and by0 <= line_y[i] < by1),
                        key=lambda i: -rights[i]):
            if rights[i] <= stop_left or reach - rights[i] > gap:
                break
            keep[i] = True
            reach = min(reach, int(lefts[i]))
    if extend_right and keep.any():
        # 期間／日期／流水號常寫不下、一路寫過「）」：同一行、緊接在框內字後面的字也算這一格，
        # 一個接一個往右收，字和字之間隔太遠，或碰到同一列的下一個欄位框就停
        reach = int(rights[keep].max())
        for i in sorted((i for i in valid if not keep[i] and cx[i] >= bx1 and by0 <= line_y[i] < by1),
                        key=lambda i: lefts[i]):
            if lefts[i] >= stop_x or lefts[i] - reach > gap:
                break
            keep[i] = True
            reach = max(reach, int(rights[i]))
    keep_px = keep[lab] & ink
    # 上下兩行的字碰在一起（例如簽名的筆畫拖到下一行的字）會黏成一塊、跨過兩行：逐像素歸到最近的那一行
    others = [(ly, members) for members, ly in lines]
    for i in valid:
        if not (bx0 <= cx[i] < bx1):
            continue
        spans = [ly for ly, members in others if any(j != i for j in members) and tops[i] <= ly <= bots[i]]
        if len(spans) < 2:
            continue
        c = np.array(sorted(spans))
        m = (lab == i) & ink
        py, px = np.nonzero(m)
        near = c[np.argmin(np.abs(py[:, None] - c[None, :]), axis=1)]
        own = (near >= by0) & (near < by1)
        keep_px[py, px] = own
        keep[i] = bool(own.any())
    dropped = int(((~keep[1:]) & (inside[1:] > 0)).sum())
    out = np.where(keep_px, 255, 0).astype(np.uint8)
    return out, dropped


# ════════════════════════════════════════════════════════════════
# 欄位左邊的印刷標籤（決定左邊界）、隔壁欄位的字（決定塗白）
# 座標一律是輸出解析度（範本像素 × OUT_SCALE）
# ════════════════════════════════════════════════════════════════
@dataclass
class FieldLabel:
    box: tuple             # 範本上標籤的範圍 (x0, y0, x1, y1)；x1 = 冒號結尾
    patch: np.ndarray      # 範本灰階圖（外擴 pad）
    core: np.ndarray       # patch 裡的印刷筆畫（侵蝕過）
    pad: int = 4


def field_label(tpl: "Template", f: FieldDef) -> Optional[FieldLabel]:
    """範本上緊接在欄位框左邊的那段印刷字（例如「學習期間：」）；沒有 → None。結果存在範本上，只算一次"""
    cache = tpl.__dict__.setdefault("_labels", {})
    if f.key in cache:
        return cache[f.key]
    cache[f.key] = None
    if f.kind not in LABEL_KINDS:
        return None
    x0, y0, x1, y1 = (int(round(v * OUT_SCALE)) for v in f.bbox)
    H, W = tpl.print_px.shape
    sx0, sx1 = max(0, x0 - LABEL_MAX_GAP - LABEL_MAX_W - LABEL_MERGE), min(W, x0 + 4)
    sy0, sy1 = max(0, y0 - 4), min(H, y1 + 4)
    strip = tpl.print_px[sy0:sy1, sx0:sx1].astype(np.uint8)
    if strip.size == 0:
        return None
    h, w = strip.shape
    strip[strip.sum(axis=1) >= 0.6 * w, :] = 0                 # 表格橫線不算標籤
    strip[:, strip.sum(axis=0) >= 0.8 * h] = 0                 # 表格直線不算標籤
    cols = np.nonzero(strip.any(axis=0))[0]
    if cols.size == 0 or sx0 + cols[-1] < x0 - LABEL_MAX_GAP:  # 欄位左邊附近沒有印刷字
        return None
    b = a = int(cols[-1])
    for c in cols[::-1][1:]:                                   # 從冒號往左收，字和字隔太遠或夠寬就停
        if a - c > LABEL_MERGE or b - c > LABEL_MAX_W:
            break
        a = int(c)
    sub = strip[:, a:b + 1]
    if sub.sum() < LABEL_MIN_INK:
        return None
    rs = np.nonzero(sub.any(axis=1))[0]
    bx0, by0, bx1, by1 = sx0 + a, sy0 + int(rs.min()), sx0 + b + 1, sy0 + int(rs.max()) + 1
    pad = 4
    px0, py0, px1, py1 = max(0, bx0 - pad), max(0, by0 - pad), min(W, bx1 + pad), min(H, by1 + pad)
    core = cv2.erode(tpl.print_px[py0:py1, px0:px1].astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    cache[f.key] = FieldLabel(box=(px0 + pad, py0 + pad, px1 - pad, py1 - pad),
                              patch=tpl.big[py0:py1, px0:px1].copy(), core=core, pad=pad)
    return cache[f.key]


def find_label(gray: np.ndarray, lab: FieldLabel, dx: int, dy: int) -> Optional[tuple]:
    """在頁面上找標籤（從局部微調後的位置附近找）。找到 → (dx, dy, 分數, 印刷筆畫吻合比例)；沒把握 → None"""
    H, W = gray.shape
    ph, pw = lab.patch.shape
    px0, py0 = lab.box[0] - lab.pad, lab.box[1] - lab.pad
    sx0, sy0 = max(0, px0 + dx - LABEL_SEARCH_X), max(0, py0 + dy - LABEL_SEARCH_Y)
    sx1, sy1 = min(W, px0 + dx + pw + LABEL_SEARCH_X), min(H, py0 + dy + ph + LABEL_SEARCH_Y)
    if sx1 - sx0 < pw or sy1 - sy0 < ph or lab.core.sum() < 30:
        return None
    a = gray[sy0:sy1, sx0:sx1]
    tb = cv2.GaussianBlur(255 - lab.patch, (5, 5), 0).astype(np.float32)
    ab = cv2.GaussianBlur(255 - a, (5, 5), 0).astype(np.float32)
    sc = cv2.matchTemplate(ab, tb, cv2.TM_CCOEFF_NORMED)
    _, best, _, (bx, by) = cv2.minMaxLoc(sc)
    rest = sc.copy()
    rest[:, max(0, bx - pw // 2):bx + pw // 2 + 1] = -1.0
    second = float(rest.max()) if rest.size else -1.0
    lx, ly = sx0 + bx, sy0 + by
    dark = cv2.dilate((gray[ly:ly + ph, lx:lx + pw] < 170).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    cover = float(dark[lab.core].mean())
    if best < LABEL_MIN_SCORE or cover < LABEL_COVER_MIN or best - second < LABEL_PEAK_GAP:
        return None
    return int(lx - px0), int(ly - py0), round(float(best), 3), round(cover, 3)


def neighbor_strokes(other: np.ndarray, boxes: list) -> np.ndarray:
    """other：區域內不屬於這一格的筆跡（0/1）；boxes：其他欄位框（區域座標）。
    只回傳重心落在其他欄位框裡的字（要塗白的）；不屬於任何欄位的字（例如緊貼冒號寫的數字）不塗白"""
    out = np.zeros(other.shape, bool)
    if not other.any() or not boxes:
        return out
    groups = cv2.dilate(other.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
    n, lab = cv2.connectedComponents(groups, connectivity=8)
    ys, xs = np.nonzero(other)
    ids = lab[ys, xs]
    cnt = np.bincount(ids, minlength=n).astype(np.float64)
    cx = np.bincount(ids, weights=xs, minlength=n) / np.maximum(cnt, 1)
    cy = np.bincount(ids, weights=ys, minlength=n) / np.maximum(cnt, 1)
    hit = np.zeros(n, bool)
    for i in range(1, n):
        if cnt[i] and any(b[0] <= cx[i] < b[2] and b[1] <= cy[i] < b[3] for b in boxes):
            hit[i] = True
    return hit[lab] & (other > 0)


# ════════════════════════════════════════════════════════════════
# 錨點：同一行的印刷字（v11.7，處理「多一行／少一行」的改版）
# ════════════════════════════════════════════════════════════════
@dataclass
class FieldAnchor:
    box: tuple             # 範本上錨點的範圍 (x0, y0, x1, y1)（輸出解析度）
    core: np.ndarray       # 錨點裡的印刷筆畫（侵蝕過、去掉長橫線），0/1 float32
    blur: np.ndarray       # 錨點的範本圖（反白、模糊），算相似度用


def field_anchor(tpl: "Template", f: FieldDef) -> Optional[FieldAnchor]:
    """欄位所在那一行的印刷字（左邊的標籤、框裡印的「年 月 日」、右邊接著的字）；附近沒有印刷字 → None。存在範本上，只算一次"""
    cache = tpl.__dict__.setdefault("_anchors", {})
    if f.key in cache:
        return cache[f.key]
    cache[f.key] = None
    H, W = tpl.print_px.shape
    x0, y0, x1, y1 = (int(round(v * OUT_SCALE)) for v in f.bbox)
    ax0, ay0 = max(0, x0 - ANCHOR_LEFT), max(0, y0 - ANCHOR_PAD_Y)
    ax1, ay1 = min(W, x1 + ANCHOR_RIGHT), min(H, y1 + ANCHOR_PAD_Y)
    if ax1 - ax0 < 20 or ay1 - ay0 < 10:
        return None
    pp = tpl.print_px[ay0:ay1, ax0:ax1].astype(np.uint8)
    # 表格長橫線不當錨點：每一列都有，會在錯的行也對上
    lines = cv2.morphologyEx(pp, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (120, 1)))
    pp[cv2.dilate(lines, np.ones((3, 3), np.uint8)) > 0] = 0
    core = cv2.erode(pp, np.ones((3, 3), np.uint8))
    if int(core.sum()) < ANCHOR_MIN_INK:
        return None
    t = tpl.big[ay0:ay1, ax0:ax1].copy()
    t[cv2.dilate(lines, np.ones((5, 5), np.uint8)) > 0] = 255
    blur = cv2.GaussianBlur(255 - t, (5, 5), 0).astype(np.float32)
    cache[f.key] = FieldAnchor(box=(ax0, ay0, ax1, ay1), core=core.astype(np.float32), blur=blur)
    return cache[f.key]


def _anchor_maps(gray: np.ndarray, an: FieldAnchor, dx: int, dy: int, sx: int, sy: int, dark=None):
    """以 (dx, dy) 為中心、左右 sx 上下 sy 的範圍內：錨點吻合比例圖、相似度圖，以及 (dx, dy) 在圖上的位置"""
    H, W = gray.shape
    ax0, ay0, ax1, ay1 = an.box
    h, w = ay1 - ay0, ax1 - ax0
    sx0, sy0 = max(0, ax0 + dx - sx), max(0, ay0 + dy - sy)
    sx1, sy1 = min(W, ax1 + dx + sx), min(H, ay1 + dy + sy)
    if sx1 - sx0 < w or sy1 - sy0 < h:
        return None
    if dark is None:
        dark = cv2.dilate((gray < 170).astype(np.uint8), np.ones((5, 5), np.uint8))
    d = dark[sy0:sy1, sx0:sx1].astype(np.float32)
    cover = cv2.matchTemplate(d, an.core, cv2.TM_CCORR) / float(an.core.sum())
    a = cv2.GaussianBlur(255 - gray[sy0:sy1, sx0:sx1], (5, 5), 0).astype(np.float32)
    sim = cv2.matchTemplate(a, an.blur, cv2.TM_CCOEFF_NORMED)
    return cover, sim, (ax0 + dx - sx0, ay0 + dy - sy0), (ax0 - sx0, ay0 - sy0)


def anchor_cover_at(gray: np.ndarray, an: FieldAnchor, dx: int, dy: int, dark=None) -> Optional[float]:
    got = _anchor_maps(gray, an, dx, dy, 0, 0, dark)
    return None if got is None else round(float(got[0].max()), 3)


def find_anchor(gray: np.ndarray, an: FieldAnchor, dark=None) -> tuple[Optional[tuple], str]:
    """上下大範圍找錨點。找到 → ((dx, dy, 吻合比例), "")；找不到或模稜兩可 → (None, 原因)"""
    got = _anchor_maps(gray, an, 0, 0, ANCHOR_SEARCH_X, ANCHOR_SEARCH_Y, dark)
    if got is None:
        return None, "錨點超出頁面"
    cover, sim, _, (zx, zy) = got
    ok = cover >= ANCHOR_COVER
    if not ok.any():
        return None, f"同一行的印刷字最多只對上 {float(cover.max()):.0%}"
    s = np.where(ok, sim, -2.0)
    _, best, _, (bx, by) = cv2.minMaxLoc(s)
    rest = s.copy()
    rest[max(0, by - ANCHOR_PEAK_DY):by + ANCHOR_PEAK_DY + 1, :] = -2.0
    second = float(rest.max())
    if second > -2.0 and best - second < ANCHOR_PEAK_GAP:
        return None, "同一行的印刷字在頁面上有兩個以上很像的位置，無法確定是哪一行"
    return (int(bx - zx), int(by - zy), round(float(cover[by, bx]), 3)), ""


@dataclass
class FieldPos:
    dx: int = 0
    dy: int = 0
    score: float = 0.0
    how: str = "none"                 # near / wide / label / anchor / uncertain / none
    pos_ok: bool = True
    label: Optional[FieldLabel] = None
    label_found: bool = False
    notes: list = field(default_factory=list)


def locate_field(gray: np.ndarray, tpl: "Template", f: FieldDef, dark=None) -> FieldPos:
    """決定這一格在拉正後頁面上的位移（原本 extract_fields 開頭那一段，v11.7 加上錨點）
    1. 局部微調 local_shift（near / wide）
    2. 錨點：目前位置同一行的印刷字對不上（< ANCHOR_KEEP）→ 上下大範圍找這一行（多一行／少一行的改版）
    3. 流水號／期間：左邊的印刷標籤（從上一步的位置附近找），決定左邊界"""
    P = FieldPos()
    x0, y0, x1, y1 = (int(round(v * OUT_SCALE)) for v in f.bbox)
    dx, dy, sc, how = local_shift(gray, tpl, (x0, y0, x1, y1))
    an = field_anchor(tpl, f) if f.kind != "checkbox" else None
    if an is not None:
        here = anchor_cover_at(gray, an, dx, dy, dark)
        if here is None or here < ANCHOR_KEEP:
            got, why = find_anchor(gray, an, dark)
            if got and (abs(got[0] - dx) + abs(got[1] - dy) > 6):
                adx, ady, acov = got
                P.notes.append(f"表單和範本的行數不同（多一行或少一行），依同一行的印刷字重新定位"
                               f"（{'下' if ady > 0 else '上'}移 {abs(ady) / OUT_SCALE / 150 * 25.4:.1f} mm）")
                dx, dy, sc, how = adx, ady, acov, "anchor"
            elif not got and how != "uncertain":
                cov = _local_cover(gray, tpl, (x0, y0, x1, y1), dx, dy)
                if cov is not None and cov < LOCAL_COVER_MIN:
                    how = "uncertain"
                elif here is not None and here < ANCHOR_COVER - 0.2:
                    how, sc = "uncertain", here
                    P.notes.append(f"找不到這一格同一行的印刷字（{why}）")
    lab = field_label(tpl, f)
    got = find_label(gray, lab, dx, dy) if lab else None
    if got:
        ldx, ldy, lsc, lcov = got
        if abs(ldx - dx) + abs(ldy - dy) > LABEL_AGREE:
            P.notes.append(f"依左邊印刷標籤重新定位（和原本的局部微調差 "
                           f"{(abs(ldx - dx) + abs(ldy - dy)) / OUT_SCALE / 150 * 25.4:.1f} mm）")
        dx, dy, sc, how = ldx, ldy, lcov, "label"
    elif lab:
        P.notes.append("頁面上找不到左邊的印刷標籤（可能被字蓋住），左邊界沿用範本位置")
    if how == "wide":
        P.notes.append(f"欄位位置依旁邊的印刷字重新校正（{'下' if dy > 0 else '上'}移 {abs(dy) / OUT_SCALE / 150 * 25.4:.1f} mm）："
                       f"表單排版和範本有落差，整頁對齊後這一格仍有偏移")
    elif how == "uncertain":
        P.pos_ok = False
        P.notes.append(f"這一格旁邊的印刷字只有 {sc:.0%} 和範本對上，欄位位置可能不準")
    P.dx, P.dy, P.score, P.how, P.label, P.label_found = dx, dy, sc, how, lab, bool(got)
    return P


def anchors_ok(aligned_gray: np.ndarray, tpl: "Template") -> tuple[bool, list]:
    """整頁印刷吻合率偏低時（可能是多一行／少一行的改版）：每個審核欄位都找得到位置才算同一份表單。回傳 (是否通過, 找不到的欄位)"""
    dark = cv2.dilate((aligned_gray < 170).astype(np.uint8), np.ones((5, 5), np.uint8))
    lost = []
    for f in tpl.fields:
        if f.kind == "checkbox" or not f.audit:
            continue
        if field_anchor(tpl, f) is None:
            lost.append(f.label)
            continue
        if not locate_field(aligned_gray, tpl, f, dark).pos_ok:
            lost.append(f.label)
    return not lost, lost


def row_line_below(gray: np.ndarray, x0: int, x1: int, ya: int, yb: int) -> Optional[int]:
    """[ya, yb) 之間由上往下第一條橫跨這一格大部分寬度的表格線（頁面座標）；沒有回傳 None"""
    H, W = gray.shape
    x0, x1, ya, yb = max(0, x0), min(W, x1), max(0, ya), min(H, yb)
    if x1 - x0 < 20 or yb <= ya:
        return None
    frac = (gray[ya:yb, x0:x1] < 150).mean(axis=1)
    hit = np.nonzero(frac > 0.6)[0]
    return int(ya + hit[0]) if len(hit) else None


SIGN_SEARCH_UP, SIGN_SEARCH_DOWN = 120, 560   # 輸出像素（約 300 DPI）：往上／往下找「簽名：」的範圍（多出「學習類型」整段約 5 行）
SIGN_LABEL_OK = 0.62                            # 標籤比對分數門檻（TM_CCOEFF_NORMED）


def sign_label_dy(gray: np.ndarray, tpl: "Template", f: FieldDef, dx: int, dy: int) -> Optional[tuple]:
    """
    v17：簽名欄左邊印刷的「簽名：」（或「兼任助理簽名：」）不在範本的位置 → 回傳它真正位置對應的 (dy, dx)；位置正確或找不到回傳 None
      新版同意書在簽名列上方多了「學習類型：□課程 □論文研究 □畢業條件」一整段，簽名列往下移好幾行，
      整頁對齊和局部微調都對不到（上方幾行的印刷字本來就不一樣），所以直接找簽名列自己的標籤
    """
    x0, y0, x1, y1 = (int(round(v * OUT_SCALE)) for v in f.bbox)
    lx0 = max(0, x0 - int(80 * OUT_SCALE))          # 標籤緊貼在簽名框左邊（「簽名：」約 65 範本像素寬）
    reg = tpl.print_px[y0:y1, lx0:x0 + int(4 * OUT_SCALE)].astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(reg, 8)
    keep = np.zeros(n, bool)
    for i in range(1, n):                            # 表格線（細長）不算標籤
        w, h = st[i, cv2.CC_STAT_WIDTH], st[i, cv2.CC_STAT_HEIGHT]
        keep[i] = not (w > 6 * max(h, 1) or h > 6 * max(w, 1)) and st[i, cv2.CC_STAT_AREA] >= 4
    ys, xs = np.nonzero(keep[lab])
    if len(xs) < 60:
        return None
    px0, px1, py0, py1 = lx0 + xs.min(), lx0 + xs.max() + 1, y0 + ys.min(), y0 + ys.max() + 1
    if px1 - px0 < 30 or py1 - py0 < 12:
        return None
    patch = tpl.big[py0:py1, px0:px1]
    H, W = gray.shape
    sx0, sx1 = max(0, px0 + dx - 60), min(W, px1 + dx + 200)   # 新版的「簽名：」也可能往右縮排
    sy0, sy1 = max(0, py0 + dy - SIGN_SEARCH_UP), min(H, py1 + dy + SIGN_SEARCH_DOWN)
    win = gray[sy0:sy1, sx0:sx1]
    if win.shape[0] <= patch.shape[0] or win.shape[1] <= patch.shape[1]:
        return None
    res = cv2.matchTemplate(win, patch, cv2.TM_CCOEFF_NORMED)
    row = res.max(axis=1)
    here = py0 + dy - sy0
    if 0 <= here < len(row) and row[max(0, here - 6):here + 7].max() >= SIGN_LABEL_OK:
        return None                                   # 標籤就在範本的位置：不用動
    # 由上往下第一個夠像的位置（再往下可能是「指定代理人簽名(蓋章)」，不能取整段最高分）
    hits = np.nonzero(row >= SIGN_LABEL_OK)[0]
    if not len(hits):
        return None
    k = int(hits[0])
    k = k + int(np.argmax(row[k:k + 12]))
    kx = int(np.argmax(res[k]))
    return int(sy0 + k - py0), int(sx0 + kx - px0)   # 轉成一般整數：numpy 的 int64 存不進 prep.json


def extract_fields(aligned: np.ndarray, tpl: Template, out_dir: str, rel_prefix: str) -> list[FieldOut]:
    """aligned：已拉正（範本尺寸 × OUT_SCALE）的彩色影像"""
    os.makedirs(out_dir, exist_ok=True)
    flat = flatten_light(aligned)                              # 照片陰影校正
    gray = cv2.cvtColor(flat, cv2.COLOR_BGR2GRAY)
    dark = cv2.dilate((gray < 170).astype(np.uint8), np.ones((5, 5), np.uint8))   # 錨點比對用（v11.7）
    H, W = gray.shape
    res = []
    row_dy = {}   # v17：簽名列依「簽名：」重新定位後，同一列的日期跟著移（key：p1s／p1）
    for f in tpl.fields:
        r = FieldOut(key=f.key, label=f.label, kind=f.kind, audit=f.audit, read=f.read, bbox=list(f.bbox))
        try:
            x0, y0, x1, y1 = (int(round(v * OUT_SCALE)) for v in f.bbox)
            # 局部微調 → 錨點（同一行的印刷字，多一行／少一行時）→ 左邊的印刷標籤（流水號／期間），見 locate_field
            P = locate_field(gray, tpl, f, dark)
            col = f.key.split(".")[0]
            if f.kind == "signature":
                got = sign_label_dy(gray, tpl, f, P.dx, P.dy)
                ndy, ndx = got if got else (None, None)
                if ndy is not None and abs(ndy - P.dy) > 12:
                    P.notes.append(f"簽名列不在範本的位置（表單上方多了幾行，例如「學習類型」），依「簽名：」重新定位"
                                   f"（{'下' if ndy > P.dy else '上'}移 {abs(ndy - P.dy) / OUT_SCALE / 150 * 25.4:.1f} mm）")
                    P.dy, P.dx, P.how, P.pos_ok = ndy, max(P.dx, ndx), "sign_label", True   # 標籤往右縮排 → 簽名框左緣跟著右移（不往左，避免切到標籤）
                    P.notes = [n for n in P.notes if "位置可能不準" not in n]
                    row_dy[col] = ndy
            elif f.kind == "date" and col in ("p1s", "p1") and col in row_dy:
                P.notes.append("簽名列重新定位過，日期跟著同一列移動")
                P.dy, P.how, P.pos_ok = row_dy[col], "sign_label", True
                P.notes = [n for n in P.notes if "位置可能不準" not in n]
            dx, dy, sc, how, lab = P.dx, P.dy, P.score, P.how, P.label
            if how == "sign_label":   # 新版的簽名列比較矮：框的下緣停在簽名列下方的表格線，不切到下一列的印刷字
                yb = row_line_below(gray, x0 + dx, x1 + dx, y0 + dy + int((y1 - y0) * 0.4), y1 + dy + 40)
                if yb is not None and yb - dy < y1:
                    y1 = max(y0 + 10, yb - dy - 2)
            got = P.label_found
            r.notes += P.notes
            r.pos_ok = P.pos_ok
            if got:
                r.label_bbox = [round(v / OUT_SCALE) for v in lab.box]
            r.shift, r.shift_mode, r.shift_score = [dx, dy], how, sc
            safe = f.key.replace(".", "_")
            if f.kind == "checkbox":                             # 勾選框：只看框內，外框線對不準時也不會誤判成有勾
                ax0, ay0, ax1, ay1 = max(0, x0 + dx), max(0, y0 + dy), min(W, x1 + dx), min(H, y1 + dy)
                bw = _ink_bw(flat, tpl, ay0, ay1, ax0, ax1, ay0 - dy, ay1 - dy, ax0 - dx, ax1 - dx, halo=False)
                h, w = bw.shape
                py, px = max(2, int(h * f.inner)), max(2, int(w * f.inner))
                inner = np.zeros_like(bw)
                inner[py:h - py, px:w - px] = bw[py:h - py, px:w - px]
                _, ratio, ncomp, _ = detect_ink(inner)
                has = ratio >= (f.ink_min if f.ink_min is not None else CHECK_RATIO_MIN)
                r.has_ink, r.ink_ratio, r.ink_components = has, round(ratio, 4), ncomp
                r.status = "INK" if has else "EMPTY"
                cv2.imwrite(os.path.join(out_dir, safe + "_ink.png"), 255 - inner)
                r.ink_crop = f"{rel_prefix}/{safe}_ink.png"
                res.append(r)
                continue

            # 其他欄位：多看框外一圈，筆畫依「字」歸屬到重心所在的欄位
            # 看的範圍要夠大：上下相鄰的字要整個看得到，才判斷得出它屬於哪一行（只看到半個字會誤判）
            mx, my = min(220, int((x1 - x0) * 0.4)), min(320, int((y1 - y0) * 2.0) + 60)
            extend = f.kind in EXTEND_RIGHT_KINDS
            # 往右寫出框的欄位：右邊多看一點，但不超過同一列下一個欄位框
            stop = min((int(round(o.bbox[0] * OUT_SCALE)) for o in tpl.fields
                        if o is not f and o.bbox[0] >= f.bbox[2] - 2
                        and min(o.bbox[3], f.bbox[3]) - max(o.bbox[1], f.bbox[1]) > 0.5 * (f.bbox[3] - f.bbox[1])),
                       default=10 ** 9) if extend else 10 ** 9
            # 同一列右邊下一格的標籤：往右延伸最多到它（字寫進下一個標籤的前段也還算這一格）
            if extend:
                nxt = [field_label(tpl, o) for o in tpl.fields
                       if o is not f and o.bbox[0] >= f.bbox[2] - 2
                       and min(o.bbox[3], f.bbox[3]) - max(o.bbox[1], f.bbox[1]) > 0.5 * (f.bbox[3] - f.bbox[1])]
                nxt = [l.box[0] + LABEL_OVERLAP for l in nxt if l and l.box[0] >= x1 - 4]
                if nxt:
                    stop = min(stop, min(nxt))
            mxr = min(max(mx, EXTEND_RIGHT_PX), stop - x1) if extend else mx
            # 左邊界：找到標籤 = 冒號（再往左包含一點，字壓在冒號上也算）；沒找到 = 範本框左緣
            left = (lab.box[2] - LABEL_OVERLAP) if got else x0
            # 往左收字最多到：標籤開頭（字寫在標籤上）、同一列左邊那一格的右緣，取比較靠右的
            prev = [int(round(o.bbox[2] * OUT_SCALE)) for o in tpl.fields
                    if o is not f and o.bbox[2] <= f.bbox[0] + 2
                    and min(o.bbox[3], f.bbox[3]) - max(o.bbox[1], f.bbox[1]) > 0.5 * (f.bbox[3] - f.bbox[1])]
            stop_l = max(prev + ([lab.box[0]] if lab else []), default=-10 ** 9)
            mxl = max(mx, x0 - min(left, (lab.box[0] if lab else x0)) + 20)
            ex0, ey0 = max(0, x0 - mxl, -dx), max(0, y0 - my, -dy)
            ex1, ey1 = min(W - dx, x1 + max(mxr, 0), tpl.print_mask.shape[1]), min(H - dy, y1 + my, tpl.print_mask.shape[0])
            bw_all = _ink_bw(flat, tpl, ey0 + dy, ey1 + dy, ex0 + dx, ex1 + dx, ey0, ey1, ex0, ex1, halo=True, ref=(x1 - x0, y1 - y0))
            box = (min(left, x0) - ex0, y0 - ey0, x1 - ex0, y1 - ey0)
            bw, dropped = own_strokes(bw_all, box, extend_right=extend, stop_x=stop - ex0,
                                      extend_left=f.kind in LABEL_KINDS, stop_left=stop_l - ex0)
            if extend and bw[:, box[2]:].any() and bw[box[1]:box[3], box[0]:box[2]].any():
                r.notes.append("字寫出欄位框外（往右），已把同一行接在後面的字一起切給辨識")
            has, ratio, ncomp, _ = detect_ink(bw[box[1]:box[3], box[0]:box[2]], (x1 - x0) * (y1 - y0))   # 門檻依範本框的大小計算
            _, _, _, bbox = detect_ink(bw)                                         # 範圍含超出框的筆畫
            r.has_ink, r.ink_ratio, r.ink_components = has, round(ratio, 4), ncomp
            r.status = "INK" if has else "EMPTY"
            if dropped:
                r.notes.append(f"框內有 {dropped} 個字屬於相鄰欄位（字寫得比較大），已排除")
            if has and bbox and ex0 + bbox[0] < x0 - 4:
                r.notes.append("字緊貼冒號寫（在範本欄位框左邊），已一起切給辨識")
            cv2.imwrite(os.path.join(out_dir, safe + "_ink.png"), 255 - bw)
            r.ink_crop = f"{rel_prefix}/{safe}_ink.png"
            if has and bbox:
                r.ink_bbox = [round((ex0 + bbox[0]) / OUT_SCALE), round((ey0 + bbox[1]) / OUT_SCALE),
                              round((ex0 + bbox[2]) / OUT_SCALE), round((ey0 + bbox[3]) / OUT_SCALE)]
            if has:
                region = aligned[ey0 + dy:ey1 + dy, ex0 + dx:ex1 + dx].copy()
                # 隔壁欄位的筆跡：在裁切圖上塗白。只塗「重心落在其他欄位框裡」的字，
                # 不屬於任何欄位的字（例如緊貼冒號、在範本框左邊的數字）保留，不再被誤塗掉
                boxes = []
                for o in tpl.fields:
                    if o is f:
                        continue
                    ox0, oy0, ox1, oy1 = (int(round(v * OUT_SCALE)) - e for v, e in zip(o.bbox, (ex0, ey0, ex0, ey0)))
                    if ox1 > 0 and oy1 > 0 and ox0 < bw.shape[1] and oy0 < bw.shape[0]:
                        boxes.append((ox0, oy0, ox1, oy1))
                other = neighbor_strokes((bw_all > 0) & (bw == 0), boxes)
                if other.any():
                    region[cv2.dilate(other.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0] = 255
                m = 14
                bx0, by0, bx1, by1 = bbox
                if f.kind in ("date", "period"):                  # 整段：保留印刷的年月日
                    bx0, by0, bx1, by1 = min(bx0, box[0]), min(by0, box[1]), max(bx1, box[2]), max(by1, box[3])
                    m = 4
                if got:                                           # 找到標籤：固定從冒號開始切，不靠筆跡範圍（不含冒號前的印刷字）
                    bx0 = min(bbox[0], lab.box[2] - 2 - ex0 + m)
                crop = region[max(0, by0 - m):by1 + m, max(0, bx0 - m):bx1 + m]
                cv2.imwrite(os.path.join(out_dir, safe + ".png"), pad_white(crop))
                r.crop = f"{rel_prefix}/{safe}.png"
            else:
                r.notes.append("此欄位未偵測到手寫筆跡")
        except Exception as e:  # noqa
            r.status = "ERROR"
            r.notes.append(f"{type(e).__name__}: {e}")
        res.append(r)
    return res


def preview(aligned: np.ndarray, tpl: Template, fields: list[FieldOut], path: str):
    """對齊預覽：縮小一半、畫出欄位框（綠=有筆跡、灰=空白、紅=錯誤）與實際筆跡範圍（藍色細框），給行政人員確認切的位置
    紫色細框：找到的左邊印刷標籤（流水號／期間／日期的左邊界）"""
    img = cv2.resize(aligned, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    k = 0.5 * OUT_SCALE
    color = {"INK": (40, 160, 40), "EMPTY": (150, 150, 150)}
    for i, f in enumerate(fields, 1):
        dx, dy = (f.shift or [0, 0])
        x0, y0, x1, y1 = (int(v * k) for v in f.bbox)
        x0, x1, y0, y1 = x0 + dx // 2, x1 + dx // 2, y0 + dy // 2, y1 + dy // 2
        c = color.get(f.status, (40, 40, 220))
        if f.label_bbox:  # 紫色細框：頁面上找到的左邊印刷標籤（右緣 = 這一格的左邊界）
            u0, v0, u1, v1 = (int(v * k) for v in f.label_bbox)
            cv2.rectangle(img, (u0 + dx // 2, v0 + dy // 2), (u1 + dx // 2, v1 + dy // 2), (200, 60, 200), 1)
        if f.ink_bbox:   # 藍色細框：實際切給手寫辨識的筆跡範圍（字寫出框外時會比欄位框大；隔壁欄位的字不算）
            u0, v0, u1, v1 = (int(v * k) for v in f.ink_bbox)
            cv2.rectangle(img, (u0 + dx // 2, v0 + dy // 2), (u1 + dx // 2, v1 + dy // 2), (220, 120, 0), 1)
        cv2.rectangle(img, (x0, y0), (x1, y1), c, 2)
        cv2.putText(img, str(i), (x0 + 3, y0 + 16), cv2.FONT_HERSHEY_SIMPLEX, 0.55, c, 2)
    cv2.imwrite(path, img, [cv2.IMWRITE_JPEG_QUALITY, 85])


def best_assignment(pages: list[dict], templates: list[Template]) -> dict[str, tuple[dict, Match, Template]]:
    """
    pages：[{img, role, file, page}]（所有表單附件的所有頁）
    同一種表單可以有多個版本的範本（例如保密同意書版次 1.2 / 1.3、同意書掃描版 / 電子檔版）：
    每種表單（role）在所有頁面 × 所有版本中找吻合點最多的組合；同一頁不會同時算成兩種表單
    回傳 {role: (page, Match, Template)}；每頁的比對紀錄寫回 page["matches"]
    """
    # v17 加速：每一頁先只和「它上傳的欄位那一類」範本比對（同意書 5 個、保密同意書 7 個，不是全部 12 個）
    #   兩種表單都找到了 → 結束
    #   有表單沒找到、又有頁面沒用到 → 每頁補比其他範本，照原本全部比對的方式再選一次（放錯欄位、兩份合在同一個檔案都抓得到）
    feats = [page_features(p["img"]) for p in pages]
    raw = [{t.name: match_template(feat, t) for t in templates if t.role == p["role"]} for p, feat in zip(pages, feats)]
    for p, r in zip(pages, raw):
        p["matches"] = {k: replace(m) for k, m in r.items()}   # 選的時候會改寫比對紀錄：第一輪用複本
    out = _pick(pages, templates)
    used = {id(v[0]) for v in out.values()}
    missing = {t.role for t in templates} - set(out)
    # 還有表單沒找到、而且有頁面沒被用掉（例如兩份表單合在同一個 PDF、或放錯欄位）→ 和原本一樣全部比對再選
    if missing and any(id(p) not in used for p in pages):
        for p, r, feat in zip(pages, raw, feats):
            p["matches"] = {t.name: r.get(t.name) or match_template(feat, t) for t in templates}
        out = _pick(pages, templates)
    return out


def _pick(pages: list[dict], templates: list[Template]) -> dict:
    used, out = set(), {}
    cands = sorted(((m.inliers, i, t.name) for i, p in enumerate(pages) for t in templates
                    for m in [p["matches"].get(t.name)] if m is not None and m.ok), reverse=True)
    by_name = {t.name: t for t in templates}
    for _, i, name in cands:
        role = by_name[name].role
        if i in used or role in out:
            continue
        m, tpl = pages[i]["matches"][name], by_name[name]
        # 吻合點夠多還不夠：拉正後檢查範本上的印刷內容是不是真的都在（避免把另一種表單硬套上來）
        warped = warp_to_template(pages[i]["img"], m, tpl)
        m.coverage = print_coverage(cv2.cvtColor(flatten_light(warped), cv2.COLOR_BGR2GRAY), tpl)
        # v11.7：版面和範本有差異（可能多一行／少一行）→ 也試嚴格的對應，印刷內容對得比較多才換
        if m.coverage < LAYOUT_WARN_COVERAGE:
            H2 = refit_strict(m)
            if H2 is not None:
                H1, m.H_small = m.H_small, H2
                w2 = warp_to_template(pages[i]["img"], m, tpl)
                c2 = print_coverage(cv2.cvtColor(flatten_light(w2), cv2.COLOR_BGR2GRAY), tpl)
                if c2 > m.coverage + 0.01:
                    warped, m.coverage, m.strict = w2, c2, True
                else:
                    m.H_small = H1
        # PIMS 1.2 掃描樣本有較大印刷位移；僅在強特徵對齊時允許進入欄位辨識。
        # 原本 layoutWarning (85%) 及欄位局部校正仍保留。
        min_coverage = (0.55 if tpl.name == "confidential_pims12"
                        and m.inliers >= 200 and m.inliers >= 0.30 * m.good
                        else MIN_PRINT_COVERAGE)
        if m.coverage < min_coverage:
            # v11.7：可能只是多一行／少一行的改版 → 每個審核欄位都找得到同一行的印刷字，就當成同一份表單
            passed, lost = (anchors_ok(cv2.cvtColor(flatten_light(warped), cv2.COLOR_BGR2GRAY), tpl)
                            if m.coverage >= ANCHOR_MIN_PAGE else (False, []))
            if not passed:
                m.ok = False
                m.reason = (f"版面和範本不同（範本上的印刷內容只對上 {m.coverage:.0%}，可能是另一個版本的表單"
                            + (f"；找不到 {'、'.join(x.split('｜')[-1] for x in lost)} 的位置" if lost else "") + "）")
                continue
            m.by_anchor = True
        used.add(i)
        out[role] = (pages[i], m, tpl)
    return out


def match_summary(m: Match) -> dict:
    d = {k: v for k, v in asdict(m).items() if k not in ("H_small", "pairs")}
    return d


# ════════════════════════════════════════════════════════════════
# v20：前置處理失敗的頁面轉正（只給懸浮卡顯示用，不影響辨識）
# ════════════════════════════════════════════════════════════════
UPRIGHT_MIN_INLIERS = 60       # 範本比對沒成功，但吻合點至少這麼多 → 它算出的角度還可以信
UPRIGHT_MIN_MARGIN = 0.015     # 整頁版面：最像的方向要比第二像的方向高出這麼多才轉
_ROT_FIX = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}


def rotate_upright(bgr: np.ndarray, rotation: int) -> np.ndarray:
    """match_template 的 rotation（這一頁相對範本轉了幾度）→ 把頁面轉回正"""
    code = _ROT_FIX.get(int(rotation) % 360)
    return cv2.rotate(bgr, code) if code is not None else bgr


def _layout_sig(gray: np.ndarray, size=(60, 85)) -> np.ndarray:
    """整頁版面的縮圖（哪裡有印刷字、表格線），標準化後拿來算相似度"""
    g = cv2.resize(255 - gray, size, interpolation=cv2.INTER_AREA).astype(np.float32)
    g = cv2.GaussianBlur(g, (3, 3), 0)
    g -= g.mean()
    n = float(np.linalg.norm(g))
    return g / n if n > 0 else g


def layout_rotation(bgr: np.ndarray, tpls: list) -> tuple[int, float]:
    """範本比對失敗（例如表單改版）時，比整頁版面和範本有多像，四個方向取最像的 → (rotation, 領先第二名多少)
    rotation 的意思和 match_template 一樣（這一頁相對範本轉了幾度）；分不出來 → (0, 0)"""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    best = {}
    for t in tpls:
        size = (60, 85) if t.h >= t.w else (85, 60)
        ts = _layout_sig(t.gray, size)
        for rot, code in ((0, None), (90, cv2.ROTATE_90_CLOCKWISE), (180, cv2.ROTATE_180), (270, cv2.ROTATE_90_COUNTERCLOCKWISE)):
            g = gray if code is None else cv2.rotate(gray, code)
            s = float((_layout_sig(g, size) * ts).sum())
            # 頁面轉回正需要順時針轉 rot 度 → 這一頁相對範本轉了 rot 度
            best[rot] = max(best.get(rot, -1.0), s)
    if not best:
        return 0, 0.0
    order = sorted(best.items(), key=lambda kv: -kv[1])
    return order[0][0], order[0][1] - order[1][1]


def upright_page(bgr: np.ndarray, matches: list, tpls: list) -> tuple[np.ndarray, str]:
    """前置處理失敗的頁面轉正 →（轉正後的頁面, 怎麼判斷的）
    1. 比整頁版面和同類範本像不像，四個方向取最像的（要明顯比其他方向像）
       （測試：12 份範本 × 4 個方向，扣掉自己那一版、只和其他版本比，全部轉對）
    2. 分不出來 → 範本比對雖然沒成功，但吻合點很多（≥ UPRIGHT_MIN_INLIERS）且對應關係合理 → 用它算出的角度
       （吻合點少的時候算出的角度常常是錯的，所以不先用）
    3. 都判斷不了 → 不轉"""
    if tpls:
        rot, margin = layout_rotation(bgr, tpls)
        if margin >= UPRIGHT_MIN_MARGIN:
            return rotate_upright(bgr, rot), f"依整頁版面（{rot}°）"
    ms = [m for m in matches if m is not None and m.H_small is not None and m.inliers >= UPRIGHT_MIN_INLIERS
          and "不合理" not in (m.reason or "")]
    if ms:
        m = max(ms, key=lambda x: x.inliers)
        return rotate_upright(bgr, m.rotation), f"依範本比對的角度（{m.rotation}°）"
    return bgr, "無法判斷方向，未轉"
