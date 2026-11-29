from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from .data import DATA, STATS, read_json, write_json
from .vision import OCR, Vision, pixel_box, template_for


PAGES = ("home", "training", "training_overseas", "ss", "aptitude", "skills", "race",
         "event", "done",
         "flow_race_confirm", "flow_race_result", "flow_rest_confirm", "flow_dialog")
TARGETS = {
    "home": ("training", "rest", "outing", "medical", "race_open", "aptitude_open", "skills_open"),
    "training": (*("tab_" + k for k in STATS), *("commit_" + k for k in STATS), "tab_ss", "back"),
    "ss": ("commit", "back"),
    "skills": ("back", "confirm"),
    "aptitude": ("back", *(f"buy_{k}" for k in read_json(DATA / "larc.json")["aptitudes"])),
}
TARGETS["training_overseas"] = TARGETS["training"]
FIELDS = {
    "home": ("date", "goal_counter", "energy", *STATS, "mood", "supporters", "ss_wins", "aptitude_points", "skill_points"),
    "training": ("failure", *("failure_" + k for k in STATS), *("gain_" + k for k in STATS), "energy_delta", "skill_gain",
                 "bond", "gauge", "aptitude_gain", "ss_members"),
    "aptitude": ("aptitude_points", *(f"level_{k}" for k in read_json(DATA / "larc.json")["aptitudes"])),
    "skills": ("skill_points",),
    "event": ("title",),
}
FIELDS["ss"] = tuple(key for key in FIELDS["training"] if key.startswith("gain_")) + (
    "energy_delta", "skill_gain", "aptitude_gain", "ss_members", "supporter_gain")
FIELDS["training_overseas"] = FIELDS["training"]
MARKERS = {
    "home": ("ailment",),
    "training": (*(f"active_{k}" for k in STATS), "ss_charming",
                 *(f"{kind}_{i}" for kind in ("bond", "gauge") for i in range(1, 7))),
    "ss": ("sss", "charming", "danger"),
    "aptitude": tuple(f"locked_{k}" for k in read_json(DATA / "larc.json")["aptitudes"]),
}
MARKERS["training_overseas"] = MARKERS["training"]
MODES = {"anchor":"页面锚点", "field":"OCR 读数", "bar":"满体力条", "target":"可点击按钮",
         "marker":"状态模板", "region":"搜索范围", "portrait":"资产图标", "viewport":"游戏画面边界"}


class Calibrator(tk.Toplevel):
    def __init__(self, owner, layout_path, layout, frame, capture, saved):
        super().__init__(owner)
        self.title("雷电界面标定")
        self.minsize(780, 690)
        self.frame = None
        self.frame_is_raw = False
        self.tk_image = None
        self.layout_path = Path(layout_path)
        self.layout = layout
        self.layout.setdefault("pages", {})
        self.saved, self.capture = saved, capture
        self._press = self._rect = self.selection = None
        self.page = tk.StringVar(value="home")
        self.mode = tk.StringVar(value=MODES["anchor"])
        self.key = tk.StringVar()
        self.priority = tk.IntVar(value=0)
        self.status = tk.StringVar(value="打开截图或抓取雷电窗口，再拖框选择区域。")
        bar = ttk.Frame(self, padding=10)
        bar.pack(fill="x")
        ttk.Button(bar, text="抓取雷电", command=self.grab_window).pack(side="left", padx=3)
        ttk.Button(bar, text="打开截图", command=self.open_image).pack(side="left", padx=3)
        ttk.Button(bar, text="编辑流程 JSON", command=self.edit_json).pack(side="left", padx=3)
        ttk.Button(bar, text="保存标定", command=self.save).pack(side="right", padx=3)
        row = ttk.Frame(self, padding=(10, 1))
        row.pack(fill="x")
        self.pages = ttk.Combobox(row, textvariable=self.page,
                                  values=tuple(dict.fromkeys((*PAGES, *self.layout["pages"]))), width=24)
        self.pages.pack(side="left", padx=3)
        modes = ttk.Combobox(row, textvariable=self.mode, values=tuple(MODES.values()),
                             state="readonly", width=12)
        modes.pack(side="left", padx=3)
        self.keys = ttk.Combobox(row, textvariable=self.key, width=21)
        self.keys.pack(side="left", padx=3)
        for item in (modes, self.pages):
            item.bind("<<ComboboxSelected>>", self.refresh_keys)
        ttk.Button(row, text="记录选区", command=self.record).pack(side="left", padx=2)
        ttk.Button(row, text="清除", command=self.remove).pack(side="left", padx=2)
        main = ttk.Frame(self, padding=(10, 8))
        main.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(main, background="#10202c", highlightthickness=0, width=420)
        self.canvas.pack(side="left", expand=True, fill="both")
        self.canvas.bind("<Configure>", lambda _: self.draw())
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        right = ttk.Frame(main, padding=(8, 0, 0, 0))
        right.pack(side="right", fill="y")
        ttk.Label(right, text="本页标定").pack(anchor="w")
        self.entries = tk.Listbox(right, height=20, width=25)
        self.entries.pack(fill="y", expand=True, pady=4)
        self.entries.bind("<<ListboxSelect>>", self.entry_selected)
        ttk.Label(right, text="遮罩重叠时的识别优先级").pack(anchor="w")
        ttk.Spinbox(right, from_=-10, to=50, textvariable=self.priority, width=5).pack(anchor="w")
        ttk.Button(right, text="测试本帧识别", command=self.test).pack(fill="x", pady=7)
        ttk.Label(self, textvariable=self.status, padding=(12, 4), wraplength=735).pack(fill="x")
        self.set_image(frame) if frame is not None else self.draw()
        self.refresh_keys()

    def page_spec(self):
        return self.layout.setdefault("pages", {}).setdefault(self.page.get().strip(), {})

    def refresh_keys(self, _event=None):
        page = self.page.get()
        mode = next(k for k, v in MODES.items() if v == self.mode.get())
        options = {"field": FIELDS.get(page, ()), "target": TARGETS.get(page, ("next", "back")),
                   "marker": MARKERS.get(page, ()), "region": ("name_list", "options"),
                   "bar": ("energy",), "anchor": (), "viewport": (), "portrait": ()}[mode]
        self.keys.configure(values=options)
        self.key.set(options[0] if options else "")
        self.priority.set(self.layout["pages"].get(page, {}).get("priority", 0))
        self.list_entries()
        if mode == "viewport":
            self.status.set("抓取雷电会读取完整窗口，请在完整截图上框选游戏画面。")
        elif mode == "bar":
            self.status.set("请在体力 100% 的育成主界面上，框选整条色带内部，从最左端到最右端。")

    def list_entries(self):
        spec = self.layout["pages"].get(self.page.get(), {})
        self.entries.delete(0, "end")
        self.rows = []
        for i, anchor in enumerate(spec.get("anchors", [])):
            self.rows.append(("anchor", i, anchor["box"]))
        for mode in ("field", "target", "marker", "region"):
            for name, value in spec.get(mode + "s", {}).items():
                self.rows.append((mode, name, value["box"] if isinstance(value, dict) else value))
        for mode, key, _ in self.rows:
            self.entries.insert("end", f"{MODES[mode]}  {key}")

    def set_image(self, image, *, raw=False):
        if not self.winfo_exists():
            return
        self.frame = image.convert("RGB")
        self.frame_is_raw = raw
        self.selection = None
        self.draw()

    def grab_window(self):
        try:
            raw = self.mode.get() == MODES["viewport"]
            self.capture(lambda image: self.set_image(image, raw=raw), raw=raw, layout=self.layout)
        except Exception as exc:
            messagebox.showerror("抓取失败", str(exc), parent=self)

    def open_image(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("截图", "*.png *.jpg *.jpeg *.bmp")])
        if path:
            try:
                with Image.open(path) as im:
                    self.set_image(im, raw=self.mode.get() == MODES["viewport"])
            except (ValueError, OSError) as exc:
                messagebox.showerror("截图", str(exc), parent=self)

    def draw(self):
        self.canvas.delete("all")
        self._rect = None
        if self.frame is None:
            return
        w, h = max(2, self.canvas.winfo_width()), max(2, self.canvas.winfo_height())
        view = self.frame.copy()
        view.thumbnail((w, h))
        self.offset = ((w - view.width)//2, (h - view.height)//2, *view.size)
        self.tk_image = ImageTk.PhotoImage(view)
        self.canvas.create_image(*self.offset[:2], anchor="nw", image=self.tk_image)
        if self.selection:
            self.selection_rect()

    def at(self, event):
        x, y, w, h = self.offset
        return min(1, max(0, (event.x-x) / w)), min(1, max(0, (event.y-y) / h))

    def press(self, event):
        if self.frame is not None:
            self._press = self.at(event)

    def drag(self, event):
        if self._press is not None:
            x, y = self._press
            xx, yy = self.at(event)
            self.selection = (min(x, xx), min(y, yy), max(x, xx), max(y, yy))
            self.selection_rect()

    def release(self, event):
        self.drag(event)
        self._press = None

    def selection_rect(self):
        if self._rect is not None:
            self.canvas.delete(self._rect)
        x, y, w, h = self.offset
        a, b, c, d = self.selection
        self._rect = self.canvas.create_rectangle(x+a*w, y+b*h, x+c*w, y+d*h,
                                                  outline="#41e3ab", width=2)

    def entry_selected(self, _):
        selection = self.entries.curselection()
        if selection and self.frame is not None:
            mode, key, self.selection = self.rows[selection[0]]
            self.mode.set(MODES[mode])
            self.key.set(str(key))
            self.selection_rect()

    def record(self):
        try:
            self._record()
        except (KeyError, OSError, ValueError, RuntimeError, tk.TclError) as exc:
            messagebox.showerror("标定", str(exc), parent=self)

    def _record(self):
        if self.frame is None or self.selection is None:
            raise ValueError("先拖框选中画面区域")
        mode = next(k for k, v in MODES.items() if v == self.mode.get())
        if mode == "viewport" and not self.frame_is_raw:
            raise ValueError("请在游戏画面边界模式下重新抓取完整窗口")
        if mode != "viewport" and self.frame_is_raw:
            raise ValueError("请切换到所需的标定类型后重新抓取游戏画面")
        name = self.key.get().strip()
        region = [round(x, 6) for x in self.selection]
        x, y, right, bottom = pixel_box(self.frame, region)
        if right - x < 8 or bottom - y < 4:
            raise ValueError("选择面积过小")
        if mode == "viewport":
            self.layout["viewport"] = region
            self.set_image(self.frame.crop((x, y, right, bottom)))
            self.mode.set(MODES["anchor"])
            self.refresh_keys()
            self.status.set("已记录游戏画面边界，可以继续标定。使用「保存标定」写入文件。")
            return
        if mode != "anchor" and not name:
            raise ValueError("请输入区域键名，资产图标使用资产 JSON 中的 id")
        page = self.page_spec()
        page["priority"] = self.priority.get()
        if mode == "anchor":
            page.setdefault("anchors", []).append(template_for(self.frame, region))
        elif mode == "target":
            entry = {"box": region, "reference": template_for(self.frame, region)}
            page.setdefault("targets", {})[name] = entry
        elif mode == "portrait":
            self.layout.setdefault("portraits", {})[name] = template_for(self.frame, region)
        elif mode == "marker":
            page.setdefault("markers", {})[name] = template_for(self.frame, region)
        elif mode == "bar":
            if right - x < 25:
                raise ValueError("请框选整条色带内部")
            entry = {"box": region, "mode": "bar", "reference": template_for(self.frame, region)}
            page.setdefault("fields", {})[name] = entry
        else:
            page.setdefault(mode + "s", {})[name] = region
        self.status.set(f"记录了 {self.page.get()} / {MODES[mode]} / {name or '锚点'}")
        self.list_entries()

    def remove(self):
        selected = self.entries.curselection()
        if not selected:
            return
        mode, key, _ = self.rows[selected[0]]
        self.page_spec()[mode + "s"].pop(key)
        self.list_entries()

    def test(self):
        if self.frame is None:
            return
        try:
            reader = Vision(self.layout)
            page = reader.identify(self.frame)
            hits = reader.fields(self.frame, page)
            description = "\n".join(f"{k}  {reader.text(v)}" for k, v in hits.items())
            messagebox.showinfo("识别结果", f"{page}\n{description}", parent=self)
        except Exception as exc:
            messagebox.showerror("识别结果", str(exc), parent=self)

    def edit_json(self):
        dlg = tk.Toplevel(self)
        dlg.title("页面、配队与事件规则")
        txt = tk.Text(dlg, wrap="none", width=85, height=27)
        txt.pack(padx=12, pady=10, fill="both", expand=True)
        keys = ("flow", "events", "skills")
        values = {key: self.layout.get(key, {} if key == "flow" else []) for key in keys}
        txt.insert("1.0", json.dumps(values, ensure_ascii=False, indent=2))

        def commit():
            try:
                edited = json.loads(txt.get("1.0", "end"))
                if not isinstance(edited, dict) or any(k not in keys for k in edited):
                    raise ValueError("仅包含 flow、events、skills 三个键")
                self.layout.update(edited)
                dlg.destroy()
            except ValueError as exc:
                messagebox.showerror("流程规则", str(exc), parent=dlg)

        ttk.Button(dlg, text="应用规则", command=commit).pack(pady=(0, 8))

    def save(self):
        try:
            page = self.layout["pages"].get(self.page.get().strip())
            if page is not None:
                page["priority"] = self.priority.get()
            write_json(self.layout_path, self.layout)
            self.saved(self.layout)
            self.status.set(f"已保存 {self.layout_path.name}")
        except (ValueError, OSError, tk.TclError) as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)
