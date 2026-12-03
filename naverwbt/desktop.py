import logging
import tkinter as tk
from collections import Counter
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from tkinter import filedialog, messagebox, ttk

import requests

from . import __version__
from .export import episode_range, export_episodes
from .naver import CrawlError, MAX_EPISODES, Naver, parse_source

SORTS = {"최신순": "DESC", "첫 회차순": "ASC"}


class StopExport(Exception):
    pass


class Desktop:
    def __init__(self, root, output):
        self.root = root
        self.title = None
        self.rows = {}
        self.selected = set()
        self.page = self.pages = 1
        self.order = "최신순"
        self.busy = False
        self.saving = False
        self.close_requested = False
        self.stop = Event()
        self.messages = Queue()
        self.errors = []
        self.summary = Counter()

        self.folder = tk.StringVar(value=str(output))
        self.sort = tk.StringVar(value=self.order)
        self.mode = tk.StringVar(value="선택 회차")
        self.format = tk.StringVar(value="JPG")
        self.position = tk.StringVar(value="—")
        self.selection = tk.StringVar(value="0개 선택")
        self.status = tk.StringVar(value="")

        root.title(f"웹툰 저장소 {__version__}")
        root.geometry("760x520")
        root.minsize(620, 400)
        root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Treeview", rowheight=max(23, round(root.winfo_fpixels("17p"))))
        self.build()
        self.refresh()
        self.source.focus_set()
        root.after(60, self.poll)

    def build(self):
        content = ttk.Frame(self.root, padding=12)
        content.pack(fill="both", expand=True)
        content.columnconfigure(0, weight=1)
        content.rowconfigure(2, weight=1)

        lookup = ttk.Frame(content)
        lookup.grid(row=0, column=0, sticky="ew")
        lookup.columnconfigure(1, weight=1)
        ttk.Label(lookup, text="작품 주소 / 번호").grid(row=0, column=0, padx=(0, 8))
        self.source = ttk.Entry(lookup)
        self.source.grid(row=0, column=1, sticky="ew")
        self.source.bind("<Return>", lambda _: self.lookup())
        self.lookup_button = ttk.Button(lookup, text="조회", command=self.lookup)
        self.lookup_button.grid(row=0, column=2, padx=(8, 0))

        toolbar = ttk.Frame(content)
        toolbar.grid(row=1, column=0, sticky="ew", pady=(10, 5))
        toolbar.columnconfigure(0, weight=1)
        self.work = ttk.Label(toolbar, width=1)
        self.work.grid(row=0, column=0, sticky="ew")
        self.order_control = ttk.Combobox(toolbar, textvariable=self.sort, values=list(SORTS), width=9)
        self.order_control.grid(row=0, column=1, padx=(5, 7))
        self.order_control.bind("<<ComboboxSelected>>", lambda _: self.load_page(1))
        self.previous = ttk.Button(toolbar, text="이전", width=5, command=lambda: self.load_page(self.page - 1))
        self.previous.grid(row=0, column=2)
        ttk.Label(toolbar, textvariable=self.position, width=9, anchor="center").grid(row=0, column=3)
        self.next = ttk.Button(toolbar, text="다음", width=5, command=lambda: self.load_page(self.page + 1))
        self.next.grid(row=0, column=4)

        table = ttk.Frame(content)
        table.grid(row=2, column=0, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(
            table, columns=("checked", "number", "name", "date", "state"), show="headings", selectmode="browse"
        )
        for column, label, width in (
            ("checked", "선택", 54), ("number", "번호", 58), ("name", "회차", 335),
            ("date", "등록일", 83), ("state", "상태", 72),
        ):
            self.tree.heading(column, text=label)
            self.tree.column(column, width=width, stretch=column == "name", anchor="w" if column == "name" else "center")
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.bind("<Button-1>", self.on_row_click)
        self.tree.bind("<space>", self.on_row_key)

        selection = ttk.Frame(content)
        selection.grid(row=3, column=0, sticky="ew", pady=(5, 8))
        self.page_selection = ttk.Button(selection, text="페이지 선택", width=12, command=self.toggle_page)
        self.page_selection.pack(side="left")
        self.clear_selection = ttk.Button(selection, text="선택 해제", width=9, command=self.clear)
        self.clear_selection.pack(side="left", padx=5)
        ttk.Label(selection, textvariable=self.selection).pack(side="left", padx=3)

        options = ttk.Frame(content)
        options.grid(row=4, column=0, sticky="ew")
        ttk.Label(options, text="저장 대상").pack(side="left", padx=(0, 8))
        self.mode_control = ttk.Combobox(
            options, textvariable=self.mode, values=("선택 회차", "번호 범위"), width=9
        )
        self.mode_control.pack(side="left")
        self.mode_control.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        self.bounds = ttk.Frame(options)
        self.first = self.bound(self.bounds, "시작")
        self.last = self.bound(self.bounds, "끝")
        self.format_control = ttk.Combobox(options, textvariable=self.format, values=("JPG", "ZIP"), width=5)
        self.format_control.pack(side="right")
        ttk.Label(options, text="형식").pack(side="right", padx=8)

        destination = ttk.Frame(content)
        destination.grid(row=5, column=0, sticky="ew", pady=(7, 6))
        destination.columnconfigure(1, weight=1)
        ttk.Label(destination, text="저장 폴더").grid(row=0, column=0, padx=(0, 8))
        self.path_control = ttk.Entry(destination, textvariable=self.folder)
        self.path_control.grid(row=0, column=1, sticky="ew")
        self.browse = ttk.Button(destination, text="찾아보기", command=self.choose_folder)
        self.browse.grid(row=0, column=2, padx=6)
        self.save_button = ttk.Button(destination, text="저장", command=self.save)
        self.save_button.grid(row=0, column=3)

        footer = ttk.Frame(content)
        footer.grid(row=6, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(footer, maximum=100, length=110)
        self.progress.grid(row=0, column=1, padx=(8, 0))
        ttk.Label(footer, textvariable=self.status, width=1).grid(row=0, column=0, sticky="ew")
        self.details = ttk.Button(footer, text="실패 내역", command=self.show_errors)
        self.details.grid(row=0, column=2, padx=(6, 0))

    @staticmethod
    def bound(parent, text):
        ttk.Label(parent, text=text).pack(side="left", padx=(8, 4))
        entry = ttk.Entry(parent, width=7)
        entry.pack(side="left")
        return entry

    def refresh(self):
        have_title = self.title is not None
        ranged = self.mode.get() == "번호 범위"
        if ranged:
            self.bounds.pack(side="left")
        else:
            self.bounds.pack_forget()
        available = {number for number, row in self.rows.items() if not row["locked"]}
        self.page_selection.configure(text="페이지 해제" if available and available <= self.selected else "페이지 선택")
        self.selection.set(f"{len(self.selected)}개 선택")
        for widget, enabled, normal in (
            (self.lookup_button, not self.busy, "normal"),
            (self.previous, not self.busy and self.page > 1, "normal"),
            (self.next, not self.busy and self.page < self.pages, "normal"),
            (self.page_selection, not self.busy and bool(available), "normal"),
            (self.clear_selection, not self.busy and bool(self.selected), "normal"),
            (self.order_control, not self.busy and have_title, "readonly"),
            (self.mode_control, not self.busy, "readonly"),
            (self.format_control, not self.busy, "readonly"),
            (self.first, not self.busy, "normal"),
            (self.last, not self.busy, "normal"),
            (self.path_control, not self.busy, "normal"),
            (self.browse, not self.busy, "normal"),
            (self.save_button, not self.busy and have_title and (ranged or bool(self.selected)), "normal"),
        ):
            widget.configure(state=normal if enabled else "disabled")
        for number, row in self.rows.items():
            check = "—" if row["locked"] else "☑" if number in self.selected else "☐"
            self.tree.set(str(number), "checked", check)
        if self.errors and not self.busy:
            self.details.grid()
        else:
            self.details.grid_remove()

    def lookup(self):
        if self.busy:
            return
        try:
            title_id, requested = parse_source(self.source.get())
        except CrawlError as exc:
            self.status.set(str(exc))
            return
        order = "첫 회차순" if requested else "최신순"

        def fetch(_):
            with requests.Session() as session:
                naver = Naver(session)
                title = naver.title(title_id)
                return title, naver.episodes(title, 1, SORTS[order])

        def opened(result):
            self.title, data = result
            self.selected = {requested} if requested else set()
            self.mode.set("선택 회차")
            self.first.delete(0, tk.END)
            self.last.delete(0, tk.END)
            self.show_page(data, order)
            if requested in self.rows:
                self.tree.see(str(requested))

        self.start(fetch, opened, "작품 조회 중…")

    def load_page(self, page):
        if self.busy or not self.title or not 1 <= page <= self.pages:
            return
        order = self.sort.get()
        title = self.title

        def fetch(_):
            with requests.Session() as session:
                return Naver(session).episodes(title, page, SORTS[order])

        self.start(fetch, lambda data: self.show_page(data, order), "회차 조회 중…")

    def show_page(self, data, order):
        self.page, self.pages = data["page"], data["pages"]
        self.order = order
        self.sort.set(order)
        self.position.set(f"{self.page} / {self.pages}")
        self.work.configure(text=f'{self.title["name"]}  ·  {data["total"]:,}개')
        self.rows = {row["no"]: row for row in data["episodes"]}
        self.selected.difference_update(number for number, row in self.rows.items() if row["locked"])
        self.tree.delete(*self.tree.get_children())
        for number, row in self.rows.items():
            self.tree.insert(
                "", "end", iid=str(number),
                values=("", number, row["name"], row["date"], "접근 제한" if row["locked"] else ""),
            )
        self.status.set("" if self.rows else "표시할 회차가 없습니다.")

    def on_row_click(self, event):
        if self.tree.identify_region(event.x, event.y) == "cell" and self.tree.identify_column(event.x) == "#1":
            row = self.tree.identify_row(event.y)
            self.tree.focus(row)
            self.tree.selection_set(row)
            self.tree.focus_set()
            self.toggle(int(row))
            return "break"
        return None

    def on_row_key(self, _event):
        row = self.tree.focus()
        if row:
            self.toggle(int(row))
        return "break"

    def toggle(self, number):
        if not self.busy and not self.rows[number]["locked"]:
            self.change_selection({number})

    def toggle_page(self):
        self.change_selection({number for number, row in self.rows.items() if not row["locked"]})

    def change_selection(self, numbers):
        updated = self.selected - numbers if numbers <= self.selected else self.selected | numbers
        if len(updated) > MAX_EPISODES:
            self.status.set(f"한 번에 최대 {MAX_EPISODES}개까지 선택할 수 있습니다.")
            return
        self.selected = updated
        self.status.set("")
        self.refresh()

    def clear(self):
        self.selected.clear()
        self.status.set("")
        self.refresh()

    def choose_folder(self):
        current = Path(self.folder.get()).expanduser()
        selected = filedialog.askdirectory(
            parent=self.root, initialdir=current if current.is_dir() else Path.home()
        )
        if selected:
            self.folder.set(selected)

    def save(self):
        if self.busy or not self.title:
            return
        try:
            numbers = (episode_range(self.first.get(), self.last.get())
                       if self.mode.get() == "번호 범위" else sorted(self.selected))
            folder = self.folder.get().strip()
            if not folder:
                raise CrawlError("저장 폴더를 지정해 주세요.")
            output = Path(folder).expanduser().resolve()
            output.mkdir(parents=True, exist_ok=True)
        except (CrawlError, OSError, ValueError) as exc:
            self.status.set(str(exc))
            return
        if not numbers:
            return
        title = self.title
        format_name = self.format.get().lower()
        self.errors.clear()
        self.summary.clear()
        self.stop.clear()
        self.progress["value"] = 0
        self.saving = True

        def download(emit):
            with requests.Session() as session:
                export_episodes(Naver(session), title, numbers, output, format_name, emit)

        self.start(download, self.saved, "저장 준비 중…")

    def saved(self, _result):
        self.status.set(f'저장 {self.summary["saved"]}  ·  기존 {self.summary["exists"]}  ·  실패 {self.summary["failed"]}')

    def show_errors(self):
        latest = self.errors[:10]
        text = "\n\n".join(latest)
        if len(latest) < len(self.errors):
            text += f"\n\n외 {len(self.errors) - len(latest)}건"
        messagebox.showerror("실패 내역", text, parent=self.root)

    def start(self, job, finished, status):
        self.busy = True
        self.finished = finished
        self.status.set(status)
        self.refresh()

        def emit(event):
            if self.stop.is_set():
                raise StopExport()
            self.messages.put(("progress", event))

        def work():
            try:
                self.messages.put(("done", job(emit)))
            except StopExport:
                self.messages.put(("stopped", None))
            except CrawlError as exc:
                self.messages.put(("error", str(exc)))
            except Exception:
                logging.exception("Desktop task failed")
                self.messages.put(("error", "작업을 완료하지 못했습니다. 잠시 후 다시 시도해 주세요."))

        Thread(target=work, daemon=True).start()

    def poll(self):
        try:
            while True:
                kind, value = self.messages.get_nowait()
                if kind == "progress":
                    if not self.close_requested:
                        self.show_progress(value)
                    continue
                if self.close_requested:
                    self.root.destroy()
                    return
                self.busy = self.saving = False
                self.refresh()
                if kind == "done":
                    self.finished(value)
                elif kind == "error":
                    self.sort.set(self.order)
                    self.status.set(value)
                self.refresh()
        except Empty:
            self.root.after(60, self.poll)

    def show_progress(self, event):
        kind = event["type"]
        index, total, number = event["index"], event["total"], event["number"]
        if kind == "start":
            self.progress["value"] = 100 * (index - 1) / total
            self.status.set(f"{number}번 회차  ({index}/{total})")
        elif kind == "progress":
            fraction = event["panels"] / event["panelTotal"]
            self.progress["value"] = 100 * (index - 1 + fraction * 0.95) / total
        else:
            self.summary[kind] += 1
            self.progress["value"] = 100 * index / total
            if kind == "failed":
                self.errors.append(f'{number}번 회차 — {event["message"]}')

    def close(self):
        if not self.saving:
            self.root.destroy()
        elif not self.close_requested and messagebox.askyesno(
            "종료", "진행 중인 저장을 중단하고 닫을까요?", parent=self.root
        ):
            if not self.saving:
                self.root.destroy()
                return
            self.close_requested = True
            self.stop.set()
            self.status.set("저장을 중단하는 중…")


def run(output):
    root = tk.Tk()
    Desktop(root, output)
    root.mainloop()
