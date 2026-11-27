#!/usr/bin/env python3
"""
Pagewing - a fast, very low-memory PDF viewer for Windows (Python + MuPDF + Tk).

Why it is light on RAM
  * Only what is on screen is rendered, in 1024-pixel tiles, so even 800 % zoom stays
    small; a page's drawing commands are kept for the last few pages only.
  * Rendered tiles sit in a small LRU cache (24 MB cap, on-screen tiles always kept);
    thumbnails have their own 6 MB cache; word lists / links are kept for a few pages.
  * MuPDF's own cache is trimmed after every redraw and emptied every 24 new pages.
  * Text recognition (OCR) runs in a separate short-lived process, so its memory goes
    back to Windows as soon as it finishes.
  * Native Tk UI: no browser engine, no Qt.

Features
  Start screen with recent files, page thumbnails + outline sidebar, continuous scroll,
  smooth scrolling, zoom (Ctrl+wheel at the pointer, fit width / fit page), rotate,
  reading modes (Light, Sepia, Eye care, Dark, Dark app, Night), focus mode, go to page,
  search with highlights, text selection + copy, clickable links with Back, an
  annotation panel (highlighter / underline / strikethrough that stay switched on, pen,
  eraser, colour choices, undo / redo), OCR for scanned pages (Windows' built-in engine)
  that makes them selectable + searchable and can be saved into the PDF, save / save as /
  print, password-protected PDFs, document properties, RAM meter.

Run:  python pagewing.py [file.pdf]        (or double-click Pagewing.exe / Pagewing.bat)
Add to Windows' "Open with" list:  python register_windows.py   (undo: --remove)
"""
import os
import sys
import json
import time
import gc
import bisect
import queue
import threading
import subprocess
import webbrowser
from collections import OrderedDict

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, filedialog, messagebox, simpledialog

try:
    import pymupdf as fitz
except ImportError:  # older PyMuPDF
    import fitz

if sys.platform == "win32":
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

try:
    import psutil
    _PROC = psutil.Process()
except Exception:
    _PROC = None

APP = "Pagewing"
VERSION = "1.0.0"
STATE_FILE = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP, "state.json")
GAP = 14                              # gap between pages (px at 100 % UI scale)
CACHE_BYTES = 24 * 1024 * 1024        # rendered tiles kept beyond the ones on screen
TILE = 1024                           # pages are rendered in TILE x TILE pixel squares, and only
                                      # the squares on screen - memory no longer grows with zoom
DLIST_CACHE = 4                       # pages whose MuPDF drawing list is kept for tile rendering
THUMB_CACHE_BYTES = 6 * 1024 * 1024   # rendered thumbnails
IMG_COST = 8                          # bytes per pixel: Tk keeps an RGBA copy + a screen copy
WORD_CACHE = 8
ZOOM_MIN, ZOOM_MAX = 0.1, 8.0
ZOOM_STEPS = (0.1, 0.25, 0.33, 0.5, 0.67, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0,
              2.5, 3.0, 4.0, 5.0, 6.0, 8.0)
OCR_DPI = 220
OCR_PKGS = ("winrt-runtime winrt-Windows.Foundation winrt-Windows.Foundation.Collections "
            "winrt-Windows.Globalization winrt-Windows.Graphics.Imaging "
            "winrt-Windows.Media.Ocr winrt-Windows.Storage.Streams")
ASCII_FIX = str.maketrans({
    "‘": "'", "’": "'", "‚": ",", "‛": "'", "“": '"', "”": '"',
    "„": '"', "′": "'", "″": '"', "‐": "-", "‑": "-", "‒": "-",
    "–": "-", "—": "-", "―": "-", "−": "-", "…": "...", "•": "*",
    " ": " ", "ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl"})

# Segoe Fluent Icons / Segoe MDL2 Assets glyphs (both ship with Windows 10/11)
ICONS = {
    "menu": "", "open": "", "save": "", "print": "",
    "up": "", "down": "", "zoom_out": "", "zoom_in": "",
    "fit_width": "", "fit_page": "", "rotate": "", "search": "",
    "highlight": "", "ocr": "", "mode": "", "focus": "",
    "more": "", "doc": "", "info": "", "close": "", "warn": "",
}
ICON_TEXT = {  # fallback when the icon fonts are missing
    "menu": "☰", "open": "Open", "save": "Save", "print": "Print", "up": "▲",
    "down": "▼", "zoom_out": "−", "zoom_in": "+", "fit_width": "↔",
    "fit_page": "□", "rotate": "↻", "search": "⌕", "highlight": "Hi",
    "ocr": "OCR", "mode": "◐", "focus": "⛶", "more": "⋯", "doc": "▤",
    "info": "i", "close": "✕", "warn": "!",
}

ICONS.update({"select": "", "underline": "", "strike": "", "pen": "",
              "eraser": "", "undo": "", "redo": "", "palette": "",
              "annotate": "", "done": ""})
ICON_TEXT.update({"select": "↖", "underline": "U", "strike": "S", "pen": "✎",
                  "eraser": "⌫", "undo": "↶", "redo": "↷", "palette": "◐",
                  "annotate": "✍", "done": "✓"})

_COMMON = dict(hit="#ffd400", hit_cur="#ff8c00", selection="#3390ff")
PALETTES = {
    "light": dict(_COMMON,
                  bg="#f3f3f3", bar="#fafafa", side="#f3f3f3", surface="#ffffff",
                  canvas="#e6e6e9", border="#e0e0e0", text="#1a1a1a", sub="#616161",
                  dis="#b8b8b8", hover="#ebebeb", press="#dedede", accent="#005fb8",
                  accent_hover="#196ebf", accent_text="#ffffff", sel="#dbe9f7", info="#e9f2fb",
                  thumb_hover="#e8e8ec", shadow=("#dcdce0", "#d2d2d7", "#c6c6cc"),
                  scroll="#c2c2c2", scroll_hover="#a0a0a0"),
    "dark": dict(_COMMON,
                 bg="#202020", bar="#2b2b2b", side="#242424", surface="#1f1f1f",
                 canvas="#181818", border="#3a3a3a", text="#f0f0f0", sub="#a8a8a8",
                 dis="#5e5e5e", hover="#383838", press="#424242", accent="#4cc2ff",
                 accent_hover="#6ccdff", accent_text="#00253a", sel="#33404d", info="#1f2c38",
                 thumb_hover="#2f2f2f", shadow=("#141414", "#101010", "#0b0b0b"),
                 scroll="#5c5c5c", scroll_hover="#7c7c7c"),
    "sepia": dict(_COMMON,
                  bg="#efe5cf", bar="#f6eedb", side="#efe5cf", surface="#fbf6ea",
                  canvas="#e2d6bb", border="#dacbaa", text="#3b2f22", sub="#7a6650",
                  dis="#bba98a", hover="#ebdfc4", press="#e1d2b2", accent="#9a5b1e",
                  accent_hover="#ad6825", accent_text="#ffffff", sel="#e8d6b0", info="#f2e3c1",
                  thumb_hover="#e8dcc0", shadow=("#d6c8aa", "#cbbc9c", "#beae8d"),
                  scroll="#c9b893", scroll_hover="#b09d77"),
    "night": dict(_COMMON,
                  bg="#16120f", bar="#1d1814", side="#181411", surface="#110e0b",
                  canvas="#0e0b09", border="#30281f", text="#dcb98b", sub="#9c8467",
                  dis="#5b4b3a", hover="#2b231c", press="#352b22", accent="#e2a65a",
                  accent_hover="#ebb877", accent_text="#1a1209", sel="#3a2d20", info="#241c14",
                  thumb_hover="#231c16", shadow=("#0b0907", "#080605", "#050403"),
                  scroll="#4b3e31", scroll_hover="#6b5844"),
}

# Reading modes: how pages are coloured + which interface palette goes with them.
# tint = (colour that black becomes, colour that white becomes), applied after invert.
MODES = OrderedDict([
    ("light", dict(short="Light", label="Light - original colours",
                   ui="light", invert=False, tint=None, paper="#ffffff")),
    ("sepia", dict(short="Sepia", label="Sepia - warm paper for long reading",
                   ui="sepia", invert=False, tint=(0x3B2F22, 0xF4ECD8), paper="#f4ecd8")),
    ("green", dict(short="Eye care", label="Eye care - soft green paper",
                   ui="light", invert=False, tint=(0x1E2B1F, 0xCCE8CF), paper="#cce8cf")),
    ("dark", dict(short="Dark", label="Dark - light text on dark pages",
                  ui="dark", invert=True, tint=(0x1E1E1E, 0xD8D8D8), paper="#1e1e1e",
                  island=(0.82, 0.82, 0.82))),      # highlights: real colours, a little dimmed
    ("dark_ui", dict(short="Dark app", label="Dark app - keep original page colours",
                     ui="dark", invert=False, tint=None, paper="#ffffff")),
    ("night", dict(short="Night", label="Night - amber text, minimal blue light",
                   ui="night", invert=True, tint=(0x120F0C, 0xD2A86A), paper="#120f0c",
                   island=(0.80, 0.66, 0.46))),     # highlights: warm and dim, little blue light
])

# Annotation tools. Text tools stay switched on: whatever text you select gets marked.
TOOLS = OrderedDict([
    ("select", dict(label="Select", icon="select",
                    tip="Select text and follow links (V or Esc)")),
    ("highlight", dict(label="Highlight", icon="highlight",
                       tip="Highlighter: any text you select is highlighted (H)")),
    ("underline", dict(label="Underline", icon="underline",
                       tip="Underline: any text you select is underlined (U)")),
    ("strikeout", dict(label="Strikethrough", icon="strike",
                       tip="Strikethrough: any text you select is struck through (S)")),
    ("pen", dict(label="Pen", icon="pen", tip="Pen: draw freely on the page (P)")),
    ("eraser", dict(label="Eraser", icon="eraser",
                    tip="Eraser: click or drag over highlights, lines and drawings (E)")),
])
TOOL_KEYS = {"v": "select", "h": "highlight", "u": "underline", "s": "strikeout",
             "p": "pen", "e": "eraser"}
MARKUP_TOOLS = ("highlight", "underline", "strikeout")
TOOL_PALETTES = {
    "highlight": ("#ffe14d", "#8ef08a", "#7fd8ff", "#ff9ed8", "#ffb35c", "#c9a6ff"),
    "underline": ("#1e6fe0", "#e53935", "#2e9e4f", "#111111", "#ff9800", "#8e44ad"),
    "strikeout": ("#e53935", "#111111", "#1e6fe0", "#2e9e4f", "#ff9800", "#8e44ad"),
    "pen": ("#111111", "#e53935", "#1e6fe0", "#2e9e4f", "#ffb300", "#ffffff"),
}
PEN_WIDTHS = (1.0, 2.0, 4.0)          # points
TOOL_HINTS = {
    "select": "Pick a tool to mark up the page.   Ctrl+Z undoes, Ctrl+Y redoes.",
    "highlight": "Drag over text to highlight it",
    "underline": "Drag over text to underline it",
    "strikeout": "Drag over text to strike it through",
    "pen": "Draw on the page",
    "eraser": "Click or drag over a highlight, line or drawing to remove it",
}
ANNOT_KINDS = {fitz.PDF_ANNOT_HIGHLIGHT: "highlight", fitz.PDF_ANNOT_UNDERLINE: "underline",
               fitz.PDF_ANNOT_STRIKE_OUT: "strikeout", fitz.PDF_ANNOT_SQUIGGLY: "squiggly",
               fitz.PDF_ANNOT_INK: "ink"}
ERASABLE = list(ANNOT_KINDS)


# ---------------------------------------------------------------- helpers
def windows_dark():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except Exception:
        return False


def self_cmd():
    """Command line that starts this program again. Inside Pagewing.exe (which hosts Python
    and finds pagewing.py itself) or a frozen build, that is just the .exe."""
    if getattr(sys, "frozen", False) or os.path.basename(sys.executable).lower() == "pagewing.exe":
        return [sys.executable]
    return [sys.executable, os.path.abspath(__file__)]


def round_rect(c, x0, y0, x1, y1, r, **kw):
    r = max(0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    pts = (x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
           x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0)
    return c.create_polygon(pts, smooth=True, **kw)


# ---- the Pagewing logo: a white paper plane on a sky-to-indigo tile --------------------
# Layers on a 256 x 256 grid: (svg shapes, fill). Fill is "#rrggbb", ("#rrggbb", opacity)
# or a gradient ("#from", "#to", "d"iagonal / "v"ertical). Shapes are drawn by MuPDF,
# colours and gradients are added with Pillow (flat colours if Pillow is missing).
_TILE = '<rect x="14" y="14" width="228" height="228" rx="58"/>'
LOGO_LAYERS = [
    (_TILE, ("#0EA5E9", "#6366F1", "d")),
    ('<path d="M44 214 Q84 206 104 178" stroke="#000" stroke-width="7" stroke-linecap="round" '
     'fill="none"/>', ("#FFFFFF", 0.8)),                    # swoosh
    ('<path d="M206 54 L52 122 L114 150 Z"/>', "#FFFFFF"),   # upper wing
    ('<path d="M206 54 L114 150 L150 200 Z"/>', "#E0E7FF"),  # lower wing
    ('<path d="M114 150 L122 196 L140 172 Z"/>', "#A5B4FC"),  # fold
]
LOGO_LAYERS_SMALL = [          # 32 px and below: a bigger plane, no swoosh or fold
    (_TILE, ("#0EA5E9", "#6366F1", "d")),
    ('<path d="M214 46 L40 120 L110 152 Z"/>', "#FFFFFF"),
    ('<path d="M214 46 L110 152 L152 212 Z"/>', "#E0E7FF"),
]


def _logo_svg(body):
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" '
            'viewBox="0 0 256 256">' + body + "</svg>").encode()


def logo_png(size=64):
    """The Pagewing logo as PNG bytes, drawn crisply for the requested pixel size."""
    layers = LOGO_LAYERS_SMALL if size <= 32 else LOGO_LAYERS
    m = fitz.Matrix(size / 256, size / 256)
    Image = pil_image()
    if Image is None:                       # no Pillow: flat colours straight from MuPDF
        body = ""
        for shapes, fill in layers:
            col = fill if isinstance(fill, str) else fill[0]
            op = fill[1] if isinstance(fill, tuple) and isinstance(fill[1], float) else 1
            body += (f'<g fill="{col}" fill-opacity="{op}">'
                     + shapes.replace('stroke="#000"', f'stroke="{col}"') + "</g>")
        doc = fitz.open(stream=_logo_svg(body), filetype="svg")
        return doc[0].get_pixmap(matrix=m, alpha=True).tobytes("png")
    import io

    def rgb(h):
        return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))

    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    for shapes, fill in layers:
        pix = fitz.open(stream=_logo_svg(shapes), filetype="svg")[0].get_pixmap(matrix=m, alpha=True)
        alpha = Image.frombytes("RGBA", (pix.width, pix.height), pix.samples).getchannel("A")
        if isinstance(fill, str) or isinstance(fill[1], float):
            col = fill if isinstance(fill, str) else fill[0]
            layer = Image.new("RGBA", (size, size), rgb(col) + (255,))
            if not isinstance(fill, str):
                alpha = alpha.point(lambda v, o=fill[1]: int(v * o))
        else:                               # 2x2 seed image stretched into a smooth gradient
            a, b = rgb(fill[0]), rgb(fill[1])
            mid = tuple((x + y) // 2 for x, y in zip(a, b))
            seed = Image.new("RGB", (2, 2))
            seed.putdata([a, a, b, b] if fill[2] == "v" else [a, mid, mid, b])
            layer = seed.resize((size, size), Image.BILINEAR).convert("RGBA")
        layer.putalpha(alpha)
        out = Image.alpha_composite(out, layer)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


app_icon_png = logo_png                     # older name, kept for compatibility


_TOUCHED = set()       # pages read since MuPDF's cache was last emptied completely


def shrink_store(*pages):
    """Trim MuPDF's object / image cache. Left alone it grows by ~0.3 MB for every page
    read (hundreds of MB on a big book). Emptying it completely frees the most, but then
    MuPDF reloads the page fonts next time, and with some PDFs (e.g. made by Chrome) every
    reload leaks ~3 MB. So: trim by 90% normally, and empty completely only after 24 new
    pages - a small document then never reloads fonts, a big book stays bounded."""
    _TOUCHED.update(pages)
    level = 90
    if len(_TOUCHED) >= 24:
        _TOUCHED.clear()
        level = 100
    try:
        fitz.TOOLS.store_shrink(level)
    except Exception:
        pass


_PIL = None


def pil_image():
    """Pillow's Image module, imported only when a dark reading mode needs it."""
    global _PIL
    if _PIL is None:
        try:
            from PIL import Image
            _PIL = Image
        except Exception:
            _PIL = False
    return _PIL or None


# Invert + rotate the hue by 180 degrees: light and dark swap, but colours keep their hue,
# so a yellow highlight stays yellow (just darker) instead of turning blue.
SMART_INVERT = ((0.574, -1.430, -0.144, 255.0),
                (-0.426, -0.430, -0.144, 255.0),
                (-0.426, -1.430, 0.856, 255.0))


def smart_matrix(tint):
    """Pillow colour matrix: smart invert, then black -> tint[0] and white -> tint[1]."""
    c0 = [(tint[0] >> s) & 255 for s in (16, 8, 0)]
    c1 = [(tint[1] >> s) & 255 for s in (16, 8, 0)]
    m = []
    for i, row in enumerate(SMART_INVERT):
        k = (c1[i] - c0[i]) / 255.0
        m += [row[0] * k, row[1] * k, row[2] * k, c0[i] + row[3] * k]
    return tuple(m)


_HELV = None


def helv():
    global _HELV
    if _HELV is None:
        _HELV = fitz.Font("helv")
    return _HELV


def img_cost(img):
    return img.width() * img.height() * IMG_COST


def overlap(a, b):
    i = fitz.Rect(a) & b
    if i.is_empty:
        return False
    return i.width * i.height > 0.4 * min(a.width * a.height, b.width * b.height)


def hex_rgb(h):
    return tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))


def seg_dist(p, a, b):
    """Distance from point p to the segment a-b."""
    dx, dy = b.x - a.x, b.y - a.y
    ll = dx * dx + dy * dy
    t = 0.0 if ll == 0 else max(0.0, min(1.0, ((p.x - a.x) * dx + (p.y - a.y) * dy) / ll))
    return ((p.x - a.x - t * dx) ** 2 + (p.y - a.y - t * dy) ** 2) ** 0.5


def oriented_quad(r, dx, dy):
    """Quad for rectangle r whose 'bottom' edge (where MuPDF draws an underline) is under
    the text for writing direction (dx, dy) - e.g. upside-down text on 180-degree pages."""
    x0, y0, x1, y1 = r
    if abs(dx) >= abs(dy):
        if dx >= 0:          # left to right
            pts = (x0, y0), (x1, y0), (x0, y1), (x1, y1)
        else:                # upside down
            pts = (x1, y1), (x0, y1), (x1, y0), (x0, y0)
    elif dy >= 0:            # top to bottom
        pts = (x1, y0), (x1, y1), (x0, y0), (x0, y1)
    else:                    # bottom to top
        pts = (x0, y1), (x0, y0), (x1, y1), (x1, y0)
    return fitz.Quad(*pts)


def annot_recipe(a):
    """Everything needed to re-create a markup / ink annotation (used by undo and redo)."""
    kind = ANNOT_KINDS.get(a.type[0])
    if kind is None:
        return None
    v = a.vertices or []
    if kind == "ink":
        geo = [[(float(q[0]), float(q[1])) for q in s] for s in v]
    else:
        geo = [(float(q[0]), float(q[1])) for q in v]
    stroke = a.colors.get("stroke")
    return {"kind": kind, "geo": geo, "stroke": tuple(stroke) if stroke else None,
            "width": (a.border or {}).get("width"), "opacity": a.opacity}


class Tooltip:
    def __init__(self, widget, text, app):
        self.widget, self.text, self.app = widget, text, app
        self.tip = self.job = None
        widget.bind("<Enter>", self._enter, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _enter(self, e=None):
        self._hide()
        self.job = self.widget.after(600, self._show)

    def _hide(self, e=None):
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.tip:
            self.tip.destroy()
            self.tip = None

    def _show(self):
        self.job = None
        if not self.text:
            return
        p, S = self.app.pal, self.app.S
        self.tip = t = tk.Toplevel(self.widget)
        t.wm_overrideredirect(True)
        t.attributes("-topmost", True)
        tk.Label(t, text=self.text, font=self.app.f_small, bg=p["surface"], fg=p["text"],
                 padx=int(8 * S), pady=int(4 * S), highlightthickness=1,
                 highlightbackground=p["border"]).pack()
        t.update_idletasks()
        w = self.widget
        x = w.winfo_rootx() + w.winfo_width() // 2 - t.winfo_width() // 2
        y = w.winfo_rooty() + w.winfo_height() + int(4 * S)
        t.geometry(f"+{max(0, x)}+{y}")


class IconButton(tk.Label):
    """Flat, theme-aware button (icon glyph or short text) with hover / pressed states."""

    def __init__(self, master, app, text, command, tip=None, font=None, bg="bar",
                 accent=False, padx=7, pady=4):
        super().__init__(master, text=text, font=font or app.f_icon, bd=0,
                         padx=int(padx * app.S), pady=int(pady * app.S))
        self.app, self.command, self.bgkey, self.accent = app, command, bg, accent
        self.enabled = True
        self.active = self.hover = self.pressed = False
        self.bind("<Enter>", self._enter, add="+")
        self.bind("<Leave>", self._leave, add="+")
        self.bind("<ButtonPress-1>", self._press, add="+")
        self.bind("<ButtonRelease-1>", self._release, add="+")
        self.tip = Tooltip(self, tip, app) if tip else None
        app.themed.append(self.retheme)
        self.retheme()

    def retheme(self):
        p = self.app.pal
        if self.accent:
            bg = p["accent_hover"] if self.hover and self.enabled else p["accent"]
            fg = p["accent_text"]
        elif not self.enabled:
            bg, fg = p[self.bgkey], p["dis"]
        elif self.pressed:
            bg, fg = p["press"], p["text"]
        elif self.active:
            bg, fg = p["sel"], p["accent"]
        elif self.hover:
            bg, fg = p["hover"], p["text"]
        else:
            bg, fg = p[self.bgkey], p["text"]
        self.configure(bg=bg, fg=fg)

    def _enter(self, e):
        self.hover = True
        self.retheme()

    def _leave(self, e):
        self.hover = self.pressed = False
        self.retheme()

    def _press(self, e):
        if self.enabled:
            self.pressed = True
            self.retheme()

    def _release(self, e):
        fire = (self.pressed and self.enabled and 0 <= e.x < self.winfo_width()
                and 0 <= e.y < self.winfo_height())
        self.pressed = False
        self.retheme()
        if fire:
            self.command()

    def set_enabled(self, on):
        if self.enabled != on:
            self.enabled = on
            self.retheme()

    def set_active(self, on):
        if self.active != on:
            self.active = on
            self.retheme()


class ToolButton(tk.Frame):
    """Flat toggle button with an icon and a label (used for the annotation tools)."""

    def __init__(self, master, app, icon, text, command, tip=None):
        super().__init__(master, bd=0, highlightthickness=0)
        S = app.S
        self.app, self.command = app, command
        self.enabled = True
        self.active = self.hover = self.pressed = False
        self.icon = tk.Label(self, text=icon, bd=0, padx=int(6 * S), pady=int(6 * S),
                             font=app.f_icon_s if app.icon_family else app.f_ui)
        self.text = tk.Label(self, text=text, font=app.f_ui, bd=0, padx=int(6 * S), pady=int(6 * S))
        self.icon.pack(side="left")
        self.text.pack(side="left")
        for w in (self.icon, self.text):
            w.bind("<Enter>", self._enter, add="+")
            w.bind("<Leave>", lambda e: self.after_idle(self._sync), add="+")
            w.bind("<ButtonPress-1>", self._press, add="+")
            w.bind("<ButtonRelease-1>", self._release, add="+")
            if tip:
                Tooltip(w, tip, app)
        app.themed.append(self.retheme)
        self.retheme()

    def _inside(self):
        try:
            w = self.winfo_containing(*self.winfo_pointerxy())
        except (KeyError, tk.TclError):
            return False
        return w in (self, self.icon, self.text)

    def _sync(self):
        inside = self._inside()
        if inside != self.hover:
            self.hover = inside
            if not inside:
                self.pressed = False
            self.retheme()

    def _enter(self, e):
        self.hover = True
        self.retheme()

    def _press(self, e):
        if self.enabled:
            self.pressed = True
            self.retheme()

    def _release(self, e):
        fire = self.pressed and self.enabled and self._inside()
        self.pressed = False
        self.retheme()
        if fire:
            self.command()

    def retheme(self):
        p = self.app.pal
        if self.active:
            bg, fg, ic = p["sel"], p["text"], p["accent"]
        elif self.pressed:
            bg, fg, ic = p["press"], p["text"], p["text"]
        elif self.hover:
            bg, fg, ic = p["hover"], p["text"], p["text"]
        else:
            bg, fg, ic = p["bar"], p["text"], p["text"]
        if not self.enabled:
            fg = ic = p["dis"]
        for w in (self, self.icon, self.text):
            w.configure(bg=bg)
        self.icon.configure(fg=ic)
        self.text.configure(fg=fg)

    def set_active(self, on):
        if self.active != on:
            self.active = on
            self.retheme()

    def set_compact(self, on):
        """Icon only (narrow windows) or icon + label."""
        if on and self.text.winfo_manager():
            self.text.pack_forget()
        elif not on and not self.text.winfo_manager():
            self.text.pack(side="left")


# ================================================================== viewer
class Viewer:
    # ------------------------------------------------------------------ setup
    def __init__(self, root, path=None):
        self.root = root
        ppi = root.winfo_fpixels("1i")
        self.dpi = ppi / 72.0                 # screen pixels per PDF point at 100 %
        self.S = ppi / 96.0                   # UI scale factor
        self.state = self._load_state()
        mode = self.state.get("mode")
        self.mode = mode if mode in MODES else ("dark_ui" if windows_dark() else "light")
        self.pal = PALETTES[MODES[self.mode]["ui"]]
        self.themed, self.menus = [], []

        self.doc = self.path = self.password = None
        self.dirty = False
        self.base, self.prm = [], {}
        self.tops, self.sizes, self.total, self.width, self.content_w = [], [], 1, 1, 1
        self.zoom, self.rot, self.fit = 1.0, 0, "width"
        self.M = fitz.Matrix(1, 1)
        self.iM = ~self.M
        self.cur, self.vis = 0, (0, -1)
        self.gap = max(8, int(GAP * self.S))
        self.cache, self.cache_bytes = OrderedDict(), 0     # tile key -> (image, x, y)
        self.dlists = OrderedDict()                          # page -> MuPDF display list
        self.words, self.links, self.history = OrderedDict(), {}, []
        self.anchor = self.sel = self.press = None
        self.dragged = False
        self.hits, self.hit_pages, self.hit_i = [], {}, -1
        self.last_q, self.search_job, self.scanning = "", 0, False
        self._redraw_pending = False
        self._cursor = ""
        self._scroll_target, self._scroll_anim = 0.0, None
        self.flash_msg, self._flash_job = "", None
        self.focus_mode, self.focus_hint_until = False, 0

        self.side_on = False                                  # sidebar currently shown
        self.side_pref = bool(self.state.get("side", True))   # user wants it (when a PDF is open)
        self.tab = self.state.get("tab") if self.state.get("tab") in ("pages", "outline") else "pages"
        self.side_w = int(self.state.get("side_w") or 200 * self.S)
        self.thumb_w = int(140 * self.S)
        self.t_lab = int(24 * self.S)
        self.t_tops, self.t_sizes, self.t_total = [], [], 1
        self.t_vis, self.t_hover = (0, -1), None
        self.tcache, self.tcache_bytes = OrderedDict(), 0
        self._t_pending, self._t_job, self._t_resize_job = False, None, None
        self.toc_pages = {}

        self.ocr_proc, self.ocr_job, self.ocr_q, self.ocr_stats = None, 0, None, {}
        self.info_on = False

        # Dark / Night: show highlights in their real colours (True) or flipped with the page
        self.bright_hl = bool(self.state.get("bright_hl", True))
        self.tool = "select"
        saved = self.state.get("tool_colors") or {}
        self.tool_colors = {k: saved[k] if isinstance(saved.get(k), str) else pal[0]
                            for k, pal in TOOL_PALETTES.items()}
        try:
            self.pen_width = float(self.state.get("pen_width") or 2.0)
        except (TypeError, ValueError):
            self.pen_width = 2.0
        self.ann_on = False
        self._stale, self._stale_job, self._tile_items = set(), None, {}
        self._last_yview = None
        self._tier = None                     # toolbar width tier (see _responsive)
        self.undo_stack, self.redo_stack = [], []
        self.stroke = self.erase_step = self._erase_hover = None

        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w, h = min(int(1220 * self.S), int(sw * .9)), min(int(860 * self.S), int(sh * .86))
        root.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        root.minsize(int(800 * self.S), int(480 * self.S))
        root.title(APP)
        try:
            self._icons = [tk.PhotoImage(data=logo_png(s)) for s in (64, 48, 32, 16)]
            root.iconphoto(True, *self._icons)
        except Exception:
            pass

        self._fonts()
        self._style()
        self._build_ui()
        self._build_menus()
        self._bind_keys()
        self.apply_theme()
        self._set_doc_controls(False)
        self.mode_lbl.config(text=MODES[self.mode]["short"])
        self._apply_side()
        root.bind("<Configure>", self._responsive, add="+")
        self._tick_ram()
        root.protocol("WM_DELETE_WINDOW", self.quit)
        if path:
            root.after(80, lambda: self.open(path))

    def _load_state(self):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                s = json.load(f)
            if not isinstance(s, dict):
                s = {}
        except Exception:
            s = {}
        s.setdefault("recent", [])
        s.setdefault("files", {})
        return s

    def _save_state(self):
        try:
            if self.doc and self.path:
                files = self.state["files"]
                files.pop(self.path, None)
                files[self.path] = {"page": self.cur, "zoom": self.zoom, "rot": self.rot,
                                    "fit": self.fit}
                for k in list(files)[:-60]:
                    del files[k]
            self.state["mode"] = self.mode
            self.state["tab"] = self.tab
            self.state["tool_colors"] = self.tool_colors
            self.state["bright_hl"] = self.bright_hl
            self.state["pen_width"] = self.pen_width
            self.state["side"] = self.side_pref
            if self.side_on:
                self.state["side_w"] = max(self.side.winfo_width(), int(130 * self.S))
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            tmp = STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state, f)
            os.replace(tmp, STATE_FILE)
        except Exception:
            pass

    # ------------------------------------------------------------ look & feel
    def _fonts(self):
        fams = set(tkfont.families(self.root))

        def pick(*names):
            return next((n for n in names if n in fams), None)

        ui = pick("Segoe UI Variable Text", "Segoe UI", "Helvetica", "Arial") or "TkDefaultFont"
        semi = pick("Segoe UI Variable Text Semibold", "Segoe UI Semibold")
        disp = pick("Segoe UI Variable Display Semib", "Segoe UI Semibold")
        self.icon_family = pick("Segoe Fluent Icons", "Segoe MDL2 Assets")

        def F(fam, size, bold=False):
            return tkfont.Font(root=self.root, family=fam, size=size,
                               weight="bold" if bold else "normal")

        self.f_ui = F(ui, 10)
        self.f_small = F(ui, 9)
        self.f_bold = F(semi, 10) if semi else F(ui, 10, True)
        self.f_title = F(disp, 18) if disp else F(ui, 18, True)
        ic = self.icon_family or ui
        self.f_icon = F(ic, 12)
        self.f_icon_s = F(ic, 10)
        self.f_icon_xl = F(ic, 44)

    def icon(self, name):
        return ICONS[name] if self.icon_family else ICON_TEXT[name]

    def _style(self):
        st = self.style = ttk.Style(self.root)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        for o, sticky in (("Vertical", "ns"), ("Horizontal", "ew")):
            for pre in ("Main", "Side"):
                st.layout(f"{pre}.{o}.TScrollbar", [
                    (f"{o}.Scrollbar.trough", {"sticky": sticky, "children": [
                        (f"{o}.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
        st.layout("Side.Treeview", [("Side.Treeview.treearea", {"sticky": "nswe"})])
        st.layout("Treeview.Item", [("Treeitem.padding", {"sticky": "nswe", "children": [
            ("Treeitem.indicator", {"side": "left", "sticky": ""}),
            ("Treeitem.image", {"side": "left", "sticky": ""}),
            ("Treeitem.text", {"side": "left", "sticky": ""})]})])

    def _restyle(self):
        p, st, S = self.pal, self.style, self.S
        for pre, trough in (("Main", p["canvas"]), ("Side", p["side"])):
            for o in ("Vertical", "Horizontal"):
                name = f"{pre}.{o}.TScrollbar"
                st.configure(name, troughcolor=trough, background=p["scroll"],
                             bordercolor=trough, lightcolor=p["scroll"], darkcolor=p["scroll"],
                             arrowcolor=p["scroll"], gripcount=0, relief="flat", borderwidth=0,
                             arrowsize=int(10 * S), width=int(10 * S))
                hov = [("pressed", p["scroll_hover"]), ("active", p["scroll_hover"])]
                st.map(name, background=hov, lightcolor=hov, darkcolor=hov)
        st.configure("Side.Treeview", background=p["side"], fieldbackground=p["side"],
                     foreground=p["text"], borderwidth=0, relief="flat",
                     rowheight=int(28 * S), font=self.f_ui, indent=int(16 * S))
        st.map("Side.Treeview", background=[("selected", p["sel"])],
               foreground=[("selected", p["text"])])

    def _reg(self, widget, **opts):
        """Register a widget's colour options (palette keys) so themes can be switched."""
        def fn():
            widget.configure(**{k: self.pal[v] for k, v in opts.items()})
        self.themed.append(fn)
        fn()
        return widget

    def _sep(self, parent, side="left"):
        f = tk.Frame(parent, width=1, height=int(22 * self.S))
        self._reg(f, bg="border")
        f.pack(side=side, padx=int(6 * self.S))
        return f

    def _responsive(self, e=None):
        """Fit the toolbars to the window width: shorter search box, icon-only tools and
        fewer buttons on narrow windows (anything hidden is still in the ... menu)."""
        if e is not None and e.widget is not self.root:
            return
        W = self.root.winfo_width() / self.S
        tier = 0 if W >= 1200 else 1 if W >= 1060 else 2 if W >= 940 else 3
        if tier == self._tier:
            return
        self._tier = tier
        self.q_entry.config(width=(22, 14, 10, 8)[tier])
        if tier >= 2:
            for b in (self.b_print, self.b_fitp, self.b_rot):
                b.pack_forget()
        elif not self.b_rot.winfo_manager():
            self.b_rot.pack(side="left", padx=1)
            self.b_fitp.pack(side="left", padx=1, before=self.b_rot)
            self.b_print.pack(side="left", padx=1, after=self.b_save)
        if tier >= 3:
            for w in (self.b_ocr, self.b_focus, self.q_count, self.b_qprev, self.b_qnext):
                w.pack_forget()
        elif not self.b_focus.winfo_manager():
            self.b_focus.pack(side="right", padx=1, after=self.b_more)
            self.b_ocr.pack(side="right", padx=1, after=self.sep_r1)
            self.q_count.pack(side="left", after=self.q_entry)
            self.b_qprev.pack(side="left", after=self.q_count)
            self.b_qnext.pack(side="left", padx=(0, int(3 * self.S)), after=self.b_qprev)
        for b in self.tool_btns.values():
            b.set_compact(tier >= 2)
        self._build_swatches()

    def apply_theme(self):
        self.pal = PALETTES[MODES[self.mode]["ui"]]
        alive = []
        for fn in self.themed:
            try:
                fn()
                alive.append(fn)
            except tk.TclError:
                pass                     # widget no longer exists
        self.themed = alive
        self._restyle()
        kw = self._menu_kw()
        for m in self.menus:
            try:
                m.configure(**kw)
            except tk.TclError:
                pass
        self._titlebar()
        self._schedule_redraw()
        self._schedule_thumbs()

    def _titlebar(self):
        """Colour the Windows title bar to match the app (dark mode / Windows 11 colours)."""
        if sys.platform != "win32":
            return
        try:
            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            if not hwnd:
                return
            dwm = ctypes.windll.dwmapi

            def put(attr, value):
                v = ctypes.c_int(value)
                dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))

            def cref(h):
                return int(h[5:7] + h[3:5] + h[1:3], 16)

            put(20, 1 if MODES[self.mode]["ui"] in ("dark", "night") else 0)
            put(35, cref(self.pal["bar"]))       # caption colour (Windows 11)
            put(36, cref(self.pal["text"]))      # caption text colour
            put(34, cref(self.pal["border"]))    # window border colour
            ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x37)
        except Exception:
            pass

    def _menu_kw(self):
        p = self.pal
        return dict(bg=p["surface"], fg=p["text"], activebackground=p["sel"],
                    activeforeground=p["text"], disabledforeground=p["dis"],
                    selectcolor=p["accent"], font=self.f_ui, bd=0, relief="flat",
                    activeborderwidth=0)

    def _menu(self):
        m = tk.Menu(self.root, tearoff=0)
        m.configure(**self._menu_kw())
        self.menus.append(m)
        return m

    # ----------------------------------------------------------------- layout
    def _build_ui(self):
        r, S = self.root, self.S
        self._reg(r, bg="bg")

        # ---- toolbar
        tb = self.toolbar = tk.Frame(r)
        self._reg(tb, bg="bar")
        tb.pack(side="top", fill="x")
        self.tb_line = tk.Frame(r, height=1)
        self._reg(self.tb_line, bg="border")
        self.tb_line.pack(side="top", fill="x")
        left, right = tk.Frame(tb), tk.Frame(tb)
        self._reg(left, bg="bar")
        self._reg(right, bg="bar")
        right.pack(side="right", padx=int(6 * S), pady=int(5 * S))
        left.pack(side="left", padx=int(6 * S), pady=int(5 * S))

        def B(parent, icon, cmd, tip, side="left", **kw):
            b = IconButton(parent, self, self.icon(icon), cmd, tip, **kw)
            b.pack(side=side, padx=1)
            return b

        self.b_side = B(left, "menu", self.toggle_side, "Sidebar: pages and outline (F4)")
        self._sep(left)
        self.b_open = B(left, "open", self.ask_open, "Open (Ctrl+O)")
        self.b_save = B(left, "save", self.save, "Save (Ctrl+S)")
        self.b_print = B(left, "print", self.print_doc, "Print (Ctrl+P)")
        self._sep(left)
        self.b_prev = B(left, "up", lambda: self.goto(self.cur - 1), "Previous page")
        pf = tk.Frame(left, highlightthickness=1, bd=0)
        self._reg(pf, bg="surface", highlightbackground="border", highlightcolor="border")
        pf.pack(side="left", padx=(int(4 * S), int(4 * S)))
        self.page_var = tk.StringVar()
        self.page_entry = tk.Entry(pf, textvariable=self.page_var, width=4, justify="center",
                                   relief="flat", bd=0, font=self.f_ui)
        self._reg(self.page_entry, bg="surface", fg="text", insertbackground="text",
                  disabledbackground="surface", disabledforeground="dis",
                  selectbackground="accent", selectforeground="accent_text")
        self.page_entry.pack(ipady=int(3 * S), padx=int(4 * S))
        self.page_entry.bind("<Return>", self._page_entered)
        self.page_entry.bind("<Escape>", lambda e: self.canvas.focus_set())
        self.page_total = tk.Label(left, text="/ 0", font=self.f_ui)
        self._reg(self.page_total, bg="bar", fg="sub")
        self.page_total.pack(side="left", padx=(0, int(4 * S)))
        self.b_next = B(left, "down", lambda: self.goto(self.cur + 1), "Next page")
        self._sep(left)
        self.b_zout = B(left, "zoom_out", lambda: self.zoom_step(-1), "Zoom out (Ctrl+-)")
        self.b_zoom = IconButton(left, self, "100%  ▾", self._zoom_popup, "Zoom level",
                                 font=self.f_ui, padx=8)
        self.b_zoom.pack(side="left", padx=1)
        self.b_zin = B(left, "zoom_in", lambda: self.zoom_step(1), "Zoom in (Ctrl++)")
        self.b_fitw = B(left, "fit_width", lambda: self.set_fit("width"), "Fit width (Ctrl+0)")
        self.b_fitp = B(left, "fit_page", lambda: self.set_fit("page"), "Fit page (Ctrl+9)")
        self.b_rot = B(left, "rotate", self.rotate, "Rotate view (R)")

        self.b_more = B(right, "more", self._more_popup, "More options", side="right")
        self.b_focus = B(right, "focus", self.toggle_focus, "Focus mode (F11)", side="right")
        self.b_mode = B(right, "mode", self._mode_popup,
                        "Reading mode: light, sepia, eye care, dark, night (D)", side="right")
        self.sep_r1 = self._sep(right, side="right")
        self.b_ocr = B(right, "ocr", self._ocr_button,
                       "Recognize text in scanned pages (Ctrl+R)", side="right")
        self.b_ann = B(right, "annotate", self.toggle_annotate,
                       "Annotate: highlight, underline, strikethrough, pen, eraser", side="right")
        self._sep(right, side="right")

        sb = self.search_box = tk.Frame(right, highlightthickness=1, bd=0)
        self._reg(sb, bg="surface", highlightbackground="border", highlightcolor="border")
        sb.pack(side="right", padx=int(4 * S))
        ic = tk.Label(sb, text=self.icon("search"), font=self.f_icon_s)
        self._reg(ic, bg="surface", fg="sub")
        ic.pack(side="left", padx=(int(8 * S), int(2 * S)))
        self.q_var = tk.StringVar()
        self.q_entry = tk.Entry(sb, textvariable=self.q_var, width=20, relief="flat", bd=0,
                                font=self.f_ui)
        self._reg(self.q_entry, bg="surface", fg="text", insertbackground="text",
                  disabledbackground="surface", disabledforeground="dis",
                  selectbackground="accent", selectforeground="accent_text")
        self.q_entry.pack(side="left", ipady=int(4 * S), padx=int(4 * S))
        self.q_ph = tk.Label(sb, text="Search", font=self.f_ui, cursor="xterm")
        self._reg(self.q_ph, bg="surface", fg="sub")
        self.q_ph.bind("<Button-1>", lambda e: self.focus_search())
        self.q_count = tk.Label(sb, text="", font=self.f_small, width=7, anchor="e")
        self._reg(self.q_count, bg="surface", fg="sub")
        self.q_count.pack(side="left")
        self.b_qprev = IconButton(sb, self, self.icon("up"), lambda: self.find(-1),
                                  "Previous match (Shift+F3)", font=self.f_icon_s,
                                  bg="surface", padx=6, pady=3)
        self.b_qprev.pack(side="left")
        self.b_qnext = IconButton(sb, self, self.icon("down"), lambda: self.find(1),
                                  "Next match (Enter / F3)", font=self.f_icon_s,
                                  bg="surface", padx=6, pady=3)
        self.b_qnext.pack(side="left", padx=(0, int(3 * S)))
        self.q_entry.bind("<Return>", lambda e: self.find(1))
        self.q_entry.bind("<Shift-Return>", lambda e: self.find(-1))
        self.q_entry.bind("<Escape>", lambda e: (self.q_var.set(""), self.canvas.focus_set()))
        self.q_entry.bind("<FocusIn>", lambda e: (sb.configure(highlightbackground=self.pal["accent"]),
                                                  self._placeholder()))
        self.q_entry.bind("<FocusOut>", lambda e: (sb.configure(highlightbackground=self.pal["border"]),
                                                   self._placeholder()))
        self.q_var.trace_add("write", lambda *a: self._q_changed())
        self._placeholder()

        self._build_annot_panel()

        # ---- info bar (shown on demand below the toolbar)
        self.info = tk.Frame(r)
        self._reg(self.info, bg="info")
        self.info_icon = tk.Label(self.info, text=self.icon("info"), font=self.f_icon_s)
        self._reg(self.info_icon, bg="info", fg="accent")
        self.info_icon.pack(side="left", padx=(int(14 * S), int(8 * S)), pady=int(7 * S))
        self.info_close = IconButton(self.info, self, self.icon("close"), self.hide_info,
                                     "Dismiss", font=self.f_icon_s, bg="info", padx=8, pady=4)
        self.info_close.pack(side="right", padx=int(8 * S))
        self.info_actions = tk.Frame(self.info)
        self._reg(self.info_actions, bg="info")
        self.info_actions.pack(side="right")
        self.info_msg = tk.Label(self.info, text="", font=self.f_ui, anchor="w", justify="left")
        self._reg(self.info_msg, bg="info", fg="text")
        self.info_msg.pack(side="left", fill="x", expand=True)
        self.info_line = tk.Frame(r, height=1)
        self._reg(self.info_line, bg="border")

        # ---- status bar
        self.statusbar = tk.Frame(r)
        self._reg(self.statusbar, bg="bar")
        self.statusbar.pack(side="bottom", fill="x")
        self.sb_line = tk.Frame(r, height=1)
        self._reg(self.sb_line, bg="border")
        self.sb_line.pack(side="bottom", fill="x")
        self.status = tk.Label(self.statusbar, text="", font=self.f_small, anchor="w")
        self._reg(self.status, bg="bar", fg="sub")
        self.status.pack(side="left", padx=int(12 * S), pady=int(3 * S))
        self.ram = tk.Label(self.statusbar, text="", font=self.f_small)
        self._reg(self.ram, bg="bar", fg="sub")
        self.ram.pack(side="right", padx=(int(4 * S), int(12 * S)))
        self.mode_lbl = tk.Label(self.statusbar, text="", font=self.f_small, cursor="hand2")
        self._reg(self.mode_lbl, bg="bar", fg="sub")
        self.mode_lbl.pack(side="right", padx=int(10 * S))
        self.mode_lbl.bind("<Button-1>", lambda e: self._mode_popup(self.mode_lbl))

        # ---- body: sidebar | pages
        self.body = tk.PanedWindow(r, orient="horizontal", bd=0, sashwidth=max(3, int(4 * S)),
                                   sashrelief="flat", showhandle=False, opaqueresize=True)
        self._reg(self.body, bg="side")
        self.body.pack(side="top", fill="both", expand=True)

        self.side = tk.Frame(self.body)
        self._reg(self.side, bg="side")
        hdr = tk.Frame(self.side)
        self._reg(hdr, bg="side")
        hdr.pack(side="top", fill="x", padx=int(8 * S), pady=(int(6 * S), 0))
        self.tab_widgets = {}
        for key, label in (("pages", "Pages"), ("outline", "Outline")):
            f = tk.Frame(hdr)
            self._reg(f, bg="side")
            f.pack(side="left", padx=(0, int(2 * S)))
            lab = tk.Label(f, text=label, font=self.f_bold, padx=int(10 * S), pady=int(5 * S),
                           cursor="hand2")
            lab.pack()
            und = tk.Frame(f, height=max(2, int(2 * S)))
            und.pack(fill="x", padx=int(10 * S))
            lab.bind("<Button-1>", lambda e, k=key: self.set_tab(k))
            self.tab_widgets[key] = (lab, und)
        self.themed.append(self._retheme_tabs)
        hl = tk.Frame(self.side, height=1)
        self._reg(hl, bg="border")
        hl.pack(side="top", fill="x")

        self.thumb_frame = tk.Frame(self.side)
        self._reg(self.thumb_frame, bg="side")
        self.tcanvas = tk.Canvas(self.thumb_frame, highlightthickness=0, bd=0, takefocus=0)
        self._reg(self.tcanvas, bg="side")
        self.tvsb = ttk.Scrollbar(self.thumb_frame, orient="vertical", command=self.tcanvas.yview,
                                  style="Side.Vertical.TScrollbar")
        self.tcanvas.configure(yscrollcommand=self._on_tscroll)
        self.tvsb.pack(side="right", fill="y")
        self.tcanvas.pack(side="left", fill="both", expand=True)
        self.tcanvas.bind("<Configure>", self._t_configure)
        self.tcanvas.bind("<MouseWheel>", self._t_wheel)
        self.tcanvas.bind("<Motion>", self._t_motion)
        self.tcanvas.bind("<Leave>", lambda e: self._t_set_hover(None))
        self.tcanvas.bind("<ButtonRelease-1>", self._t_click)

        self.outline_frame = tk.Frame(self.side)
        self._reg(self.outline_frame, bg="side")
        self.tree = ttk.Treeview(self.outline_frame, show="tree", selectmode="browse",
                                 style="Side.Treeview")
        osb = ttk.Scrollbar(self.outline_frame, orient="vertical", command=self.tree.yview,
                            style="Side.Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=osb.set)
        osb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True, padx=(int(4 * S), 0),
                       pady=(int(4 * S), 0))
        self.tree.bind("<ButtonRelease-1>", self._outline_click)
        self.tree.bind("<Return>", self._outline_click)
        self.no_outline = tk.Label(self.outline_frame, text="This document has no outline.",
                                   font=self.f_small)
        self._reg(self.no_outline, bg="side", fg="sub")

        self.main = tk.Frame(self.body)
        self._reg(self.main, bg="canvas")
        self.main_line = tk.Frame(self.main, width=1)
        self._reg(self.main_line, bg="border")
        self.canvas = tk.Canvas(self.main, highlightthickness=0, bd=0, takefocus=1)
        self._reg(self.canvas, bg="canvas")
        self.vsb = ttk.Scrollbar(self.main, orient="vertical", command=self.canvas.yview,
                                 style="Main.Vertical.TScrollbar")
        self.hsb = ttk.Scrollbar(self.main, orient="horizontal", command=self.canvas.xview,
                                 style="Main.Horizontal.TScrollbar")
        self.hsb_on = False
        self.canvas.configure(yscrollcommand=self._on_yscroll, xscrollcommand=self._on_xscroll)
        self.vsb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body.add(self.main, stretch="always")

        c = self.canvas
        c.bind("<Configure>", self._on_configure)
        c.bind("<MouseWheel>", self._on_wheel)
        c.bind("<Control-MouseWheel>", self._on_ctrl_wheel)
        c.bind("<Shift-MouseWheel>", lambda e: self._hscroll_by(-e.delta / 120 * 80 * self.S))
        c.bind("<ButtonPress-1>", self._on_press)
        c.bind("<B1-Motion>", self._on_drag)
        c.bind("<ButtonRelease-1>", self._on_release)
        c.bind("<Double-Button-1>", self._on_double)
        c.bind("<Motion>", self._on_motion)
        c.bind("<ButtonPress-2>", lambda e: c.scan_mark(e.x, e.y))
        c.bind("<B2-Motion>", lambda e: (c.scan_dragto(e.x, e.y, gain=1), self._schedule_redraw()))
        c.bind("<Button-3>", self._context_menu)
        step = int(48 * S)
        for k, fn in {
            "<Up>": lambda e: self._scroll_by(-step),
            "<Down>": lambda e: self._scroll_by(step),
            "<Left>": lambda e: self._hscroll_by(-step),
            "<Right>": lambda e: self._hscroll_by(step),
            "<Prior>": lambda e: self._scroll_by(-c.winfo_height() * .9),
            "<Next>": lambda e: self._scroll_by(c.winfo_height() * .9),
            "<space>": lambda e: self._scroll_by(c.winfo_height() * .9),
            "<Shift-space>": lambda e: self._scroll_by(-c.winfo_height() * .9),
            "<Home>": lambda e: self.goto(0),
            "<End>": lambda e: self.goto(len(self.base) - 1),
            "<r>": lambda e: self.rotate(),
            "<d>": lambda e: self.cycle_mode(1),
            "<D>": lambda e: self.cycle_mode(-1),
            "<Escape>": lambda e: self._escape(),
        }.items():
            c.bind(k, fn)
        for k, tool in TOOL_KEYS.items():
            c.bind(f"<{k}>", lambda e, t=tool: self.set_tool(t))

    def _build_annot_panel(self):
        """Second toolbar row with the annotation tools, colours, undo / redo."""
        r, S = self.root, self.S
        self.ann = tk.Frame(r)
        self._reg(self.ann, bg="bar")
        self.ann_line = tk.Frame(r, height=1)
        self._reg(self.ann_line, bg="border")
        left, right = tk.Frame(self.ann), tk.Frame(self.ann)
        self._reg(left, bg="bar")
        self._reg(right, bg="bar")
        right.pack(side="right", padx=int(6 * S), pady=int(4 * S))
        left.pack(side="left", padx=int(6 * S), pady=int(4 * S))
        self.tool_btns = {}
        for key, t in TOOLS.items():
            b = ToolButton(left, self, self.icon(t["icon"]), t["label"],
                           lambda k=key: self.set_tool(k), t["tip"])
            b.pack(side="left", padx=1)
            self.tool_btns[key] = b
        self.tool_btns["select"].set_active(True)
        self._sep(left)
        self.swatch_frame = tk.Frame(left)
        self._reg(self.swatch_frame, bg="bar")
        self.swatch_frame.pack(side="left")
        self.themed.append(self._build_swatches)
        done = ToolButton(right, self, self.icon("done"), "Done", self.toggle_annotate,
                          "Close the annotation tools")
        done.pack(side="right", padx=(int(4 * S), 0))
        self._sep(right, side="right")
        self.b_redo = IconButton(right, self, self.icon("redo"), self.redo, "Redo (Ctrl+Y)")
        self.b_redo.pack(side="right", padx=1)
        self.b_undo = IconButton(right, self, self.icon("undo"), self.undo, "Undo (Ctrl+Z)")
        self.b_undo.pack(side="right", padx=1)
        self._update_undo_buttons()

    def _build_menus(self):
        self.v_mode = tk.StringVar(value=self.mode)
        self.v_side = tk.BooleanVar(value=False)
        self.v_focus = tk.BooleanVar(value=False)
        self.v_ann = tk.BooleanVar(value=False)
        self.v_bright = tk.BooleanVar(value=self.bright_hl)

        self.mode_menu = self._menu()
        self._fill_mode_menu(self.mode_menu)

        zm = self.zoom_menu = self._menu()
        for z in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0):
            zm.add_command(label=f"{int(z * 100)}%", command=lambda z=z: self.set_zoom(z))
        zm.add_separator()
        zm.add_command(label="Fit width", accelerator="Ctrl+0", command=lambda: self.set_fit("width"))
        zm.add_command(label="Fit page", accelerator="Ctrl+9", command=lambda: self.set_fit("page"))
        zm.add_command(label="Actual size", accelerator="Ctrl+1", command=lambda: self.set_zoom(1.0))

        m = self.more_menu = self._menu()
        m.add_command(label="Open...", accelerator="Ctrl+O", command=self.ask_open)
        self.recent_menu = self._menu()
        self.recent_menu.configure(postcommand=self._fill_recent)
        m.add_cascade(label="Open recent", menu=self.recent_menu)
        m.add_command(label="New window", accelerator="Ctrl+N", command=self.new_window)
        m.add_command(label="Close document", accelerator="Ctrl+W", command=self.close_document)
        m.add_separator()
        m.add_command(label="Save", accelerator="Ctrl+S", command=self.save)
        m.add_command(label="Save as...", accelerator="Ctrl+Shift+S", command=self.save_as)
        m.add_command(label="Print...", accelerator="Ctrl+P", command=self.print_doc)
        m.add_separator()
        m.add_command(label="Undo", accelerator="Ctrl+Z", command=self.undo)
        m.add_command(label="Redo", accelerator="Ctrl+Y", command=self.redo)
        m.add_checkbutton(label="Annotation tools", variable=self.v_ann,
                          command=self.toggle_annotate)
        m.add_separator()
        tm = self._menu()
        tm.add_command(label="Find", accelerator="Ctrl+F", command=self.focus_search)
        tm.add_command(label="Copy", accelerator="Ctrl+C", command=self.copy)
        tm.add_command(label="Select all", accelerator="Ctrl+A", command=self.select_all)
        tm.add_separator()
        tm.add_command(label="Highlight", accelerator="Ctrl+H", command=lambda: self.annotate("highlight"))
        tm.add_command(label="Underline", command=lambda: self.annotate("underline"))
        tm.add_command(label="Strike out", command=lambda: self.annotate("strikeout"))
        m.add_cascade(label="Text", menu=tm)
        om = self._menu()
        om.add_command(label="All scanned pages", accelerator="Ctrl+R", command=self.ocr_start)
        om.add_command(label="Current page", command=lambda: self.ocr_start([self.cur]))
        om.add_command(label="Stop", command=self.ocr_stop)
        m.add_cascade(label="Recognize text (OCR)", menu=om)
        m.add_separator()
        vm = self._menu()
        self._fill_mode_menu(vm)
        m.add_cascade(label="Reading mode", menu=vm)
        m.add_checkbutton(label="Sidebar", accelerator="F4", variable=self.v_side,
                          command=lambda: self.set_side(self.v_side.get()))
        m.add_checkbutton(label="Focus mode", accelerator="F11", variable=self.v_focus,
                          command=lambda: self.set_focus(self.v_focus.get()))
        m.add_command(label="Rotate view", accelerator="R", command=self.rotate)
        m.add_command(label="Go to page...", accelerator="Ctrl+G", command=self.focus_page)
        m.add_command(label="Back", accelerator="Alt+Left", command=self.back)
        m.add_separator()
        m.add_command(label="Document properties", command=self.properties)
        m.add_command(label="Keyboard shortcuts", command=self.shortcuts)
        m.add_separator()
        m.add_command(label="Quit", accelerator="Ctrl+Q", command=self.quit)

        c = self.ctx = self._menu()
        c.add_command(label="Undo", accelerator="Ctrl+Z", command=self.undo)
        c.add_command(label="Redo", accelerator="Ctrl+Y", command=self.redo)
        c.add_separator()
        c.add_command(label="Copy", accelerator="Ctrl+C", command=self.copy)
        c.add_command(label="Highlight", accelerator="Ctrl+H", command=lambda: self.annotate("highlight"))
        c.add_command(label="Underline", command=lambda: self.annotate("underline"))
        c.add_command(label="Strike out", command=lambda: self.annotate("strikeout"))
        c.add_separator()
        c.add_command(label="Recognize text on this page", command=self._ocr_ctx_page)
        c.add_command(label="Delete annotation here", command=self.delete_annot_here)
        self._ctx_pos = (0, 0)

    def _fill_mode_menu(self, m):
        for key, md in MODES.items():
            m.add_radiobutton(label=md["label"], value=key, variable=self.v_mode,
                              command=lambda k=key: self.set_mode(k))
        m.add_separator()
        m.add_checkbutton(label="Real highlight colours in Dark / Night", variable=self.v_bright,
                          command=lambda: self.set_bright_hl(self.v_bright.get()))

    def set_bright_hl(self, on):
        """Dark / Night: real-colour highlighter bands with dark text (on), or highlights
        colour-flipped together with the page (off)."""
        self.bright_hl = bool(on)
        self.v_bright.set(self.bright_hl)
        self.state["bright_hl"] = self.bright_hl
        self._clear_page_cache()
        self._clear_thumbs()
        self._schedule_redraw()
        self._schedule_thumbs()
        self._flash("Highlights in Dark / Night: " +
                    ("real colours" if self.bright_hl else "flipped with the page"))

    def _islands_on(self):
        return self.bright_hl and MODES[self.mode]["invert"] and pil_image() is not None

    def _bind_keys(self):
        r = self.root

        def key(seqs, fn, in_entry=True):
            def cb(e, fn=fn):
                if not in_entry and isinstance(e.widget, tk.Entry):
                    return None
                fn()
                return "break"
            for s in seqs.split():
                r.bind(s, cb)

        key("<Control-o> <Control-O>", self.ask_open)
        key("<Control-s> <Control-S>", self.save)
        key("<Control-Shift-S> <Control-Shift-s>", self.save_as)
        key("<Control-p> <Control-P>", self.print_doc)
        key("<Control-n> <Control-N>", self.new_window)
        key("<Control-w> <Control-W>", self.close_document)
        key("<Control-q> <Control-Q>", self.quit)
        key("<Control-f> <Control-F>", self.focus_search)
        key("<Control-g> <Control-G>", self.focus_page)
        key("<F3>", lambda: self.find(1))
        key("<Shift-F3>", lambda: self.find(-1))
        key("<Control-c> <Control-C>", self.copy, in_entry=False)
        key("<Control-a> <Control-A>", self.select_all, in_entry=False)
        key("<Control-h> <Control-H>", lambda: self.annotate("highlight"), in_entry=False)
        key("<Control-plus> <Control-equal> <Control-KP_Add>", lambda: self.zoom_step(1))
        key("<Control-minus> <Control-KP_Subtract>", lambda: self.zoom_step(-1))
        key("<Control-0>", lambda: self.set_fit("width"))
        key("<Control-9>", lambda: self.set_fit("page"))
        key("<Control-1>", lambda: self.set_zoom(1.0))
        key("<Control-r> <Control-R>", self.ocr_start)
        key("<F4>", self.toggle_side)
        key("<F11>", self.toggle_focus)
        key("<Alt-Left>", self.back)
        key("<Control-z> <Control-Z>", self.undo, in_entry=False)
        key("<Control-y> <Control-Y> <Control-Shift-Z> <Control-Shift-z>", self.redo, in_entry=False)

    # --------------------------------------------------------------- popups
    def _popup(self, menu, widget):
        x = widget.winfo_rootx()
        y = widget.winfo_rooty() + widget.winfo_height() + int(2 * self.S)
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _zoom_popup(self):
        if self.doc:
            self._popup(self.zoom_menu, self.b_zoom)

    def _more_popup(self):
        self._popup(self.more_menu, self.b_more)

    def _mode_popup(self, widget=None):
        self.v_mode.set(self.mode)
        if widget is self.mode_lbl:
            x, y = widget.winfo_rootx(), widget.winfo_rooty()
            try:
                self.mode_menu.tk_popup(x, y - int(170 * self.S))
            finally:
                self.mode_menu.grab_release()
        else:
            self._popup(self.mode_menu, self.b_mode)

    def _context_menu(self, e):
        self._ctx_pos = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        if not self.doc:
            return
        try:
            self.ctx.tk_popup(e.x_root, e.y_root)
        finally:
            self.ctx.grab_release()

    def _placeholder(self):
        if not self.q_var.get() and self.root.focus_get() is not self.q_entry:
            self.q_ph.place(in_=self.q_entry, x=0, rely=0.5, anchor="w")
        else:
            self.q_ph.place_forget()

    # ---------------------------------------------------------- reading modes
    def set_mode(self, key):
        if key not in MODES:
            return
        old_ui = MODES[self.mode]["ui"]
        self.mode = key
        self.v_mode.set(key)
        self._clear_page_cache()
        self._clear_thumbs()
        if MODES[key]["ui"] != old_ui:
            self.apply_theme()
        else:
            self._schedule_redraw()
            self._schedule_thumbs()
        self.mode_lbl.config(text=MODES[key]["short"])
        self._flash(f"Reading mode: {MODES[key]['short']}")

    def cycle_mode(self, step=1):
        keys = list(MODES)
        self.set_mode(keys[(keys.index(self.mode) + step) % len(keys)])

    def _photo(self, pix, hl=None):
        """Rendered pixmap -> Tk image, coloured for the current reading mode. hl is the
        page's highlights rendered on their own (Dark / Night with real highlight colours):
        those areas keep their light-mode look - coloured band, dark text - slightly dimmed."""
        md = MODES[self.mode]
        Image = pil_image() if md["invert"] else None
        if Image:
            data = getattr(pix, "samples_mv", None) or pix.samples
            base = Image.frombuffer("RGB", (pix.width, pix.height), data, "raw", "RGB", pix.stride, 1)
            img = base.convert("RGB", smart_matrix(md["tint"]))
            if hl is not None and (hl.width, hl.height) == (pix.width, pix.height):
                hdata = getattr(hl, "samples_mv", None) or hl.samples
                h = Image.frombuffer("RGBa", (hl.width, hl.height), hdata, "raw", "RGBa",
                                     hl.stride, 1).convert("RGBA")
                alpha = h.getchannel("A")
                if alpha.getbbox():
                    from PIL import ImageChops
                    fr, fg, fb = md.get("island", (0.82, 0.82, 0.82))
                    island = ImageChops.multiply(base, h.convert("RGB")).convert(
                        "RGB", (fr, 0, 0, 0, 0, fg, 0, 0, 0, 0, fb, 0))
                    img = Image.composite(island, img, alpha)
            return tk.PhotoImage(data=b"P6 %d %d 255\n" % img.size + img.tobytes())
        return tk.PhotoImage(data=self._colorize(pix).tobytes("ppm"))

    def _colorize(self, pix):
        md = MODES[self.mode]
        if md["invert"]:
            pix.invert_irect(pix.irect)
        if md["tint"]:
            try:
                pix.tint_with(*md["tint"])
            except Exception:
                pass
        return pix

    def toggle_focus(self):
        self.set_focus(not self.focus_mode)

    def set_focus(self, on):
        if on == self.focus_mode:
            return
        self.focus_mode = on
        self._apply_side()
        if on:
            self.hide_info()
            for w in (self.toolbar, self.tb_line, self.statusbar, self.sb_line, self.ann,
                      self.ann_line):
                w.pack_forget()
            self.root.attributes("-fullscreen", True)
            self.focus_hint_until = time.time() + 3
            self.root.after(3100, self._schedule_redraw)
        else:
            self.root.attributes("-fullscreen", False)
            self.toolbar.pack(side="top", fill="x", before=self.body)
            self.tb_line.pack(side="top", fill="x", before=self.body)
            self.statusbar.pack(side="bottom", fill="x", before=self.body)
            self.sb_line.pack(side="bottom", fill="x", before=self.body)
            if self.ann_on:
                self.ann.pack(side="top", fill="x", after=self.tb_line)
                self.ann_line.pack(side="top", fill="x", after=self.ann)
        self.v_focus.set(on)
        self.b_focus.set_active(on)
        self.canvas.focus_set()
        self._schedule_redraw()

    # ----------------------------------------------------------------- info bar
    def show_info(self, msg, actions=(), kind="info", closable=True):
        for w in self.info_actions.winfo_children():
            w.destroy()
        for label, fn in actions:
            IconButton(self.info_actions, self, label, fn, None, font=self.f_bold, accent=True,
                       padx=12, pady=3).pack(side="left", padx=int(4 * self.S),
                                             pady=int(5 * self.S))
        self.info_icon.config(text=self.icon(kind if kind in ("warn", "ocr") else "info"))
        self.info_msg.config(text=msg)
        if closable:
            self.info_close.pack(side="right", padx=int(8 * self.S), before=self.info_actions)
        else:
            self.info_close.pack_forget()
        if not self.info_on and not self.focus_mode:
            self.info.pack(side="top", fill="x", after=self.ann_line if self.ann_on else self.tb_line)
            self.info_line.pack(side="top", fill="x", after=self.info)
            self.info_on = True

    def hide_info(self):
        if self.info_on:
            self.info.pack_forget()
            self.info_line.pack_forget()
            self.info_on = False

    def _flash(self, msg, ms=2500):
        self.flash_msg = msg
        if self._flash_job:
            self.root.after_cancel(self._flash_job)
        self._flash_job = self.root.after(ms, self._unflash)
        self._status()

    def _unflash(self):
        self._flash_job = None
        self.flash_msg = ""
        self._status()

    # ---------------------------------------------------------------- home
    def _hover_tag(self, tag, item, normal, hover):
        c = self.canvas
        c.tag_bind(tag, "<Enter>", lambda e: (c.itemconfigure(item, fill=hover), c.configure(cursor="hand2")))
        c.tag_bind(tag, "<Leave>", lambda e: (c.itemconfigure(item, fill=normal), c.configure(cursor="")))

    @staticmethod
    def _elide(text, font, maxw, left=False):
        if font.measure(text) <= maxw:
            return text
        while len(text) > 1 and font.measure("…" + text if left else text + "…") > maxw:
            text = text[1:] if left else text[:-1]
        return "…" + text if left else text + "…"

    def _draw_home(self):
        c, p, S = self.canvas, self.pal, self.S
        W, H = max(c.winfo_width(), 2), max(c.winfo_height(), 2)
        if c.cget("scrollregion") != f"0 0 {W} {H}":
            c.configure(scrollregion=(0, 0, W, H))
        if c.canvasx(0) or c.canvasy(0):
            c.xview_moveto(0)
            c.yview_moveto(0)
        cx = W // 2
        recent = [f for f in self.state["recent"] if os.path.exists(f)][:5]
        block = int(290 * S) + (int(30 * S) + len(recent) * int(50 * S) if recent else 0)
        y = max(int(24 * S), (H - block) // 2)
        if getattr(self, "_home_logo", None) is None:
            try:
                self._home_logo = tk.PhotoImage(data=logo_png(int(84 * S)))
            except Exception:
                self._home_logo = False
        if self._home_logo:
            c.create_image(cx, y, image=self._home_logo, anchor="n")
            y += self._home_logo.height() + int(30 * S)
        else:
            c.create_text(cx, y + int(30 * S), text=self.icon("doc"), font=self.f_icon_xl,
                          fill=p["accent"])
            y += int(92 * S)
        c.create_text(cx, y, text="Open a PDF to start reading", font=self.f_title, fill=p["text"])
        y += int(30 * S)
        c.create_text(cx, y, text="Light on memory  ·  thumbnails  ·  search  ·  reading modes  ·  OCR",
                      font=self.f_ui, fill=p["sub"])
        y += int(34 * S)
        bw, bh = int(170 * S), int(40 * S)
        btn = round_rect(c, cx - bw // 2, y, cx + bw // 2, y + bh, int(7 * S), fill=p["accent"],
                         outline="", tags=("hb",))
        c.create_text(cx, y + bh // 2, text="Open file...", font=self.f_bold, fill=p["accent_text"],
                      tags=("hb",))
        self._hover_tag("hb", btn, p["accent"], p["accent_hover"])
        c.tag_bind("hb", "<ButtonRelease-1>", lambda e: self.ask_open())
        y += bh + int(18 * S)
        c.create_text(cx, y, text="or press Ctrl+O", font=self.f_small, fill=p["sub"])
        y += int(40 * S)
        if recent:
            cw = min(int(560 * S), W - int(48 * S))
            x0 = cx - cw // 2
            c.create_text(x0 + int(4 * S), y, text="Recent", font=self.f_bold, fill=p["sub"], anchor="w")
            y += int(16 * S)
            rh = int(50 * S)
            for i, f in enumerate(recent):
                tag = f"rec{i}"
                card = round_rect(c, x0, y, x0 + cw, y + rh - int(6 * S), int(7 * S), fill=p["bar"],
                                  outline="", tags=(tag,))
                mid = y + (rh - int(6 * S)) // 2
                c.create_text(x0 + int(24 * S), mid, text=self.icon("doc"), font=self.f_icon,
                              fill=p["accent"], tags=(tag,))
                maxw = cw - int(64 * S)
                c.create_text(x0 + int(48 * S), mid - int(8 * S), anchor="w", font=self.f_ui,
                              text=self._elide(os.path.basename(f), self.f_ui, maxw),
                              fill=p["text"], tags=(tag,))
                c.create_text(x0 + int(48 * S), mid + int(10 * S), anchor="w", font=self.f_small,
                              text=self._elide(os.path.dirname(f), self.f_small, maxw, left=True),
                              fill=p["sub"], tags=(tag,))
                self._hover_tag(tag, card, p["bar"], p["hover"])
                c.tag_bind(tag, "<ButtonRelease-1>", lambda e, f=f: self.open(f))
                y += rh

    # ------------------------------------------------------------- open/close
    def ask_open(self):
        p = filedialog.askopenfilename(filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")])
        if p:
            self.open(p)

    def open(self, path):
        path = os.path.abspath(path)
        if self.doc and not self._confirm_discard():
            return
        try:
            doc = fitz.open(path)
            if doc.page_count < 1:
                raise ValueError("the document has no pages")
        except Exception as ex:
            messagebox.showerror(APP, f"Cannot open file:\n{ex}")
            return
        pw = None
        if doc.needs_pass:
            ok = False
            for _ in range(3):
                pw = simpledialog.askstring(APP, "This PDF is password protected.\nPassword:",
                                            show="*", parent=self.root)
                if pw is None:
                    break
                if doc.authenticate(pw):
                    ok = True
                    break
            if not ok:
                doc.close()
                return
        self._close_doc()
        self.doc, self.path, self.password = doc, path, pw
        self.base, self.prm = [], {}
        for i in range(doc.page_count):
            pg = doc.load_page(i)
            r = pg.rect
            self.base.append((r.width, r.height))
            if pg.rotation:
                self.prm[i] = (pg.rotation_matrix, pg.derotation_matrix)
        saved = self.state["files"].get(path, {})
        self.rot = saved.get("rot", 0) if saved.get("rot", 0) in (0, 90, 180, 270) else 0
        self.fit = saved.get("fit", "width")
        self.zoom = float(saved.get("zoom", 1.0))
        self.cur = max(0, min(int(saved.get("page", 0)), doc.page_count - 1))
        rec = self.state["recent"]
        if path in rec:
            rec.remove(path)
        rec.insert(0, path)
        del rec[12:]
        self._build_outline()
        self.page_total.config(text=f"/ {doc.page_count}")
        self._set_doc_controls(True)
        self._apply_side()
        self.root.update_idletasks()
        self._refit(relayout=False)
        self._relayout()
        self._thumb_layout()
        self.goto(self.cur)
        self.canvas.focus_set()
        self._title()
        self._check_scanned()
        self._save_state()

    def _close_doc(self):
        self._save_state()
        self.ocr_stop(quiet=True)
        self.search_job += 1
        if self.doc:
            try:
                self.doc.close()
            except Exception:
                pass
        self.doc = self.path = self.password = None
        self.base, self.prm, self.tops, self.sizes = [], {}, [], []
        self.vis = (0, -1)
        self._clear_page_cache()
        self._clear_thumbs()
        self.t_tops, self.t_sizes = [], []
        self.words.clear()
        self.links.clear()
        self.history.clear()
        self.sel = self.anchor = None
        self.stroke = self.erase_step = self._erase_hover = None
        self._stale.clear()
        self._tile_items = {}
        self._last_yview = None
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._update_undo_buttons()
        self.hits, self.hit_pages, self.hit_i, self.last_q = [], {}, -1, ""
        self.q_var.set("")
        self.q_count.config(text="")
        self.dirty = False
        self.hide_info()
        self.canvas.delete("all")
        self.tcanvas.delete("all")
        gc.collect()

    def close_document(self):
        if not self.doc or not self._confirm_discard():
            return
        self._close_doc()
        self._build_outline()
        self._set_doc_controls(False)
        self._apply_side()
        self._title()
        self._schedule_redraw()
        self._status()

    def _set_doc_controls(self, on):
        for b in (self.b_side, self.b_save, self.b_print, self.b_prev, self.b_next, self.b_zout,
                  self.b_zoom, self.b_zin, self.b_fitw, self.b_fitp, self.b_rot, self.b_ann,
                  self.b_ocr, self.b_qprev, self.b_qnext):
            b.set_enabled(on)
        if not on:
            self.set_tool("select")
            self._show_ann(False)
        if on:
            self.vsb.pack(side="right", fill="y", before=self.canvas)
        else:
            self.vsb.pack_forget()
        st = "normal" if on else "disabled"
        self.page_entry.config(state=st)
        self.q_entry.config(state=st)
        if not on:
            self.page_var.set("")
            self.page_total.config(text="/ 0")
            self.b_zoom.config(text="100%  ▾")

    def _confirm_discard(self):
        if not self.dirty:
            return True
        a = messagebox.askyesnocancel(
            APP, "Save your changes (annotations / recognized text) to the PDF first?")
        if a is None:
            return False
        if a:
            self.save()
            return not self.dirty
        return True

    def quit(self):
        if self.doc and not self._confirm_discard():
            return
        self.ocr_stop(quiet=True)
        self._save_state()
        self.root.destroy()

    def new_window(self):
        try:
            subprocess.Popen(self_cmd())
        except Exception as ex:
            messagebox.showerror(APP, str(ex))

    def _fill_recent(self):
        m = self.recent_menu
        m.delete(0, "end")
        for p in self.state["recent"]:
            if os.path.exists(p):
                m.add_command(label=os.path.basename(p), command=lambda p=p: self.open(p))
        if m.index("end") is None:
            m.add_command(label="(empty)", state="disabled")

    def _title(self):
        if self.doc:
            self.root.title(f"{'* ' if self.dirty else ''}{os.path.basename(self.path)} - {APP}")
        else:
            self.root.title(APP)

    def _check_scanned(self):
        try:
            pg = self.doc[self.cur]
            if not pg.get_text("words") and pg.get_images():
                self.show_info("This page is a scanned image, so its text can't be selected or "
                               "searched yet.", actions=[("Recognize text", self.ocr_start)],
                               kind="ocr")
        except Exception:
            pass

    # ----------------------------------------------------------------- layout
    def _relayout(self):
        s = self.zoom * self.dpi
        self.M = fitz.Matrix(s, s).prerotate(self.rot)
        self.iM = ~self.M
        swap = self.rot in (90, 270)
        self.tops, self.sizes = [], []
        y, mw = self.gap, 0
        for bw, bh in self.base:
            w, h = (bh, bw) if swap else (bw, bh)
            w, h = int(w * s + .5), int(h * s + .5)
            self.sizes.append((w, h))
            self.tops.append(y)
            y += h + self.gap
            mw = max(mw, w)
        self.total = max(y, 1)
        self.content_w = mw + 2 * self.gap
        self._set_scrollregion()
        cw = self.canvas.winfo_width()
        if self.content_w > cw > 1:        # mixed page widths: keep the middle in view
            self.canvas.xview_moveto((self.width - cw) / 2 / self.width)
        self.b_zoom.config(text=f"{round(self.zoom * 100)}%  ▾")
        self._schedule_redraw()

    def _set_scrollregion(self):
        c = self.canvas
        cw, ch = max(c.winfo_width(), 1), max(c.winfo_height(), 1)
        if self.doc:
            self.width = max(self.content_w, cw)
            c.configure(scrollregion=(0, 0, self.width, self.total))
        else:
            c.configure(scrollregion=(0, 0, cw, ch))

    def _anchor_get(self):
        if not self.doc or not self.tops:
            return None
        top = self.canvas.canvasy(0)
        p = self._page_at(top)
        return p, (top - self.tops[p]) / max(self.sizes[p][1], 1)

    def _anchor_set(self, a):
        if a and self.doc:
            p, f = a
            p = min(p, len(self.tops) - 1)
            self._yto(self.tops[p] + f * self.sizes[p][1])

    def _yto(self, y):
        self.canvas.yview_moveto(max(0.0, y) / max(self.total, 1))

    @staticmethod
    def _index_at(tops, y):
        return max(0, min(len(tops) - 1, bisect.bisect_right(tops, y) - 1))

    def _page_at(self, cy):
        return self._index_at(self.tops, cy) if self.tops else 0

    def _px(self, p):
        return (self.width - self.sizes[p][0]) // 2

    def _origin(self, p):
        bw, bh = self.base[p]
        return (fitz.Rect(0, 0, bw, bh) * self.M).top_left

    def p2s(self, p, rect, displayed=False):
        """PDF rectangle -> canvas coordinates. Text, search hits and annotations use the
        unrotated page space; links (displayed=True) are already in the rotated space."""
        r = fitz.Rect(rect)
        if not displayed and p in self.prm:
            r = r * self.prm[p][0]
        r = r * self.M
        o = self._origin(p)
        x, y = self._px(p) - o.x, self.tops[p] - o.y
        return r.x0 + x, r.y0 + y, r.x1 + x, r.y1 + y

    def s2p(self, p, cx, cy, displayed=False):
        o = self._origin(p)
        pt = fitz.Point(cx - self._px(p) + o.x, cy - self.tops[p] + o.y) * self.iM
        if not displayed and p in self.prm:
            pt = pt * self.prm[p][1]
        return pt

    def _refit(self, relayout=True):
        if not self.doc or not self.fit:
            return
        cw = max(self.canvas.winfo_width(), 200)
        ch = max(self.canvas.winfo_height(), 200)
        bw, bh = self.base[min(self.cur, len(self.base) - 1)]
        if self.rot in (90, 270):
            bw, bh = bh, bw
        zw = (cw - 2 * self.gap) / bw / self.dpi
        zh = (ch - 2 * self.gap) / bh / self.dpi
        z = max(ZOOM_MIN, min(ZOOM_MAX, zw if self.fit == "width" else min(zw, zh)))
        if abs(z - self.zoom) < 1e-4 and self.tops:
            return
        self.zoom = z
        if relayout:
            a = self._anchor_get()
            self._relayout()
            self._anchor_set(a)

    # ------------------------------------------------------------- navigation
    def goto(self, p, dy=0, push=False):
        if not self.doc:
            return
        if push:
            self.history.append(self._anchor_get())
            del self.history[:-50]
        p = max(0, min(len(self.base) - 1, int(p)))
        self._stop_scroll()
        self._yto(self.tops[p] + dy - self.gap)
        self._schedule_redraw()

    def back(self):
        if self.history:
            self._stop_scroll()
            self._anchor_set(self.history.pop())

    def _page_entered(self, e=None):
        try:
            self.goto(int(self.page_var.get()) - 1, push=True)
        except ValueError:
            pass
        self.canvas.focus_set()

    def focus_page(self):
        if self.doc:
            self.page_entry.focus_set()
            self.page_entry.selection_range(0, "end")

    def focus_search(self):
        if self.focus_mode:
            self.set_focus(False)
        if self.doc:
            self.q_entry.focus_set()
            self.q_entry.selection_range(0, "end")

    def _escape(self):
        if self.focus_mode:
            self.set_focus(False)
            return
        if self.tool != "select":
            self.set_tool("select")
            return
        self.sel = self.anchor = None
        self._draw_overlays()

    def _scroll_by(self, dy, smooth=True):
        if not self.doc:
            return
        c = self.canvas
        top = c.canvasy(0)
        maxtop = max(0, self.total - c.winfo_height())
        if not smooth:
            self._stop_scroll()
            self._yto(min(maxtop, max(0, top + dy)))
            return
        base = self._scroll_target if self._scroll_anim else top
        self._scroll_target = min(maxtop, max(0, base + dy))
        if not self._scroll_anim:
            self._scroll_anim = self.root.after(0, self._scroll_tick)

    def _scroll_tick(self):
        c = self.canvas
        top = c.canvasy(0)
        diff = self._scroll_target - top
        if abs(diff) < 1.5:
            self._yto(self._scroll_target)
            self._scroll_anim = None
            return
        step = diff * 0.35
        if abs(step) < 1:
            step = 1 if diff > 0 else -1
        self._yto(top + step)
        if c.canvasy(0) == top:             # hit an edge
            self._scroll_anim = None
            return
        self._scroll_anim = self.root.after(12, self._scroll_tick)

    def _stop_scroll(self):
        if self._scroll_anim:
            self.root.after_cancel(self._scroll_anim)
            self._scroll_anim = None

    def _hscroll_by(self, dx):
        if self.doc:
            c = self.canvas
            c.xview_moveto(max(0.0, c.canvasx(0) + dx) / max(self.width, 1))

    # ------------------------------------------------------------------- zoom
    def set_zoom(self, z, at=None):
        if not self.doc:
            return
        self._stop_scroll()
        self.fit = None
        z = max(ZOOM_MIN, min(ZOOM_MAX, z))
        c = self.canvas
        ax, ay = at if at else (c.winfo_width() / 2, 0)
        cx, cy = c.canvasx(ax), c.canvasy(ay)
        p = self._page_at(cy)
        w, h = self.sizes[p]
        fx, fy = (cx - self._px(p)) / max(w, 1), (cy - self.tops[p]) / max(h, 1)
        self.zoom = z
        self._relayout()
        w, h = self.sizes[p]
        self._yto(self.tops[p] + fy * h - ay)
        c.xview_moveto(max(0.0, self._px(p) + fx * w - ax) / max(self.width, 1))

    def zoom_step(self, d):
        z = self.zoom
        if d > 0:
            nz = next((s for s in ZOOM_STEPS if s > z * 1.001), ZOOM_MAX)
        else:
            nz = next((s for s in reversed(ZOOM_STEPS) if s < z / 1.001), ZOOM_MIN)
        self.set_zoom(nz)

    def set_fit(self, mode):
        if not self.doc:
            return
        self.fit = mode
        self._refit()
        self._flash("Fit width" if mode == "width" else "Fit page")

    def rotate(self):
        if not self.doc:
            return
        self.rot = (self.rot + 90) % 360
        self._clear_page_cache()
        self._clear_thumbs()
        self.sel = self.anchor = None
        a = self._anchor_get()
        if self.fit:
            self._refit(relayout=False)
        self._relayout()
        self._anchor_set(a)
        self._thumb_layout()

    # ---------------------------------------------------------------- sidebar
    def toggle_side(self):
        if not self.doc:
            return
        if self.focus_mode:
            self.set_focus(False)
        self.set_side(not self.side_pref)

    def set_side(self, on):
        self.side_pref = bool(on)
        self.state["side"] = self.side_pref
        self._apply_side()

    def _apply_side(self):
        """Show the sidebar only when the user wants it, a PDF is open and not in focus mode."""
        show = self.side_pref and self.doc is not None and not self.focus_mode
        self.b_side.set_active(show)
        self.v_side.set(self.side_pref)
        if show == self.side_on:
            return
        if show:
            self.body.add(self.side, before=self.main, width=self.side_w,
                          minsize=int(130 * self.S), stretch="never")
            self.main_line.pack(side="left", fill="y", before=self.canvas)
            self.side_on = True
            self.set_tab(self.tab)
        else:
            self.side_w = max(self.side.winfo_width(), int(130 * self.S))
            self.body.forget(self.side)
            self.main_line.pack_forget()
            self.side_on = False
            self._clear_thumbs()
            self.tcanvas.delete("all")

    def set_tab(self, key):
        self.tab = key
        if key == "pages":
            self.outline_frame.pack_forget()
            self.thumb_frame.pack(side="top", fill="both", expand=True)
            self.root.after_idle(self._thumb_follow)
        else:
            self.thumb_frame.pack_forget()
            self.outline_frame.pack(side="top", fill="both", expand=True)
            self._clear_thumbs()
        self._retheme_tabs()
        self._schedule_thumbs()

    def _retheme_tabs(self):
        p = self.pal
        for key, (lab, und) in self.tab_widgets.items():
            on = key == self.tab
            lab.configure(bg=p["side"], fg=p["text"] if on else p["sub"])
            und.configure(bg=p["accent"] if on else p["side"])

    def _build_outline(self):
        self.tree.delete(*self.tree.get_children())
        self.toc_pages = {}
        toc = []
        if self.doc:
            try:
                toc = self.doc.get_toc(simple=True)
            except Exception:
                toc = []
        stack = [("", 0)]
        for lvl, title, page in toc:
            while stack[-1][1] >= lvl:
                stack.pop()
            iid = self.tree.insert(stack[-1][0], "end", text=" " + (title.strip() or "-"),
                                   open=lvl < 2)
            self.toc_pages[iid] = page - 1
            stack.append((iid, lvl))
        if toc:
            self.no_outline.place_forget()
        else:
            self.no_outline.place(relx=0.5, y=int(28 * self.S), anchor="n")

    def _outline_click(self, e=None):
        iid = None
        if e is not None and e.type == tk.EventType.ButtonRelease:
            iid = self.tree.identify_row(e.y)
        iid = iid or (self.tree.selection() or [None])[0]
        if iid and self.toc_pages.get(iid, -1) >= 0:
            self.goto(self.toc_pages[iid], push=True)

    # ------------------------------------------------------------- thumbnails
    def _thumbs_visible(self):
        return bool(self.doc) and self.side_on and self.tab == "pages"

    def _thumb_layout(self):
        S = self.S
        self.t_tops, self.t_sizes = [], []
        if not self.doc:
            self.t_total = 1
            return
        tw = self.thumb_w
        maxh = int(tw * 1.45)
        swap = self.rot in (90, 270)
        y = int(12 * S)
        for bw, bh in self.base:
            w, h = (bh, bw) if swap else (bw, bh)
            sc = min(tw / w, maxh / h)
            self.t_sizes.append((max(1, int(w * sc + .5)), max(1, int(h * sc + .5))))
            self.t_tops.append(y)
            y += self.t_sizes[-1][1] + self.t_lab + int(12 * S)
        self.t_total = y
        self.tcanvas.configure(scrollregion=(0, 0, max(self.tcanvas.winfo_width(), 1), self.t_total))
        self._schedule_thumbs()

    def _tkey(self, p):
        return (p, self.thumb_w, self.rot, self.mode)

    def _clear_thumbs(self):
        self.tcache.clear()
        self.tcache_bytes = 0

    def _schedule_thumbs(self):
        if not self._t_pending:
            self._t_pending = True
            self.root.after_idle(self._thumb_redraw)

    def _thumb_redraw(self):
        self._t_pending = False
        c = self.tcanvas
        c.delete("all")
        if not self._thumbs_visible() or not self.t_tops:
            return
        p_, S = self.pal, self.S
        W = c.winfo_width()
        top, H = c.canvasy(0), c.winfo_height()
        lo, hi = self._index_at(self.t_tops, top), self._index_at(self.t_tops, top + H)
        self.t_vis = (lo, hi)
        pad, missing = int(7 * S), False
        paper = MODES[self.mode]["paper"]
        for p in range(lo, hi + 1):
            w, h = self.t_sizes[p]
            x, y = (W - w) // 2, self.t_tops[p]
            if p == self.cur or p == self.t_hover:
                round_rect(c, x - pad, y - pad, x + w + pad, y + h + self.t_lab - int(2 * S),
                           int(7 * S), fill=p_["sel"] if p == self.cur else p_["thumb_hover"],
                           outline="")
            c.create_rectangle(x + 1, y + 2, x + w + 1, y + h + 2, fill=p_["shadow"][1], outline="")
            c.create_rectangle(x, y, x + w, y + h, fill=paper, outline=p_["border"])
            key = self._tkey(p)
            img = self.tcache.get(key)
            if img is not None:
                self.tcache.move_to_end(key)
                c.create_image(x, y, image=img, anchor="nw")
            else:
                missing = True
            c.create_text(W // 2, y + h + int(5 * S), text=str(p + 1), anchor="n",
                          font=self.f_bold if p == self.cur else self.f_small,
                          fill=p_["accent"] if p == self.cur else p_["sub"])
        if missing and self._t_job is None:
            self._t_job = self.root.after(1, self._thumb_step)

    def _thumb_step(self):
        """Render one missing thumbnail per idle step so scrolling stays smooth."""
        self._t_job = None
        if not self._thumbs_visible():
            return
        lo, hi = self.t_vis
        for p in range(lo, min(hi, len(self.base) - 1) + 1):
            key = self._tkey(p)
            if key not in self.tcache:
                self._thumb_render(p, key)
                self._trim_thumbs()
                self._schedule_thumbs()
                return

    def _thumb_render(self, p, key):
        w, h = self.t_sizes[p]
        bw, bh = self.base[p]
        s = w / (bh if self.rot in (90, 270) else bw)
        try:
            mt = fitz.Matrix(s, s).prerotate(self.rot)
            if self._islands_on():
                img = self._render(p, mt, cache=False)[0]
            else:
                img = self._photo(self.doc[p].get_pixmap(matrix=mt, alpha=False))
        except Exception:
            img = tk.PhotoImage(width=1, height=1)
        self.tcache[key] = img
        self.tcache_bytes += img_cost(img)
        shrink_store(p)

    def _trim_thumbs(self):
        lo, hi = self.t_vis
        for key in list(self.tcache):
            if self.tcache_bytes <= THUMB_CACHE_BYTES:
                break
            if lo <= key[0] <= hi and key == self._tkey(key[0]):
                continue
            img = self.tcache.pop(key)
            self.tcache_bytes -= img_cost(img)

    def _thumb_follow(self):
        if not self._thumbs_visible() or not self.t_tops:
            return
        c = self.tcanvas
        top, H = c.canvasy(0), c.winfo_height()
        p = min(self.cur, len(self.t_tops) - 1)
        y0 = self.t_tops[p] - int(10 * self.S)
        y1 = self.t_tops[p] + self.t_sizes[p][1] + self.t_lab
        if y0 < top or y1 > top + H:
            c.yview_moveto(max(0.0, y0 - (H - (y1 - y0)) / 2) / max(self.t_total, 1))
        self._schedule_thumbs()

    def _on_tscroll(self, a, b):
        self.tvsb.set(a, b)
        self._schedule_thumbs()

    def _t_configure(self, e=None):
        S = self.S
        tw = max(int(60 * S), min(int(360 * S), self.tcanvas.winfo_width() - int(44 * S)))
        if abs(tw - self.thumb_w) > 4:
            if self._t_resize_job:
                self.root.after_cancel(self._t_resize_job)

            def apply(tw=tw):
                self._t_resize_job = None
                self.thumb_w = tw
                self._clear_thumbs()
                self._thumb_layout()
                self._thumb_follow()
            self._t_resize_job = self.root.after(150, apply)
        self.tcanvas.configure(scrollregion=(0, 0, max(self.tcanvas.winfo_width(), 1), self.t_total))
        self._schedule_thumbs()

    def _t_wheel(self, e):
        c = self.tcanvas
        dy = -e.delta / 120 * 90 * self.S
        c.yview_moveto(max(0.0, c.canvasy(0) + dy) / max(self.t_total, 1))

    def _thumb_at(self, e):
        if not self.t_tops:
            return None
        cy = self.tcanvas.canvasy(e.y)
        p = self._index_at(self.t_tops, cy)
        y = self.t_tops[p]
        return p if y - 8 * self.S <= cy <= y + self.t_sizes[p][1] + self.t_lab else None

    def _t_set_hover(self, p):
        if p != self.t_hover:
            self.t_hover = p
            self.tcanvas.configure(cursor="hand2" if p is not None else "")
            self._schedule_thumbs()

    def _t_motion(self, e):
        self._t_set_hover(self._thumb_at(e))

    def _t_click(self, e):
        p = self._thumb_at(e)
        if p is not None and self.doc:
            self.goto(p, push=True)
            self.canvas.focus_set()

    # ---------------------------------------------------------------- drawing
    def _on_configure(self, e=None):
        self._set_scrollregion()
        if self.doc and self.fit:
            self._refit()
        self._schedule_redraw()

    def _on_yscroll(self, a, b):
        self.vsb.set(a, b)
        # Tk also calls this for unrelated canvas changes (e.g. the cursor); redraw only
        # when the view really moved - the start screen never scrolls
        if self.doc and (a, b) != self._last_yview:
            self._last_yview = (a, b)
            self._schedule_redraw()

    def _on_xscroll(self, a, b):
        self.hsb.set(a, b)
        need = float(a) > 0.0 or float(b) < 1.0
        if need != self.hsb_on:
            self.hsb_on = need
            if need:
                self.hsb.pack(side="bottom", fill="x", before=self.canvas)
            else:
                self.hsb.pack_forget()

    def _schedule_redraw(self):
        if not self._redraw_pending:
            self._redraw_pending = True
            self.root.after_idle(self._redraw)

    def _redraw(self):
        self._redraw_pending = False
        c = self.canvas
        c.delete("all")
        if not self.doc:
            self._draw_home()
            self._status()
            return
        if not self.tops:                 # document still being laid out
            return
        p_, S = self.pal, self.S
        top, H = c.canvasy(0), c.winfo_height()
        first, last = self._page_at(top), self._page_at(top + H)
        self.vis = (first, last)
        sh = p_["shadow"]
        paper = MODES[self.mode]["paper"]
        left, W = c.canvasx(0), c.winfo_width()
        self._tile_items = {}
        for p in range(first, last + 1):
            w, h = self.sizes[p]
            x, y = self._px(p), self.tops[p]
            for i, col in enumerate(sh):         # soft drop shadow, outermost first
                d = max(1, int((len(sh) - i) * S))
                c.create_rectangle(x - d + 1, y - d + 2, x + w + d, y + h + d + 1, fill=col, outline="")
            c.create_rectangle(x, y, x + w, y + h, fill=paper, outline="")
            for key in self._visible_tiles(p, left, top, W, H):
                hit = self._tile(key)
                if hit is not None:
                    img, ix, iy = hit
                    self._tile_items[key] = c.create_image(x + ix, y + iy, image=img, anchor="nw")
        shrink_store(*range(first, last + 1))   # once per redraw: tiles of a page share decoded images
        self._update_current()
        self._draw_overlays()
        if self.focus_mode:
            self._draw_focus_overlay()
        self._trim_cache()

    def _draw_focus_overlay(self):
        c, p, S = self.canvas, self.pal, self.S
        W, H = c.winfo_width(), c.winfo_height()
        txt = f"{self.cur + 1} / {len(self.base)}"
        tw = self.f_small.measure(txt) + int(28 * S)
        x1, y1 = c.canvasx(W) - int(18 * S), c.canvasy(H) - int(16 * S)
        round_rect(c, x1 - tw, y1 - int(28 * S), x1, y1, int(14 * S), fill=p["bar"],
                   outline="", tags="pill")
        c.create_text(x1 - tw / 2, y1 - int(14 * S), text=txt, font=self.f_small, fill=p["sub"],
                      tags="pill")
        if time.time() < self.focus_hint_until:
            msg = "Focus mode  ·  press Esc or F11 to exit"
            mw = self.f_ui.measure(msg) + int(36 * S)
            cx, ty = c.canvasx(W / 2), c.canvasy(0) + int(18 * S)
            round_rect(c, cx - mw / 2, ty, cx + mw / 2, ty + int(34 * S), int(17 * S),
                       fill=p["bar"], outline="", tags="pill")
            c.create_text(cx, ty + int(17 * S), text=msg, font=self.f_ui, fill=p["text"], tags="pill")

    def _visible_tiles(self, p, left, top, W, H):
        """Keys of the TILE x TILE squares of page p that are inside the visible area."""
        w, h = self.sizes[p]
        x, y = self._px(p), self.tops[p]
        vx0, vy0 = max(0, left - x), max(0, top - y)
        vx1, vy1 = min(w, left + W - x), min(h, top + H - y)
        if vx1 <= vx0 or vy1 <= vy0:
            return []
        state = (round(self.zoom * 1000), self.rot, self.mode)
        return [(p, tx, ty) + state
                for ty in range(int(vy0 // TILE), int((vy1 - 1) // TILE) + 1)
                for tx in range(int(vx0 // TILE), int((vx1 - 1) // TILE) + 1)]

    def _displaylists(self, p, cache=True):
        """(page, highlights) drawing commands, read once and re-used for each tile. The
        highlights list is only made in Dark / Night with real highlight colours, and the
        page list then holds everything except the highlights."""
        hit = self.dlists.get(p) if cache else None
        if hit is not None:
            self.dlists.move_to_end(p)
            return hit
        page = self.doc[p]
        hit = None
        if self._islands_on() and any(True for _ in page.annots(types=[fitz.PDF_ANNOT_HIGHLIGHT])):
            try:
                hit = self._split_displaylists(page)
            except Exception:
                hit = None
        if hit is None:
            hit = (page.get_displaylist(), None)
        if cache:
            self.dlists[p] = hit
            while len(self.dlists) > DLIST_CACHE:
                self.dlists.popitem(last=False)
        return hit

    @staticmethod
    def _split_displaylists(page):
        m = fitz.mupdf
        fzpage = page.this if isinstance(page.this, m.FzPage) else page.this.super()
        bounds = m.fz_bound_page(fzpage)
        main, hls = m.FzDisplayList(bounds), m.FzDisplayList(bounds)
        dev_main, dev_hl = m.fz_new_list_device(main), m.fz_new_list_device(hls)
        ctm, cookie = m.FzMatrix(), m.FzCookie()
        m.fz_run_page_contents(fzpage, dev_main, ctm, cookie)
        for a in page.annots():
            m.pdf_run_annot(a.this, dev_hl if a.type[0] == fitz.PDF_ANNOT_HIGHLIGHT else dev_main,
                            ctm, cookie)
        m.fz_run_page_widgets(fzpage, dev_main, ctm, cookie)
        m.fz_close_device(dev_main)
        m.fz_close_device(dev_hl)
        return fitz.DisplayList(main), fitz.DisplayList(hls)

    def _render(self, p, matrix, clip=None, cache=True):
        """Page p (or the clip part of it) as a Tk image in the current reading mode, plus
        the pixmap's position."""
        main, hls = self._displaylists(p, cache)
        pix = main.get_pixmap(matrix=matrix, alpha=False, clip=clip)
        hl = hls.get_pixmap(matrix=matrix, alpha=True, clip=clip) if hls is not None else None
        return self._photo(pix, hl), pix.x, pix.y

    def _tile(self, key):
        """(image, x, y) of one square of a page, rendered at the current zoom on demand."""
        hit = self.cache.get(key)
        if hit is not None:
            self.cache.move_to_end(key)
            return hit
        p, tx, ty = key[:3]
        w, h = self.sizes[p]
        o = self._origin(p)
        area = fitz.Rect(tx * TILE + o.x, ty * TILE + o.y,
                         min((tx + 1) * TILE, w) + o.x, min((ty + 1) * TILE, h) + o.y)
        try:
            img, px, py = self._render(p, self.M, clip=area * self.iM)
        except Exception:
            return None
        hit = (img, px - o.x, py - o.y)
        self.cache[key] = hit
        self.cache_bytes += img_cost(img)
        return hit

    def _trim_cache(self):
        if self.cache_bytes <= CACHE_BYTES:
            return
        for key in list(self.cache):
            if self.cache_bytes <= CACHE_BYTES:
                break
            if key in self._tile_items:          # on screen right now
                continue
            img = self.cache.pop(key)[0]
            self.cache_bytes -= img_cost(img)

    def _clear_page_cache(self):
        self.cache.clear()
        self.cache_bytes = 0
        self.dlists.clear()

    def _draw_overlays(self):
        c = self.canvas
        c.delete("ov")
        if not self.doc:
            return
        p_ = self.pal
        lo, hi = self.vis
        sel_col = self.tool_colors[self.tool] if self.tool in MARKUP_TOOLS else p_["selection"]
        for p in range(lo, hi + 1):
            for idx in self.hit_pages.get(p, ()):
                x0, y0, x1, y1 = self.p2s(p, self.hits[idx][1])
                c.create_rectangle(x0, y0, x1, y1, outline="", stipple="gray50", tags="ov",
                                   fill=p_["hit_cur"] if idx == self.hit_i else p_["hit"])
            if self.sel:
                for r in self._sel_line_rects(p):
                    x0, y0, x1, y1 = self.p2s(p, r)
                    c.create_rectangle(x0, y0, x1, y1, fill=sel_col, stipple="gray50",
                                       outline="", tags="ov")
        if self._erase_hover and lo <= self._erase_hover[0] <= hi:
            x0, y0, x1, y1 = self.p2s(*self._erase_hover)
            g = int(3 * self.S)
            c.create_rectangle(x0 - g, y0 - g, x1 + g, y1 + g, outline="#e53935",
                               width=max(1, int(2 * self.S)), dash=(4, 3), tags="ov")
        self._draw_stroke()
        c.tag_raise("pill")

    def _update_current(self):
        c = self.canvas
        p = self._page_at(c.canvasy(0) + c.winfo_height() * 0.35)
        changed = p != self.cur
        self.cur = p
        if self.root.focus_get() is not self.page_entry:
            self.page_var.set(str(p + 1))
        self._status()
        if changed:
            self._thumb_follow()

    def _status(self):
        if self.flash_msg:
            text = self.flash_msg
        elif not self.doc:
            text = "No document open"
        else:
            text = f"Page {self.cur + 1} of {len(self.base)}      {round(self.zoom * 100)}%"
            if self.hits:
                text += f"      Match {self.hit_i + 1} of {len(self.hits)}"
        self.status.config(text=text)

    def _tick_ram(self):
        if _PROC:
            try:
                try:      # private memory, like Task Manager's "Memory" column
                    used = _PROC.memory_full_info().uss
                except Exception:
                    used = _PROC.memory_info().rss
                self.ram.config(text=f"RAM {used / 1048576:.0f} MB")
            except Exception:
                pass
        self.root.after(2000, self._tick_ram)

    # ------------------------------------------------------------ wheel/mouse
    def _on_wheel(self, e):
        self._scroll_by(-e.delta / 120 * 110 * self.S)

    def _on_ctrl_wheel(self, e):
        if self.doc:
            self.set_zoom(self.zoom * (1.1 ** (e.delta / 120)), at=(e.x, e.y))

    def _canvas_xy(self, e):
        return self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)

    # -------------------------------------------------------- text / selection
    def _words(self, p):
        w = self.words.get(p)
        if w is None:
            try:
                # sorting uses unrotated coordinates, so rotated pages keep reading order
                w = self.doc[p].get_text("words", sort=p not in self.prm)
            except Exception:
                w = []
            shrink_store(p)
            self.words[p] = w
            while len(self.words) > WORD_CACHE:
                self.words.popitem(last=False)
        else:
            self.words.move_to_end(p)
        return w

    def _word_at(self, p, pt):
        best, bd = None, 1e18
        for i, w in enumerate(self._words(p)):
            dx = max(w[0] - pt.x, 0, pt.x - w[2])
            dy = max(w[1] - pt.y, 0, pt.y - w[3])
            d = dx * dx + 4 * dy * dy
            if d < bd:
                best, bd = i, d
                if d == 0:
                    break
        return best

    def _pos_at(self, cx, cy):
        if not self.tops:
            return None
        p = self._page_at(cy)
        i = self._word_at(p, self.s2p(p, cx, cy))
        return (p, i) if i is not None else None

    def _on_press(self, e):
        self.canvas.focus_set()
        if not self.doc:
            return
        self._stop_scroll()
        if self.tool == "pen":
            self._pen_start(e)
            return
        if self.tool == "eraser":
            self.erase_step = []
            self._erase_at(*self._canvas_xy(e), top_only=True)
            return
        cx, cy = self._canvas_xy(e)
        self.press = (e.x, e.y)
        self.dragged = False
        self.anchor = self._pos_at(cx, cy)
        if self.sel:
            self.sel = None
            self._draw_overlays()

    def _on_drag(self, e):
        if self.doc and self.tool == "pen":
            self._pen_move(e)
            return
        if self.doc and self.tool == "eraser":
            if self.erase_step is not None:
                self._erase_at(*self._canvas_xy(e))
            return
        if not self.doc or not self.press:
            return
        if not self.dragged and abs(e.x - self.press[0]) + abs(e.y - self.press[1]) < 5:
            return
        self.dragged = True
        H = self.canvas.winfo_height()
        if e.y < 0:
            self._scroll_by(-24 * self.S, smooth=False)
        elif e.y > H:
            self._scroll_by(24 * self.S, smooth=False)
        cur = self._pos_at(*self._canvas_xy(e))
        if self.anchor and cur:
            self.sel = tuple(sorted([self.anchor, cur]))
            self._draw_overlays()

    def _on_release(self, e):
        if not self.doc:
            return
        if self.tool == "pen":
            self._pen_end()
            return
        if self.tool == "eraser":
            step, self.erase_step = self.erase_step, None
            if step:
                self._push_step("erase", step)
            return
        if self.tool in MARKUP_TOOLS:          # sticky tool: mark whatever was selected
            if self.dragged and self.sel:
                self.annotate(self.tool)
            return
        if self.dragged or not self.press:
            return
        link = self._link_at(*self._canvas_xy(e))
        if link:
            self._follow(link)

    def _on_double(self, e):
        if not self.doc or self.tool in ("pen", "eraser"):
            return
        pos = self._pos_at(*self._canvas_xy(e))
        if pos:
            self.sel = (pos, pos)
            if self.tool in MARKUP_TOOLS:
                self.annotate(self.tool)
            else:
                self._draw_overlays()

    def _span(self, q):
        a, b = self.sel
        if q < a[0] or q > b[0]:
            return None
        s = a[1] if q == a[0] else 0
        e = b[1] if q == b[0] else len(self._words(q)) - 1
        return (s, e) if s <= e else None

    def _sel_line_rects(self, q):
        if not self.sel:
            return []
        sp = self._span(q)
        if not sp:
            return []
        rects, cur, key = [], None, None
        for w in self._words(q)[sp[0]:sp[1] + 1]:
            k = (w[5], w[6])
            r = fitz.Rect(w[:4])
            if k == key:
                cur |= r
            else:
                if cur is not None:
                    rects.append(cur)
                cur, key = r, k
        if cur is not None:
            rects.append(cur)
        return rects

    def selected_text(self):
        if not self.sel:
            return ""
        a, b = self.sel
        out = []
        for q in range(a[0], b[0] + 1):
            sp = self._span(q)
            if not sp:
                continue
            line, key = [], None
            for w in self._words(q)[sp[0]:sp[1] + 1]:
                k = (w[5], w[6])
                if key is not None and k != key:
                    out.append(" ".join(line))
                    line = []
                line.append(w[4])
                key = k
            if line:
                out.append(" ".join(line))
        return "\n".join(out)

    def _copy_text(self, t):
        self.root.clipboard_clear()
        self.root.clipboard_append(t)

    def copy(self):
        t = self.selected_text()
        if t:
            self._copy_text(t)
            self._flash(f"Copied {len(t)} characters")

    def select_all(self):
        if not self.doc:
            return
        last = len(self.base) - 1
        self.sel = ((0, 0), (last, max(len(self._words(last)) - 1, 0)))
        self._draw_overlays()

    # ------------------------------------------------------------------ links
    def _page_links(self, p):
        if p not in self.links:
            try:
                self.links[p] = self.doc[p].get_links()
            except Exception:
                self.links[p] = []
            shrink_store(p)
            if len(self.links) > 40:
                self.links.pop(next(iter(self.links)))
        return self.links[p]

    def _link_at(self, cx, cy):
        if not self.tops:
            return None
        p = self._page_at(cy)
        w, h = self.sizes[p]
        x = self._px(p)
        if not (x <= cx <= x + w and self.tops[p] <= cy <= self.tops[p] + h):
            return None
        pt = self.s2p(p, cx, cy, displayed=True)
        for lk in self._page_links(p):
            if lk.get("kind") in (fitz.LINK_GOTO, fitz.LINK_URI) and lk["from"].contains(pt):
                return lk
        return None

    def _on_motion(self, e):
        if not self.doc:
            return
        if self.tool == "eraser":
            hover = self._erase_target(*self._canvas_xy(e))
            if hover != self._erase_hover:
                self._erase_hover = hover
                self._draw_overlays()
            return
        if self.tool != "select":
            return
        cur = "hand2" if self._link_at(*self._canvas_xy(e)) else ""
        if cur != self._cursor:
            self._cursor = cur
            self.canvas.configure(cursor=cur)

    def _follow(self, lk):
        if lk["kind"] == fitz.LINK_URI:
            webbrowser.open(lk["uri"])
        elif lk["kind"] == fitz.LINK_GOTO and lk.get("page", -1) >= 0:
            p = min(lk["page"], len(self.base) - 1)
            dy = 0
            to = lk.get("to")
            if to is not None:
                dy = max(0, self.p2s(p, fitz.Rect(to, to), displayed=True)[1] - self.tops[p])
            self.goto(p, dy, push=True)

    # ----------------------------------------------------------------- search
    def _q_changed(self):
        self._placeholder()
        if not self.q_var.get().strip() and (self.hits or self.last_q):
            self._clear_search()

    def _clear_search(self):
        self.search_job += 1
        self.scanning = False
        self.hits, self.hit_pages, self.hit_i, self.last_q = [], {}, -1, ""
        self.q_count.config(text="")
        self._draw_overlays()
        self._status()

    def find(self, direction=1):
        if not self.doc:
            return
        text = self.q_var.get().strip()
        if not text:
            self._clear_search()
            return
        if text != self.last_q:
            self.last_q = text
            self.hits, self.hit_pages, self.hit_i = [], {}, -1
            self.search_job += 1
            self.scanning = True
            self.q_count.config(text="...")
            self._scan(text, 0, self.search_job)
        elif self.hits:
            self.hit_i = (self.hit_i + direction) % len(self.hits)
            self._show_hit()

    def _scan(self, text, start, job):
        if job != self.search_job or not self.doc:
            return
        t0, p, n = time.time(), start, len(self.base)
        while p < n and time.time() - t0 < 0.03:
            try:
                for r in self.doc[p].search_for(text):
                    self.hit_pages.setdefault(p, []).append(len(self.hits))
                    self.hits.append((p, r))
            except Exception:
                pass
            shrink_store(p)
            p += 1
        if self.hit_i == -1 and self.hits:
            for i, (hp, _) in enumerate(self.hits):
                if hp >= self.cur:
                    self.hit_i = i
                    break
            else:
                if p >= n:
                    self.hit_i = 0
            if self.hit_i != -1:
                self._show_hit()
        if p < n:
            self.q_count.config(text=f"{len(self.hits)}..." if self.hits else "...")
            self.root.after(1, lambda: self._scan(text, p, job))
        else:
            self.scanning = False
            if self.hits:
                self.q_count.config(text=f"{self.hit_i + 1}/{len(self.hits)}")
            else:
                self.q_count.config(text="None")
            self._draw_overlays()
            self._status()

    def _show_hit(self):
        p, r = self.hits[self.hit_i]
        x0, y0, x1, y1 = self.p2s(p, r)
        c = self.canvas
        H, top = c.winfo_height(), c.canvasy(0)
        self._stop_scroll()
        if y0 < top + 30 or y1 > top + H - 30:
            self._yto(y0 - H / 3)
        cl, cr = c.canvasx(0), c.canvasx(c.winfo_width())
        if x0 < cl or x1 > cr:
            c.xview_moveto(max(0, x0 - c.winfo_width() / 3) / max(self.width, 1))
        if not self.scanning:
            self.q_count.config(text=f"{self.hit_i + 1}/{len(self.hits)}")
        self._schedule_redraw()

    # ------------------------------------------------------- annotation tools
    def toggle_annotate(self):
        if self.ann_on:
            self.set_tool("select")
            self._show_ann(False)
        else:
            self._show_ann(True)

    def _show_ann(self, on):
        on = bool(on) and self.doc is not None
        self.ann_on = on
        if on and not self.focus_mode:
            self.ann.pack(side="top", fill="x", after=self.tb_line)
            self.ann_line.pack(side="top", fill="x", after=self.ann)
        else:
            self.ann.pack_forget()
            self.ann_line.pack_forget()
        self.b_ann.set_active(on)
        self.v_ann.set(on)

    def set_tool(self, key):
        if key not in TOOLS:
            return
        if key != "select":
            if not self.doc or not self.doc.is_pdf:
                return
            if not self.ann_on:
                self._show_ann(True)
        changed = key != self.tool
        self.tool = key
        self.stroke = self.erase_step = self._erase_hover = None
        self.sel = self.anchor = None
        for k, b in self.tool_btns.items():
            b.set_active(k == key)
        self._build_swatches()
        self._cursor = {"select": "", "pen": "pencil", "eraser": "circle"}.get(key, "xterm")
        try:
            self.canvas.configure(cursor=self._cursor)
        except tk.TclError:
            self.canvas.configure(cursor="")
        self._draw_overlays()
        if changed and key != "select":
            self._flash(TOOL_HINTS[key])

    def _swatch(self, parent, color, selected, command, dot=None):
        p, S = self.pal, self.S
        d = int(26 * S)
        cv = tk.Canvas(parent, width=d, height=d, highlightthickness=0, bd=0, bg=p["bar"],
                       cursor="hand2")
        cv.pack(side="left", padx=1)
        if selected:
            cv.create_oval(2, 2, d - 3, d - 3, outline=p["accent"], width=max(2, int(2 * S)))
        if dot is None:
            m = int(6 * S)
            cv.create_oval(m, m, d - m, d - m, fill=color, outline=p["border"])
        else:
            r = max(1.5, dot * 1.6 * S)
            cv.create_oval(d / 2 - r, d / 2 - r, d / 2 + r, d / 2 + r, fill=p["text"], outline="")
        cv.bind("<Button-1>", lambda e: command())
        return cv

    def _build_swatches(self):
        """Colour (and pen thickness) choices for the current tool, plus a short hint."""
        f = self.swatch_frame
        for w in f.winfo_children():
            w.destroy()
        p, S = self.pal, self.S
        tool = self.tool
        # fixed-height spacer: the panel keeps its height for every tool, so the page never jumps
        tk.Frame(f, width=1, height=int(28 * S), bg=p["bar"]).pack(side="left")
        if tool in TOOL_PALETTES:
            cur = self.tool_colors[tool]
            colors = list(TOOL_PALETTES[tool])
            if cur not in colors:
                colors.append(cur)
            for col in colors:
                self._swatch(f, col, col == cur, lambda c=col: self.set_tool_color(c))
            IconButton(f, self, self.icon("palette"), self.pick_color, "More colours...",
                       font=self.f_icon_s, padx=6, pady=3).pack(side="left", padx=(int(4 * S), 0))
            if tool == "pen":
                tk.Frame(f, width=1, height=int(22 * S), bg=p["border"]).pack(side="left",
                                                                             padx=int(8 * S))
                for wdt in PEN_WIDTHS:
                    self._swatch(f, cur, wdt == self.pen_width, lambda w=wdt: self.set_pen_width(w),
                                 dot=wdt)
        if self._tier in (None, 0):           # the hint only when there is room for it
            tk.Label(f, text=TOOL_HINTS[tool], font=self.f_small, bg=p["bar"],
                     fg=p["sub"]).pack(side="left", padx=int(10 * S))

    def set_tool_color(self, color):
        if self.tool in self.tool_colors:
            self.tool_colors[self.tool] = color.lower()
            self._build_swatches()
            self._draw_overlays()

    def pick_color(self):
        from tkinter import colorchooser
        if self.tool not in self.tool_colors:
            return
        res = colorchooser.askcolor(color=self.tool_colors[self.tool], parent=self.root,
                                    title="Choose a colour")
        if res and res[1]:
            self.set_tool_color(res[1])

    def set_pen_width(self, w):
        self.pen_width = float(w)
        self._build_swatches()

    # ------------------------------------------------------------ annotations
    def annotate(self, kind):
        """Highlight / underline / strike through the selected text in the tool's colour."""
        if not self.doc:
            return
        if not self.doc.is_pdf:
            self._flash("Annotations need a PDF file")
            return
        if not self.sel:
            self._flash("Select some text first (drag over it)")
            return
        a, b = self.sel
        rgb = hex_rgb(self.tool_colors[kind])
        actions = []
        for q in range(a[0], b[0] + 1):
            rects = self._sel_line_rects(q)
            if not rects:
                continue
            page = self.doc[q]      # keep the page alive: annotations only hold a weak link to it
            try:
                quads = self._oriented_quads(page, q, rects)
                annot = getattr(page, f"add_{kind}_annot")(quads=quads)
                annot.set_colors(stroke=rgb)
                annot.update()
                actions.append({"op": "add", "page": q, "recipe": annot_recipe(annot),
                                "xref": annot.xref})
            except Exception as ex:
                self._flash(f"Could not annotate: {ex}")
                break
            finally:
                self._changed(q)
        shrink_store()
        self.sel = self.anchor = None
        self._push_step({"highlight": "highlight", "underline": "underline",
                         "strikeout": "strikethrough"}[kind], actions)
        if not self._stale:              # otherwise the refresh clears the selection in step
            self._draw_overlays()

    def _oriented_quads(self, page, p, rects):
        """One quad per line rectangle, turned to follow the text's reading direction so
        underlines land below the words even on rotated or upside-down pages."""
        try:
            lines = [(fitz.Rect(ln["bbox"]), ln["dir"])
                     for b in page.get_text("dict", flags=0)["blocks"] for ln in b.get("lines", ())]
        except Exception:
            lines = []
        shrink_store()
        dm = self.prm[p][1] if p in self.prm else None
        default = (dm.a, dm.b) if dm else (1.0, 0.0)     # text upright as displayed
        quads = []
        for r in rects:
            best, area = default, 0.0
            for lb, d in lines:
                i = fitz.Rect(r) & lb
                a = 0.0 if i.is_empty else max(0.0, i.width) * max(0.0, i.height)
                if a > area:
                    best, area = d, a
            quads.append(oriented_quad(r, *best))
        return quads

    def delete_annot_here(self):
        if not self.doc:
            return
        self.erase_step = []
        self._erase_at(*self._ctx_pos, top_only=True)
        step, self.erase_step = self.erase_step, None
        if step:
            self._push_step("delete", step)
        else:
            self._flash("No highlight, line or drawing under the cursor")

    def _changed(self, p):
        """Page p's annotations changed. Its picture is refreshed once, on idle, by swapping
        the new image in place - no blank frame, so nothing blinks."""
        self.words.pop(p, None)
        self.links.pop(p, None)
        self._stale.add(p)
        if self._stale_job is None:
            self._stale_job = self.root.after_idle(self._refresh_stale)
        self.dirty = True
        self._title()

    def _refresh_stale(self):
        self._stale_job = None
        stale, self._stale = self._stale, set()
        if not self.doc:
            return
        keep = []                  # old images stay alive until the new ones are on screen
        tlo, thi = self.t_vis
        need_redraw = False
        for p in sorted(stale):
            self.dlists.pop(p, None)                 # its drawing commands changed
            for key in [k for k in self.cache if k[0] == p]:
                img = self.cache.pop(key)[0]
                self.cache_bytes -= img_cost(img)
                keep.append(img)
            for key, item in list(self._tile_items.items()):
                if key[0] != p:
                    continue
                hit = self._tile(key)                # same square, re-rendered: swap in place
                if hit is not None:
                    self.canvas.itemconfigure(item, image=hit[0])
                else:
                    need_redraw = True
            for key in [k for k in self.tcache if k[0] == p]:
                img = self.tcache.pop(key)
                self.tcache_bytes -= img_cost(img)
                keep.append(img)
                if self._thumbs_visible() and tlo <= p <= thi and key == self._tkey(p):
                    self._thumb_render(p, key)
        shrink_store()
        self._draw_overlays()
        if self._thumbs_visible():
            self._thumb_redraw()
        if need_redraw:
            self._schedule_redraw()
        del keep

    def _create_from_recipe(self, p, r):
        page = self.doc[p]
        k = r["kind"]
        if k == "ink":
            a = page.add_ink_annot(r["geo"])
        else:
            v = r["geo"]
            quads = [fitz.Quad(v[i], v[i + 1], v[i + 2], v[i + 3]) for i in range(0, len(v) - 3, 4)]
            a = getattr(page, f"add_{k}_annot")(quads=quads)
        if r.get("stroke"):
            a.set_colors(stroke=r["stroke"])
        if k == "ink" and r.get("width"):
            a.set_border(width=r["width"])
        op = r.get("opacity")
        if op is not None and 0 <= op < 1:
            a.set_opacity(op)
        a.update()
        xref = a.xref
        self._changed(p)
        shrink_store()
        return xref

    def _delete_xref(self, p, xref):
        page = self.doc[p]
        try:
            a = page.load_annot(xref)
        except Exception:
            a = None
        if a is not None:
            page.delete_annot(a)
        self._changed(p)
        shrink_store()

    # ------------------------------------------------------------ undo / redo
    def _push_step(self, label, actions):
        if not actions:
            return
        self.undo_stack.append({"label": label, "actions": actions})
        del self.undo_stack[:-200]
        self.redo_stack.clear()
        self._update_undo_buttons()

    def _update_undo_buttons(self):
        self.b_undo.set_enabled(bool(self.undo_stack))
        self.b_redo.set_enabled(bool(self.redo_stack))

    def undo(self):
        if not self.doc:
            return
        if not self.undo_stack:
            self._flash("Nothing to undo")
            return
        step = self.undo_stack.pop()
        try:
            for act in reversed(step["actions"]):
                if act["op"] == "add":
                    self._delete_xref(act["page"], act["xref"])
                else:
                    act["xref"] = self._create_from_recipe(act["page"], act["recipe"])
        except Exception as ex:
            self._flash(f"Undo failed: {ex}")
        self.redo_stack.append(step)
        self._update_undo_buttons()
        self._flash(f"Undid {step['label']}")

    def redo(self):
        if not self.doc:
            return
        if not self.redo_stack:
            self._flash("Nothing to redo")
            return
        step = self.redo_stack.pop()
        try:
            for act in step["actions"]:
                if act["op"] == "add":
                    act["xref"] = self._create_from_recipe(act["page"], act["recipe"])
                else:
                    self._delete_xref(act["page"], act["xref"])
        except Exception as ex:
            self._flash(f"Redo failed: {ex}")
        self.undo_stack.append(step)
        self._update_undo_buttons()
        self._flash(f"Redid {step['label']}")

    # -------------------------------------------------------------------- pen
    def _in_page(self, p, cx, cy):
        w, h = self.sizes[p]
        x, y = self._px(p), self.tops[p]
        return x <= cx <= x + w and y <= cy <= y + h

    def _pen_start(self, e):
        self.stroke = None
        if not self.tops or not self.doc.is_pdf:
            return
        cx, cy = self._canvas_xy(e)
        p = self._page_at(cy)
        if self._in_page(p, cx, cy):
            self.stroke = {"page": p, "pts": [(cx, cy)]}
            self._draw_stroke()

    def _pen_move(self, e):
        st = self.stroke
        if not st:
            return
        H = self.canvas.winfo_height()
        if e.y < 0:
            self._scroll_by(-24 * self.S, smooth=False)
        elif e.y > H:
            self._scroll_by(24 * self.S, smooth=False)
        cx, cy = self._canvas_xy(e)
        p = st["page"]
        w, h = self.sizes[p]
        x0, y0 = self._px(p), self.tops[p]
        cx, cy = min(max(cx, x0), x0 + w), min(max(cy, y0), y0 + h)
        lx, ly = st["pts"][-1]
        if (cx - lx) ** 2 + (cy - ly) ** 2 >= 4:
            st["pts"].append((cx, cy))
            self._draw_stroke()

    def _draw_stroke(self):
        """Live preview of the stroke being drawn (it becomes a PDF ink annotation)."""
        c = self.canvas
        c.delete("stroke")
        st = self.stroke
        if not st:
            return
        pts = st["pts"]
        if len(pts) == 1:
            pts = pts + [(pts[0][0] + 0.5, pts[0][1] + 0.5)]
        c.create_line(*[v for xy in pts for v in xy], fill=self.tool_colors["pen"],
                      width=max(1.0, self.pen_width * self.zoom * self.dpi), capstyle="round",
                      joinstyle="round", smooth=True, tags="stroke")

    def _pen_end(self):
        # the live stroke stays on screen until the page is re-rendered with the ink in it
        st, self.stroke = self.stroke, None
        if not st or not self.doc:
            self.canvas.delete("stroke")
            return
        p = st["page"]
        pts = []
        for cx, cy in st["pts"]:
            q = self.s2p(p, cx, cy)
            if not pts or abs(q.x - pts[-1][0]) + abs(q.y - pts[-1][1]) > 0.3:
                pts.append((round(q.x, 2), round(q.y, 2)))
        if len(pts) == 1:
            pts.append((pts[0][0] + 0.3, pts[0][1] + 0.3))
        rec = {"kind": "ink", "geo": [pts], "stroke": hex_rgb(self.tool_colors["pen"]),
               "width": self.pen_width, "opacity": None}
        try:
            xref = self._create_from_recipe(p, rec)
        except Exception as ex:
            self.canvas.delete("stroke")
            self._flash(f"Could not draw: {ex}")
            return
        self._push_step("pen stroke", [{"op": "add", "page": p, "recipe": rec, "xref": xref}])

    # ----------------------------------------------------------------- eraser
    @staticmethod
    def _annot_hit(a, pt, tol):
        r = a.rect
        if not (r.x0 - tol <= pt.x <= r.x1 + tol and r.y0 - tol <= pt.y <= r.y1 + tol):
            return False
        v = a.vertices or []
        if a.type[0] == fitz.PDF_ANNOT_INK:
            reach = ((a.border or {}).get("width") or 1) / 2 + tol
            for stroke in v:
                pts = [fitz.Point(q[0], q[1]) for q in stroke]
                if len(pts) == 1 and ((pts[0].x - pt.x) ** 2 + (pts[0].y - pt.y) ** 2) ** .5 <= reach:
                    return True
                if any(seg_dist(pt, p1, p2) <= reach for p1, p2 in zip(pts, pts[1:])):
                    return True
            return False
        for i in range(0, len(v) - 3, 4):
            q = fitz.Quad(v[i], v[i + 1], v[i + 2], v[i + 3]).rect
            if q.x0 - tol <= pt.x <= q.x1 + tol and q.y0 - tol <= pt.y <= q.y1 + tol:
                return True
        return not v

    def _annots_under(self, cx, cy):
        """(page, [(xref, rect), ...]) of highlights / lines / drawings under a canvas point."""
        if not self.tops or not self.doc or not self.doc.is_pdf:
            return None, []
        p = self._page_at(cy)
        if not self._in_page(p, cx, cy):
            return p, []
        pt = self.s2p(p, cx, cy)
        tol = 5 * self.S / (self.zoom * self.dpi)
        hits = []
        try:
            for a in self.doc[p].annots(types=ERASABLE):
                if self._annot_hit(a, pt, tol):
                    hits.append((a.xref, fitz.Rect(a.rect)))
        except Exception:
            pass
        return p, hits

    def _erase_target(self, cx, cy):
        p, hits = self._annots_under(cx, cy)
        return (p, hits[-1][1]) if hits else None

    def _erase_at(self, cx, cy, top_only=False):
        """Remove what is under the pointer: a click takes only the top-most mark,
        a drag removes everything it passes over."""
        p, hits = self._annots_under(cx, cy)
        if not hits:
            return
        if top_only:
            hits = hits[-1:]
        page = self.doc[p]
        for xref, _ in hits:
            try:
                a = page.load_annot(xref)
                rec = annot_recipe(a)
                page.delete_annot(a)
            except Exception:
                continue
            if self.erase_step is not None and rec:
                self.erase_step.append({"op": "del", "page": p, "recipe": rec, "xref": xref})
        self._erase_hover = None
        self._changed(p)
        shrink_store()

    # ------------------------------------------------------------- OCR (text)
    def _ocr_button(self):
        if self.ocr_proc:
            self.ocr_stop()
        else:
            self.ocr_start()

    def _ocr_ctx_page(self):
        self.ocr_start([self._page_at(self._ctx_pos[1])])

    def ocr_start(self, pages=None):
        if not self.doc or self.ocr_proc:
            return
        if sys.platform != "win32":
            self.show_info("Text recognition uses the OCR engine built into Windows 10 / 11.",
                           kind="warn")
            return
        try:
            proc = subprocess.Popen(self_cmd() + ["--ocr-worker", self.path],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            req = {"password": self.password or "", "pages": pages, "start": self.cur}
            proc.stdin.write((json.dumps(req) + "\n").encode())
            proc.stdin.close()
        except Exception as ex:
            self.show_info(f"Could not start text recognition: {ex}", kind="warn")
            return
        self.ocr_proc = proc
        self.ocr_job += 1
        job = self.ocr_job
        self.ocr_q = queue.Queue()
        self.ocr_stats = {"total": 0, "seen": 0, "pages": 0, "words": 0, "forced": pages is not None}
        threading.Thread(target=self._ocr_reader, args=(proc, self.ocr_q), daemon=True).start()
        self.b_ocr.set_active(True)
        self.b_ocr.tip.text = "Stop text recognition"
        self.show_info("Starting text recognition...", actions=[("Stop", self.ocr_stop)],
                       kind="ocr", closable=False)
        self.root.after(100, lambda: self._ocr_poll(job))

    @staticmethod
    def _ocr_reader(proc, q):
        try:
            for line in iter(proc.stdout.readline, b""):
                try:
                    q.put(json.loads(line))
                except ValueError:
                    pass
        except Exception:
            pass
        q.put({"eof": True})

    def _ocr_poll(self, job):
        if job != self.ocr_job:
            return
        t0 = time.time()
        while time.time() - t0 < 0.06:
            try:
                msg = self.ocr_q.get_nowait()
            except queue.Empty:
                break
            if not self._ocr_msg(msg):
                return
        self.root.after(60, lambda: self._ocr_poll(job))

    def _ocr_msg(self, m):
        st = self.ocr_stats
        if "error" in m:
            self._ocr_end()
            self._ocr_error(m["error"])
            return False
        if "start" in m:
            st["total"] = m["start"]
            st["lang"] = m.get("lang", "")
            return True
        if "page" in m:
            st["seen"] += 1
            st["found"] = st.get("found", 0) + len(m.get("words") or ())
            if m.get("words") and self.doc:
                n = self._embed_ocr(m["page"], m["words"])
                if n:
                    st["pages"] += 1
                    st["words"] += n
            msg = f"Recognizing text...  page {st['seen']} of {st['total']}"
            if st["words"]:
                msg += f"  ·  {st['words']} words found"
            self.info_msg.config(text=msg)
            return True
        # "done" or "eof"
        self._ocr_end()
        if "eof" in m:
            self.show_info("Text recognition stopped unexpectedly.", kind="warn")
        elif st["words"]:
            pg = "page" if st["pages"] == 1 else "pages"
            self.show_info(f"Recognized {st['words']} words on {st['pages']} {pg}. You can now "
                           "select, copy and search it. Save to keep it in the PDF.",
                           actions=[("Save", self.save)], kind="ocr")
        elif st["forced"]:
            self.show_info("This page already has selectable text." if st.get("found")
                           else "No text was found on this page.", kind="ocr")
        else:
            self.show_info("No scanned pages needed recognition - this PDF already has text.",
                           kind="ocr")
        return False

    def _ocr_end(self):
        proc, self.ocr_proc = self.ocr_proc, None
        self.ocr_job += 1
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        self.b_ocr.set_active(False)
        if self.b_ocr.tip:
            self.b_ocr.tip.text = "Recognize text in scanned pages (Ctrl+R)"
        self.last_q = ""                     # let the next search see the new text

    def ocr_stop(self, quiet=False):
        if not self.ocr_proc:
            return
        words = self.ocr_stats.get("words", 0)
        self._ocr_end()
        if not quiet:
            self.show_info("Text recognition stopped." +
                           (" The text found so far is kept." if words else ""), kind="ocr")

    def _ocr_error(self, err):
        if err == "missing":
            cmd = "python -m pip install " + OCR_PKGS
            self.show_info("Text recognition needs the small Windows OCR bridge for Python.",
                           actions=[("Copy install command", lambda: (self._copy_text(cmd),
                                                                      self._flash("Command copied")))],
                           kind="warn")
        elif err == "nolang":
            self.show_info("Windows has no OCR language installed. Add one in Settings > "
                           "Time & language > Language & region.", kind="warn")
        else:
            self.show_info(f"Text recognition failed: {err}", kind="warn")

    def _embed_ocr(self, p, words):
        """Add recognized words as invisible text, exactly over the words in the image."""
        try:
            page = self.doc[p]
            dm, rm = page.derotation_matrix, page.rotation_matrix
            lin = fitz.Matrix(rm.a, rm.b, rm.c, rm.d, 0, 0)
            existing = [fitz.Rect(w[:4]) for w in page.get_text("words")]
            font = helv()
            asc, desc = font.ascender, font.descender
        except Exception:
            return 0
        lines = OrderedDict()
        for w in words:
            lines.setdefault(w[5], []).append(w)
        shape, n = None, 0
        for ln in lines.values():
            hs = sorted(w[3] - w[1] for w in ln)
            med = hs[len(hs) // 2]
            top, bot = min(w[1] for w in ln), max(w[3] for w in ln)
            straight = med > 0 and bot - top <= 1.6 * med
            for x0, y0, x1, y1, text, _ in ln:
                text = text.translate(ASCII_FIX).encode("latin-1", "replace").decode("latin-1").strip()
                t, b = (top, bot) if straight else (y0, y1)
                if not text or x1 - x0 < 0.5 or b - t < 0.5:
                    continue
                box = fitz.Rect(x0, t, x1, b) * dm
                if any(overlap(box, e) for e in existing):
                    continue                      # real text already there
                fs = (b - t) / (asc - desc)
                length = font.text_length(text, fontsize=fs)
                if length <= 0:
                    continue
                pt = fitz.Point(x0, b + desc * fs) * dm
                if shape is None:
                    shape = page.new_shape()
                shape.insert_text(pt, text, fontsize=fs, fontname="helv", render_mode=3,
                                  morph=(pt, fitz.Matrix((x1 - x0) / length, 1) * lin))
                n += 1
        shrink_store()
        if shape is not None and n:
            try:
                shape.commit()
            except Exception:
                return 0
            self.words.pop(p, None)
            self.dlists.pop(p, None)
            if self.sel and self.sel[0][0] <= p <= self.sel[1][0]:
                self.sel = None
            self.dirty = True
            self._title()
        return n

    # ------------------------------------------------------------ save / print
    def save(self):
        if not self.doc or not self.dirty:
            return
        try:
            if self.doc.can_save_incrementally():
                self.doc.saveIncr()
                self.dirty = False
                self._title()
                self._flash("Saved")
                if self.info_on and not self.ocr_proc:
                    self.hide_info()
                return
        except Exception:
            pass
        self.save_as()

    def save_as(self):
        if not self.doc:
            return
        p = filedialog.asksaveasfilename(defaultextension=".pdf", filetypes=[("PDF", "*.pdf")],
                                         initialfile=os.path.basename(self.path))
        if not p:
            return
        p = os.path.abspath(p)
        if p == self.path:
            messagebox.showinfo(APP, "Choose a different file name.")
            return
        try:
            self.doc.save(p, garbage=3, deflate=True)
        except Exception as ex:
            messagebox.showerror(APP, f"Save failed:\n{ex}")
            return
        self.dirty = False
        self.open(p)

    def print_doc(self):
        if not self.doc:
            return
        if self.dirty:
            self.save()
            if self.dirty:
                return
        try:
            os.startfile(self.path, "print")
        except Exception as ex:
            messagebox.showerror(APP, f"Print failed:\n{ex}")

    def properties(self):
        if not self.doc:
            return
        m = self.doc.metadata or {}
        lines = [f"File: {self.path}",
                 f"Size: {os.path.getsize(self.path) / 1048576:.2f} MB",
                 f"Pages: {self.doc.page_count}"]
        lines += [f"{k}: {v}" for k, v in m.items() if v]
        messagebox.showinfo("Document properties", "\n".join(lines))

    def shortcuts(self):
        messagebox.showinfo("Keyboard shortcuts", "\n".join([
            "Ctrl+O  open          Ctrl+S  save          Ctrl+P  print",
            "Ctrl+F  find           F3 / Shift+F3  next / previous match",
            "Ctrl+G  go to page     Alt+Left  back",
            "Ctrl+wheel, Ctrl+ +/-  zoom      Ctrl+0  fit width     Ctrl+9  fit page",
            "R  rotate      D / Shift+D  next / previous reading mode",
            "F4  sidebar     F11  focus mode     Esc  exit focus mode / clear selection",
            "Drag  select text      Double-click  select word      Ctrl+C  copy",
            "Ctrl+H  highlight selection      Ctrl+R  recognize text (OCR)",
            "Tools:  V select   H highlight   U underline   S strikethrough   P pen   E eraser",
            "Ctrl+Z  undo      Ctrl+Y  redo      Esc  back to Select",
            "Middle-drag  pan       Space / PgDn  next screen"]))


# ================================================================ OCR worker
def _needs_ocr(page):
    words = page.get_text("words")
    if len(words) >= 40:
        return False
    return not words or bool(page.get_images())


def ocr_worker(path):
    """Runs in its own process: recognizes text with Windows' OCR and prints JSON lines."""
    out = sys.stdout

    def send(**kw):
        out.write(json.dumps(kw) + "\n")
        out.flush()

    try:
        try:
            req = json.loads(sys.stdin.readline() or "{}")
        except ValueError:
            req = {}
        try:
            import asyncio
            from winrt.windows.media.ocr import OcrEngine
            from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat
            from winrt.windows.storage.streams import DataWriter
            import winrt.windows.foundation  # noqa: F401  (needed to await WinRT calls)
            import winrt.windows.foundation.collections  # noqa: F401
            import winrt.windows.globalization  # noqa: F401
        except Exception:
            send(error="missing")
            return
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            langs = list(OcrEngine.available_recognizer_languages)
            engine = OcrEngine.try_create_from_language(langs[0]) if langs else None
        if engine is None:
            send(error="nolang")
            return
        doc = fitz.open(path)
        if doc.needs_pass and not doc.authenticate(req.get("password") or ""):
            send(error="wrong password")
            return
        n = doc.page_count
        pages = req.get("pages")
        auto = pages is None
        if auto:
            start = max(0, min(int(req.get("start") or 0), n - 1))
            pages = list(range(start, n)) + list(range(start))
        pages = [p for p in pages if isinstance(p, int) and 0 <= p < n]
        send(start=len(pages), lang=engine.recognizer_language.display_name)
        maxdim = OcrEngine.max_image_dimension or 4000
        loop = asyncio.new_event_loop()

        async def recognize(bmp):
            return await engine.recognize_async(bmp)

        for p in pages:
            page = doc[p]
            if auto and not _needs_ocr(page):
                send(page=p, words=[])
                shrink_store(p)
                continue
            r = page.rect
            s = min(OCR_DPI / 72, (maxdim - 2) / max(r.width, r.height, 1))
            pix = page.get_pixmap(matrix=fitz.Matrix(s, s), colorspace=fitz.csGRAY,
                                  alpha=False, annots=False)
            dw = DataWriter()
            dw.write_bytes(pix.samples)
            bmp = SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), BitmapPixelFormat.GRAY8,
                                                         pix.width, pix.height)
            res = loop.run_until_complete(recognize(bmp))
            words = []
            for li, line in enumerate(res.lines):
                for w in line.words:
                    b = w.bounding_rect
                    words.append([round(b.x / s, 2), round(b.y / s, 2),
                                  round((b.x + b.width) / s, 2), round((b.y + b.height) / s, 2),
                                  w.text, li])
            send(page=p, words=words)
            pix = bmp = res = dw = None
            shrink_store(p)
        send(done=True)
    except Exception as ex:
        send(error=str(ex) or ex.__class__.__name__)


def check_launch(pdf=None):
    """Self-test for launchers and release builds; never shows a window. Writes a report to
    %TEMP%\\pagewing_launch_check.json: how the app was started and whether Tk, the logo,
    Pillow, psutil and MuPDF work (and, given a PDF, that it opens and renders)."""
    import tempfile
    report = {"argv": sys.argv, "executable": sys.executable, "prefix": sys.base_prefix,
              "self_cmd": self_cmd(), "version": VERSION,
              "frozen": bool(getattr(sys, "frozen", False)),
              "mupdf": getattr(fitz, "VersionFitz", None), "psutil": _PROC is not None,
              "pillow": pil_image() is not None}
    try:
        root = tk.Tk()
        root.withdraw()
        report["tk"] = str(root.tk.call("info", "patchlevel"))
        report["logo_px"] = tk.PhotoImage(master=root, data=logo_png(32)).width()
        root.destroy()
    except Exception as ex:
        report["tk"] = f"error: {ex}"
    if pdf:
        try:
            with fitz.open(pdf) as doc:
                pix = doc[0].get_pixmap(matrix=fitz.Matrix(0.25, 0.25))
                report["pdf"] = {"pages": doc.page_count, "render": [pix.width, pix.height]}
        except Exception as ex:
            report["pdf"] = f"error: {ex}"
    with open(os.path.join(tempfile.gettempdir(), "pagewing_launch_check.json"), "w",
              encoding="utf-8") as f:
        json.dump(report, f)


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--ocr-worker":
        ocr_worker(sys.argv[2])
        return
    if sys.argv[1:2] == ["--check-launch"]:
        check_launch(sys.argv[2] if len(sys.argv) > 2 else None)
        return
    if sys.platform == "win32":
        try:      # own taskbar button and icon, instead of being grouped with Python
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Pagewing.Viewer")
        except Exception:
            pass
    root = tk.Tk()
    path = sys.argv[1] if len(sys.argv) > 1 else None
    app = Viewer(root, path)
    root.after(50, app._titlebar)
    root.mainloop()


if __name__ == "__main__":
    main()
