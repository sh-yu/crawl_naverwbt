import re
import tkinter as tk
from bisect import bisect_right
from contextlib import contextmanager
from tkinter import messagebox, ttk
from zipfile import BadZipFile, ZipFile

from PIL import Image, ImageTk

from .library import Library
from .naver import CrawlError

TILE_HEIGHT = 512
IMAGE_ENTRY = re.compile(r"[0-9]+\.(?:jpg|jpeg|png|gif|webp|avif)", re.IGNORECASE)


class Reader:
    def __init__(self, parent, folder, title, number, preferred):
        with Library.open(folder) as series:
            self.items = series.readable(preferred)
        if not self.items:
            raise CrawlError("저장한 회차가 없습니다.")
        self.folder = folder
        self.title = title
        self.index = 0
        self.archive = self.decoded = None
        self.decoded_index = -1
        self.pieces = []
        self.bounds = []
        self.tiles = {}
        self.redraw = None
        self.fraction = 0
        self.reposition = False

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

        body = ttk.Frame(self.window)
        body.pack(fill="both", expand=True)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.scroll_to)
        scroll.pack(side="right", fill="y")
        self.canvas = tk.Canvas(body, bg="#202020", highlightthickness=0, yscrollcommand=scroll.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", self.resized)
        self.window.bind("<MouseWheel>", self.wheel)
        self.window.bind("<Prior>", lambda _: self.scroll_to("scroll", -1, "pages"))
        self.window.bind("<Next>", lambda _: self.scroll_to("scroll", 1, "pages"))
        self.window.bind("<Escape>", lambda _: self.close())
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
            if source.file_size > 32 * 1024 * 1024:
                raise CrawlError("ZIP에 읽을 수 없는 크기의 패널이 있습니다.")
            with self.archive.open(source) as member, Image.open(member) as image:
                yield image

    def open(self, index):
        if not 0 <= index < len(self.items):
            return False
        self.remember()
        self.release_images()
        self.pieces.clear()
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

    def layout(self, width):
        self.canvas.delete("all")
        self.tiles.clear()
        self.bounds = []
        y = 0
        for _, source_width, source_height in self.pieces:
            shown_width = max(1, min(width, source_width))
            shown_height = max(1, round(source_height * shown_width / source_width))
            self.bounds.append((y, y + shown_height, shown_width))
            y += shown_height
        self.offsets = [top for top, _, _ in self.bounds]
        self.canvas.configure(scrollregion=(0, 0, width, y))
        self.reposition = True
        self.schedule()

    def scroll_to(self, *args):
        self.canvas.yview(*args)
        self.fraction = self.canvas.yview()[0]
        self.reposition = False
        self.schedule()

    def wheel(self, event):
        if event.delta:
            steps = max(1, abs(event.delta) // 120) * 2
            self.scroll_to("scroll", -steps if event.delta > 0 else steps, "units")

    def schedule(self):
        if self.redraw is None and self.bounds:
            self.redraw = self.window.after_idle(self.render)

    def render(self):
        self.redraw = None
        if not self.bounds:
            return
        if self.reposition:
            self.canvas.yview_moveto(self.fraction)
            self.reposition = False
        top = max(0, int(self.canvas.canvasy(0)))
        bottom = top + self.canvas.winfo_height()
        start = max(0, bisect_right(self.offsets, top) - 1)
        needed = set()
        try:
            for index in range(start, len(self.bounds)):
                y, end, width = self.bounds[index]
                if y >= bottom:
                    break
                for tile in range((max(y, top) - y) // TILE_HEIGHT, (min(end, bottom) - y - 1) // TILE_HEIGHT + 1):
                    needed.add((index, tile))
                    if (index, tile) not in self.tiles:
                        self.draw(index, tile, y, end, width)
        except (CrawlError, OSError, BadZipFile, Image.DecompressionBombError) as exc:
            self.bounds.clear()
            messagebox.showerror("뷰어", str(exc), parent=self.window)
        for key in self.tiles.keys() - needed:
            self.canvas.delete(self.tiles.pop(key)[0])

    def draw(self, index, tile, y, end, width):
        source, sw, sh = self.pieces[index]
        if self.decoded_index != index:
            if self.decoded is not None:
                self.decoded.close()
                self.decoded = None
                self.decoded_index = -1
            with self.image(source) as image:
                self.decoded = image.convert("RGB")
            self.decoded_index = index
        start = tile * TILE_HEIGHT
        height = min(TILE_HEIGHT, end - y - start)
        ratio = sh / (end - y)
        with self.decoded.resize((width, height), Image.Resampling.LANCZOS,
                                 box=(0, start * ratio, sw, min(sh, (start + height) * ratio))) as strip:
            photo = ImageTk.PhotoImage(strip, master=self.canvas)
        x = (self.canvas.winfo_width() - width) // 2
        visible = self.canvas.create_image(x, y + start, image=photo, anchor="nw")
        self.tiles[index, tile] = visible, photo

    def remember(self):
        if self.bounds and self.pieces:
            try:
                with Library.open(self.folder) as series:
                    series.remember(self.items[self.index]["number"], self.fraction)
            except CrawlError as exc:
                messagebox.showwarning("뷰어", str(exc), parent=self.window)

    def close(self):
        self.remember()
        if self.redraw is not None:
            self.window.after_cancel(self.redraw)
        self.release_images()
        self.window.destroy()
