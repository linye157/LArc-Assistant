"""FastAPI + WebSocket backend powering LArc Assistant v2."""
from __future__ import annotations

import asyncio
from pathlib import Path
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import __version__
from ..core import (
    AccountBox,
    CareerConfig,
    DailyConfig,
    GameCatalog,
    LocalWorkspaceStore,
    RacePlan,
    ShopSkillOffer,
    optimize_skill_purchases,
    rank_parents,
)
from ..engine import (
    BarReader,
    CaptureBackend,
    Detector,
    EmulatorInstance,
    FastInput,
    FrameCapture,
    InputBackend,
    dhash,
    discover_ldplayer_instances,
)
from ..integrations import build_jita_priority_map
from ..tasks import DailyQueueRunner, FastCareerRunner, FriendFarmConfig, FriendFarmRunner, TaskController

STATIC_DIR = Path(__file__).resolve().parent / "static"


class SelectDeviceRequest(BaseModel):
    index: int = 0
    capture_backend: str = "printwindow"
    input_backend: str = "win32_msg"


class SimulateShopRequest(BaseModel):
    available_sp: int = 1300
    offers: list[dict[str, Any]]


class RankParentsRequest(BaseModel):
    preferred_blue: str = "power"
    wanted_whites: list[str] = []
    require_blue_nine: bool = True


class DailyStartRequest(BaseModel):
    distance_hint: str = "short"
    surface_hint: str = "turf"


class CareerRunRequest(BaseModel):
    plan_id: str = ""
    exam_mode: bool = True
    buy_skills: bool = True
    device_index: int | None = None


class FarmStartRequest(BaseModel):
    device_index: int = 1
    config: FriendFarmConfig = FriendFarmConfig()


class AppRuntime:
    """Holds shared catalog, local store, active emulator transport, and task supervisor."""

    def __init__(self, store: LocalWorkspaceStore | None = None, catalog: GameCatalog | None = None) -> None:
        self.catalog = catalog or GameCatalog()
        self.store = store or LocalWorkspaceStore()
        self.detector = Detector()
        self.tasks = TaskController()
        self.farm_tasks = TaskController()
        self.farm_detector = Detector()
        self.active_instance: EmulatorInstance | None = None
        self.capture: FrameCapture | None = None
        self.capture_backend = CaptureBackend.PRINTWINDOW
        self.input_backend = InputBackend.WIN32_MSG

    def refresh_devices(self) -> list[EmulatorInstance]:
        return discover_ldplayer_instances()

    def connect(
        self,
        index: int = 0,
        *,
        capture_backend: str = "printwindow",
        input_backend: str = "win32_msg",
    ) -> EmulatorInstance:
        instances = self.refresh_devices()
        if not instances:
            raise RuntimeError("未检测到运行中的雷电模拟器 9 实例，请先启动雷电模拟器")
        selected = next((i for i in instances if i.index == index), instances[0])
        if self.capture is not None:
            self.capture.close()
        self.capture_backend = CaptureBackend(capture_backend)
        self.input_backend = InputBackend(input_backend)
        self.active_instance = selected
        self.capture = FrameCapture(
            selected.render_hwnd,
            backend=self.capture_backend,
            adb_serial=selected.adb_serial,
        )
        return selected

    def ensure_capture(self) -> FrameCapture:
        if self.capture is None:
            self.connect(0, capture_backend=self.capture_backend.value, input_backend=self.input_backend.value)
        assert self.capture is not None
        return self.capture

    def make_input(self) -> FastInput:
        inst = self.active_instance
        return FastInput(
            hwnd=inst.render_hwnd if inst else None,
            backend=self.input_backend,
            adb_serial=inst.adb_serial if inst else None,
            stop_event=self.tasks.stop_event,
        )

    def benchmark(self, rounds: int = 15) -> dict:
        cap = self.ensure_capture()
        frames = [cap.grab() for _ in range(max(3, min(30, rounds)))]
        t0 = time.perf_counter()
        _ = dhash(frames[-1])
        dhash_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        t0 = time.perf_counter()
        _ = BarReader.read_horizontal_fill(frames[-1], (212, 118, 514, 138))
        bar_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        t0 = time.perf_counter()
        _ = Detector.classify_aptitude(frames[-1], (212, 412, 248, 444))
        apt_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        return {
            "device": self.active_instance.to_dict() if self.active_instance else None,
            "capture": cap.stats.to_dict(),
            "zero_ocr_ops_ms": {
                "dhash": dhash_ms,
                "energy_bar": bar_ms,
                "aptitude_grade": apt_ms,
            },
            "ocr_loaded": self.detector._ocr_engine is not None,
        }

    def close(self) -> None:
        self.tasks.stop()
        self.farm_tasks.stop()
        if self.capture is not None:
            self.capture.close()


def create_app(runtime: AppRuntime | None = None) -> FastAPI:
    rt = runtime or AppRuntime()
    app = FastAPI(title="LArc Assistant v2", version=__version__)
    app.state.runtime = rt

    # --- Health & Device ---
    @app.get("/api/health")
    def health() -> dict:
        return {
            "version": __version__,
            "device": rt.active_instance.to_dict() if rt.active_instance else None,
            "capture_stats": rt.capture.stats.to_dict() if rt.capture else None,
            "ocr_loaded": rt.detector._ocr_engine is not None,
            "task": rt.tasks.snapshot().to_dict(),
        }

    @app.get("/api/devices")
    def list_devices() -> dict:
        instances = rt.refresh_devices()
        return {
            "devices": [i.to_dict() for i in instances],
            "active": rt.active_instance.to_dict() if rt.active_instance else None,
            "capture_backend": rt.capture_backend.value,
            "input_backend": rt.input_backend.value,
        }

    @app.post("/api/devices/select")
    def select_device(req: SelectDeviceRequest) -> dict:
        try:
            inst = rt.connect(req.index, capture_backend=req.capture_backend, input_backend=req.input_backend)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"active": inst.to_dict(), "capture_backend": req.capture_backend, "input_backend": req.input_backend}

    @app.post("/api/devices/benchmark")
    def run_benchmark() -> dict:
        try:
            return rt.benchmark(15)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/preview.jpg")
    def preview_jpeg() -> Response:
        try:
            cap = rt.ensure_capture()
            jpg = cap.encode_jpeg(quality=76, max_width=400)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return Response(content=jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    # --- Catalog ---
    @app.get("/api/catalog/races")
    def catalog_races(q: str = "") -> dict:
        return {"races": [r.model_dump() for r in rt.catalog.search_races(q)]}

    @app.get("/api/catalog/skills")
    def catalog_skills(
        plan_id: str = "",
        race_id: str = "",
        style: str = "",
        only_eligible: bool = False,
        q: str = "",
    ) -> dict:
        race = rt.catalog.races_by_id.get(race_id) if race_id else None
        extra_skills = None
        if plan_id:
            plan = rt.store.get_plan(plan_id)
            if plan:
                race = race or plan.race
                style = style or plan.style
                extra_skills = plan.custom_skills
        rows = rt.catalog.list_skills(
            race=race,
            style=style or None,  # type: ignore[arg-type]
            extra_skills=extra_skills,
            only_eligible=only_eligible,
            query=q,
        )
        return {"skills": rows, "total": len(rows)}

    # --- Account Box ---
    @app.get("/api/account")
    def get_account() -> dict:
        return rt.store.load_account().model_dump(mode="json")

    @app.put("/api/account")
    def save_account(account: AccountBox) -> dict:
        saved = rt.store.save_account(account)
        return saved.model_dump(mode="json")

    @app.post("/api/account/rank-parents")
    def api_rank_parents(req: RankParentsRequest) -> dict:
        account = rt.store.load_account()
        ranked = rank_parents(
            account.parents,
            preferred_blue=req.preferred_blue,  # type: ignore[arg-type]
            wanted_whites=req.wanted_whites,
            require_blue_nine=req.require_blue_nine,
        )
        return {
            "ranked": [{"parent": p.model_dump(mode="json"), "score": meta} for p, meta in ranked],
            "total_parents": len(account.parents),
        }

    # --- Race Plans & Visual Skill Policy ---
    @app.get("/api/plans")
    def list_plans() -> dict:
        plans = rt.store.list_plans()
        return {"plans": [{**p.model_dump(mode="json"), "revision": p.revision} for p in plans]}

    @app.post("/api/plans/migrate-legacy")
    def migrate_legacy() -> dict:
        imported = rt.store.migrate_legacy_profiles()
        return {"imported": imported, "count": len(imported)}

    @app.get("/api/plans/{plan_id}")
    def get_plan(plan_id: str) -> dict:
        plan = rt.store.get_plan(plan_id)
        if not plan:
            raise HTTPException(status_code=404, detail="未找到该备赛单")
        return {**plan.model_dump(mode="json"), "revision": plan.revision}

    @app.put("/api/plans/{plan_id}")
    def upsert_plan(plan_id: str, plan: RacePlan) -> dict:
        plan.id = plan_id
        saved = rt.store.save_plan(plan)
        return {**saved.model_dump(mode="json"), "revision": saved.revision}

    @app.delete("/api/plans/{plan_id}")
    def delete_plan(plan_id: str) -> dict:
        if not rt.store.delete_plan(plan_id):
            raise HTTPException(status_code=404, detail="未找到该备赛单")
        return {"deleted": plan_id}

    @app.post("/api/plans/{plan_id}/jita-preview")
    def jita_preview(plan_id: str) -> dict:
        plan = rt.store.get_plan(plan_id)
        if not plan:
            raise HTTPException(status_code=404, detail="未找到该备赛单")
        priorities, enabled, missing = build_jita_priority_map(plan, rt.catalog)
        return {
            "total_ids": len(priorities),
            "enabled_count": len(enabled),
            "enabled": enabled,
            "missing_ids": missing,
        }

    @app.post("/api/plans/{plan_id}/simulate-shop")
    def simulate_shop(plan_id: str, req: SimulateShopRequest) -> dict:
        plan = rt.store.get_plan(plan_id)
        if not plan:
            raise HTTPException(status_code=404, detail="未找到该备赛单")
        offers = [
            ShopSkillOffer(
                name=str(item["name"]),
                cost=int(item["cost"]),
                already_learned=bool(item.get("already_learned", False)),
            )
            for item in req.offers
        ]
        catalog_map = {s["name"]: s for s in rt.catalog.skills_raw}
        res = optimize_skill_purchases(offers, plan, req.available_sp, catalog_skills=catalog_map)
        return {
            "selected": [{"name": o.name, "cost": o.cost} for o in res.selected],
            "total_cost": res.total_cost,
            "remaining_sp": res.remaining_sp,
            "missing_core": res.missing_core,
            "skipped_mutual_exclusion": res.skipped_mutual_exclusion,
        }

    # --- Daily & Career Tasks ---
    @app.get("/api/daily/config")
    def get_daily_config() -> dict:
        return rt.store.load_daily_config().model_dump(mode="json")

    @app.put("/api/daily/config")
    def save_daily_config(cfg: DailyConfig) -> dict:
        return rt.store.save_daily_config(cfg).model_dump(mode="json")

    @app.post("/api/tasks/daily/start")
    def start_daily(req: DailyStartRequest) -> dict:
        cfg = rt.store.load_daily_config()
        try:
            cap = rt.ensure_capture()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        def _job(log, _stop):
            with rt.make_input() as touch:
                runner = DailyQueueRunner(cap, touch, rt.detector)
                return runner.run(
                    cfg,
                    log=log,
                    distance_hint=req.distance_hint,  # type: ignore[arg-type]
                    surface_hint=req.surface_hint,
                )

        if not rt.tasks.start("日常与活动队列", _job):
            raise HTTPException(status_code=409, detail="已有任务正在运行，请先停止")
        return {"started": True, "status": rt.tasks.snapshot().to_dict()}

    @app.get("/api/career/config")
    def get_career_config() -> dict:
        return rt.store.load_career_config().model_dump(mode="json")

    @app.put("/api/career/config")
    def save_career_config(cfg: CareerConfig) -> dict:
        return rt.store.save_career_config(cfg).model_dump(mode="json")

    @app.post("/api/tasks/career/inspect")
    def inspect_career() -> dict:
        cfg = rt.store.load_career_config()
        plans = rt.store.list_plans()
        plan = rt.store.get_plan(cfg.plan_id) if cfg.plan_id else (plans[0] if plans else None)
        if not plan:
            raise HTTPException(status_code=400, detail="请先创建或导入至少一份备赛单")
        try:
            cap = rt.ensure_capture()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        def _job(log, _stop):
            with rt.make_input() as touch:
                runner = FastCareerRunner(cap, touch, rt.detector, rt.catalog, plan, cfg)
                return runner.inspect_live(log=log)

        if not rt.tasks.start(f"极速核对 · {plan.title}", _job):
            raise HTTPException(status_code=409, detail="已有任务正在运行")
        return {"started": True, "status": rt.tasks.snapshot().to_dict()}

    @app.post("/api/tasks/career/settle")
    def settle_career(req: CareerRunRequest) -> dict:
        cfg = rt.store.load_career_config()
        plans = rt.store.list_plans()
        pid = req.plan_id or cfg.plan_id
        plan = rt.store.get_plan(pid) if pid else (plans[0] if plans else None)
        if not plan:
            raise HTTPException(status_code=400, detail="请先创建或导入至少一份备赛单")
        try:
            if req.device_index is not None:
                rt.connect(req.device_index, capture_backend=rt.capture_backend.value, input_backend=rt.input_backend.value)
            cap = rt.ensure_capture()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        def _job(log, _stop):
            with rt.make_input() as touch:
                runner = FastCareerRunner(cap, touch, rt.detector, rt.catalog, plan, cfg)
                return runner.settle_closing_career(exam_mode=req.exam_mode, buy_skills=req.buy_skills, log=log)

        if not rt.tasks.start(f"自动购技与结算 · {plan.title}", _job):
            raise HTTPException(status_code=409, detail="已有任务正在运行")
        return {"started": True, "status": rt.tasks.snapshot().to_dict()}

    @app.post("/api/tasks/career/start")
    def start_career(req: CareerRunRequest) -> dict:
        cfg = rt.store.load_career_config()
        plans = rt.store.list_plans()
        pid = req.plan_id or cfg.plan_id
        plan = rt.store.get_plan(pid) if pid else (plans[0] if plans else None)
        if not plan:
            raise HTTPException(status_code=400, detail="请先创建或导入至少一份备赛单")
        try:
            if req.device_index is not None:
                rt.connect(req.device_index, capture_backend=rt.capture_backend.value, input_backend=rt.input_backend.value)
            cap = rt.ensure_capture()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        def _job(log, _stop):
            with rt.make_input() as touch:
                runner = FastCareerRunner(cap, touch, rt.detector, rt.catalog, plan, cfg)
                return runner.run_career(exam_mode=req.exam_mode, log=log)

        if not rt.tasks.start(f"自动养成 · {plan.title}", _job):
            raise HTTPException(status_code=409, detail="已有任务正在运行")
        return {"started": True, "status": rt.tasks.snapshot().to_dict()}

    @app.get("/api/tasks/status")
    def task_status() -> dict:
        return rt.tasks.snapshot().to_dict()

    @app.post("/api/tasks/stop")
    def stop_task() -> dict:
        rt.tasks.stop()
        return {"stopped": True, "status": rt.tasks.snapshot().to_dict()}

    # --- Multi-Instance Friend-Point & Crown Farmer (independent controller for LDPlayer-1) ---
    @app.get("/api/tasks/farm/status")
    def farm_status() -> dict:
        return rt.farm_tasks.snapshot().to_dict()

    @app.post("/api/tasks/farm/start")
    def start_farm(req: FarmStartRequest) -> dict:
        instances = rt.refresh_devices()
        target = next((i for i in instances if i.index == req.device_index), None)
        if target is None:
            raise HTTPException(status_code=400, detail=f"未找到雷电模拟器实例 #{req.device_index}")

        def _job(log, stop_ev):
            with FrameCapture(target.render_hwnd, backend=CaptureBackend.PRINTWINDOW, adb_serial=target.adb_serial) as cap, \
                 FastInput(hwnd=target.render_hwnd, backend=InputBackend.WIN32_MSG, stop_event=stop_ev) as touch:
                runner = FriendFarmRunner(cap, touch, rt.farm_detector, req.config)
                return runner.run(log=log)

        if not rt.farm_tasks.start(f"高速刷皇冠/友情点 · #{target.index} {target.title}", _job):
            raise HTTPException(status_code=409, detail="刷友情点任务已在运行中")
        return {"started": True, "status": rt.farm_tasks.snapshot().to_dict()}

    @app.post("/api/tasks/farm/stop")
    def stop_farm() -> dict:
        rt.farm_tasks.stop()
        return {"stopped": True, "status": rt.farm_tasks.snapshot().to_dict()}

    @app.websocket("/ws/telemetry")
    async def ws_telemetry(ws: WebSocket) -> None:
        await ws.accept()
        try:
            while True:
                payload = {
                    "task": rt.tasks.snapshot().to_dict(),
                    "farm_task": rt.farm_tasks.snapshot().to_dict(),
                    "capture_stats": rt.capture.stats.to_dict() if rt.capture else None,
                    "ocr_loaded": rt.detector._ocr_engine is not None,
                }
                await ws.send_json(payload)
                await asyncio.sleep(0.35)
        except WebSocketDisconnect:
            return

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(str(STATIC_DIR / "index.html"))

    return app
