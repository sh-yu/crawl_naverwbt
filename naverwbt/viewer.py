import re
import tkinter as tk
from bisect import bisect_right
from contextlib import contextmanager
from tkinter import messagebox, ttk
from zipfile import BadZipFile, ZipFile

from PIL import Image, ImageTk

from .library import Library
from .naver import CrawlError

TILE_SIZE = 512
FIT_WIDTH = "너비 맞춤"
ZOOM_LEVELS = (50, 75, 100, 125, 150, 200, 250)
IMAGE_ENTRY = re.compile(r"[0-9]+\.(?:jpg|jpeg|png|gif|webp|avif)", re.IGNORECASE)


class Reader:
    def __init__(self, parent, folder, title, number, preferred, *, on_close=None):
        with Library.open(folder) as series:
            self.items = series.readable(preferred)
            if number is None:
                number, _ = series.last_read()
        if not self.items:
            raise CrawlError("저장한 회차가 없습니다.")
        self.folder = folder
        self.title = title
        self.on_close = on_close
        self.index = 0
        self.archive = self.decoded = None
        self.decoded_index = -1
        self.pieces = []
        self.bounds = []
        self.tiles = {}
        self.redraw = None
        self.fraction = 0
        self.x_center = 0.5
        self.reposition = False
        self.auto_anchor = None
        self.auto_timer = None

        self.window = tk.Toplevel(parent)
        self.window.geometry("740x800")
        self.window.minsize(360, 340)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        toolbar = ttk.Frame(self.window, padding=(8, 5))
        toolbar.pack(fill="x")
        self.previous = ttk.Button(toolbar, text="이전 회차", command=lambda: self.open(self.index - 1))
        self.previous.pack(side="left")
        self.next = ttk.Button(toolbar, text="다음 회차", command=lambda: self.open(self.index + 1))
        self.next.pack(side="right")
        self.choice = ttk.Combobox(toolbar, state="readonly", values=[
            f'{item["number"]} · {item["name"]}' for item in self.items
        ])
        self.choice.pack(side="left", fill="x", expand=True, padx=6)
        self.choice.bind("<<ComboboxSelected>>", lambda _: self.open(self.choice.current()))

        zoom_bar = ttk.Frame(self.window, padding=(8, 0, 8, 5))
        zoom_bar.pack(fill="x")
        self.zoom = tk.StringVar(value=FIT_WIDTH)
        ttk.Button(zoom_bar, text="−", width=3, command=lambda: self.step_zoom(-1)).pack(side="left")
        zoom_control = ttk.Combobox(
            zoom_bar, state="readonly", width=10, textvariable=self.zoom,
            values=(FIT_WIDTH, *(f"{value}%" for value in ZOOM_LEVELS)),
        )
        zoom_control.pack(side="left", padx=4)
        zoom_control.bind("<<ComboboxSelected>>", lambda _: self.resize_image())
        ttk.Button(zoom_bar, text="+", width=3, command=lambda: self.step_zoom(1)).pack(side="left")

        body = ttk.Frame(self.window)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        vertical = ttk.Scrollbar(body, orient="vertical", command=self.scroll_to)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(body, orient="horizontal", command=self.scroll_x)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.canvas = tk.Canvas(body, bg="#202020", highlightthickness=0, yscrollincrement=1,
                                yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", self.resized)
        self.canvas.bind("<MouseWheel>", self.wheel)
        self.canvas.bind("<Button-2>", self.toggle_auto)
        self.canvas.bind("<Button-1>", lambda _: self.stop_auto())
        self.canvas.bind("<Leave>", lambda _: self.stop_auto())
        self.canvas.bind("<FocusOut>", lambda _: self.stop_auto())
        self.window.bind("<Prior>", lambda _: self.scroll_to("scroll", -1, "pages"))
        self.window.bind("<Next>", lambda _: self.scroll_to("scroll", 1, "pages"))
        self.window.bind("<Escape>", self.escape)
        if self.open(next((i for i, item in enumerate(self.items) if item["number"] == number), 0)):
            self.canvas.focus_set()
        else:
            self.window.destroy()

    @contextmanager
    def image(self, source):
        if self.archive is None:
            with Image.open(source) as image:
                yield image
        else:
            if source.file_size > 64 * 1024 * 1024:
                raise CrawlError("ZIP에 읽을 수 없는 크기의 패널이 있습니다.")
            with self.archive.open(source) as member, Image.open(member) as image:
                yield image

    def open(self, index):
        if not 0 <= index < len(self.items):
            return False
        self.stop_auto()
        self.remember()
        self.release_images()
        self.pieces.clear()
        self.bounds.clear()
        self.x_center = 0.5
        self.index = index
        item = self.items[index]
        try:
            sources = item["paths"]
            if item["format"] == "zip":
                self.archive = ZipFile(sources[0])
                sources = sorted(
                    (member for member in self.archive.infolist() if IMAGE_ENTRY.fullmatch(member.filename)),
                    key=lambda member: int(member.filename.split(".", 1)[0]),
                )
            for source in sources:
                with self.image(source) as image:
                    self.pieces.append((source, image.width, image.height))
            if not self.pieces:
                raise CrawlError("표시할 이미지가 없습니다.")
            with Library.open(self.folder) as series:
                self.fraction = series.position(item["number"])
                series.mark_read(item["number"])
        except (CrawlError, OSError, BadZipFile, Image.DecompressionBombError) as exc:
            self.pieces.clear()
            self.bounds.clear()
            self.release_images()
            messagebox.showerror("뷰어", str(exc), parent=self.window)
            return False
        self.choice.current(index)
        self.previous.configure(state="normal" if index else "disabled")
        self.next.configure(state="normal" if index + 1 < len(self.items) else "disabled")
        self.window.title(f'{self.title} · {item["name"]}')
        self.window.update_idletasks()
        self.layout(self.canvas.winfo_width())
        return True

    def release_images(self):
        if self.archive is not None:
            self.archive.close()
            self.archive = None
        if self.decoded is not None:
            self.decoded.close()
            self.decoded = None
        self.decoded_index = -1
        self.canvas.delete("all")
        self.tiles.clear()

    def resized(self, event):
        if self.pieces:
            self.layout(event.width)

    def resize_image(self):
        if self.pieces:
            self.layout(self.canvas.winfo_width())

    def step_zoom(self, direction):
        mode = self.zoom.get()
        if mode == FIT_WIDTH:
            width = max(piece[1] for piece in self.pieces) if self.pieces else self.canvas.winfo_width()
            percent = 100 * self.canvas.winfo_width() / width
        else:
            percent = int(mode[:-1])
        if direction > 0:
            target = next((value for value in ZOOM_LEVELS if value > percent), ZOOM_LEVELS[-1])
        else:
            target = next((value for value in reversed(ZOOM_LEVELS) if value < percent), ZOOM_LEVELS[0])
        self.zoom.set(f"{target}%")
        self.resize_image()

    def layout(self, width):
        anchor = None
        if self.bounds:
            previous_y = min(self.height - 1, self.fraction * self.height)
            index = max(0, bisect_right(self.offsets, previous_y) - 1)
            top, bottom, _ = self.bounds[index]
            anchor = index, (previous_y - top) / (bottom - top)
        self.canvas.delete("all")
        self.tiles.clear()
        self.bounds = []
        self.width = width
        mode = self.zoom.get()
        scale = None if mode == FIT_WIDTH else int(mode[:-1]) / 100
        y = 0
        for _, source_width, source_height in self.pieces:
            shown_width = max(1, width if scale is None else round(source_width * scale))
            shown_height = max(1, round(source_height * shown_width / source_width))
            self.bounds.append((y, y + shown_height, shown_width))
            y += shown_height
            self.width = max(self.width, shown_width)
        self.height = y
        if anchor is not None:
            index, within = anchor
            top, bottom, _ = self.bounds[index]
            self.fraction = (top + within * (bottom - top)) / y
        self.offsets = [top for top, _, _ in self.bounds]
        self.canvas.configure(scrollregion=(0, 0, self.width, y))
        self.reposition = True
        self.schedule()

    def scroll_to(self, *args):
        self.apply_position()
        self.canvas.yview(*args)
        self.fraction = self.canvas.yview()[0]
        self.schedule()

    def scroll_x(self, *args):
        self.apply_position()
        self.canvas.xview(*args)
        left, right = self.canvas.xview()
        self.x_center = (left + right) / 2
        self.schedule()

    def wheel(self, event):
        self.stop_auto()
        if event.delta and event.state & 4:
            self.step_zoom(1 if event.delta > 0 else -1)
        elif event.delta:
            self.scroll_to("scroll", -int(event.delta), "units")
        return "break"

    def toggle_auto(self, event):
        if self.auto_anchor is None and self.bounds:
            self.canvas.focus_set()
            self.auto_anchor = event.y
            self.canvas.configure(cursor="sb_v_double_arrow")
            self.auto_timer = self.window.after(16, self.auto_scroll)
        else:
            self.stop_auto()
        return "break"

    def auto_scroll(self):
        self.auto_timer = None
        if self.auto_anchor is None:
            return
        offset = self.canvas.winfo_pointery() - self.canvas.winfo_rooty() - self.auto_anchor
        if abs(offset) > 14:
            distance = min(80, max(1, (abs(offset) - 14) // 4))
            self.scroll_to("scroll", distance if offset > 0 else -distance, "units")
        self.auto_timer = self.window.after(16, self.auto_scroll)

    def stop_auto(self):
        if self.auto_anchor is not None:
            self.auto_anchor = None
            self.canvas.configure(cursor="")
        if self.auto_timer is not None:
            self.window.after_cancel(self.auto_timer)
            self.auto_timer = None

    def escape(self, _event):
        if self.auto_anchor is None:
            self.close()
        else:
            self.stop_auto()
        return "break"

    def apply_position(self):
        if self.reposition:
            self.canvas.yview_moveto(self.fraction)
            visible = self.canvas.winfo_width() / self.width
            self.canvas.xview_moveto(max(0, self.x_center - visible / 2))
            self.reposition = False

    def schedule(self):
        if self.redraw is None and self.bounds:
            self.redraw = self.window.after_idle(self.render)

    def render(self):
        self.redraw = None
        if not self.bounds:
            return
        self.apply_position()
        top = max(0, int(self.canvas.canvasy(0)))
        bottom = top + self.canvas.winfo_height()
        left = max(0, int(self.canvas.canvasx(0)))
        right = left + self.canvas.winfo_width()
        start = max(0, bisect_right(self.offsets, top) - 1)
        needed = set()
        try:
            for index in range(start, len(self.bounds)):
                y, end, width = self.bounds[index]
                if y >= bottom:
                    break
                x = (self.width - width) // 2
                columns = range((max(x, left) - x) // TILE_SIZE, (min(x + width, right) - x - 1) // TILE_SIZE + 1)
                rows = range((max(y, top) - y) // TILE_SIZE, (min(end, bottom) - y - 1) // TILE_SIZE + 1)
                for row in rows:
                    for column in columns:
                        key = index, row, column
                        needed.add(key)
                        if key not in self.tiles:
                            self.draw(key, x, y, width, end - y)
        except (CrawlError, OSError, BadZipFile, Image.DecompressionBombError) as exc:
            self.bounds.clear()
            messagebox.showerror("뷰어", str(exc), parent=self.window)
        for key in self.tiles.keys() - needed:
            self.canvas.delete(self.tiles.pop(key)[0])

    def draw(self, key, x, y, width, height):
        index, row, column = key
        source, sw, sh = self.pieces[index]
        if self.decoded_index != index:
            if self.decoded is not None:
                self.decoded.close()
                self.decoded = None
                self.decoded_index = -1
            with self.image(source) as image:
                self.decoded = image.convert("RGB")
            self.decoded_index = index
        left, top = column * TILE_SIZE, row * TILE_SIZE
        tile_width, tile_height = min(TILE_SIZE, width - left), min(TILE_SIZE, height - top)
        box = (left * sw / width, top * sh / height, (left + tile_width) * sw / width, (top + tile_height) * sh / height)
        with self.decoded.resize((tile_width, tile_height), Image.Resampling.LANCZOS, box=box) as strip:
            photo = ImageTk.PhotoImage(strip, master=self.canvas)
        visible = self.canvas.create_image(x + left, y + top, image=photo, anchor="nw")
        self.tiles[key] = visible, photo

    def remember(self):
        if self.bounds and self.pieces:
            try:
                with Library.open(self.folder) as series:
                    series.remember(self.items[self.index]["number"], self.fraction)
            except CrawlError as exc:
                messagebox.showwarning("뷰어", str(exc), parent=self.window)

    def close(self):
        self.stop_auto()
        self.remember()
        if self.redraw is not None:
            self.window.after_cancel(self.redraw)
        self.release_images()
        self.window.destroy()
        if self.on_close:
            self.on_close()
