"""Coordinate a single already verified L'Arc career with Jita and the local closer."""
from __future__ import annotations

from dataclasses import asdict
import json
import time

from .android import AndroidWindow
from .data import normalized, read_json, write_json
from .jita import read_observation
from .jita_ui import JitaPanel, has_banner
from .vision import HOME_PAGES, ReadError


def confirm_review(image, vision, profile):
    if vision.identify(image) != "flow_end_review" or has_banner(image.resize((360, 640))):
        raise ReadError("尚未确认姬塔停在加技能前")
    hits = vision.ocr.scan(image, (.02, .57, .39, .65))
    labels = {normalized(h.text) for h in hits if h.confidence >= .78}
    if not all(normalized(name) in labels for name in (profile.character, profile.costume)):
        raise ReadError("结束确认页与本局角色、服装不符")


def handoff_path(checkpoint):
    return checkpoint.parent / "jita-run.local.json"


def check_ownership(checkpoint):
    path = handoff_path(checkpoint)
    active = path.exists() and read_json(path)["status"] == "submitted"
    if active:
        raise ReadError("姬塔已接手，禁止重复运行。用 arc_assistant.jita --watch 只读查看日志")


def supervise(session, clocks, page):
    """Monitor only while Jita owns the screen. Never replay a submitted start."""
    runner = session.runner
    profile = session.profile
    path = handoff_path(session.checkpoint)
    window = AndroidWindow(runner.window.executable, runner.window.serial, capture_format="raw")
    identity = {"device": window.identity, "profile": profile.identity,
                "session": session.directory.name}
    if page not in HOME_PAGES or path.exists():
        raise ReadError("仅从已核对的育成主界面进行一次姬塔交接")
    session.save("paused")
    panel = JitaPanel(window, runner.vision.ocr, runner._check)
    panel.configure(panel.open(), profile, clocks)
    record = {**identity, "status": "submitted", "from_turn": runner.state.turn,
              "clocks": clocks, "start": time.time()}

    def submit():
        with path.open("x", encoding="utf-8") as destination:
            json.dump(record, destination, ensure_ascii=False)

    panel.start(clocks, submit)
    runner.report("status", {"status": "jita", "from_turn": record["from_turn"]})
    print("姬塔单局监督中，训练期间不发送游戏操作。", flush=True)
    watch(session, window, record)
    confirm_review(runner.window.capture(), runner.vision, profile)
    # Persist the verified review checkpoint before releasing the ownership guard.
    session.save("paused")
    if read_json(session.checkpoint)["page"] != "flow_end_review":
        raise ReadError("交接页面发生变化，未进行技能操作")
    write_json(session.directory / path.name, {**record, "status": "review", "review": time.time()})
    path.unlink()
    runner.report("verified", {"kind": "jita_handoff", "page": "flow_end_review"})
    print("已核实姬塔停止，交由本项目核对技能。", flush=True)


def watch(session, window, record):
    runner = session.runner
    vision = runner.vision
    last_change = time.monotonic()
    last_turn = runner.state.turn
    last_overlay = time.monotonic()
    seen_running = False
    reviews = 0
    while True:
        runner._check()
        raw = window.capture()
        banner = has_banner(raw.resize((360, 640)))
        if banner:
            seen_running = True
            last_overlay = time.monotonic()
        image = raw.resize(runner.window.output_size)
        try:
            page = vision.identify(image)
        except ReadError:
            page = None
        if page == "flow_end_review" and not banner:
            confirm_review(image, vision, session.profile)
            reviews += 1
            if reviews >= 3 and seen_running:
                return
        else:
            reviews = 0
        if page in HOME_PAGES:
            try:
                observed = vision.home(image, page, runner.state)
            except (ReadError, ValueError):
                observed = None
            if observed and observed.turn < runner.state.turn:
                raise ReadError("检测到回合倒退，未继续交接")
            if observed and observed.turn > runner.state.turn:
                runner.state = observed
                runner.report("state", asdict(observed))
        if time.monotonic() - last_overlay > 45:
            raise ReadError("姬塔运行标识消失且未到结束确认页，请核对实机；不会重启脚本")
        if time.monotonic() - last_change > 3:
            last_change = time.monotonic()
            try:
                observation = read_observation(window)
            except (ReadError, ValueError):
                observation = None
            if observation and observation.state.turn > last_turn and observation.state.turn >= record["from_turn"]:
                last_turn = observation.state.turn
                runner.report("status", {"status": "jita", "log_turn": last_turn,
                                         "training": observation.choice, "clock": observation.clock})
        runner._wait(1.8)
