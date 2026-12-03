import tkinter as tk
from tkinter import ttk

from .naver import CrawlError


class Shelf:
    def __init__(self, parent, library, preferred, open_episode, sync):
        self.library = library
        self.preferred = preferred
        self.open_episode = open_episode
        self.sync = sync
        self.works = []
        self.window = tk.Toplevel(parent)
        self.window.title("보관함")
        self.window.geometry("540x410")
        self.window.minsize(375, 300)

        content = ttk.Frame(self.window, padding=10)
        content.pack(fill="both", expand=True)
        content.columnconfigure(1, weight=1)
        content.rowconfigure(1, weight=1)
        ttk.Label(content, text="작품").grid(row=0, column=0, padx=(0, 8))
        self.work = ttk.Combobox(content, state="readonly")
        self.work.grid(row=0, column=1, sticky="ew")
        self.work.bind("<<ComboboxSelected>>", lambda _: self.list_episodes())
        self.sync_button = ttk.Button(content, text="DB 동기화", command=self.start_sync)
        self.sync_button.grid(row=0, column=2, padx=(8, 0))

        list_frame = ttk.Frame(content)
        list_frame.grid(row=1, column=0, columnspan=3, sticky="nsew", pady=8)
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)
        self.episodes = ttk.Treeview(list_frame, columns=("number", "name"), show="headings", selectmode="browse")
        self.episodes.heading("number", text="회차 번호")
        self.episodes.heading("name", text="회차 제목")
        self.episodes.column("number", width=75, stretch=False, anchor="center")
        self.episodes.column("name", minwidth=135, width=340)
        self.episodes.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.episodes.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.episodes.configure(yscrollcommand=scroll.set)
        self.episodes.bind("<<TreeviewSelect>>", lambda _: self.update_open_button())
        self.episodes.bind("<Double-1>", self.double_click)
        self.episodes.bind("<Return>", lambda _: self.open_selected())

        self.status = tk.StringVar()
        ttk.Label(content, textvariable=self.status, width=1).grid(row=2, column=0, columnspan=2, sticky="ew")
        self.open_button = ttk.Button(content, text="열기", command=self.open_selected)
        self.open_button.grid(row=2, column=2, padx=(8, 0))
        self.refresh()
        self.work.focus_set()

    def current(self):
        selected = self.work.current()
        return self.works[selected] if 0 <= selected < len(self.works) else None

    def refresh(self):
        selected = self.current()
        try:
            self.works = self.library.works()
        except (CrawlError, OSError) as exc:
            self.status.set(str(exc))
            return
        self.work.configure(values=[f'{work["name"]} ({work["id"]})' for work in self.works])
        if self.works:
            latest = max(range(len(self.works)), key=lambda i: self.works[i]["last_read"][1])
            self.work.current(next(
                (index for index, work in enumerate(self.works) if selected and work["id"] == selected["id"]),
                latest,
            ))
        else:
            self.work.set("")
        self.list_episodes()

    def list_episodes(self):
        self.episodes.delete(*self.episodes.get_children())
        work = self.current()
        if work is None:
            self.status.set("저장된 작품이 없습니다. 기존 폴더는 DB 동기화로 가져오세요.")
            self.update_open_button()
            return
        try:
            with self.library.open(work["folder"]) as series:
                items = series.readable(self.preferred)
                last, _ = series.last_read()
        except (CrawlError, OSError) as exc:
            self.status.set(str(exc))
            self.update_open_button()
            return
        for item in items:
            self.episodes.insert("", "end", iid=str(item["number"]), values=(item["number"], item["name"]))
        if items:
            target = str(last) if last is not None and self.episodes.exists(str(last)) else str(items[0]["number"])
            self.episodes.selection_set(target)
            self.episodes.focus(target)
            self.episodes.see(target)
        self.status.set(f"마지막으로 본 회차 · {last}번" if last is not None else f"저장된 회차 {len(items)}개")
        self.update_open_button()

    def update_open_button(self):
        self.open_button.configure(state="normal" if self.episodes.selection() else "disabled")

    def double_click(self, event):
        if self.episodes.identify_region(event.x, event.y) == "cell":
            self.open_selected()

    def open_selected(self):
        selected = self.episodes.selection()
        work = self.current()
        if selected and work:
            self.open_episode(work["folder"], work["name"], int(selected[0]), self.preferred)

    def start_sync(self):
        if self.sync(self.finish_sync):
            self.sync_button.configure(state="disabled")
            self.status.set("DB 동기화 중…")

    def finish_sync(self, total, error):
        if not self.window.winfo_exists():
            return
        self.sync_button.configure(state="normal")
        if total is None:
            self.status.set(error)
        else:
            self.refresh()
            self.status.set(f"작품 {total}개 동기화 완료" + (f" · {error}" if error else ""))
