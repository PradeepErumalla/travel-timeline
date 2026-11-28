"""
Image -> PDF Collage  (Windows desktop app, Python / Tkinter)

Install:   pip install pillow pillow-heif reportlab pymupdf
Run:       python image_pdf_collage.py
Build EXE: pip install pyinstaller
           pyinstaller --noconsole --onefile --name ImagePDFCollage image_pdf_collage.py

Features
  * Add up to 100 images from decodable image files (including HEIC) and PDF pages
  * Convert every imported image to JPEG before previewing and exporting
  * 8 images per A4 page by default (last page holds the remainder)
  * Clipping-mask frames: every image is cover-fitted into a rectangular frame
  * Random template layouts (or fixed 2x4 grid) - all frames square-cornered,
    never rotated
  * Block border around every frame, 2 px by default, adjustable (0-12 px)
  * On-screen editing: drag = pan, mouse wheel = zoom, sliders for brightness /
    contrast / saturation / sharpness, grayscale, rotate image, flip image
  * Download: images are cropped to their frame, capped at 300 dpi, saved as
    optimized JPEG and the PDF is stream-compressed (visually lossless, small file)
"""
import io
import math
import os
import random
import threading
import tkinter as tk
from datetime import datetime
from tkinter import ttk, filedialog, messagebox, colorchooser

from PIL import Image, ImageOps, ImageEnhance, ImageTk
import pymupdf
from pillow_heif import register_heif_opener
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas

register_heif_opener()

A4W, A4H = A4            # 595.27 x 841.89 pt
PAGE_SIZES = {
    "A4": (595.27, 841.89),
    "Desktop": (1920, 1080)
}
PER_PAGE = 8
MAX_IMAGES = 100
PX = 0.75                # 1 CSS px = 0.75 pt
EXPORT_DPI = 300
RES = Image.Resampling.LANCZOS


def parse_datetime(value):
    if not value:
        return None
    value = str(value).strip()
    if value.startswith("D:"):
        value = value[2:]
    for fmt, length in (
        ("%Y:%m:%d %H:%M:%S", 19),
        ("%Y-%m-%d %H:%M:%S", 19),
        ("%Y%m%d%H%M%S", 14),
    ):
        try:
            return datetime.strptime(value[:length], fmt)
        except (TypeError, ValueError):
            pass
    return None


def capture_datetime(path):
    """Return an image/PDF capture or modification timestamp for chronological sorting."""
    exif_datetime = None
    try:
        with Image.open(path) as image:
            exif = image.getexif()
            for tag in (36867, 36868, 306):  # DateTimeOriginal, DateTimeDigitized, DateTime
                exif_datetime = parse_datetime(exif.get(tag))
                if exif_datetime is not None:
                    break
    except Exception:
        pass

    if exif_datetime is not None:
        return exif_datetime

    try:
        document = pymupdf.open(path)
        try:
            metadata = document.metadata or {}
            for key in ("creationDate", "modDate"):
                exif_datetime = parse_datetime(metadata.get(key))
                if exif_datetime is not None:
                    break
        finally:
            document.close()
    except Exception:
        pass

    if exif_datetime is not None:
        return exif_datetime

    try:
        return datetime.fromtimestamp(os.path.getmtime(path))
    except Exception:
        return datetime.min


def page_dimensions(size_name, orientation):
    w, h = PAGE_SIZES[size_name]
    if orientation == "Landscape":
        w, h = max(w, h), min(w, h)
    else:
        w, h = min(w, h), max(w, h)
    return w, h


def image_to_jpeg(image):
    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        rgb = Image.new("RGB", rgba.size, "white")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        image = rgb
    else:
        image = image.convert("RGB")
    output = io.BytesIO()
    image.save(output, "JPEG", quality=95, optimize=True)
    return output.getvalue()


def convert_file_to_jpegs(path, max_pages, progress=None):
    try:
        with Image.open(path) as image:
            jpeg_data = image_to_jpeg(image)
            if progress:
                progress(1, 1)
            return [(None, jpeg_data)], False
    except Exception as image_error:
        try:
            document = pymupdf.open(path)
        except Exception as pdf_error:
            raise ValueError(
                f"Not a readable image or PDF ({image_error}; {pdf_error})"
            ) from pdf_error

    try:
        if not document.is_pdf:
            raise ValueError("File is not a supported image or PDF")
        if document.is_encrypted and not document.authenticate(""):
            raise ValueError("PDF is password-protected")
        if document.page_count == 0:
            raise ValueError("PDF contains no pages")
        page_count = min(document.page_count, max_pages)
        images = []
        for page_number in range(page_count):
            pixmap = document[page_number].get_pixmap(
                matrix=pymupdf.Matrix(2, 2), alpha=False)
            images.append((page_number, pixmap.tobytes("jpeg", jpg_quality=95)))
            if progress:
                progress(page_number + 1, page_count)
        return images, document.page_count > max_pages
    finally:
        document.close()


# --------------------------------------------------------------------------- #
#  Image item                                                                 #
# --------------------------------------------------------------------------- #
class Item:
    def __init__(self, path, jpeg_data, page_number=None):
        self.path = path
        self.jpeg_data = jpeg_data
        self.page_number = page_number
        self.capture_datetime = capture_datetime(path)
        self.identity = (os.path.normcase(os.path.abspath(path)), page_number)
        self.zoom = 1.0
        self.cx = 0.5
        self.cy = 0.5
        self.bri = self.con = self.sat = self.shp = 1.0
        self.gray = False
        self.rot = 0            # clockwise quarter turns of the IMAGE (never the frame)
        self.flip = False
        self._thumb = None
        self._pimg = None
        self._pkey = None

    def apply_tf(self, im):
        for _ in range(self.rot % 4):
            im = im.transpose(Image.Transpose.ROTATE_270)
        if self.flip:
            im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        return im

    def preview_base(self):
        if self._thumb is None:
            im = Image.open(io.BytesIO(self.jpeg_data))
            im.thumbnail((1600, 1600), RES)
            self._thumb = im
        key = (self.rot % 4, self.flip)
        if self._pkey != key:
            self._pimg = self.apply_tf(self._thumb)
            self._pkey = key
        return self._pimg

    def enhance(self, im):
        if self.gray:
            im = im.convert("L").convert("RGB")
        if self.bri != 1.0:
            im = ImageEnhance.Brightness(im).enhance(self.bri)
        if self.con != 1.0:
            im = ImageEnhance.Contrast(im).enhance(self.con)
        if self.sat != 1.0 and not self.gray:
            im = ImageEnhance.Color(im).enhance(self.sat)
        if self.shp != 1.0:
            im = ImageEnhance.Sharpness(im).enhance(self.shp)
        return im

    def crop_box(self, iw, ih, fa):
        """Largest box with frame aspect `fa` (cover fit), divided by zoom."""
        if iw / ih > fa:
            ch = float(ih)
            cw = ch * fa
        else:
            cw = float(iw)
            ch = cw / fa
        cw /= self.zoom
        ch /= self.zoom
        x0 = min(max(self.cx * iw - cw / 2, 0), iw - cw)
        y0 = min(max(self.cy * ih - ch / 2, 0), ih - ch)
        return x0, y0, x0 + cw, y0 + ch


# --------------------------------------------------------------------------- #
#  Layout templates (unit rectangles, square corners, no rotation)            #
# --------------------------------------------------------------------------- #
def grid_layout(n):
    if n <= 0:
        return []
    if n <= 2:
        h = 1.0 / n
        return [(0, i * h, 1, h) for i in range(n)]
    rows = math.ceil(n / 2)
    h = 1.0 / rows
    out = []
    for i in range(n):
        r, c = divmod(i, 2)
        if i == n - 1 and n % 2 == 1:
            out.append((0, r * h, 1, h))
        else:
            out.append((c * 0.5, r * h, 0.5, h))
    return out


def random_layout(n, rng=random, page_w=None, page_h=None):
    if n <= 2:
        return grid_layout(n)
    page_w = A4W if page_w is None else page_w
    page_h = A4H if page_h is None else page_h

    def split(x, y, w, h, k):
        if k == 1:
            return [(x, y, w, h)]
        a = rng.randint(1, k - 1)
        frac = min(0.72, max(0.28, (a / k) * rng.uniform(0.9, 1.1)))
        wide = w * page_w >= h * page_h
        cut_vertical = wide if rng.random() < 0.75 else not wide
        if cut_vertical:
            return (split(x, y, w * frac, h, a) +
                    split(x + w * frac, y, w * (1 - frac), h, k - a))
        return (split(x, y, w, h * frac, a) +
                split(x, y + h * frac, w, h * (1 - frac), k - a))

    for _ in range(400):
        cells = split(0.0, 0.0, 1.0, 1.0, n)
        if all(0.45 <= (w * page_w) / (h * page_h) <= 2.2 for _, _, w, h in cells):
            rng.shuffle(cells)
            return cells
    return grid_layout(n)


# --------------------------------------------------------------------------- #
#  Export                                                                     #
# --------------------------------------------------------------------------- #
def export_pdf(path, jobs, border_pt, border_hex, jpeg_q, state, page_w, page_h):
    c = rl_canvas.Canvas(path, pagesize=(page_w, page_h), pageCompression=1)
    c.setTitle("Image Collage")
    sub = 0 if jpeg_q >= 90 else 2          # 4:4:4 at high quality, else 4:2:0
    for page in jobs:
        for item, (x, y, w, h) in page:
            im = Image.open(io.BytesIO(item.jpeg_data))
            im = item.apply_tf(im)
            iw, ih = im.size
            box = item.crop_box(iw, ih, w / h)
            box = tuple(int(round(v)) for v in box)
            im = im.crop(box)
            tw = max(1, round(w / 72 * EXPORT_DPI))
            th = max(1, round(h / 72 * EXPORT_DPI))
            if im.width > tw:                # downscale only, never upscale
                im = im.resize((tw, th), RES)
            im = item.enhance(im)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=jpeg_q, optimize=True,
                    progressive=True, subsampling=sub)
            buf.seek(0)
            c.drawImage(ImageReader(buf), x, page_h - y - h, w, h)
            if border_pt > 0:
                c.setLineWidth(border_pt)
                c.setStrokeColor(HexColor(border_hex))
                c.setLineJoin(0)
                c.rect(x + border_pt / 2, page_h - y - h + border_pt / 2,
                       w - border_pt, h - border_pt, stroke=1, fill=0)
            state["done"] += 1
        c.showPage()
    c.save()


# --------------------------------------------------------------------------- #
#  Application                                                                #
# --------------------------------------------------------------------------- #
class App:
    def __init__(self, root):
        self.root = root
        root.title("Image to PDF Collage")
        root.geometry("1320x880")
        root.minsize(1000, 700)

        self.items = []
        self.sel = None
        self.page = 0
        self.layouts = {}
        self.photos_per_page = {}
        self.hit = []
        self._photos = []
        self._lock = False
        self._drag = None
        self._exp = None
        self._imp = None

        # global settings
        self.v_border = tk.DoubleVar(value=2)
        self.v_gap = tk.DoubleVar(value=4)
        self.v_margin = tk.DoubleVar(value=14)
        self.v_mode = tk.StringVar(value="Random")
        self.v_quality = tk.IntVar(value=85)
        self.v_per_page = tk.IntVar(value=8)
        self.v_page_size = tk.StringVar(value="A4")
        self.v_orientation = tk.StringVar(value="Portrait")
        self.page_w, self.page_h = page_dimensions("A4", "Portrait")
        self.border_color = "#000000"

        # per-image vars
        self.v_bri = tk.DoubleVar(value=1)
        self.v_con = tk.DoubleVar(value=1)
        self.v_sat = tk.DoubleVar(value=1)
        self.v_shp = tk.DoubleVar(value=1)
        self.v_zoom = tk.DoubleVar(value=1)
        self.v_gray = tk.BooleanVar(value=False)

        self._build_ui()
        self.root.bind("<Left>", lambda e: self.go(-1))
        self.root.bind("<Right>", lambda e: self.go(1))

    # ---- UI ---------------------------------------------------------------
    def _build_ui(self):
        left = ttk.Frame(self.root)
        left.pack(side="left", fill="both", expand=True)
        self.canvas = tk.Canvas(left, bg="#6b6b6b", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self.redraw())
        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag", None))
        self.canvas.bind("<MouseWheel>", self.on_wheel)

        nav = ttk.Frame(left)
        nav.pack(fill="x", pady=4)
        ttk.Button(nav, text="< Prev", command=lambda: self.go(-1)).pack(side="left", padx=6)
        self.lbl_page = ttk.Label(nav, text="No images")
        self.lbl_page.pack(side="left", padx=10)
        ttk.Button(nav, text="Next >", command=lambda: self.go(1)).pack(side="left")
        ttk.Button(nav, text="Shuffle this page", command=self.shuffle_page).pack(side="right", padx=6)
        ttk.Button(nav, text="Shuffle all pages", command=self.shuffle_all).pack(side="right")

        right = ttk.Frame(self.root, width=310)
        right.pack(side="right", fill="y", padx=8, pady=8)
        right.pack_propagate(False)

        f = ttk.LabelFrame(right, text="Images (max 100)")
        f.pack(fill="x", pady=3)
        r = ttk.Frame(f); r.pack(fill="x", padx=4, pady=3)
        self.btn_add = ttk.Button(r, text="Add files...", command=self.add_images)
        self.btn_add.pack(side="left")
        self.btn_remove = ttk.Button(r, text="Remove", command=self.remove_sel)
        self.btn_remove.pack(side="left", padx=3)
        self.btn_clear = ttk.Button(r, text="Clear", command=self.clear_all)
        self.btn_clear.pack(side="left")
        r = ttk.Frame(f); r.pack(fill="x", padx=4, pady=3)
        self.btn_move_left = ttk.Button(r, text="Move <-", command=lambda: self.move_sel(-1))
        self.btn_move_left.pack(side="left")
        self.btn_move_right = ttk.Button(r, text="Move ->", command=lambda: self.move_sel(1))
        self.btn_move_right.pack(side="left", padx=3)
        self.lbl_count = ttk.Label(f, text="0 / 100")
        self.lbl_count.pack(anchor="w", padx=6)
        self.upload_status = ttk.Label(f, text="Ready", foreground="#555")
        self.upload_status.pack(anchor="w", padx=6)
        self.upload_progress = ttk.Progressbar(f, mode="determinate", maximum=100)
        self.upload_progress.pack(fill="x", padx=6, pady=(0, 4))

        f = ttk.LabelFrame(right, text="Page settings")
        f.pack(fill="x", pady=3)
        r = ttk.Frame(f); r.pack(fill="x", padx=4, pady=2)
        ttk.Label(r, text="Page size").pack(side="left")
        cb_size = ttk.Combobox(r, textvariable=self.v_page_size,
                                values=["A4", "Desktop"],
                                state="readonly", width=18)
        cb_size.pack(side="right")
        cb_size.bind("<<ComboboxSelected>>", lambda e: self.on_page_settings_changed())
        r = ttk.Frame(f); r.pack(fill="x", padx=4, pady=2)
        ttk.Label(r, text="Orientation").pack(side="left")
        cb_orientation = ttk.Combobox(r, textvariable=self.v_orientation,
                                        values=["Portrait", "Landscape"],
                                        state="readonly", width=12)
        cb_orientation.pack(side="right")
        cb_orientation.bind("<<ComboboxSelected>>", lambda e: self.on_page_settings_changed())

        f = ttk.LabelFrame(right, text="Page layout")
        f.pack(fill="x", pady=3)
        r = ttk.Frame(f); r.pack(fill="x", padx=4, pady=2)
        ttk.Label(r, text="Template").pack(side="left")
        cb = ttk.Combobox(r, textvariable=self.v_mode, values=["Random", "Grid 2x4"],
                          state="readonly", width=12)
        cb.pack(side="right")
        cb.bind("<<ComboboxSelected>>", lambda e: self.redraw())
        r = ttk.Frame(f); r.pack(fill="x", padx=4, pady=2)
        ttk.Label(r, text="Photos / page").pack(side="left")
        self.sp_per_page = ttk.Spinbox(r, from_=1, to=10,
                                       textvariable=self.v_per_page, width=5,
                                       command=self.on_per_page_changed)
        self.sp_per_page.pack(side="right")
        self.sp_per_page.bind("<Return>", lambda e: self.on_per_page_changed())
        self.sp_per_page.bind("<<Increment>>", lambda e: self.on_per_page_changed())
        self.sp_per_page.bind("<<Decrement>>", lambda e: self.on_per_page_changed())
        self._scale(f, "Border (px)", self.v_border, 0, 12, 1, self.redraw)
        self._scale(f, "Gap (pt)", self.v_gap, 0, 20, 1, self.redraw)
        self._scale(f, "Margin (pt)", self.v_margin, 0, 40, 1, self.redraw)
        r = ttk.Frame(f); r.pack(fill="x", padx=4, pady=3)
        ttk.Label(r, text="Border colour").pack(side="left")
        self.btn_color = tk.Button(r, bg=self.border_color, width=4, relief="flat",
                                   command=self.pick_color)
        self.btn_color.pack(side="right")

        f = ttk.LabelFrame(right, text="Edit selected image")
        f.pack(fill="x", pady=3)
        self._scale(f, "Zoom", self.v_zoom, 1, 6, 0.05, self.on_adjust)
        self._scale(f, "Brightness", self.v_bri, 0.5, 1.5, 0.05, self.on_adjust)
        self._scale(f, "Contrast", self.v_con, 0.5, 1.5, 0.05, self.on_adjust)
        self._scale(f, "Saturation", self.v_sat, 0, 2, 0.05, self.on_adjust)
        self._scale(f, "Sharpness", self.v_shp, 0, 3, 0.1, self.on_adjust)
        r = ttk.Frame(f); r.pack(fill="x", padx=4, pady=3)
        ttk.Checkbutton(r, text="Grayscale", variable=self.v_gray,
                        command=self.on_adjust).pack(side="left")
        r = ttk.Frame(f); r.pack(fill="x", padx=4, pady=3)
        ttk.Button(r, text="Rotate image 90", command=self.rotate_img).pack(side="left")
        ttk.Button(r, text="Flip", command=self.flip_img).pack(side="left", padx=3)
        ttk.Button(r, text="Reset", command=self.reset_img).pack(side="left")
        ttk.Label(f, text="Drag in frame = pan   |   Wheel = zoom",
                  foreground="#555").pack(anchor="w", padx=6, pady=2)

        f = ttk.LabelFrame(right, text="Download")
        f.pack(fill="x", pady=3)
        r = ttk.Frame(f); r.pack(fill="x", padx=4, pady=2)
        ttk.Label(r, text="JPEG quality").pack(side="left")
        ttk.Spinbox(r, from_=60, to=95, textvariable=self.v_quality, width=5).pack(side="right")
        ttk.Label(f, text="85 = smallest size with no visible loss",
                  foreground="#555").pack(anchor="w", padx=6)
        self.progress = ttk.Progressbar(f, mode="determinate")
        self.progress.pack(fill="x", padx=6, pady=4)
        ttk.Button(f, text="Download PDF", command=self.download).pack(fill="x", padx=6, pady=4)

       

    def _scale(self, parent, label, var, lo, hi, res, cmd):
        r = ttk.Frame(parent)
        r.pack(fill="x", padx=4)
        ttk.Label(r, text=label, width=12).pack(side="left")
        tk.Scale(r, variable=var, from_=lo, to=hi, resolution=res, orient="horizontal",
                 showvalue=True, length=170, command=lambda v: cmd()).pack(side="right")

    def on_per_page_changed(self):
        try:
            value = int(self.v_per_page.get())
        except (TypeError, ValueError):
            value = self.photos_per_page.get(self.page, 8)
        value = min(10, max(1, value))
        self.v_per_page.set(value)
        self.photos_per_page[self.page] = value
        self.layouts.clear()
        self.page = min(self.page, max(0, self.pages() - 1))
        self.redraw()

    def count_for_page(self, p):
        return self.photos_per_page.get(p, 8)

    def page_start(self, p):
        start = 0
        for page in range(p):
            start += self.count_for_page(page)
        return start

    # ---- Layout helpers -----------------------------------------------------
    def pages(self):
        if not self.items:
            return 1
        used = 0
        p = 0
        while used < len(self.items):
            used += self.count_for_page(p)
            p += 1
        return p

    def page_range(self, p):
        start = self.page_start(p)
        return range(start, min(len(self.items), start + self.count_for_page(p)))

    def get_layout(self, p):
        n = len(self.page_range(p))
        mode = self.v_mode.get()
        e = self.layouts.get(p)
        if e is None or e[0] != n or e[1] != mode:
            rects = (random_layout(n, page_w=self.page_w, page_h=self.page_h)
                     if mode == "Random" else grid_layout(n))
            e = (n, mode, rects)
            self.layouts[p] = e
        return e[2]

    def frame_rect(self, p, k):
        ux, uy, uw, uh = self.get_layout(p)[k]
        m = self.v_margin.get()
        cw, ch = self.page_w - 2 * m, self.page_h - 2 * m
        g = self.v_gap.get() / 2
        return (m + ux * cw + g, m + uy * ch + g, uw * cw - 2 * g, uh * ch - 2 * g)

    def shuffle_page(self):
        self.layouts.pop(self.page, None)
        self.redraw()

    def shuffle_all(self):
        self.layouts.clear()
        self.redraw()

    # ---- Drawing --------------------------------------------------------------
    def redraw(self):
        c = self.canvas
        c.delete("all")
        self._photos = []
        self.hit = []
        cw, ch = c.winfo_width(), c.winfo_height()
        if cw < 50 or ch < 50:
            return

        if self.items:
            self.page = min(self.page, self.pages() - 1)
            self.v_per_page.set(self.count_for_page(self.page))

        s = min((cw - 24) / self.page_w, (ch - 24) / self.page_h)
        ox, oy = (cw - self.page_w * s) / 2, (ch - self.page_h * s) / 2
        c.create_rectangle(ox + 4, oy + 4, ox + self.page_w * s + 4, oy + self.page_h * s + 4,
                           fill="#4a4a4a", outline="")
        c.create_rectangle(ox, oy, ox + self.page_w * s, oy + self.page_h * s, fill="white", outline="")

        self.page = min(self.page, self.pages() - 1)
        n_total = len(self.items)
        self.lbl_count.config(text=f"{n_total} / {MAX_IMAGES}")
        self.lbl_page.config(text=f"Page {self.page + 1} / {self.pages()}"
                             if n_total else "No images - click Add images")

        bw = self.v_border.get() * PX
        for k, g in enumerate(self.page_range(self.page)):
            item = self.items[g]
            x, y, w, h = self.frame_rect(self.page, k)
            px0, py0 = ox + x * s, oy + y * s
            fw, fh = max(1, round(w * s)), max(1, round(h * s))
            try:
                base = item.preview_base()
                iw, ih = base.size
                box = item.crop_box(iw, ih, w / h)
                im = base.crop(tuple(int(round(v)) for v in box)).resize((fw, fh), Image.Resampling.BILINEAR)
                im = item.enhance(im)
                ph = ImageTk.PhotoImage(im)
                self._photos.append(ph)
                c.create_image(round(px0), round(py0), image=ph, anchor="nw")
                src_w, src_h = box[2] - box[0], box[3] - box[1]
            except Exception:
                c.create_rectangle(px0, py0, px0 + fw, py0 + fh, fill="#ddd", outline="")
                c.create_text(px0 + fw / 2, py0 + fh / 2, text="cannot read image")
                iw = ih = src_w = src_h = 1
            if bw > 0:
                lw = max(1, round(bw * s))
                c.create_rectangle(px0 + lw / 2, py0 + lw / 2, px0 + fw - lw / 2, py0 + fh - lw / 2,
                                   outline=self.border_color, width=lw)
            if g == self.sel:
                c.create_rectangle(px0 + 1, py0 + 1, px0 + fw - 1, py0 + fh - 1,
                                   outline="#1e90ff", width=2, dash=(6, 4))
            self.hit.append((px0, py0, px0 + fw, py0 + fh, g, src_w, src_h, iw, ih, fw, fh))

    # ---- Interaction ----------------------------------------------------------
    def find(self, ex, ey):
        for h in self.hit:
            if h[0] <= ex <= h[2] and h[1] <= ey <= h[3]:
                return h
        return None

    def select(self, g):
        self.sel = g
        self.load_sel()

    def on_press(self, e):
        h = self.find(e.x, e.y)
        if not h:
            return
        self.select(h[4])
        it = self.items[h[4]]
        self._drag = (e.x, e.y, it.cx, it.cy, h)
        self.redraw()

    def on_drag(self, e):
        if not self._drag:
            return
        x0, y0, cx0, cy0, h = self._drag
        it = self.items[h[4]]
        _, _, _, _, _, sw, sh, iw, ih, fw, fh = h
        it.cx = min(1, max(0, cx0 - (e.x - x0) * (sw / fw) / iw))
        it.cy = min(1, max(0, cy0 - (e.y - y0) * (sh / fh) / ih))
        self.redraw()

    def on_wheel(self, e):
        h = self.find(e.x, e.y)
        if not h:
            return
        self.select(h[4])
        it = self.items[h[4]]
        it.zoom = min(6, max(1, it.zoom * (1.1 if e.delta > 0 else 1 / 1.1)))
        self.load_sel()
        self.redraw()

    def load_sel(self):
        if self.sel is None or self.sel >= len(self.items):
            return
        it = self.items[self.sel]
        self._lock = True
        self.v_zoom.set(round(it.zoom, 2)); self.v_bri.set(it.bri)
        self.v_con.set(it.con); self.v_sat.set(it.sat); self.v_shp.set(it.shp)
        self.v_gray.set(it.gray)
        self._lock = False

    def on_adjust(self):
        if self._lock or self.sel is None or self.sel >= len(self.items):
            return
        it = self.items[self.sel]
        it.zoom = self.v_zoom.get(); it.bri = self.v_bri.get(); it.con = self.v_con.get()
        it.sat = self.v_sat.get(); it.shp = self.v_shp.get(); it.gray = self.v_gray.get()
        self.redraw()

    def rotate_img(self):
        if self.sel is not None:
            it = self.items[self.sel]
            it.rot = (it.rot + 1) % 4
            it.cx = it.cy = 0.5
            self.redraw()

    def flip_img(self):
        if self.sel is not None:
            self.items[self.sel].flip = not self.items[self.sel].flip
            self.redraw()

    def reset_img(self):
        if self.sel is not None:
            it = self.items[self.sel]
            it.zoom = 1.0; it.cx = it.cy = 0.5
            it.bri = it.con = it.sat = it.shp = 1.0
            it.gray = False; it.rot = 0; it.flip = False
            self.load_sel()
            self.redraw()

    def pick_color(self):
        col = colorchooser.askcolor(color=self.border_color, title="Border colour")[1]
        if col:
            self.border_color = col
            self.btn_color.config(bg=col)
            self.redraw()

    def go(self, d):
        self.page = min(self.pages() - 1, max(0, self.page + d))
        self.redraw()

    def on_page_settings_changed(self):
        size = self.v_page_size.get()
        orientation = self.v_orientation.get()
        self.page_w, self.page_h = page_dimensions(size, orientation)
        self.layouts.clear()
        self.page = 0
        self.redraw()

    # ---- Image list ---------------------------------------------------------
    def add_images(self):
        if self._imp is not None:
            return
        room = MAX_IMAGES - len(self.items)
        if room <= 0:
            messagebox.showinfo("Limit", f"You already have {MAX_IMAGES} images.")
            return
        paths = filedialog.askopenfilenames(
            title="Select image files or PDFs",
            filetypes=[("All files", "*.*")])
        if not paths:
            return
        state = {
            "progress": 0,
            "message": "Preparing files...",
            "results": [],
            "errors": [],
            "limit_reached": False,
            "finished": False,
            "fatal_error": None,
        }
        self._imp = state
        for button in (self.btn_add, self.btn_remove, self.btn_clear,
                       self.btn_move_left, self.btn_move_right):
            button.config(state="disabled")
        self.upload_progress.config(value=0)
        self.upload_status.config(text=state["message"])

        existing_identities = {item.identity for item in self.items}
        existing_count = len(self.items)

        def work():
            results = []
            errors = []
            limit_reached = False
            try:
                ordered_paths = sorted(
                    paths,
                    key=lambda path: (
                        capture_datetime(path),
                        os.path.normcase(os.path.abspath(path)),
                    ),
                )
                for file_index, path in enumerate(ordered_paths):
                    remaining = MAX_IMAGES - existing_count - len(results)
                    if remaining <= 0:
                        limit_reached = True
                        break

                    filename = os.path.basename(path)
                    state["progress"] = 100 * file_index / len(ordered_paths)
                    state["message"] = f"Converting {file_index + 1}/{len(ordered_paths)}: {filename}"

                    def report_file_progress(done, total):
                        fraction = done / max(total, 1)
                        state["progress"] = 100 * (file_index + fraction) / len(ordered_paths)
                        state["message"] = (
                            f"Converting {file_index + 1}/{len(ordered_paths)}: {filename} "
                            f"(page {done}/{total})"
                        )

                    try:
                        converted, truncated = convert_file_to_jpegs(
                            path, remaining, report_file_progress)
                        for page_number, jpeg_data in converted:
                            item = Item(path, jpeg_data, page_number)
                            if item.identity not in existing_identities:
                                results.append(item)
                                existing_identities.add(item.identity)
                        limit_reached = limit_reached or truncated
                    except Exception as ex:
                        errors.append(f"{filename}: {ex}")

                    state["progress"] = 100 * (file_index + 1) / len(ordered_paths)
                    state["message"] = f"Processed {file_index + 1}/{len(ordered_paths)} files"

                results.sort(key=lambda item: (
                    item.capture_datetime,
                    os.path.normcase(os.path.abspath(item.path)),
                    -1 if item.page_number is None else item.page_number,
                ))
                state["results"] = results
                state["errors"] = errors
                state["limit_reached"] = limit_reached
            except Exception as ex:
                state["fatal_error"] = str(ex)
            finally:
                state["finished"] = True

        threading.Thread(target=work, daemon=True).start()
        self.root.after(100, self.poll_import)

    def poll_import(self):
        state = self._imp
        if state is None:
            return
        self.upload_progress.config(value=state["progress"])
        self.upload_status.config(text=state["message"])
        if not state["finished"]:
            self.root.after(100, self.poll_import)
            return

        self._imp = None
        for button in (self.btn_add, self.btn_remove, self.btn_clear,
                       self.btn_move_left, self.btn_move_right):
            button.config(state="normal")
        if state["fatal_error"]:
            self.upload_status.config(text="Import failed")
            messagebox.showerror("Add files failed", state["fatal_error"])
            return

        self.items.extend(state["results"])
        self.items.sort(key=lambda item: (
            item.capture_datetime,
            os.path.normcase(os.path.abspath(item.path)),
            -1 if item.page_number is None else item.page_number,
        ))
        if self.sel is None and self.items:
            self.sel = 0
        self.redraw()
        added = len(state["results"])
        notices = []
        if state["limit_reached"]:
            notices.append(f"Only {MAX_IMAGES} images can be added; extra pages/files were skipped.")
        if state["errors"]:
            shown = state["errors"][:8]
            if len(state["errors"]) > len(shown):
                shown.append(f"...and {len(state['errors']) - len(shown)} more file(s).")
            notices.append("Could not convert:\n" + "\n".join(shown))
        self.upload_status.config(text=f"Added {added} image(s)")
        if notices:
            messagebox.showinfo("Add files", f"Added {added} image(s).\n\n" + "\n\n".join(notices))

    def remove_sel(self):
        if self.sel is not None and self.sel < len(self.items):
            del self.items[self.sel]
            self.sel = min(self.sel, len(self.items) - 1) if self.items else None
            self.redraw()

    def clear_all(self):
        if self.items and messagebox.askyesno("Clear", "Remove all images?"):
            self.items.clear()
            self.layouts.clear()
            self.photos_per_page.clear()
            self.sel = None
            self.page = 0
            self.v_per_page.set(8)
            self.redraw()

    def move_sel(self, d):
        if self.sel is None:
            return
        j = self.sel + d
        if 0 <= j < len(self.items):
            self.items[self.sel], self.items[j] = self.items[j], self.items[self.sel]
            self.sel = j
            self.page = next((p for p in range(self.pages())
                              if j in self.page_range(p)), 0)
            self.redraw()

    # ---- Download -------------------------------------------------------------
    def download(self):
        if not self.items:
            messagebox.showinfo("Nothing to export", "Add some images first.")
            return
        if self._exp and not self._exp["finished"]:
            return
        path = filedialog.asksaveasfilename(defaultextension=".pdf",
                                            filetypes=[("PDF", "*.pdf")], initialfile="collage.pdf")
        if not path:
            return
        jobs = []
        for p in range(self.pages()):
            jobs.append([(self.items[g], self.frame_rect(p, k))
                         for k, g in enumerate(self.page_range(p))])
        bw = self.v_border.get() * PX
        state = {"done": 0, "total": len(self.items), "err": None, "finished": False}
        self._exp = state
        self.progress.config(maximum=state["total"], value=0)
        q = int(min(95, max(60, self.v_quality.get())))

        def work():
            try:
                export_pdf(path, jobs, bw, self.border_color, q, state,
                           self.page_w, self.page_h)
            except Exception as ex:
                state["err"] = str(ex)
            state["finished"] = True

        threading.Thread(target=work, daemon=True).start()
        self.root.after(100, lambda: self.poll(path))

    def poll(self, path):
        st = self._exp
        self.progress.config(value=st["done"])
        if not st["finished"]:
            self.root.after(100, lambda: self.poll(path))
            return
        if st["err"]:
            messagebox.showerror("Export failed", st["err"])
        else:
            mb = os.path.getsize(path) / 1048576
            messagebox.showinfo("Done", f"Saved {path}\nSize: {mb:.2f} MB")


if __name__ == "__main__":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()
