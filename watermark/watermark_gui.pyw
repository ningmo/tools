#!/usr/bin/env pythonw
# -*- coding: utf-8 -*-
"""快捷水印工具（Windows）

启动方式：双击同目录下的“一键水印.bat”。
功能：弹出设置窗口，浏览选择最多 10 张图片，生成带水印副本。

依赖：Python 3.9+、Pillow、tkinter。
"""

from __future__ import annotations

import math
import os
import queue
import random
import re
import sys
import threading
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional

import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

from PIL import (
    Image,
    ImageChops,
    ImageColor,
    ImageDraw,
    ImageFont,
    ImageOps,
    ImageTk,
)
from PIL.PngImagePlugin import PngInfo

APP_TITLE = "快捷水印"
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
PREVIEW_MAX = (460, 280)
MAX_IMAGES = 10

DEFAULT_TEXT = "仅供展示 · 禁止盗用"
DEFAULT_SIZE = 60
DEFAULT_COLOR = "#FFFFFF"
DEFAULT_LAYOUT_LABEL = "平铺"
DEFAULT_OPACITY = 25

LAYOUTS = {
    "平铺": "tile",
    "居中大字": "center",
    "对角线": "diagonal",
    "四角": "corners",
}

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}

_WINDIR = Path(os.environ.get("WINDIR", r"C:\Windows"))
FONT_CANDIDATES = (
    _WINDIR / "Fonts" / "msyh.ttc",
    _WINDIR / "Fonts" / "msyhbd.ttc",
    _WINDIR / "Fonts" / "simhei.ttf",
    _WINDIR / "Fonts" / "simsun.ttc",
    _WINDIR / "Fonts" / "arial.ttf",
)

# 平铺时最多贴多少个水印，防止极小字号 + 超大图片卡死
MAX_TILES = 4000


@dataclass
class WatermarkConfig:
    text: str = DEFAULT_TEXT
    size: int = DEFAULT_SIZE
    color: tuple[int, int, int] = (255, 255, 255)
    layout: str = "tile"
    opacity: int = DEFAULT_OPACITY
    enhanced: bool = True


# ---------------------------------------------------------------------------
# 字体
# ---------------------------------------------------------------------------

_FONT_PATH: Optional[str] = None


def _font_path() -> str:
    global _FONT_PATH
    if _FONT_PATH is None:
        _FONT_PATH = ""
        for p in FONT_CANDIDATES:
            if p.exists():
                _FONT_PATH = str(p)
                break
    return _FONT_PATH


@lru_cache(maxsize=128)
def _load_font(size: int) -> ImageFont.FreeTypeFont:
    path = _font_path()
    if path:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # 旧版 Pillow
        return ImageFont.load_default()


# ---------------------------------------------------------------------------
# 水印绘制引擎
# ---------------------------------------------------------------------------


def _to_rgb(im: Image.Image) -> Image.Image:
    """统一转 RGB；带透明通道的图铺白底，避免变黑。"""
    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA") or "transparency" in im.info:
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(bg, rgba).convert("RGB")
    return im.convert("RGB")


def _make_stamp(
    text: str,
    font_size: int,
    rgb: tuple[int, int, int],
    alpha: int,
    angle: float,
    enhanced: bool,
) -> Image.Image:
    """把一行水印文字渲染成一个带透明背景、可旋转的印章图。"""
    font = _load_font(font_size)
    stroke = max(1, font_size // 40)
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    bbox = probe.textbbox((0, 0), text, font=font, stroke_width=stroke)
    text_w = max(1, bbox[2] - bbox[0])
    text_h = max(1, bbox[3] - bbox[1])

    pad = max(4, int(font_size * 0.35))
    stamp = Image.new(
        "RGBA",
        (text_w + pad * 2, text_h + pad * 2),
        (0, 0, 0, 0),
    )
    draw = ImageDraw.Draw(stamp)
    ox = pad - bbox[0]
    oy = pad - bbox[1]

    # 阴影 + 深色描边，让浅色水印在亮背景上也看得见
    shadow_alpha = int(alpha * 0.45)
    off = max(1, font_size // 28)
    draw.text(
        (ox + off, oy + off),
        text,
        font=font,
        fill=(0, 0, 0, shadow_alpha),
        stroke_width=stroke,
        stroke_fill=(0, 0, 0, shadow_alpha),
    )
    draw.text(
        (ox, oy),
        text,
        font=font,
        fill=(rgb[0], rgb[1], rgb[2], alpha),
        stroke_width=stroke,
        stroke_fill=(0, 0, 0, int(alpha * 0.55)),
    )

    if enhanced:
        # 字形内部透明度带噪声，使水印掩膜不干净，增加抠除难度
        a = stamp.getchannel("A")
        noise = Image.effect_noise(stamp.size, 48)
        factor = noise.point(lambda v: 176 + (v * 79) // 255)
        stamp.putalpha(ImageChops.multiply(a, factor))

    if angle:
        stamp = stamp.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    return stamp


def _with_alpha(stamp: Image.Image, factor: float) -> Image.Image:
    out = stamp.copy()
    alpha = out.getchannel("A").point(lambda v: int(v * factor))
    out.putalpha(alpha)
    return out


def _composite_at(base: Image.Image, im: Image.Image, x: int, y: int) -> None:
    """把 im 叠到 base 的 (x, y) 处，允许越界坐标。"""
    x, y = int(round(x)), int(round(y))
    if x >= base.width or y >= base.height or x + im.width <= 0 or y + im.height <= 0:
        return
    sx0 = max(0, -x)
    sy0 = max(0, -y)
    dx0 = max(0, x)
    dy0 = max(0, y)
    w = min(im.width - sx0, base.width - dx0)
    h = min(im.height - sy0, base.height - dy0)
    if w <= 0 or h <= 0:
        return
    base.alpha_composite(im.crop((sx0, sy0, sx0 + w, sy0 + h)), (dx0, dy0))


def _fit_stamp(
    text: str,
    base_size: int,
    rgb: tuple[int, int, int],
    alpha: int,
    angle: float,
    enhanced: bool,
    max_w: float,
    max_h: float,
) -> Image.Image:
    size = max(6, int(base_size))
    while True:
        stamp = _make_stamp(text, size, rgb, alpha, angle, enhanced)
        if (stamp.width <= max_w and stamp.height <= max_h) or size <= 6:
            return stamp
        size = max(6, int(size * 0.88))


def _apply_tile(
    layer: Image.Image,
    W: int,
    H: int,
    text: str,
    font_size: int,
    rgb: tuple[int, int, int],
    alpha: int,
    enhanced: bool,
    rng: random.Random,
) -> None:
    base_angle = 30.0
    probe = _make_stamp(text, font_size, rgb, alpha, base_angle, enhanced)
    step_x = max(12, int(probe.width * 0.85))
    step_y = max(12, int(probe.height * 1.15))

    # 极端字号 + 大图时自动放大字号，避免贴图数量爆炸
    count = (W // step_x + 3) * (H // step_y + 3)
    if count > MAX_TILES:
        font_size = max(font_size, int(font_size * math.sqrt(count / MAX_TILES)) + 1)
        probe = _make_stamp(text, font_size, rgb, alpha, base_angle, enhanced)
        step_x = max(12, int(probe.width * 0.85))
        step_y = max(12, int(probe.height * 1.15))

    if enhanced:
        angles = [base_angle - 4, base_angle - 2, base_angle, base_angle + 2, base_angle + 4]
    else:
        angles = [base_angle]

    stamps = []
    for a in angles:
        if a == base_angle:
            stamps.append(probe)
        else:
            stamps.append(_make_stamp(text, font_size, rgb, alpha, a, enhanced))
    variants = stamps

    sw = max(s.width for s in variants)
    sh = max(s.height for s in variants)
    step_x = max(12, int(sw * 0.85))
    step_y = max(12, int(sh * 1.15))

    row = 0
    y = -sh
    while y < H + sh:
        x = -sw + (row % 2) * (step_x // 2)
        while x < W + sw:
            stamp = variants[rng.randrange(len(variants))]
            if enhanced:
                jx = rng.randint(-max(1, step_x // 12), max(1, step_x // 12))
                jy = rng.randint(-max(1, step_y // 12), max(1, step_y // 12))
                stamp = _with_alpha(stamp, rng.uniform(0.65, 1.0))
            else:
                jx = jy = 0
            _composite_at(layer, stamp, x + jx, y + jy)
            x += step_x
        row += 1
        y += step_y


def _apply_center(
    layer: Image.Image,
    W: int,
    H: int,
    text: str,
    font_size: int,
    rgb: tuple[int, int, int],
    alpha: int,
    enhanced: bool,
) -> None:
    stamp = _fit_stamp(
        text, font_size, rgb, alpha, 0, enhanced, W * 0.92, H * 0.92
    )
    _composite_at(layer, stamp, (W - stamp.width) // 2, (H - stamp.height) // 2)


def _apply_diagonal(
    layer: Image.Image,
    W: int,
    H: int,
    text: str,
    font_size: int,
    rgb: tuple[int, int, int],
    alpha: int,
    enhanced: bool,
) -> None:
    angle = math.degrees(math.atan2(H, W))
    stamp = _fit_stamp(
        text, font_size, rgb, alpha, angle, enhanced, W * 0.96, H * 0.96
    )
    _composite_at(layer, stamp, (W - stamp.width) // 2, (H - stamp.height) // 2)


def _apply_corners(
    layer: Image.Image,
    W: int,
    H: int,
    text: str,
    font_size: int,
    rgb: tuple[int, int, int],
    alpha: int,
    enhanced: bool,
) -> None:
    stamps = [
        _fit_stamp(text, font_size, rgb, alpha, 0, enhanced, W * 0.45, H * 0.45)
        for _ in range(4 if enhanced else 1)
    ]
    stamp = stamps[0]
    m = max(4, int(min(W, H) * 0.03))
    positions = (
        (m, m),
        (W - m - stamp.width, m),
        (m, H - m - stamp.height),
        (W - m - stamp.width, H - m - stamp.height),
    )
    for i, (x, y) in enumerate(positions):
        _composite_at(layer, stamps[i % len(stamps)], x, y)


def _add_grain(img: Image.Image, sigma: float) -> Image.Image:
    """全图加极轻的高斯颗粒，干扰修补/去噪。"""
    noise = Image.effect_noise(img.size, max(1.0, sigma))
    noise_rgb = Image.merge("RGB", (noise, noise, noise))
    return ImageChops.add(img, noise_rgb, scale=1.0, offset=-128)


def apply_watermark(
    img: Image.Image,
    cfg: WatermarkConfig,
    scale: float = 1.0,
) -> Image.Image:
    """给 RGB 图打水印，scale 用于预览时等比缩小字号。"""
    text = cfg.text.strip()
    if not text:
        return img.convert("RGB")

    W, H = img.size
    font_size = max(6, int(round(cfg.size * scale)))
    alpha = max(8, min(255, int(round(255 * cfg.opacity / 100))))
    rng = random.Random()

    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if cfg.layout == "center":
        _apply_center(layer, W, H, text, font_size, cfg.color, alpha, cfg.enhanced)
    elif cfg.layout == "diagonal":
        _apply_diagonal(layer, W, H, text, font_size, cfg.color, alpha, cfg.enhanced)
    elif cfg.layout == "corners":
        _apply_corners(layer, W, H, text, font_size, cfg.color, alpha, cfg.enhanced)
    else:
        _apply_tile(layer, W, H, text, font_size, cfg.color, alpha, cfg.enhanced, rng)

    out = Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")
    if cfg.enhanced:
        out = _add_grain(out, max(1.0, 3.0 * scale))
    return out


# ---------------------------------------------------------------------------
# 文件读写
# ---------------------------------------------------------------------------




def _save_image(
    img: Image.Image,
    out_path: Path,
    suffix: str,
    cfg: WatermarkConfig,
    exif: Image.Exif,
) -> None:
    note = f"Watermark: {cfg.text}"

    if suffix in (".jpg", ".jpeg"):
        ex = exif
        try:
            # EXIF 的 ImageDescription 是 ASCII 字段，写英文避免中文被替换成问号
            ex[270] = "Watermarked by Quick Watermark"
            ex[305] = "Quick Watermark"
        except Exception:
            pass
        try:
            exif_bytes = ex.tobytes()
        except Exception:
            exif_bytes = None
        kwargs = {
            "quality": 95,
            "subsampling": 0,
            "optimize": True,
            "comment": note.encode("utf-8"),
        }
        if exif_bytes:
            kwargs["exif"] = exif_bytes
        img.save(out_path, "JPEG", **kwargs)
    elif suffix == ".png":
        info = PngInfo()
        info.add_text("Watermark", cfg.text)
        info.add_text("Software", "Quick Watermark")
        img.save(out_path, "PNG", pnginfo=info, optimize=True)
    elif suffix == ".webp":
        img.save(out_path, "WEBP", quality=95, method=6)
    elif suffix in (".tif", ".tiff"):
        img.save(out_path, "TIFF", compression="tiff_lzw")
    elif suffix == ".bmp":
        img.save(out_path, "BMP")
    else:
        img.save(out_path)


_INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _safe_filename_part(text: str, max_len: int = 40) -> str:
    """把水印文字清洗成 Windows 文件名可用的片段。"""
    part = _INVALID_FILENAME_CHARS.sub("", text)
    part = re.sub(r"\s+", " ", part).strip().strip(".")
    if len(part) > max_len:
        part = part[:max_len].rstrip()
    return part or "watermark"


def watermark_file(path: Path, cfg: WatermarkConfig) -> Path:
    with Image.open(path) as src:
        src = ImageOps.exif_transpose(src)
        exif = src.getexif()
        rgb = _to_rgb(src)
    result = apply_watermark(rgb, cfg)
    date_tag = datetime.now().strftime("%Y%m%d")
    text_tag = _safe_filename_part(cfg.text)
    out_path = path.with_name(
        f"{path.stem}_watermarked_{text_tag}_{date_tag}{path.suffix}"
    )
    if out_path.resolve() == path.resolve():
        raise ValueError("输出文件名与源文件相同")
    _save_image(result, out_path, path.suffix.lower(), cfg, exif)
    return out_path


# ---------------------------------------------------------------------------
# 图形界面
# ---------------------------------------------------------------------------


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.base_dir = BASE_DIR
        self.inputs: list[Path] = []
        self.last_dir = self.base_dir
        self._preview_job: Optional[str] = None
        self._preview_cache: dict = {}
        self._photo: Optional[ImageTk.PhotoImage] = None
        self._queue: queue.Queue = queue.Queue()

        root.title(APP_TITLE)
        root.minsize(660, 560)

        style = ttk.Style()
        for theme in ("vista", "clam", "default"):
            if theme in style.theme_names():
                try:
                    style.theme_use(theme)
                    break
                except tk.TclError:
                    pass
        ui_font = ("Microsoft YaHei UI", 10)
        style.configure(".", font=ui_font)
        style.configure("Generate.TButton", font=("Microsoft YaHei UI", 10, "bold"))

        self._build_ui()
        self._update_status()
        self._center_window()
        self.root.after(120, self.refresh_preview)
        self.root.after(120, self._poll_queue)

    # -- 界面 ---------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=14)
        outer.pack(fill="both", expand=True)

        cfg_frame = ttk.LabelFrame(outer, text=" 水印设置 ", padding=12)
        cfg_frame.pack(fill="x")
        cfg_frame.columnconfigure(1, weight=1)
        cfg_frame.columnconfigure(3, weight=1)

        self.var_text = tk.StringVar(value=DEFAULT_TEXT)
        self.var_size = tk.StringVar(value=str(DEFAULT_SIZE))
        self.var_color = tk.StringVar(value=DEFAULT_COLOR)
        self.var_layout = tk.StringVar(value=DEFAULT_LAYOUT_LABEL)
        self.var_opacity = tk.DoubleVar(value=DEFAULT_OPACITY)
        self.var_opacity_text = tk.StringVar(value=f"{DEFAULT_OPACITY}%")
        self.var_enhanced = tk.BooleanVar(value=True)

        # 水印文字
        ttk.Label(cfg_frame, text="水印文字").grid(row=0, column=0, sticky="w", pady=5)
        self.entry_text = ttk.Entry(cfg_frame, textvariable=self.var_text)
        self.entry_text.grid(
            row=0, column=1, columnspan=5, sticky="ew", padx=(8, 0), pady=5
        )

        # 字号 + 颜色
        ttk.Label(cfg_frame, text="字号").grid(row=1, column=0, sticky="w", pady=5)
        self.spin_size = ttk.Spinbox(
            cfg_frame,
            from_=8,
            to=400,
            increment=2,
            textvariable=self.var_size,
            width=7,
        )
        self.spin_size.grid(row=1, column=1, sticky="w", padx=(8, 0), pady=5)

        ttk.Label(cfg_frame, text="颜色").grid(
            row=1, column=2, sticky="e", padx=(18, 6), pady=5
        )
        self.entry_color = ttk.Entry(cfg_frame, textvariable=self.var_color, width=12)
        self.entry_color.grid(row=1, column=3, sticky="w", pady=5)
        ttk.Button(
            cfg_frame, text="取色", width=6, command=self._pick_color
        ).grid(row=1, column=4, sticky="w", padx=(6, 0), pady=5)
        self.swatch = tk.Label(
            cfg_frame,
            width=3,
            relief="solid",
            borderwidth=1,
            background="#ffffff",
        )
        self.swatch.grid(row=1, column=5, sticky="w", padx=(8, 0), pady=5)

        # 排版 + 透明度
        ttk.Label(cfg_frame, text="排版").grid(row=2, column=0, sticky="w", pady=5)
        self.combo_layout = ttk.Combobox(
            cfg_frame,
            textvariable=self.var_layout,
            values=list(LAYOUTS.keys()),
            state="readonly",
            width=10,
        )
        self.combo_layout.grid(row=2, column=1, sticky="w", padx=(8, 0), pady=5)

        ttk.Label(cfg_frame, text="透明度").grid(
            row=2, column=2, sticky="e", padx=(18, 6), pady=5
        )
        self.scale_opacity = ttk.Scale(
            cfg_frame,
            from_=5,
            to=85,
            variable=self.var_opacity,
            command=self._on_opacity,
        )
        self.scale_opacity.grid(
            row=2, column=3, columnspan=2, sticky="ew", pady=5
        )
        ttk.Label(cfg_frame, textvariable=self.var_opacity_text, width=5).grid(
            row=2, column=5, sticky="w", padx=(8, 0), pady=5
        )

        # 防去除增强
        self.chk_enhanced = ttk.Checkbutton(
            cfg_frame,
            text="增强防去除（随机扰动 + 边缘噪声 + 全图颗粒）",
            variable=self.var_enhanced,
        )
        self.chk_enhanced.grid(
            row=3, column=0, columnspan=6, sticky="w", pady=(8, 2)
        )

        ttk.Label(
            cfg_frame,
            text=(
                "提示：可见水印无法保证 100% 不可去除，增强模式会提高去除成本并留下破坏痕迹。\n"
                "输出文件名格式：原文件名_watermarked_水印内容_日期。"
            ),
            foreground="#666666",
            justify="left",
        ).grid(row=4, column=0, columnspan=6, sticky="w", pady=(0, 2))

        # 图片选择
        pick_frame = ttk.LabelFrame(outer, text=" 图片选择 ", padding=8)
        pick_frame.pack(fill="x", pady=(12, 0))

        pick_top = ttk.Frame(pick_frame)
        pick_top.pack(fill="x")
        ttk.Button(pick_top, text="浏览选择图片…", command=self.pick_images).pack(
            side="left"
        )
        self.sel_info = tk.StringVar(value=f"未选择（最多 {MAX_IMAGES} 张）")
        ttk.Label(pick_top, textvariable=self.sel_info).pack(
            side="left", padx=(10, 0)
        )
        ttk.Button(pick_top, text="清空", command=self.clear_images).pack(
            side="right"
        )

        list_wrap = ttk.Frame(pick_frame)
        list_wrap.pack(fill="x", pady=(8, 0))
        self.file_list = tk.Listbox(
            list_wrap, height=4, activestyle="none", exportselection=False
        )
        list_scroll = ttk.Scrollbar(
            list_wrap, orient="vertical", command=self.file_list.yview
        )
        self.file_list.configure(yscrollcommand=list_scroll.set)
        self.file_list.pack(side="left", fill="both", expand=True)
        list_scroll.pack(side="right", fill="y")

        # 预览
        preview_frame = ttk.LabelFrame(outer, text=" 预览（第一张） ", padding=8)
        preview_frame.pack(fill="both", expand=True, pady=(12, 0))
        self.preview_label = ttk.Label(
            preview_frame, anchor="center", justify="center"
        )
        self.preview_label.pack(fill="both", expand=True)

        # 底部按钮
        bottom = ttk.Frame(outer)
        bottom.pack(fill="x", pady=(12, 0))

        self.status_var = tk.StringVar()
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left")

        ttk.Button(bottom, text="退出", command=self.root.destroy).pack(
            side="right", padx=(8, 0)
        )
        self.btn_refresh = ttk.Button(
            bottom, text="刷新预览", command=self.refresh_preview
        )
        self.btn_refresh.pack(side="right", padx=(8, 0))
        self.btn_gen = ttk.Button(
            bottom,
            text="生成水印图",
            style="Generate.TButton",
            command=self.on_generate,
        )
        self.btn_gen.pack(side="right")

        # 变更后自动刷新预览（防抖）
        for var in (
            self.var_text,
            self.var_size,
            self.var_color,
            self.var_layout,
            self.var_enhanced,
        ):
            var.trace_add("write", self._schedule_preview)
        self._update_swatch()

    def _center_window(self) -> None:
        self.root.update_idletasks()
        w = self.root.winfo_reqwidth()
        h = self.root.winfo_reqheight()
        x = max(0, (self.root.winfo_screenwidth() - w) // 2)
        y = max(0, (self.root.winfo_screenheight() - h) // 2)
        self.root.geometry(f"+{x}+{y}")

    def _update_status(self) -> None:
        if self.inputs:
            self.status_var.set(f"已选择 {len(self.inputs)} 张图片")
            self.sel_info.set(f"已选 {len(self.inputs)} / {MAX_IMAGES} 张")
        else:
            self.status_var.set("未选择图片")
            self.sel_info.set(f"未选择（最多 {MAX_IMAGES} 张）")

    def _refresh_file_list(self) -> None:
        self.file_list.delete(0, tk.END)
        for p in self.inputs:
            self.file_list.insert(tk.END, p.name)
        self._update_status()

    def pick_images(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self.root,
            title=f"选择要打水印的图片（最多 {MAX_IMAGES} 张）",
            initialdir=str(self.last_dir),
            filetypes=[
                ("图片文件", "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff"),
                ("所有文件", "*.*"),
            ],
        )
        if not paths:
            return

        valid: list[Path] = []
        seen: set[str] = set()
        for raw in paths:
            p = Path(raw)
            try:
                if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
                    continue
                key = str(p.resolve()).lower()
            except OSError:
                continue
            if key in seen:
                continue
            seen.add(key)
            valid.append(p)

        if not valid:
            messagebox.showwarning(
                "没有可用图片",
                "请选择 jpg / jpeg / png / webp / bmp / tif 格式的图片。",
                parent=self.root,
            )
            return

        if len(valid) > MAX_IMAGES:
            messagebox.showwarning(
                "超过数量上限",
                f"一次最多处理 {MAX_IMAGES} 张，已取前 {MAX_IMAGES} 张。",
                parent=self.root,
            )
            valid = valid[:MAX_IMAGES]

        self.last_dir = valid[0].parent
        self.inputs = valid
        self._refresh_file_list()
        self.refresh_preview()

    def clear_images(self) -> None:
        self.inputs = []
        self._refresh_file_list()
        self.refresh_preview()

    # -- 颜色 ---------------------------------------------------------------

    def _pick_color(self) -> None:
        chosen, hexval = colorchooser.askcolor(
            color=self.var_color.get(),
            parent=self.root,
            title="选择水印颜色",
        )
        if hexval:
            self.var_color.set(hexval.upper())
            self._update_swatch()

    def _update_swatch(self, *_args) -> None:
        try:
            rgb = ImageColor.getrgb(self.var_color.get().strip())
            if len(rgb) == 4:
                rgb = rgb[:3]
            self.swatch.configure(background="#%02x%02x%02x" % rgb)
        except Exception:
            self.swatch.configure(background="#ffffff")

    # -- 配置读取 -----------------------------------------------------------

    def read_config(self, strict: bool = True) -> WatermarkConfig:
        text = self.var_text.get().strip()
        if not text:
            raise ValueError("水印文字不能为空")

        try:
            size = int(float(self.var_size.get()))
        except ValueError:
            raise ValueError("字号需要是数字")
        size = max(6, min(400, size))

        try:
            rgb = ImageColor.getrgb(self.var_color.get().strip())
        except ValueError:
            if strict:
                raise ValueError("颜色格式不正确，请填写如 #FFFFFF")
            rgb = (255, 255, 255)
        if len(rgb) == 4:
            rgb = rgb[:3]

        opacity = max(5, min(85, int(round(self.var_opacity.get()))))
        layout = LAYOUTS.get(self.var_layout.get(), "tile")
        return WatermarkConfig(
            text=text,
            size=size,
            color=(rgb[0], rgb[1], rgb[2]),
            layout=layout,
            opacity=opacity,
            enhanced=bool(self.var_enhanced.get()),
        )

    # -- 预览 ---------------------------------------------------------------

    def _on_opacity(self, _value=None) -> None:
        self.var_opacity_text.set(f"{int(round(self.var_opacity.get()))}%")
        self._schedule_preview()

    def _schedule_preview(self, *_args) -> None:
        if self._preview_job is not None:
            try:
                self.root.after_cancel(self._preview_job)
            except tk.TclError:
                pass
        self._preview_job = self.root.after(350, self.refresh_preview)

    def _load_preview_source(self, path: Path) -> tuple[Image.Image, float]:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        cached = self._preview_cache.get("source")
        if cached and cached[0] == key:
            return cached[1], cached[2]

        with Image.open(path) as src:
            im = ImageOps.exif_transpose(src)
            full_w, _full_h = im.size
            thumb = _to_rgb(im)
        thumb.thumbnail(PREVIEW_MAX, Image.Resampling.LANCZOS)
        scale = thumb.width / max(1, full_w)
        self._preview_cache["source"] = (key, thumb, scale)
        return thumb, scale

    def refresh_preview(self) -> None:
        self._preview_job = None
        self._update_status()

        if not self.inputs:
            self._photo = None
            self.preview_label.configure(
                image="",
                text=f"请点击「浏览选择图片」选择图片（最多 {MAX_IMAGES} 张）\n"
                "支持 jpg / jpeg / png / webp / bmp / tif",
            )
            return

        try:
            cfg = self.read_config(strict=False)
            thumb, scale = self._load_preview_source(self.inputs[0])
            result = apply_watermark(thumb, cfg, scale=scale)
        except Exception as exc:
            self._photo = None
            self.preview_label.configure(image="", text=f"预览失败：{exc}")
            return

        self._photo = ImageTk.PhotoImage(result)
        self.preview_label.configure(image=self._photo, text="")

    # -- 生成 ---------------------------------------------------------------

    def on_generate(self) -> None:
        try:
            cfg = self.read_config(strict=True)
        except ValueError as exc:
            messagebox.showerror("设置有误", str(exc), parent=self.root)
            return

        if not self.inputs:
            messagebox.showwarning(
                "未选择图片",
                "请先点击「浏览选择图片」选择要处理的图片"
                f"（最多 {MAX_IMAGES} 张）。",
                parent=self.root,
            )
            return

        self.btn_gen.configure(state="disabled", text="生成中…")
        self.btn_refresh.configure(state="disabled")
        self.status_var.set(f"正在为 {len(self.inputs)} 张图片生成水印…")

        threading.Thread(
            target=self._worker,
            args=(cfg, list(self.inputs)),
            daemon=True,
        ).start()

    def _worker(self, cfg: WatermarkConfig, inputs: list[Path]) -> None:
        outs: list[Path] = []
        errs: list[str] = []
        for path in inputs:
            try:
                outs.append(watermark_file(path, cfg))
            except Exception as exc:  # noqa: BLE001 - 显示给用户
                errs.append(f"{path.name}: {exc}")
        self._queue.put((self._on_done, (outs, errs)))

    def _poll_queue(self) -> None:
        try:
            while True:
                fn, args = self._queue.get_nowait()
                fn(*args)
        except queue.Empty:
            pass
        try:
            self.root.after(120, self._poll_queue)
        except tk.TclError:
            pass

    def _on_done(self, outs: list[Path], errs: list[str]) -> None:
        self.btn_gen.configure(state="normal", text="生成水印图")
        self.btn_refresh.configure(state="normal")

        lines = [f"已生成 {len(outs)} 张："]
        lines += [f"· {p}" for p in outs]
        if errs:
            lines.append("")
            lines.append("失败：")
            lines += [f"· {e}" for e in errs]

        if errs:
            self.status_var.set(f"完成 {len(outs)} 张，失败 {len(errs)} 张")
            messagebox.showwarning("生成完成（有失败）", "\n".join(lines), parent=self.root)
        else:
            self.status_var.set(f"完成：{len(outs)} 张")
            messagebox.showinfo("生成完成", "\n".join(lines), parent=self.root)


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()