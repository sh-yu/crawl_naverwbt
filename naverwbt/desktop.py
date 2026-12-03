import json
import logging
import os
import tkinter as tk
import webbrowser
from collections import Counter
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from tkinter import filedialog, messagebox, ttk

from . import __version__
from . import updater
from .export import episode_range
from .account import LoginRequired, NaverAccount
from .library import Library
from .naver import CrawlError, Naver, parse_source
from .shelf import Shelf
from .viewer import Reader

SORTS = {"최신순": "DESC", "첫 회차순": "ASC"}
PAGE_SIZE = 20
PREFERENCES = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "WebtoonArchive" / "settings.json"


class StopExport(Exception):
    pass


class Desktop:
    def __init__(self, root, output, preferences=None):
        self.root = root
        self.title = None
        self.preferences = preferences
        self.account = NaverAccount()
        self.catalog = []
        self.series_folder = None
        self.downloaded = {}
        self.pending = {"jpg": [], "zip": []}
        self.reader = None
        self.shelf = None
        self.rows = {}
        self.selected = set()
        self.page = self.pages = 1
        self.order = "최신순"
        self.busy = False
        self.saving = False
        self.close_requested = False
        self.closed = False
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
        if os.name == "nt":
            icon = Path(__file__).with_name("app.ico")
            if icon.is_file():
                root.iconbitmap(default=str(icon))
        style = ttk.Style(root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Treeview", rowheight=max(23, round(root.winfo_fpixels("17p"))))
        self.build()
        self.refresh()
        self.source.focus_set()
        self.poll_id = root.after(60, self.poll)
        try:
            latest = Library(output).find()
            if latest:
                self.source.insert(0, str(latest["id"]))
                self.source.select_range(0, tk.END)
        except CrawlError as exc:
            self.status.set(str(exc))

    def build(self):
        self.build_menu()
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
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.refresh())
        self.tree.bind("<Double-1>", self.open_row)

        selection = ttk.Frame(content)
        selection.grid(row=3, column=0, sticky="ew", pady=(5, 8))
        self.all_selection = ttk.Button(selection, text="전체 선택", width=9, command=self.select_all)
        self.all_selection.pack(side="left")
        self.clear_selection = ttk.Button(selection, text="선택 해제", width=9, command=self.clear)
        self.clear_selection.pack(side="left", padx=5)
        ttk.Label(selection, textvariable=self.selection).pack(side="left", padx=3)
        self.view_button = ttk.Button(selection, text="보관함", command=self.view)
        self.view_button.pack(side="right")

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
        self.save_button = ttk.Button(options, text="저장", command=self.save)
        self.save_button.pack(side="right", padx=(10, 0))
        self.format_control.pack(side="right")
        self.format_control.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        ttk.Label(options, text="형식").pack(side="right", padx=8)

        ttk.Separator(content).grid(row=5, column=0, sticky="ew", pady=(10, 7))
        footer = ttk.Frame(content)
        footer.grid(row=6, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(footer, maximum=100, length=110)
        self.progress.grid(row=0, column=1, padx=(8, 0))
        ttk.Label(footer, textvariable=self.status, width=1).grid(row=0, column=0, sticky="ew")

    def build_menu(self):
        menu = tk.Menu(self.root)
        self.menu_items = {}
        for heading, commands in (
            ("저장", (("folder", "저장 폴더 변경…", self.choose_folder),
                    ("resume", "이어 저장", lambda: self.save(resume=True)),
                    ("stop", "작업 중지", self.stop_saving),
                    ("errors", "실패 내역", self.show_errors))),
            ("보관함 관리", (("import", "DB 불러오기…", self.import_database),
                        ("sync", "DB 동기화", self.sync_library),
                        ("zip", "JPG를 ZIP으로 정리 후 원본 삭제…", self.package_jpgs))),
            ("네이버", (("connect", "로그인 연결…", self.connect_naver),
                      ("verify_login", "로그인 확인", self.verify_naver),
                      ("cancel_login", "연결 취소", self.cancel_naver),
                      ("disconnect", "연결 해제", self.disconnect_naver))),
            ("도움말", (("update", "업데이트 확인…", self.check_update),
                     ("history", "GitHub 버전 내역", lambda: webbrowser.open(updater.RELEASES)))),
        ):
            group = tk.Menu(menu, tearoff=False, postcommand=self.refresh if heading == "네이버" else None)
            for key, label, action in commands:
                group.add_command(label=label, command=action)
                self.menu_items[key] = group, group.index("end")
            menu.add_cascade(label=heading, menu=group)
        self.root.configure(menu=menu)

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
        available = any(not row["locked"] for row in self.catalog)
        remaining = len(self.pending[self.format.get().lower()])
        for key, enabled in (
            ("folder", not self.busy), ("resume", not self.busy and bool(remaining)),
            ("stop", self.saving and not self.stop.is_set()), ("errors", not self.busy and bool(self.errors)),
            ("import", not self.busy), ("sync", not self.busy), ("zip", not self.busy), ("update", not self.busy),
            ("connect", not self.busy), ("verify_login", not self.busy and self.account.active),
            ("cancel_login", not self.busy and self.account.awaiting_confirmation),
            ("disconnect", not self.busy and self.account.connected),
        ):
            menu, index = self.menu_items[key]
            menu.entryconfigure(index, state="normal" if enabled else "disabled")
        menu, index = self.menu_items["resume"]
        menu.entryconfigure(index, label=f"이어 저장 ({remaining})" if remaining else "이어 저장")
        self.selection.set(f"{len(self.selected)}개 선택")
        for widget, enabled, normal in (
            (self.lookup_button, not self.busy, "normal"),
            (self.previous, not self.busy and self.page > 1, "normal"),
            (self.next, not self.busy and self.page < self.pages, "normal"),
            (self.all_selection, not self.busy and available, "normal"),
            (self.clear_selection, not self.busy and bool(self.selected), "normal"),
            (self.order_control, not self.busy and have_title, "readonly"),
            (self.mode_control, not self.busy, "readonly"),
            (self.format_control, not self.busy, "readonly"),
            (self.first, not self.busy, "normal"),
            (self.last, not self.busy, "normal"),
            (self.save_button, not self.busy and have_title and (ranged or bool(self.selected)), "normal"),
            (self.view_button, not self.busy, "normal"),
        ):
            widget.configure(state=normal if enabled else "disabled")
        for number, row in self.rows.items():
            check = "—" if row["locked"] else "☑" if number in self.selected else "☐"
            self.tree.set(str(number), "checked", check)
            formats = self.downloaded.get(number, [])
            state = "/".join(value.upper() for value in formats) if formats else "접근 제한" if row["locked"] else ""
            self.tree.set(str(number), "state", state)

    def lookup(self):
        if self.busy:
            return
        try:
            title_id, requested = parse_source(self.source.get())
        except CrawlError as exc:
            self.status.set(str(exc))
            return
        order = "첫 회차순" if requested else "최신순"
        library = self.library()
        was_connected = self.account.connected

        def fetch(_):
            cached = False
            try:
                with self.account.session() as session:
                    naver = Naver(session)
                    title = naver.title(title_id)
                    catalog = naver.catalog(title)
            except LoginRequired:
                raise
            except CrawlError:
                stored = library.cached(title_id)
                if stored is None:
                    raise
                title, catalog, folder = stored
                cached = True
            else:
                folder = library.store(title, catalog)
            with library.open(folder) as series:
                if cached:
                    series.reconcile()
                return title, catalog, folder, series.state(), cached

        def opened(result):
            self.title, self.catalog, self.series_folder, state, cached = result
            self.downloaded, self.pending = state
            self.selected = {row["no"] for row in self.catalog if row["no"] == requested and not row["locked"]}
            self.mode.set("선택 회차")
            self.first.delete(0, tk.END)
            self.last.delete(0, tk.END)
            self.sort.set(order)
            page = next((i // PAGE_SIZE + 1 for i, row in enumerate(self.catalog) if row["no"] == requested), 1)
            self.load_page(page)
            if requested in self.rows:
                self.tree.see(str(requested))
            if cached:
                self.status.set("오프라인 목록")
            elif self.account.awaiting_confirmation:
                self.status.set("공개 회차 조회 완료 · 계정을 사용하려면 네이버 → 로그인 확인을 누르세요.")
            elif was_connected and not self.account.connected:
                self.status.set("공개 회차 조회 완료 · 기존 로그인이 만료됐습니다.")

        self.start(fetch, opened, "작품 조회 중…")

    def load_page(self, page):
        if self.busy or not self.title:
            return
        self.pages = max(1, (len(self.catalog) + PAGE_SIZE - 1) // PAGE_SIZE)
        self.page = min(self.pages, max(1, page))
        self.order = self.sort.get()
        rows = self.catalog if self.order == "첫 회차순" else self.catalog[::-1]
        start = (self.page - 1) * PAGE_SIZE
        self.position.set(f"{self.page} / {self.pages}")
        self.work.configure(text=f'{self.title["name"]}  ·  {len(self.catalog):,}개')
        self.rows = {row["no"]: row for row in rows[start:start + PAGE_SIZE]}
        self.tree.delete(*self.tree.get_children())
        for number, row in self.rows.items():
            self.tree.insert(
                "", "end", iid=str(number),
                values=("", number, row["name"], row["date"], "접근 제한" if row["locked"] else ""),
            )
        self.status.set("" if self.rows else "표시할 회차가 없습니다.")
        self.refresh()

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
            self.selected.symmetric_difference_update({number})
            self.refresh()

    def select_all(self):
        self.selected = {row["no"] for row in self.catalog if not row["locked"]}
        self.mode.set("선택 회차")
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
            self.set_folder(Path(selected))
            if self.title is not None:
                self.rebind_folder()

    def set_folder(self, folder):
        self.folder.set(str(folder))
        self.status.set(str(folder))
        if self.shelf is not None and self.shelf.window.winfo_exists():
            self.shelf.window.destroy()
        if self.preferences is not None:
            try:
                self.preferences.parent.mkdir(parents=True, exist_ok=True)
                temp = self.preferences.with_suffix(".tmp")
                temp.write_text(json.dumps({"folder": str(folder)}, ensure_ascii=False), encoding="utf-8")
                temp.replace(self.preferences)
            except OSError:
                self.status.set("저장 폴더 설정을 기억하지 못했습니다.")

    def import_database(self):
        folder = self.library().root
        selected = filedialog.askopenfilename(parent=self.root, title="DB 불러오기",
                                               initialdir=folder if folder.is_dir() else Path.home(),
                                               filetypes=[("웹툰 DB", "*.sqlite3")])
        if not selected:
            return

        def opened(library):
            self.set_folder(library.root)
            self.title = self.series_folder = None
            self.catalog = []
            self.rows.clear()
            self.tree.delete(*self.tree.get_children())
            self.selected.clear()
            self.downloaded = {}
            self.pending = {"jpg": [], "zip": []}
            self.page = self.pages = 1
            self.position.set("—")
            self.work.configure(text="")
            self.view()

        self.start(lambda _: Library.from_database(Path(selected)), opened, "DB 불러오는 중…")

    def library(self):
        return Library(Path(self.folder.get()).expanduser().resolve())

    def rebind_folder(self):
        library, title, catalog = self.library(), self.title, self.catalog
        self.series_folder = None
        self.downloaded = {}
        self.pending = {"jpg": [], "zip": []}

        def bind(_):
            folder = library.store(title, catalog)
            with library.open(folder) as series:
                return folder, series.state()

        def bound(result):
            self.series_folder, state = result
            self.downloaded, self.pending = state
            self.status.set("")

        self.start(bind, bound, "저장 폴더 확인 중…")

    def save(self, *, resume=False):
        if self.busy or not self.title:
            return
        format_name = self.format.get().lower()
        try:
            if resume:
                numbers = self.pending[format_name]
            elif self.mode.get() == "번호 범위":
                bounds = episode_range(self.first.get(), self.last.get())
                numbers = [row["no"] for row in self.catalog if not row["locked"] and row["no"] in bounds]
            else:
                numbers = sorted(self.selected)
        except (CrawlError, OSError, ValueError) as exc:
            self.status.set(str(exc))
            return
        if not numbers:
            self.status.set("저장할 공개 회차가 없습니다.")
            return
        title, catalog = self.title, self.catalog
        library, previous_folder = self.library(), self.series_folder
        self.errors.clear()
        self.summary.clear()
        self.stop.clear()
        self.progress["value"] = 0
        self.saving = True

        def download(emit):
            folder = previous_folder or library.store(title, catalog)
            with library.open(folder) as series, self.account.session() as session:
                stopped = False
                try:
                    series.save(Naver(session), title, numbers, format_name, emit)
                except StopExport:
                    stopped = True
                return folder, series.state(), stopped

        self.start(download, self.saved, "저장 준비 중…")

    def saved(self, result):
        self.series_folder, state, stopped = result
        self.downloaded, self.pending = state
        prefix = "중지됨  ·  " if stopped else ""
        self.status.set(f'{prefix}저장 {self.summary["saved"]}  ·  기존 {self.summary["exists"]}  ·  실패 {self.summary["failed"]}')

    def stop_saving(self):
        self.stop.set()
        self.status.set("저장 중지 중…")
        self.refresh()

    def open_row(self, event):
        if self.tree.identify_column(event.x) != "#1":
            row = self.tree.identify_row(event.y)
            if row and int(row) in self.downloaded:
                self.view(int(row))

    def view(self, number=None):
        if self.busy:
            return
        preferred = self.format.get().lower()
        if number is not None:
            if self.series_folder is not None and number in self.downloaded:
                self.open_reader(self.series_folder, self.title["name"], number, preferred)
            return
        if self.shelf is not None and self.shelf.window.winfo_exists():
            self.shelf.preferred = preferred
            self.shelf.refresh()
            self.shelf.window.lift()
        else:
            self.shelf = Shelf(self.root, self.library(), preferred, self.open_reader)

    def open_reader(self, folder, title, number, preferred):
        try:
            if self.reader is not None and self.reader.window.winfo_exists():
                self.reader.close()
            self.reader = Reader(self.root, folder, title, number, preferred, on_close=self.refresh_shelf)
        except (CrawlError, OSError) as exc:
            self.status.set(str(exc))
            messagebox.showerror("뷰어", str(exc), parent=self.root)

    def refresh_shelf(self):
        if self.shelf is not None and self.shelf.window.winfo_exists():
            self.shelf.refresh()

    def sync_library(self):
        library = self.library()
        folder = self.series_folder

        def synchronize(_):
            try:
                total, errors = library.sync_saved()
                warning = f'확인하지 못한 폴더 {len(errors)}개 · {errors[0]}' if errors else None
                if folder is not None and folder.is_dir():
                    with library.open(folder) as series:
                        return total, series.state(), warning
                return total, None, warning
            except (CrawlError, OSError) as exc:
                return None, None, str(exc)

        def synchronized(result):
            total, state, error = result
            if state is not None:
                self.downloaded, self.pending = state
            self.refresh_shelf()
            self.status.set(
                (f"작품 {total}개 동기화 완료" + (f" · {error}" if error else "")) if total is not None else error
            )

        self.start(synchronize, synchronized, "DB 동기화 중…")

    def package_jpgs(self):
        library = self.library()
        if not messagebox.askyesno(
            "ZIP 정리 후 원본 삭제",
            f"{library.root}\n\nZIP을 만든 뒤 JPG와 DB를 검증합니다. 일치한 원본 JPG는 삭제하며 휴지통에 남지 않습니다.\n이 작업을 진행할까요?",
            parent=self.root,
        ):
            return
        self.errors.clear()
        self.summary.clear()
        self.stop.clear()
        self.progress["value"] = 0
        self.saving = True
        folder = self.series_folder

        def package(emit):
            try:
                failures = library.package_jpgs(emit, remove_originals=True)
                stopped = False
            except StopExport:
                failures, stopped = [], True
            if folder is not None and folder.is_dir():
                with library.open(folder) as series:
                    return failures, stopped, series.state()
            return failures, stopped, None

        def packaged(result):
            failures, stopped, state = result
            self.errors.extend(f"{name} · 폴더를 확인하지 못했습니다." for name in failures)
            if state is not None:
                self.downloaded, self.pending = state
            self.refresh_shelf()
            prefix = "중지됨 · " if stopped else ""
            self.status.set(f'{prefix}ZIP 생성 {self.summary["saved"]} · JPG 삭제 {self.summary["deleted"]}'
                            f' · JPG 보존 {self.summary["retained"]} · 실패 {len(self.errors)}')

        self.start(package, packaged, "JPG 검색 중…")

    def connect_naver(self):
        if not messagebox.askokcancel("네이버 로그인",
                                    "전용 Edge 창에서 직접 로그인하세요. 로그인 후 이 앱의 네이버 → 로그인 확인을 누르세요.\n\n"
                                    "세션을 유지하려면 Edge 창을 열어 두세요. 창을 최소화해도 됩니다.", parent=self.root):
            return
        self.start(lambda _: self.account.connect(),
                   lambda _: self.status.set("Edge에서 로그인한 뒤 네이버 → 로그인 확인을 누르세요."),
                   "네이버 로그인 창 여는 중…")

    def verify_naver(self):
        self.start(lambda _: self.account.confirm(),
                   lambda _: self.status.set("네이버 로그인을 확인했습니다. 작품을 다시 조회해 주세요."),
                   "네이버 로그인 확인 중…")

    def cancel_naver(self):
        self.start(lambda _: self.account.close(),
                   lambda _: self.status.set("네이버 로그인 연결을 취소했습니다."), "전용 Edge 닫는 중…")

    def disconnect_naver(self):
        self.start(lambda _: self.account.disconnect(),
                   lambda _: self.status.set("네이버 세션 연결을 해제했습니다."), "네이버 연결 해제 중…")

    def check_update(self):
        def checked(release):
            if release is None:
                self.status.set(f"현재 버전 {__version__} · 설치할 업데이트가 없습니다.")
                return
            if updater.installed_exe() is None:
                self.status.set(f"{release.tag} 출시")
                webbrowser.open(f"{updater.RELEASES}/tag/{release.tag}")
                return
            if not messagebox.askyesno("업데이트", f"{release.tag}을 설치하고 다시 시작할까요?", parent=self.root):
                self.status.set(f"{release.tag} 설치 가능")
                return

            def stage(_):
                return updater.prepare(release, lambda size, total: self.messages.put(("update", (size, total))))

            def staged(folder):
                try:
                    updater.launch_installer(folder, release.digest, self.folder.get() if self.preferences is None else None)
                except OSError as exc:
                    updater.cleanup(folder, updater.installed_exe())
                    self.status.set(f"업데이트를 시작하지 못했습니다. {exc}")
                    return
                self.finish_close()

            self.progress["value"] = 0
            self.start(stage, staged, f"{release.tag} 다운로드 중…")

        self.start(lambda _: updater.check_for_update(), checked, "업데이트 확인 중…")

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
            if self.stop.is_set() and event["type"] in {"start", "progress"}:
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
        self.poll_id = None
        try:
            while True:
                kind, value = self.messages.get_nowait()
                if kind == "progress":
                    if not self.close_requested and (not self.stop.is_set() or value["type"] in {"saved", "exists", "failed"}):
                        self.show_progress(value)
                    continue
                if kind == "update":
                    size, total = value
                    self.progress["value"] = 100 * size / total
                    continue
                if self.close_requested:
                    self.finish_close()
                    return
                self.busy = self.saving = False
                self.refresh()
                if kind == "done":
                    self.finished(value)
                    if self.closed:
                        return
                elif kind == "error":
                    self.sort.set(self.order)
                    self.status.set(value)
                self.refresh()
        except Empty:
            self.poll_id = self.root.after(60, self.poll)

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
            self.summary["deleted"] += int(event.get("deleted", False))
            self.summary["retained"] += int(event.get("retained", False))
            self.progress["value"] = 100 * index / total
            if kind == "failed":
                self.errors.append(f'{number}번 회차 — {event["message"]}')

    def close(self):
        if not self.saving:
            self.finish_close()
        elif not self.close_requested and messagebox.askyesno(
            "종료", "진행 중인 저장을 중단하고 닫을까요?", parent=self.root
        ):
            if not self.saving:
                self.finish_close()
                return
            self.close_requested = True
            self.stop_saving()

    def finish_close(self):
        self.closed = True
        self.account.close()
        if self.poll_id is not None:
            self.root.after_cancel(self.poll_id)
        if self.shelf is not None and self.shelf.window.winfo_exists():
            self.shelf.window.destroy()
        if self.reader is not None and self.reader.window.winfo_exists():
            self.reader.close()
        self.root.destroy()


def run(output):
    preferences = None
    if output is None:
        preferences = PREFERENCES
        output = Path.home() / "Downloads" / "Webtoon"
        try:
            stored = json.loads(preferences.read_text(encoding="utf-8"))
            if isinstance(stored, dict) and isinstance(stored.get("folder"), str) and stored["folder"]:
                output = Path(stored["folder"])
        except (OSError, ValueError):
            pass
    root = tk.Tk()
    Desktop(root, output, preferences)
    stage = os.environ.pop(updater.CLEANUP, None)
    target = updater.installed_exe()
    if stage and target is not None:
        def cleanup(attempts=10):
            if not updater.cleanup(Path(stage), target) and attempts:
                root.after(1500, lambda: cleanup(attempts - 1))

        root.after(1500, cleanup)
    root.mainloop()
