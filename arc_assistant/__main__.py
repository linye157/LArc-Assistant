from __future__ import annotations

import argparse
import queue
import threading
import tkinter as tk
import webbrowser
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageTk

from .android import AndroidWindow, devices, resolve_adb
from .calibrate import Calibrator
from .career import Career, career_plan, preview_plan
from . import jita, jita_native
from .jita_run import check_ownership, handoff_path, supervise
from .jita_tasks import EVENTS, RaceTasks
from .daily import DailyQueue, TASKS, LEGEND, SWEEP
from .legend import PREFERRED, UNLOCK
from .data import (DATA, DISTANCES, SURFACES, RACE_OPTIONS, STATS, STAT_LABELS, STYLE, Race,
                   load_races, race_matches, read_json, search_wiki, write_json)
from .planner import Action, State, fits_skill, score_actions
from .profiles import available_profiles, load_profile
from .runner import Runner
from .session import DEFAULT_CHECKPOINT, Session
from .vision import HOME_PAGES, ReadError, Vision
from .windows import LDWindow, activate_dpi_awareness, windows

SCENARIO = read_json(DATA / "larc.json")
SETTINGS = DATA / "local-settings.json"
LAYOUT = DATA / "layout.json"
WINDOW_BG = "#eef2f3"
INK = "#172d38"
MUTED = "#405863"
ACCENT = "#11735c"
WHITE = "#ffffff"


def action_rows(ranking):
    return [(action.label, f"{score:.1f}", f"{action.failure}%" if action.kind == "train" else "",
             action.energy, reason) for score, action, reason in ranking]


class Assistant(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("凯旋门养成助手")
        self.geometry("1230x820")
        self.minsize(1010, 680)
        self.configure(background=WINDOW_BG)
        self.option_add("*Font", ("Microsoft YaHei UI", 10))
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.messages = queue.Queue()
        self.stop_signal = threading.Event()
        self.busy = False
        self.last_image = None
        self.tk_image = None
        self.races = load_races()
        self.race = self.races[0]
        self.layout_path = LAYOUT
        try:
            self.layout = read_json(LAYOUT) if LAYOUT.exists() else {"pages": {}, "viewport": "auto"}
        except (ValueError, OSError):
            self.layout = {"pages": {}}
        try:
            self.settings = read_json(SETTINGS) if SETTINGS.exists() else {}
            if "race" in self.settings:
                self.race = Race(**self.settings["race"])
                self.races = [self.race, *(r for r in self.races if r.id != self.race.id)]
        except (OSError, ValueError, TypeError):
            self.settings = {}
        self.handles = {}
        self.profile = None
        self.profile_paths = {p.stem: p for p in available_profiles()}
        self._build()
        self._set_races(self.races)
        self._update_goal()
        key = self.settings.get("profile")
        if key in self.profile_paths:
            self.profile_choice.set(key)
            self.choose_profile()
        self.after(80, self.pump)

    def _build(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", background=WINDOW_BG, foreground=INK, font=("Microsoft YaHei UI", 10))
        style.configure("TNotebook.Tab", padding=(15, 8), font=("Microsoft YaHei UI", 10))
        style.map("TNotebook.Tab", background=[("selected", WHITE)])
        style.configure("Accent.TButton", background=ACCENT, foreground=WHITE, padding=(10, 6))
        style.map("Accent.TButton", background=[("active", "#0d624e")], foreground=[("active", WHITE)])
        style.configure("TButton", padding=(8, 4))
        style.configure("Treeview", background=WHITE, fieldbackground=WHITE, rowheight=28)
        style.configure("Treeview.Heading", foreground=MUTED, background="#dfe8e9")
        style.configure("TLabelframe.Label", foreground=INK)
        top = tk.Frame(self, bg="#132e38", height=68)
        top.pack(fill="x")
        tk.Label(top, text="凯旋门养成助手", bg="#132e38", fg=WHITE,
                 font=("Microsoft YaHei UI", 21, "bold"), padx=21, pady=14).pack(side="left")
        tk.Label(top, text="国服 · 逐星之旅 凯旋门计划", bg="#132e38", fg="#abcdca",
                 padx=20).pack(side="right")

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True, padx=16, pady=12)
        planning, live = ttk.Frame(self.tabs, padding=14), ttk.Frame(self.tabs, padding=12)
        self.live_tab = live
        local = ttk.Frame(self.tabs, padding=20)
        self.tabs.add(local, text="本地自动任务")
        self.tabs.add(planning, text="成品赛事与技能")
        self.tabs.add(live, text="局内养成")

        search = ttk.Frame(planning)
        search.pack(fill="x")
        self.race_search = tk.StringVar(value=self.race.name)
        entry = ttk.Entry(search, textvariable=self.race_search, width=33)
        entry.pack(side="left", padx=(0, 6))
        entry.bind("<Return>", lambda _: self.lookup())
        ttk.Button(search, text="搜索赛事", style="Accent.TButton", command=self.lookup).pack(side="left")
        self.race_choice = ttk.Combobox(search, state="readonly", width=39)
        self.race_choice.pack(side="left", padx=10)
        self.race_choice.bind("<<ComboboxSelected>>", self._select_race)
        ttk.Button(search, text="自定义或调整条件", command=self.custom_race).pack(side="left")
        self.race_info = tk.StringVar()
        race_row = ttk.Frame(planning)
        race_row.pack(fill="x", pady=(8, 12))
        ttk.Label(race_row, textvariable=self.race_info, foreground=MUTED).pack(side="left")
        ttk.Button(race_row, text="打开赛事来源", command=self.open_source).pack(side="right")
        ttk.Button(race_row, text="姬塔赛事助手", command=lambda: self.guard(self.race_tasks)).pack(side="right", padx=6)
        profile_row = ttk.Frame(planning)
        profile_row.pack(fill="x")
        ttk.Label(profile_row, text="已备赛方案").pack(side="left")
        self.profile_choice = ttk.Combobox(profile_row, state="readonly", width=37,
                                           values=("普通赛事设置", *self.profile_paths))
        self.profile_choice.current(0)
        self.profile_choice.pack(side="left", padx=6)
        self.profile_choice.bind("<<ComboboxSelected>>", self.choose_profile)
        ttk.Button(profile_row, text="导入方案", command=self.import_profile).pack(side="left")
        ttk.Button(profile_row, text="姬塔单局", command=lambda: self.start("jita")).pack(side="left", padx=6)
        ttk.Button(profile_row, text="选技名单", command=lambda: self.guard(self.skill_list)).pack(side="left")
        ttk.Button(profile_row, text="姬塔日志与选技", command=lambda: self.guard(self.jita_panel)).pack(side="right")
        ttk.Label(planning, text="请在游戏中手动选角色、协助卡和继承。赛事是成品目标，剧本内比赛仍按赛程参加。",
                  foreground=MUTED).pack(anchor="w", pady=8)
        self.detail = tk.Text(planning, bg=WHITE, fg=INK, relief="flat", padx=13, pady=12,
                              height=18, state="disabled", wrap="word")
        self.detail.pack(fill="both", expand=True, pady=8)

        link = ttk.Frame(live)
        link.pack(fill="x")
        self.connection = ttk.Combobox(link, state="readonly", values=("ADB 后台", "窗口前台"), width=12)
        self.connection.pack(side="left")
        self.connection.set(self.settings.get("connection", "ADB 后台"))
        self.connection.bind("<<ComboboxSelected>>", self._connection_changed)
        self.adb = self.settings.get("adb")
        ttk.Button(link, text="查找设备", command=self.find_windows).pack(side="left", padx=4)
        ttk.Button(link, text="选择 adb.exe", command=self.choose_adb).pack(side="left", padx=4)
        self.device = tk.StringVar()
        self.window_choices = ttk.Combobox(link, textvariable=self.device, state="readonly", width=21)
        self.window_choices.pack(side="left", padx=3)
        self.window_choices.set(self.settings.get("device", ""))
        ttk.Label(link, text="目标跑法").pack(side="left", padx=(8, 2))
        self.live_style = ttk.Combobox(link, state="readonly", values=tuple(STYLE.values()), width=6)
        self.live_style.pack(side="left")
        self.live_style.set(STYLE.get(self.settings.get("style"), STYLE["late"]))
        self.live_style.bind("<<ComboboxSelected>>", lambda _: self._update_goal())
        ttk.Label(link, text="最大训练失败率 %").pack(side="left", padx=(9, 3))
        self.risk = tk.IntVar(value=self.settings.get("risk", 8))
        ttk.Spinbox(link, from_=0, to=50, textvariable=self.risk, width=4).pack(side="left")
        actions = ttk.Frame(live)
        actions.pack(fill="x", pady=(6, 0))
        for label, mode in (("核对本局", "inspect"), ("预览回合", "preview"), ("执行一回合", "step"),
                            ("连续养成", "auto"), ("续跑", "resume")):
            ttk.Button(actions, text=label, command=lambda m=mode: self.start(m),
                       style="Accent.TButton" if mode in {"auto", "resume"} else "TButton").pack(side="left", padx=3)
        ttk.Button(actions, text="停止 / F8", command=self.stop).pack(side="left", padx=4)
        ttk.Button(actions, text="识别画面", command=lambda: self.guard(self.inspect_page)).pack(side="left", padx=4)
        ttk.Button(actions, text="界面标定", command=self.calibrate).pack(side="left", padx=4)
        ttk.Button(actions, text="保存截图", command=lambda: self.guard(self.save_frame)).pack(side="left", padx=4)
        self.status = tk.StringVar(value="在游戏中手动完成配队。进入育成主界面后，助手读取本局编成和选择的成品赛事。")
        ttk.Label(live, textvariable=self.status, foreground=MUTED, wraplength=1050).pack(
            anchor="w", pady=9)
        panels = ttk.Panedwindow(live, orient="horizontal")
        panels.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(panels, bg="#122430", highlightthickness=0, width=340)
        self.canvas.bind("<Configure>", lambda _: self.draw_frame())
        panels.add(self.canvas, weight=1)
        live_detail = ttk.Frame(panels, padding=(12, 0, 0, 0))
        panels.add(live_detail, weight=3)
        self.state_text = tk.StringVar(value="等待回合数据")
        ttk.Label(live_detail, textvariable=self.state_text, foreground=ACCENT,
                  wraplength=680, font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", pady=6)
        self.rank_table = self._table(live_detail, ("行动", "评分", "失败率", "体力变化", "依据"),
                                      (102, 60, 65, 72, 320), height=8)
        self.log = tk.Text(live_detail, height=7, bg=WHITE, fg=INK, relief="flat", state="disabled",
                           padx=8, pady=8, wrap="word")
        self.log.pack(fill="both", expand=True, pady=(8, 0))
        self.draw_frame()
        self.build_local(local, planning)

    def build_local(self, parent, planning):
        path = DATA / "local" / "daily.json"
        saved = read_json(path) if path.exists() else {}
        ttk.Label(parent, text="雷电自动任务", font=("Microsoft YaHei UI", 16, "bold")).pack(anchor="w")
        ttk.Label(parent, text="使用本机识别画面。启动前请停止模拟器里的姬塔，运行中按 F8 停止。",
                  foreground=MUTED).pack(anchor="w", pady=(4, 12))
        bar = ttk.Frame(parent)
        bar.pack(fill="x")
        ttk.Label(bar, text="ADB 设备").pack(side="left")
        self.local_device = ttk.Combobox(bar, textvariable=self.device, state="readonly", width=28)
        self.local_device.pack(side="left", padx=8)

        def refresh():
            if self.connection.get() != "ADB 后台":
                self.connection.set("ADB 后台")
                self._connection_changed()
            self.find_windows()

        ttk.Button(bar, text="查找设备", command=refresh).pack(side="left")
        ttk.Button(bar, text="选择 adb.exe", command=self.choose_adb).pack(side="left", padx=6)
        daily = ttk.LabelFrame(parent, text="日常队列  ·  从游戏主页或赛事页开始，720 × 1280", padding=12)
        daily.pack(fill="x", pady=16)
        options = {}
        descriptions = ("使用剩余日常券，多次参赛需已开启", "优先收集解锁碎片，也可填赛名",
                        "挑战一次，使用 1 竞技值", "检查入口与完成状态", "检查入口与完成状态", "一键领取已达成的奖励")
        for i, (task, desc) in enumerate(zip(TASKS, descriptions)):
            options[task] = tk.BooleanVar(value=task in saved.get("tasks", [SWEEP, LEGEND]))
            ttk.Checkbutton(daily, text=task, variable=options[task]).grid(row=i, column=0, sticky="w", pady=4)
            ttk.Label(daily, text=desc, foreground=MUTED).grid(row=i, column=1, sticky="w", padx=20)
        cup = ttk.Combobox(daily, values=("木星杯", "月光奖"), state="readonly", width=16)
        cup.set(saved.get("cup", "木星杯"))
        cup.grid(row=0, column=2, sticky="w")
        target = ttk.Combobox(daily, values=(UNLOCK, PREFERRED), width=16)
        target.set(saved.get("target", UNLOCK))
        target.grid(row=1, column=2, sticky="w")

        def launch():
            if self.busy or self.connection.get() != "ADB 后台" or not self.device.get():
                raise ReadError("请在空闲时查找并选中 ADB 设备")
            config = dict(tasks=[key for key, var in options.items() if var.get()],
                          cup=cup.get(), target=target.get().strip())
            if not config["tasks"] or (LEGEND in config["tasks"] and not config["target"]):
                raise ReadError("请选择任务及传奇赛目标")
            check_ownership(DEFAULT_CHECKPOINT)
            window = self.window(raw=True)
            window.capture_format = "raw"
            write_json(path, config)
            self.settings.update(adb=self.adb, device=window.serial, connection="ADB 后台")
            write_json(SETTINGS, self.settings)
            self.stop_signal.clear()
            self.tabs.select(self.live_tab)
            def report(message):
                self.messages.put(("log", message))
                self.messages.put(("daily", message))
            queue = DailyQueue(window, self.stop_signal.is_set, report)
            self._worker(lambda: queue.run(**config), "正在核对游戏画面…")

        ttk.Button(daily, text="开始所选任务", style="Accent.TButton",
                   command=lambda: self.guard(launch)).grid(row=len(TASKS), column=0, sticky="w", pady=(10, 0))
        ttk.Label(daily, text="自动保存勾选项。找不到合格人选或无法确认扣费时暂停。").grid(
            row=len(TASKS), column=1, columnspan=2, sticky="w", padx=20, pady=(10, 0))
        career = ttk.LabelFrame(parent, text="姬塔连跑  ·  凯旋门普通模式", padding=12)
        career.pack(fill="x")
        ttk.Label(career, text="游戏内预选双亲和卡组，姬塔保存出战马与借卡。按方案配置后由姬塔训练、购技和结算。").pack(anchor="w")
        row = ttk.Frame(career)
        row.pack(fill="x", pady=(8, 0))
        ttk.Button(row, text="选择方案与技能", command=lambda: self.tabs.select(planning)).pack(side="left")
        ttk.Button(row, text="配置并启动姬塔", style="Accent.TButton",
                   command=lambda: self.guard(self.jita_panel)).pack(side="left", padx=8)
        self.local_goal = tk.StringVar()
        ttk.Label(row, textvariable=self.local_goal, foreground=MUTED).pack(side="left", padx=12)

    @staticmethod
    def _table(parent, headings, widths, height=11):
        widget = ttk.Frame(parent)
        widget.pack(fill="both", expand=True)
        ids = tuple(str(n) for n in range(len(headings)))
        tree = ttk.Treeview(widget, columns=ids, show="headings", height=height, selectmode="browse")
        scroll = ttk.Scrollbar(widget, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        for col, label, width in zip(ids, headings, widths):
            tree.heading(col, text=label, anchor="w")
            tree.column(col, width=width, minwidth=min(60, width), anchor="w",
                        stretch=col in {"0", ids[-1]})
        return tree

    def guard(self, func):
        try:
            func()
        except (RuntimeError, OSError, ValueError, KeyError, tk.TclError) as exc:
            messagebox.showerror("操作暂未完成", str(exc), parent=self)

    def _set_races(self, races):
        self.visible_races = races
        self.race_choice.configure(values=[f"{r.name} · {r.course}{r.meters}m" +
                                           (f" · {r.weather or r.ground}" if r.weather or r.ground else "") for r in races])
        if races:
            self.race_choice.current(0)

    def _select_race(self, _event=None):
        idx = self.race_choice.current()
        if idx >= 0:
            self.race = self.visible_races[idx]
            self._update_goal()

    def lookup(self):
        query = self.race_search.get().strip()
        if not query or self.busy:
            return
        found = race_matches(query, self.races)
        if found:
            self._set_races(found)
            self._select_race()
        else:
            def search():
                found = search_wiki(query)
                self.messages.put(("races", found))
            self._worker(search, "正在搜索 BWIKI 简中赛事目录…")

    def open_source(self):
        if self.race.source:
            webbrowser.open(self.race.source)

    def _apply_profile(self, profile):
        self.profile = profile
        self.race = profile.race
        self.live_style.set(STYLE[profile.style])
        self.race_search.set(profile.race.name)
        self._set_races([profile.race, *(r for r in self.races if r.id != profile.race.id)])
        self._update_goal()

    def choose_profile(self, _=None):
        def choose():
            key = self.profile_choice.get()
            if key not in self.profile_paths:
                self.profile = None
                self._update_goal()
            else:
                self._apply_profile(load_profile(self.profile_paths[key]))
        self.guard(choose)

    def import_profile(self):
        path = filedialog.askopenfilename(title="选择已备赛方案 JSON", filetypes=[("JSON", "*.json")])
        if path:
            def load():
                profile = load_profile(path)
                self.profile_paths[profile.id] = Path(path)
                self.profile_choice.configure(values=("普通赛事设置", *self.profile_paths))
                self.profile_choice.set(profile.id)
                self._apply_profile(profile)
            self.guard(load)

    def target_style(self):
        return next((key for key, label in STYLE.items() if label == self.live_style.get()), "late")

    def custom_race(self):
        dialog = tk.Toplevel(self)
        dialog.title("自定义或调整赛事条件")
        race = self.race
        labels = {"name": "名称", "course": "赛场", "meters": "距离（米）", "surface": "跑道",
                  "turn": "方向", "season": "季节", "weather": "天气", "ground": "场地状态"}
        fields = {}
        for key, label in labels.items():
            row = ttk.Frame(dialog, padding=5)
            row.pack(fill="x")
            ttk.Label(row, text=label, width=13).pack(side="left")
            value = getattr(race, key)
            if key == "surface":
                value = "草地" if value == "turf" else "泥地"
            fields[key] = tk.StringVar(value=str(value) if value else "未指定")
            if key in RACE_OPTIONS or key == "surface":
                choices = ("草地", "泥地") if key == "surface" else ("未指定", *RACE_OPTIONS[key])
                widget = ttk.Combobox(row, textvariable=fields[key], values=choices, width=24, state="readonly")
            else:
                widget = ttk.Entry(row, textvariable=fields[key], width=26)
            widget.pack(side="left")

        def accept():
            data = {key: field.get().strip() for key, field in fields.items()}
            try:
                data["meters"] = int(data["meters"])
                data["surface"] = "turf" if data["surface"] == "草地" else "dirt"
                same_course = (data["course"].removesuffix("赛道").removesuffix("赛场"), data["meters"], data["surface"]) == (race.course, race.meters, race.surface)
                updated = Race(id=race.id if same_course else "custom-" + data["name"], **data,
                               source=race.source if same_course else "", aliases=race.aliases if same_course else (),
                               stamina_adjustment=race.stamina_adjustment if same_course else 0)
            except ValueError as exc:
                messagebox.showerror("赛事", str(exc), parent=dialog)
                return
            self.races = [updated, *(r for r in self.races if r.id != updated.id)]
            self._set_races(self.races)
            self._select_race()
            dialog.destroy()
        ttk.Button(dialog, text="设为成品目标", command=accept).pack(pady=10)

    def _update_goal(self):
        style = self.target_style()
        race = self.race
        matched = self.profile and self.profile.race == race and self.profile.style == style
        plan = preview_plan(race, style, self.profile if matched else None)
        self.race_info.set(race.description + " · " + STYLE[style])
        self.local_goal.set(f"{self.profile.character} · {race.name} · {STYLE[style]}" if matched else "尚未选择备赛方案")
        labels = ("方向", "季节", "天气", "场地状态")
        unknown = [label for (key, label) in zip(RACE_OPTIONS, labels) if not getattr(race, key)]
        compatible = [entry["name"] for entry in plan.skills if fits_skill(entry, race, style)]
        text = f"{race.name}　｜　{race.description}　｜　{STYLE[style]}\n\n"
        if unknown:
            text += "未指定：" + "、".join(unknown) + "（对应条件技能不计入）\n\n"
        targets = plan.targets
        if matched:
            text += f"方案：{self.profile.identity} · {self.profile.costume} {self.profile.character}\n{self.profile.target_basis}\n\n"
        text += "五维目标（估算）\n" + "　".join(f"{STAT_LABELS[key]} {value}" for key, value in targets.items())
        text += "\n\n符合条件的已知技能\n" + "、".join(compatible)
        text += "\n\n可买技能与折后价以本局结算技能栏为准。"
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", text)
        self.detail.configure(state="disabled")

    def race_tasks(self):
        if self.busy or self.connection.get() != "ADB 后台":
            raise ReadError("请在助手空闲时选择 ADB 后台和目标雷电实例")
        window = self.window(raw=True)
        dialog = tk.Toplevel(self)
        dialog.title(f"姬塔赛事助手 · {window.serial}")
        dialog.transient(self)
        body = ttk.Frame(dialog, padding=16)
        body.pack()
        ttk.Label(body, text="先停止姬塔。每次执行一项，F8 停止。不会报名、确认出赛或吃钻。").pack(anchor="w")

        def run(action):
            if self.busy:
                raise ReadError("请先停止正在运行的操作")
            dialog.destroy()
            self.tabs.select(self.live_tab)
            self.stop_signal.clear()

            def work():
                tasks = RaceTasks(window, self.stop_signal.is_set)
                self.messages.put(("log", action(tasks)))

            self._worker(work, "正在核对赛事画面… · F8 停止")

        def button(parent, text, action):
            ttk.Button(parent, text=text, command=lambda: self.guard(lambda: run(action))).pack(side="left", padx=3)

        def row(title):
            panel = ttk.LabelFrame(body, text=title, padding=10)
            panel.pack(fill="x", pady=(12, 0))
            return panel

        panel = row("姬塔常规页 · 滚动到日常传奇赛、限时传奇赛、限时打大赛同时可见")
        button(panel, "关闭这三项原任务", lambda t: t.disable())
        panel = row("日常传奇赛选人页 · 显示评价分，按本场实际条件选择")
        distance = ttk.Combobox(panel, values=tuple(DISTANCES.values()), state="readonly", width=9)
        surface = ttk.Combobox(panel, values=tuple(SURFACES.values()), state="readonly", width=9)
        distance.pack(side="left")
        surface.pack(side="left", padx=5)

        def choose():
            if min(distance.current(), surface.current()) < 0:
                raise ReadError("请核对比赛距离与场地")
            d, s = tuple(DISTANCES)[distance.current()], tuple(SURFACES)[surface.current()]
            run(lambda t: t.select(d, s))

        ttk.Button(panel, text="预览本屏并按适应性选人", command=lambda: self.guard(choose)).pack(side="left")
        panel = row("游戏赛事页或赛事活动页 · 仅进入目标活动")
        for task in EVENTS:
            button(panel, task, lambda t, name=task: t.enter(name))

    def skill_list(self):
        profile = self.profile
        if not profile or self.busy:
            raise ReadError("请在空闲时选择已备赛方案")
        plan = preview_plan(self.race, self.target_style(), profile)
        saved = (jita.profile_list(profile, plan) if jita.list_path(profile).is_file()
                 else jita.suggested_list(profile, plan))
        available = [s["name"] for s in plan.skills if jita.eligible(s, profile.race, profile.style)]
        known = {s["name"] for s in plan.skills}
        inherited = [n for k, n in read_json(DATA / "jita-skills.json").items()
                     if k.startswith("1") and n not in known]
        dialog = tk.Toplevel(self)
        dialog.title("本地养成与姬塔 · 选技名单")
        dialog.transient(self)
        dialog.grab_set()
        body = ttk.Frame(dialog, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=f"{profile.character} · {profile.race.name} · {STYLE[profile.style]}").pack(anchor="w")
        ttk.Label(body, text="首次按方案推荐。核心按顺序尝试，备选用剩余点数。其余禁用。继承固有请核对亲本。").pack(
            anchor="w", pady=6)
        tree = ttk.Treeview(body, columns=("group", "name", "note"), show="headings", height=14)
        for key, label, width in (("group", "分组", 90), ("name", "技能", 270), ("note", "说明", 260)):
            tree.heading(key, text=label)
            tree.column(key, width=width)
        scroll = ttk.Scrollbar(body, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        names = list(dict.fromkeys((*saved.core, *saved.extra, *available, *inherited, *saved.deny)))
        for name in names:
            group = "禁用" if name in saved.deny else "核心" if name in saved.core else "备选" if name in saved.extra else "禁用"
            note = "额外继承 · 仅可设核心" if name in inherited else profile.evolutions.get(name, "")
            tree.insert("", "end", iid=name, values=(group, name, note))

        def assign(group):
            for name in tree.selection():
                if group == "备选" and name in inherited:
                    raise ReadError("额外继承仅可设为核心或禁用")
            for name in tree.selection():
                tree.set(name, "group", group)

        def promote():
            for name in reversed(tree.selection()):
                tree.set(name, "group", "核心")
                tree.move(name, "", 0)
            tree.yview_moveto(0)

        def save():
            lists = jita.SkillList(*(tuple(n for n in tree.get_children() if tree.set(n, "group") == g)
                                     for g in ("核心", "备选", "禁用")))
            jita.save_list(profile, plan, lists)
            self.settings["profile"] = self.profile_choice.get()
            write_json(SETTINGS, self.settings)
            dialog.destroy()
            self.status.set("名单已保存，可在本地自动任务中按名单养成")
            self.tabs.select(0)

        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=8)
        for label in ("核心", "备选", "禁用"):
            ttk.Button(bar, text=label, command=lambda g=label: self.guard(lambda: assign(g))).pack(side="left")
        ttk.Button(bar, text="核心置顶", command=promote).pack(side="left")
        ttk.Button(bar, text="保存到本方案", command=lambda: self.guard(save)).pack(side="right")

    def jita_panel(self):
        if self.busy or self.connection.get() != "ADB 后台":
            raise ReadError("请在助手空闲时选择 ADB 后台")
        race, style = self.race, self.target_style()
        plan = preview_plan(race, style, self.profile)
        profile = self.profile
        skills = jita.profile_list(profile, plan) if profile and jita.list_path(profile).exists() else None
        try:
            window = AndroidWindow(self.adb, self.window_choices.get() or None)
        except ReadError as exc:
            index = simpledialog.askinteger("只读雷电存档", f"{exc}\n输入多开器实例编号读取存档（不读取日志）",
                                            minvalue=0, maxvalue=999, parent=self)
            if index is None:
                return
            window = None
            rows = jita.ld_presets(self.adb, index)
            device = f"雷电 #{index}"
        else:
            rows = jita.read_presets(window)
            device = window.serial
        dialog = tk.Toplevel(self)
        dialog.title("姬塔 · 方案配置与连跑")
        dialog.transient(self)
        dialog.grab_set()
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=f"{device}　{race.name}　{race.description}　{STYLE[style]}").pack(anchor="w")
        status = tk.StringVar()

        def refresh():
            try:
                status.set(jita.read_observation(window).describe())
            except (ReadError, ValueError) as exc:
                status.set(str(exc))

        ttk.Label(body, textvariable=status, wraplength=740, foreground=MUTED).pack(anchor="w", pady=8)
        if window:
            ttk.Button(body, text="刷新历史记录", command=refresh).pack(anchor="w")
            refresh()
        ttk.Label(body, text="使用本方案已保存的名单" if skills else "使用通用推荐，可在选技名单中限定范围").pack(anchor="w")
        ttk.Label(body, text="选择要复制的存档。保留原角色、卡组、比赛跑法和训练权重，请核对是否适用。").pack(
            anchor="w", pady=(16, 6))
        slot = ttk.Combobox(body, state="readonly", values=[
            f"{i}. {row['info']}　·　已设置 {len(jita.priorities(row))} 项" for i, row in enumerate(rows, 1)])
        slot.pack(fill="x")
        detail = tk.Text(body, width=84, height=15, wrap="word", padx=10, pady=8, state="disabled")
        detail.pack(fill="both", expand=True, pady=10)

        def preview():
            native.configure(state="disabled")
            start.configure(state="disabled")
            save.configure(state="disabled")
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.configure(state="disabled")
            output, enabled, review = jita.recommend(rows, slot.current(), race, plan, skills)
            new = jita.priorities(output[-1])
            old = jita.priorities(rows[slot.current()])
            lines = [f"新增「{output[-1]['info']}」　禁用 {list(new.values()).count('禁用')} 项，"
                     f"重新启用 {sum(old.get(k) == '禁用' and v != '禁用' for k, v in new.items())} 项"]
            for key, title in (("1", "核心"), ("2", "优先"), ("-1", "结算优先"), ("-2", "结算备选")):
                lines.append(title + "　" + ("、".join(n for n, p in enabled if p == key) or "无"))
            lines.append("需人工核对，未推荐　" + ("、".join(review) or "无"))
            lines.append("只覆盖已知 ID 和此设备存档中出现的 ID。未收录技能仍可能被姬塔补点。")
            detail.configure(state="normal")
            detail.insert("1.0", "\n\n".join(lines))
            detail.configure(state="disabled")

            def export():
                path = jita.export_copy(output)
                messagebox.showinfo("仅写入电脑，未修改模拟器", str(path), parent=dialog)

            save.configure(state="normal", command=lambda: self.guard(export))
            if not window or not profile or not skills:
                return

            def batch(launch):
                if self.busy:
                    raise ReadError("请先停止当前操作")
                check_ownership(DEFAULT_CHECKPOINT)
                if not threshold.get().isdecimal():
                    raise ReadError("请输入 100–9999 之间的整数")
                count = int(repeats.get())
                row, _ = jita_native.native_preset(rows, slot.current(), profile, plan, skills,
                                                    threshold=int(threshold.get()))
                label = row["info"]
                if not launch:
                    if jita_native.install(window, rows, row):
                        rows.append(row)
                    status.set(f"已核实存档 {label}。关闭并重新打开姬塔设置，停在常规页顶部，再点启动。")
                    return
                if not messagebox.askokcancel("启动姬塔",
                        f"{device} · {profile.costume} {profile.character} · {STYLE[style]} · {count} 次\n"
                        "请核对当前局或游戏预选的亲本与卡组，以及基础存档的出战马和借卡。\n"
                        "自然回体到 30，不用闹钟和双倍。启动后请在模拟器中停止姬塔。", parent=dialog):
                    return
                dialog.destroy()
                self.tabs.select(self.live_tab)
                self.stop_signal.clear()
                def work():
                    controller = jita_native.NativeBatch(window, self.stop_signal.is_set)
                    controller.start(row, profile, count)
                    self.messages.put(("log", f"已启动姬塔 {count} 次。请在模拟器中停止姬塔。"))
                    self.messages.put(("daily", "姬塔连跑中 · F8 只停监控，请在模拟器中停止姬塔"))
                    controller.observe(lambda text: self.messages.put(("log", text)))
                self._worker(work, "正在载入姬塔配置并核对次数…")

            native.configure(state="normal", command=lambda: self.guard(lambda: batch(False)))
            start.configure(state="normal", command=lambda: self.guard(lambda: batch(True)))

        ttk.Label(body, text="连跑需已保存选技名单。选择与方案相符的凯旋门基础存档，打开停止中的姬塔面板。").pack(anchor="w")
        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=6)
        save = ttk.Button(actions, text="导出本地副本", state="disabled")
        save.pack(side="left")
        ttk.Label(actions, text="购技门槛").pack(side="left", padx=6)
        threshold = ttk.Entry(actions, width=5)
        threshold.insert(0, "1300")
        threshold.pack(side="left")
        native = ttk.Button(actions, text="追加姬塔存档", state="disabled")
        native.pack(side="left", padx=8)
        repeats = ttk.Combobox(actions, values=tuple(range(1, 10)), width=3, state="readonly")
        repeats.current(0)
        repeats.pack(side="left")
        ttk.Label(actions, text="次").pack(side="left")
        start = ttk.Button(actions, text="载入并启动姬塔", state="disabled")
        start.pack(side="left", padx=8)
        slot.bind("<<ComboboxSelected>>", lambda _: self.guard(preview))

    def _connection_changed(self, _=None):
        self.window_choices.set("")
        self.window_choices.configure(values=())
        self.handles.clear()

    def choose_adb(self):
        path = filedialog.askopenfilename(title="选择雷电安装目录里的 adb.exe", filetypes=[("ADB", "adb.exe")])
        if path:
            self.adb = path
            self.connection.set("ADB 后台")
            self._connection_changed()
            self.find_windows()

    def find_windows(self):
        def find():
            if self.connection.get() == "ADB 后台":
                exe = resolve_adb(self.adb)
                rows = devices(exe)
                online = [serial for serial, state in rows.items() if state == "device"]
                if not online:
                    raise ReadError(f"没有在线 ADB 设备：{rows}。请确认雷电已启动并启用本地 ADB 调试。")
                self.window_choices.configure(values=online)
                self.local_device.configure(values=online)
                candidates = [i for i, serial in enumerate(online) if serial.startswith("emulator-")]
                if self.device.get() not in online:
                    self.device.set("")
                if not self.device.get() and len(candidates) == 1:
                    self.window_choices.current(candidates[0])
            else:
                rows = windows("雷电")
                if not rows:
                    raise ReadError("未找到雷电窗口")
                self.handles = {f"{name} [{handle:x}]": handle for handle, name in rows}
                self.window_choices.configure(values=tuple(self.handles))
                self.window_choices.current(0)
        self.guard(find)

    def window(self, raw=False, layout=None):
        device = self.window_choices.get()
        profile = self.layout if layout is None else layout
        if self.connection.get() == "ADB 后台":
            return AndroidWindow(self.adb, device or None,
                                 size=None if raw else tuple(profile.get("reference_size", (649, 1153))))
        if device not in self.handles:
            raise ReadError("请先查找并选中雷电窗口")
        viewport = profile.get("viewport", "auto")
        window = LDWindow(self.handles[device], (0, 0, 1, 1) if raw else viewport)
        window.identity = f"window:{self.handles[device]}"
        return window

    def capture(self, callback=None, *, raw=False, layout=None):
        if self.busy:
            raise ReadError("请先停止正在进行的养成或搜索")
        window = self.window(raw=raw, layout=layout)
        window.bring_to_front()
        self.busy = True
        self.status.set("正在抓取游戏画面…")

        def capture_now():
            try:
                image = window.capture()
            except (OSError, RuntimeError) as exc:
                self.messages.put(("error", str(exc)))
            else:
                self.messages.put(("capture", (image, callback, raw)))
        threading.Thread(target=capture_now, daemon=True).start()

    def inspect_page(self):
        def inspect(image):
            reader = Vision(self.layout)

            def recognize():
                try:
                    page = reader.identify(image)
                except ReadError as exc:
                    hits = reader.ocr.scan(image)
                    lines = [hit.text for hit in hits if hit.confidence >= .75]
                    self.messages.put(("log", f"{exc}\n画面文字\n" + "\n".join(lines or ["未读到清晰文字"])))
                    return
                self.messages.put(("log", f"已识别页面 {page}"))
                if page in HOME_PAGES:
                    self.messages.put(("state", asdict(reader.home(image, page))))
                else:
                    fields = reader.fields(image, page)
                    if fields:
                        lines = [f"{key}  {reader.text(hits) or '未读到文字'}" for key, hits in fields.items()]
                        self.messages.put(("log", "\n".join(lines)))

            self._worker(recognize, "正在识别画面…")

        self.capture(inspect)

    def calibrate(self):
        if self.busy:
            return
        def saved(layout):
            if layout.get("viewport") != self.layout.get("viewport"):
                self.last_image = None
                self.draw_frame()
            self.layout = deepcopy(layout)
            self.status.set(f"已载入 {len(layout.get('pages', {}))} 个页面的标定")
        Calibrator(self, self.layout_path, deepcopy(self.layout), self.last_image, self.capture, saved)

    def save_frame(self):
        if self.last_image is None:
            raise ReadError("请先抓取窗口画面")
        path = filedialog.asksaveasfilename(defaultextension=".png",
                                           filetypes=[("PNG 截图", "*.png")])
        if path:
            self.last_image.save(path, format="PNG")
            self.status.set("已保存当前截图")

    def draw_frame(self):
        self.canvas.delete("all")
        if self.last_image is None:
            self.canvas.create_text(max(130, self.canvas.winfo_width()//2), 55,
                                    text="等待雷电截图", fill="#c4d4d9")
            return
        image = self.last_image.copy()
        w, h = max(10, self.canvas.winfo_width()), max(10, self.canvas.winfo_height())
        image.thumbnail((w, h))
        self.tk_image = ImageTk.PhotoImage(image)
        self.canvas.create_image(w//2, h//2, image=self.tk_image)

    def show_state(self, obj):
        state = State(**obj)
        stats = "   ".join(f"{STAT_LABELS[k]} {state.stats[k]}" for k in STATS)
        mood = ("糟糕", "不佳", "普通", "良好", "绝佳")[max(0, min(state.mood, 4))]
        extras = [f"体力 {state.energy}%", f"干劲 {mood}", f"适应点 {state.aptitude_points}"]
        for key, label in (("supporters", "支持者点"), ("ss_wins", "群星赛胜场"), ("skill_points", "技能点")):
            count = getattr(state, key)
            if count is not None:
                extras.append(f"{label} {count}")
        extras.append("海外远征" if state.overseas else "国内训练")
        date = f"出道前 · 距新人战 {12 - state.turn} 回合" if state.turn < 12 else state.date
        self.state_text.set(f"{date}   {' · '.join(extras)}\n{stats}")

    def show_rank(self, ranking):
        self.rank_table.delete(*self.rank_table.get_children())
        for row in action_rows(ranking):
            self.rank_table.insert("", "end", values=row)

    def _log(self, message):
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n")
        if int(self.log.index("end-1c").split(".")[0]) > 160:
            self.log.delete("1.0", "31.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def start(self, mode):
        def begin():
            if self.busy:
                return
            if not self.layout.get("pages"):
                raise ReadError("请先标定国服客户端画面")
            race, style, risk = self.race, self.target_style(), self.risk.get()
            profile = self.profile
            if profile and (profile.race != race or profile.style != style):
                raise ReadError("赛事或跑法已调整；请选择匹配方案，或切换到普通赛事设置")
            window = self.window()
            core = extra = ()
            if mode == "resume":
                self.tabs.select(self.live_tab)
            if mode == "jita":
                if not profile or not isinstance(window, AndroidWindow):
                    raise ReadError("姬塔单局需要选择已备赛方案和 ADB 实例")
                plan = preview_plan(race, style, profile)
                skills = jita.profile_list(profile, plan)
                use_list = jita.list_path(profile).exists()
                if use_list:
                    skills = skills.checked(race, plan)
                    extra = skills.extra
                selected = simpledialog.askstring("姬塔 v26.3 · 仅当前局",
                    f"{window.serial} · {profile.costume} {profile.character} · {STYLE[style]}\n"
                    "确认后配置并启动一次，不用闹钟。姬塔停下后助手只买下列技能，结束前暂停。\n"
                    f"备选（缺核心预留 450 SP）　{'、'.join(extra) or '无'}\n"
                    "核心按优先顺序用顿号隔开。F8 只停助手，姬塔需在模拟器中停。",
                    initialvalue="、".join(skills.core), parent=self)
                if selected is None:
                    return
                core = tuple(name.strip() for name in selected.split("、") if name.strip())
                if use_list:
                    checked = jita.SkillList(core, extra, skills.deny).checked(race, plan)
                    if checked.core != core or not set(core).issubset(skills.core + skills.extra):
                        raise ReadError("核心有重复或禁用项，请在选技名单里调整")
                    extra = checked.extra
                if not core:
                    raise ReadError("请先填写允许购买的技能")
                self.tabs.select(self.live_tab)
            if not 0 <= risk <= 50:
                raise ReadError("失败率上限需在 0–50%")
            self.settings.update(race=asdict(race), style=style, risk=risk, adb=self.adb,
                                 profile=self.profile_choice.get() if profile else None,
                                 device=getattr(window, "serial", ""), connection=self.connection.get())
            write_json(SETTINGS, self.settings)
            self.stop_signal.clear()

            def report(tag, value):
                session.record(tag, value)
                self.messages.put((tag, value))

            runner = Runner(window, Vision(deepcopy(self.layout)), SCENARIO, None, race,
                            self.stop_signal.is_set, report, risk, settle=getattr(window, "settle", .48),
                            review_skills=mode == "jita", core_skills=core, extra_skills=extra,
                            transition_wait=150 if mode in {"jita", "resume"} else 0)
            session = Session(runner, style, profile=profile)
            check_ownership(session.checkpoint)
            if mode == "resume" and not session.checkpoint.is_file():
                raise ReadError("没有可续跑的本局断点")
            window.bring_to_front()

            def perform():
                page = session.prepare(resume=mode == "resume", track=mode not in {"inspect", "preview"})
                status = "paused"
                try:
                    if mode == "jita":
                        supervise(session, 0, page)
                        runner.run()
                        status = "completed"
                    elif mode == "preview":
                        runner.preview()
                    elif mode != "inspect":
                        runner.run(continuous=mode in {"auto", "resume"})
                        if mode in {"auto", "resume"}:
                            status = "completed"
                finally:
                    if handoff_path(session.checkpoint).exists():
                        self.messages.put(("log", "姬塔可能仍在运行，请在雷电中确认。勿同时操作。"))
                    else:
                        session.save(status)
            self._worker(perform, "正在核对赛程、当前编成与读数… · F8 停止")
        self.guard(begin)

    def _worker(self, fn, status):
        if self.busy:
            return
        self.busy = True
        self.status.set(status)

        def work():
            try:
                fn()
            except Exception as exc:
                self.messages.put(("error", str(exc)))
            else:
                self.messages.put(("finished", None))
        threading.Thread(target=work, daemon=True).start()

    def pump(self):
        try:
            while True:
                tag, value = self.messages.get_nowait()
                if tag == "frame":
                    self.last_image = value
                    self.draw_frame()
                elif tag == "state":
                    self.show_state(value)
                elif tag == "rank":
                    self.show_rank(value)
                elif tag == "capture":
                    self.busy = False
                    image, callback, raw = value
                    if not raw:
                        self.last_image = image
                        self.draw_frame()
                    self.status.set("已抓取游戏画面")
                    if callback:
                        self.guard(lambda: callback(image))
                elif tag == "session":
                    career = value["career"]
                    self._log(f"本局：{career['costume']} {career['character']} · {STYLE[career['style']]}")
                    self._log(f"目标：{Race(**value['race']).description}")
                    self._log("五维目标：" + " · ".join(f"{STAT_LABELS[key]} {v}" for key, v in value["targets"].items()))
                    for card in career["deck"]:
                        suffix = "（借用）" if card["source"] == "borrow" else ""
                        self._log(f"【{card['title']}】{card['name']} Lv.{card['level']}{suffix}")
                elif tag == "skill_plan":
                    self._log("结算技能：" + "、".join(f"{x['name']} ({x['cost']})" for x in value["selected"]))
                elif tag == "status" and value.get("status") == "jita":
                    self.status.set("姬塔正在单局训练 · F8 只停止助手，姬塔需在模拟器中停止")
                elif tag == "races":
                    if value:
                        self.races.extend(r for r in value if r.id not in {x.id for x in self.races})
                        self._set_races(value)
                        self._select_race()
                    else:
                        self._log("BWIKI 暂无可安全解析的赛事，使用「自定义赛事」录入赛道。")
                        messagebox.showinfo("赛事搜索", "没有解析到匹配赛道。可使用「自定义赛事」。", parent=self)
                elif tag == "log":
                    self._log(value)
                elif tag == "daily":
                    self.status.set(value)
                elif tag == "error":
                    self.busy = False
                    self._log(value)
                    self.status.set(value)
                elif tag == "finished":
                    self.busy = False
                    self.status.set("操作完成")
        except queue.Empty:
            pass
        self.after(80, self.pump)

    def stop(self):
        self.stop_signal.set()
        if self.busy:
            self.status.set("正在停止…")

    def close(self):
        self.stop_signal.set()
        self.destroy()


def main():
    args = argparse.ArgumentParser(description="凯旋门养成助手")
    args.add_argument("--demo", action="store_true", help="以命令行运行示例配队和回合")
    args.add_argument("--race", default="中山大奖赛")
    args.add_argument("--round", type=Path, default=DATA / "round.example.json")
    cfg = args.parse_args()
    if cfg.demo:
        matches = race_matches(cfg.race)
        if len(matches) != 1:
            args.error("请使用可唯一匹配的赛事名称或 ID")
        race = matches[0]
        plan = career_plan(Career(SCENARIO["id"], "示例局", "", (), "late"), race, SCENARIO)
        sample = read_json(cfg.round)
        state = State(**sample["state"])
        ranking = score_actions(state, [Action(**a) for a in sample["actions"]], plan, SCENARIO)
        print(race.description, "· 居中")
        print("\n回合", state.date, "体力", state.energy)
        for score, action, reason in ranking:
            print(f"  {action.label:<10} {score:>6.1f}  {reason}")
    else:
        activate_dpi_awareness()
        Assistant().mainloop()


if __name__ == "__main__":
    main()
