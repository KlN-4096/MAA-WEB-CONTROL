from __future__ import annotations

import asyncio
import base64
import json
import subprocess
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from .capabilities import build_capabilities
from .copilot_resolver import CopilotResolveError, resolve as resolve_copilot
from .default_profiles import complete_profile_tasks
from .diagnostics import build_log_archive
from .events import EventBus
from .image_codec import encode_peep_frame
from .logs import MaaLogService
from .inference import inference_config_error, read_inference_config, save_inference_config
from .image_tools import pixel_paint, background_image
from .tool_tasks import tool_append_call
from .models import (
    AdbStatus,
    AdapterConfig,
    InferenceConfig,
    ImageToolRequest,
    RemoteControlConfig,
    AppendCall,
    CopilotJob,
    CopilotResolveRequest,
    CopilotResolveResponse,
    CopilotStartRequest,
    CopilotUploadRequest,
    NotificationConfig,
    NotificationTestRequest,
    PostAction,
    Profile,
    RedroidStatus,
    RunnerConfig,
    RunRequest,
    SchedulerConfig,
    ToolRequest,
    UpdateConfig,
    UpdateRequest,
)
from .notifications import NotificationService
from .options import build_ui_options
from .runner import MaaRunnerService
from .remote_control import RemoteControlService
from .scheduler import SchedulerService
from .storage import ProfileStore, _replace_with_retry
from .update_service import UpdateService
from .maa_versions import get_maa_version_info


class PrivateValidationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe_handler(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                if self.path not in {"/api/notifications", "/api/notifications/test", "/api/remote"}:
                    raise
                raise HTTPException(status_code=422, detail=[
                    {"loc": error["loc"], "type": error["type"], "msg": "配置字段无效"}
                    for error in exc.errors()
                ]) from exc
        return safe_handler


def create_api_router(
    store: ProfileStore,
    runner: MaaRunnerService,
    events: EventBus,
    log_service: MaaLogService | None = None,
    scheduler: SchedulerService | None = None,
    project_root: Path | None = None,
    notifications: NotificationService | None = None,
    update_service: UpdateService | None = None,
    remote: RemoteControlService | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api", route_class=PrivateValidationRoute)
    logs = log_service or runner.log_service
    if scheduler is not None:
        runner.set_post_action(scheduler.config.post_action)

    # ── Status & Profiles ──────────────────────────────────────────

    @router.get("/status")
    async def get_status():
        return runner.status()

    @router.get("/profiles")
    async def list_profiles():
        return {"profiles": store.list_names()}

    @router.get("/inference")
    async def get_inference():
        if project_root is None:
            raise HTTPException(status_code=501, detail="Project root not configured")
        config = read_inference_config(project_root)
        configured = getattr(runner.adapter, "inference_config", InferenceConfig())
        prepared = getattr(runner.adapter, "_inference_prepared", False)
        return {"config": config, "active": configured if prepared else None,
                "static_options_accepted": prepared and configured.backend != "default",
                "resources_loaded": getattr(runner.adapter, "resources_loaded", False),
                "actual_backend": "unknown", "restart_required": config != configured,
                "error": inference_config_error(project_root)}

    @router.put("/inference")
    async def put_inference(config: InferenceConfig):
        if project_root is None:
            raise HTTPException(status_code=501, detail="Project root not configured")
        try:
            save_inference_config(project_root, config)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "config": config, "restart_required": True}

    @router.get("/remote")
    async def get_remote():
        if remote is None:
            raise HTTPException(status_code=501, detail="远控服务未启用")
        return {"config": remote.public_config(), "state": remote.state}

    @router.put("/remote")
    async def put_remote(config: RemoteControlConfig):
        if remote is None:
            raise HTTPException(status_code=501, detail="远控服务未启用")
        try:
            remote.update_config(config)
            return {"config": remote.public_config(), "state": remote.state}
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/execution/state")
    async def get_execution_state(profile_name: str):
        if runner.ledger is None:
            raise HTTPException(status_code=501, detail="执行记录未启用")
        try:
            return runner.ledger.snapshot(store.load(profile_name))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/logs/archive")
    async def get_log_archive():
        core_dir = getattr(runner.adapter, "_user_dir", None) or getattr(runner.adapter, "_core_dir", None)
        payload = await asyncio.to_thread(
            build_log_archive, logs.cards(),
            [event.model_dump(mode="json") for event in events.recent(300)],
            Path(core_dir) if core_dir else None,
        )
        return Response(payload, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="maa-logs.zip"'})

    @router.get("/options")
    async def get_options():
        return await asyncio.to_thread(
            build_ui_options,
            adapter=runner.adapter,
            project_root=project_root,
        )

    @router.get("/capabilities")
    async def get_capabilities():
        return build_capabilities()

    @router.get("/version")
    async def get_version(client_type: str = "Official"):
        if update_service is not None:
            return await asyncio.to_thread(update_service.version_info, client_type)
        return await asyncio.to_thread(
            get_maa_version_info,
            runner,
            project_root=project_root,
            client_type=client_type,
        )

    @router.get("/adapter")
    async def get_adapter_config():
        active_type = "official" if hasattr(runner.adapter, "_core_dir") else "dry-run"
        saved: dict[str, Any] = {}
        if project_root is not None:
            config_file = project_root / "data" / "adapter.json"
            if config_file.exists():
                try:
                    saved = json.loads(config_file.read_text(encoding="utf-8"))
                except Exception:
                    pass
        return {
            "active_type": active_type,
            "adapter": saved.get("adapter", ""),
            "core_dir": saved.get("core_dir", ""),
        }

    @router.put("/adapter")
    async def update_adapter_config(config: AdapterConfig):
        if project_root is None:
            raise HTTPException(status_code=501, detail="Project root not configured")
        if config.adapter in {"official", "real"} and not config.core_dir.strip():
            raise HTTPException(status_code=400, detail="MAA_CORE_DIR 不能为空（adapter 为 official 时必须填写）")
        config_file = project_root / "data" / "adapter.json"
        config_file.parent.mkdir(parents=True, exist_ok=True)
        config_file.write_text(
            json.dumps({"adapter": config.adapter, "core_dir": config.core_dir}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        from .maa_adapter import create_maa_adapter as _create_adapter
        try:
            new_adapter = _create_adapter(
                project_root,
                runner.events,
                env={"MAA_ADAPTER": config.adapter, "MAA_CORE_DIR": config.core_dir},
                log_service=runner.log_service,
            )
            runner.set_adapter(new_adapter)
            active = "official" if config.adapter in {"official", "real"} else "dry-run"
            return {"ok": True, "active_type": active, "hot_swapped": True}
        except RuntimeError as exc:
            return {"ok": True, "active_type": "pending", "hot_swapped": False, "note": str(exc)}

    @router.get("/profiles/{name}")
    async def get_profile(name: str):
        try:
            return complete_profile_tasks(store.load(name))
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.put("/profiles/{name}")
    async def put_profile(name: str, profile: Profile):
        try:
            return store.save(complete_profile_tasks(profile.model_copy(update={"name": name})))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/profiles/{name}")
    async def delete_profile(name: str):
        try:
            path = store._path_for(name)
            if not path.exists():
                raise HTTPException(status_code=404, detail=f"Profile not found: {name}")
            path.unlink()
            return {"ok": True}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ── Run & Stop ─────────────────────────────────────────────────

    @router.post("/profiles/{name}/run")
    async def run_profile(name: str):
        try:
            profile = store.load(name)
            return await runner.run(profile)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/run")
    async def run_request(request: RunRequest):
        try:
            profile = _resolve_run_profile(request, store)
            context = profile
            if not any(task.type == "StartUp" for task in profile.tasks):
                try:
                    saved = store.load(profile.name)
                    if saved.adb == profile.adb:
                        context = saved
                except FileNotFoundError:
                    pass
            return await runner.run(profile, context_profile=context)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/stop")
    async def stop_runner():
        return await runner.stop()

    # ── Logs ───────────────────────────────────────────────────────

    @router.get("/logs/recent")
    async def recent_logs(limit: int = 100):
        return {"events": events.recent(limit)}

    @router.get("/logs/cards")
    async def log_cards(run_id: str = "current"):
        return {"run_id": run_id or "current", "cards": logs.cards(run_id)}

    @router.post("/logs/clear")
    async def clear_logs():
        logs.clear()
        return {"ok": True}

    @router.get("/logs/thumbnails/{thumbnail_id}")
    async def log_thumbnail(thumbnail_id: str):
        return logs.thumbnail_response(thumbnail_id)

    @router.get("/logs/thumbnails/{thumbnail_id}/original")
    async def log_thumbnail_original(thumbnail_id: str):
        return logs.thumbnail_original_response(thumbnail_id)

    # ── ADB & Device ───────────────────────────────────────────────

    @router.get("/adb/devices")
    async def adb_devices():
        profile = _resolve_status_profile(store, runner)
        return await asyncio.to_thread(_inspect_adb_status, profile)

    @router.post("/adb/test-screenshot")
    async def adb_test_screenshot():
        adapter = runner.adapter
        get_image = getattr(adapter, "get_image", None)
        if not callable(get_image):
            return {"ok": False, "message": "截图接口不可用（当前为 DryRun 模式或未连接）"}
        try:
            image_data = await get_image()
            if image_data:
                result = {
                    "ok": True,
                    "message": "截图成功",
                    "size": len(image_data),
                }
                benchmark = getattr(adapter, "screenshot_benchmark", None)
                if isinstance(benchmark, dict):
                    result["benchmark"] = benchmark
                return result
            image_error = getattr(adapter, "last_image_error", None)
            if image_error:
                return {"ok": False, "message": f"截图失败: {image_error}"}
            return {"ok": False, "message": "截图返回空数据，请检查连接"}
        except Exception as exc:
            return {"ok": False, "message": f"截图失败: {exc}"}

    @router.get("/redroid/status")
    async def redroid_status(container: str = "redroid"):
        return await asyncio.to_thread(_inspect_redroid, container)

    # ── Screenshot ─────────────────────────────────────────────────

    @router.get("/screenshot")
    async def get_screenshot():
        adapter = runner.adapter
        get_image = getattr(adapter, "get_image", None)
        if not callable(get_image):
            raise HTTPException(status_code=501, detail="截图接口不可用")
        image_data = await get_image()
        if not image_data:
            raise HTTPException(status_code=503, detail="截图返回空数据")
        return Response(content=image_data, media_type="image/png")

    @router.get("/screenshot/base64")
    async def get_screenshot_base64():
        adapter = runner.adapter
        get_image = getattr(adapter, "get_image", None)
        if not callable(get_image):
            return {"ok": False, "data": None, "message": "截图接口不可用"}
        image_data = await get_image()
        if not image_data:
            return {"ok": False, "data": None, "message": "截图返回空数据"}
        return {
            "ok": True,
            "data": base64.b64encode(image_data).decode("ascii"),
            "size": len(image_data),
        }

    # ── Tools ──────────────────────────────────────────────────────

    @router.post("/tools/pixel/preview")
    async def pixel_preview(request: ImageToolRequest):
        try:
            return await asyncio.to_thread(pixel_paint, request.image_base64, **request.model_dump(exclude={"image_base64"}))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.put("/ui/background")
    async def put_background(request: ImageToolRequest):
        if project_root is None:
            raise HTTPException(status_code=501, detail="Project root not configured")
        try:
            content = await asyncio.to_thread(background_image, request.image_base64)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        path = project_root / "data" / "ui" / "background.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(content)
        _replace_with_retry(tmp, path)
        return {"ok": True}

    @router.get("/ui/background")
    async def get_background():
        path = project_root / "data" / "ui" / "background.jpg" if project_root else None
        if path is None or not path.is_file():
            raise HTTPException(status_code=404, detail="未设置背景")
        return Response(path.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "no-cache"})

    @router.post("/tools/run")
    async def run_tool(request: ToolRequest):
        tool = request.tool
        try:
            call = tool_append_call(request)
            result = await runner.run_external(_resolve_tool_profile(store, runner, request.profile_name), call)
            return {**result, "tool": tool}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            return {"ok": False, "message": str(exc), "tool": tool}

    @router.post("/tools/stop")
    async def stop_tool():
        await runner.stop()
        return {"ok": True}

    @router.get("/tools/state")
    async def get_tools_state():
        """识别结果持久化：刷新页面/换设备后仍能看到上次的仓库与干员数据。"""
        return await asyncio.to_thread(_read_tools_state, project_root)

    @router.put("/tools/state")
    async def put_tools_state(payload: dict[str, Any]):
        return await asyncio.to_thread(_write_tools_state, project_root, payload)

    @router.post("/adb/detect")
    async def detect_adb():
        return await asyncio.to_thread(_detect_adb_devices, _resolve_status_profile(store, runner))

    @router.post("/copilot/upload")
    async def upload_copilot(request: CopilotUploadRequest):
        """浏览器只能拿到文件名，作业内容必须由前端读出后上传到服务端 MAA 能读到的位置。"""
        try:
            content = json.loads(request.content)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"不是合法的作业 JSON：{exc}") from exc
        target_dir = (project_root / "data" / "copilot_upload") if project_root else Path("data/copilot_upload")
        target_dir.mkdir(parents=True, exist_ok=True)
        safe_name = Path(request.name or "copilot.json").name
        if not safe_name.lower().endswith(".json"):
            safe_name += ".json"
        target = target_dir / safe_name
        target.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "path": str(target), "name": safe_name}

    # ── Copilot ────────────────────────────────────────────────────

    @router.post("/copilot/start")
    async def start_copilot(request: CopilotStartRequest):
        return await _start_copilot(runner, request, _resolve_tool_profile(store, runner, request.profile_name))

    @router.post("/copilot/run")
    async def run_copilot(job: CopilotJob):
        return await _start_copilot(runner, _legacy_copilot_request(job), _resolve_status_profile(store, runner))

    @router.post("/copilot/stop")
    async def stop_copilot():
        if runner.status().current_task and not runner.status().current_task.startswith("copilot"):
            raise HTTPException(status_code=409, detail="当前不是自动战斗任务，请从当前任务入口停止。")
        await runner.stop()
        return {"ok": True}

    @router.post("/copilot/resolve")
    async def resolve_copilot_endpoint(request: CopilotResolveRequest):
        cache_dir = (project_root / "data" / "copilot_cache") if project_root else Path("data/copilot_cache")
        try:
            path, info = await asyncio.to_thread(resolve_copilot, request.code, cache_dir)
        except CopilotResolveError as exc:
            return CopilotResolveResponse(ok=False, message=str(exc))
        return CopilotResolveResponse(ok=True, path=str(path), info=info)

    # ── Scheduler ──────────────────────────────────────────────────

    @router.get("/scheduler")
    async def get_scheduler_config():
        if scheduler is None:
            return SchedulerConfig()
        return scheduler.config

    @router.put("/scheduler")
    async def update_scheduler_config(config: SchedulerConfig):
        if scheduler is None:
            raise HTTPException(status_code=501, detail="Scheduler not initialized")
        updated = scheduler.update_config(config)
        runner.set_post_action(updated.post_action)
        return updated

    # ── Runner config ──────────────────────────────────────────────

    @router.get("/runner/config")
    async def get_runner_config():
        return RunnerConfig(task_timeout_minutes=runner.task_timeout_minutes)

    @router.put("/runner/config")
    async def put_runner_config(config: RunnerConfig):
        runner.set_task_timeout_minutes(config.task_timeout_minutes)
        if project_root is not None:
            target = project_root / "data" / "runner_config.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(config.model_dump(mode="json"), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        return RunnerConfig(task_timeout_minutes=runner.task_timeout_minutes)

    # ── Updates ───────────────────────────────────────────────────

    @router.get("/update/config")
    async def get_update_config():
        if update_service is None:
            return UpdateConfig()
        return update_service.config

    @router.put("/update/config")
    async def put_update_config(config: UpdateConfig):
        if update_service is None:
            raise HTTPException(status_code=501, detail="Update service not initialized")
        return update_service.update_config(config)

    @router.get("/update/state")
    async def get_update_state():
        if update_service is None:
            return {}
        return update_service.state

    @router.post("/update/check")
    async def post_update_check(request: UpdateRequest | None = None):
        if update_service is None:
            raise HTTPException(status_code=501, detail="Update service not initialized")
        return await update_service.check_updates((request or UpdateRequest()).client_type)

    @router.post("/update/resource", status_code=202)
    async def post_resource_update(request: UpdateRequest | None = None):
        if update_service is None:
            raise HTTPException(status_code=501, detail="Update service not initialized")
        return update_service.start_resource_update((request or UpdateRequest()).client_type)

    @router.post("/update/core", status_code=202)
    async def post_core_update(request: UpdateRequest | None = None):
        if update_service is None:
            raise HTTPException(status_code=501, detail="Update service not initialized")
        return update_service.start_core_update((request or UpdateRequest()).client_type)

    # ── Notifications ──────────────────────────────────────────────

    @router.get("/notifications")
    async def get_notifications():
        if notifications is None:
            return NotificationConfig()
        return notifications.public_config()

    @router.put("/notifications")
    async def put_notifications(config: NotificationConfig):
        if notifications is None:
            raise HTTPException(status_code=501, detail="Notifications not initialized")
        try:
            notifications.update_config(config)
            return notifications.public_config()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/notifications/test")
    async def post_notifications_test(request: NotificationTestRequest | None = None):
        if notifications is None:
            raise HTTPException(status_code=501, detail="Notifications not initialized")
        override = request.config if request is not None else None
        try:
            return await notifications.dispatch_test(override)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ── Post Action ────────────────────────────────────────────────

    @router.get("/post-action")
    async def get_post_action():
        return runner.post_action

    @router.put("/post-action")
    async def set_post_action(action: PostAction):
        if scheduler is not None:
            config = scheduler.config
            scheduler.update_config(config.model_copy(update={"post_action": action}, deep=True))
        return runner.set_post_action(action)

    return router


async def adapter_stop_safe(runner: MaaRunnerService) -> None:
    try:
        await runner.adapter.stop()
    except Exception:
        pass


async def ensure_adapter_connected(runner: MaaRunnerService, profile: Profile | None) -> None:
    """小工具/自动战斗直接驱动 adapter，必须自己保证已经连接过一次模拟器。"""
    if runner.is_running():
        raise RuntimeError("一键长草任务正在运行，请先停止后再使用该功能。")
    if getattr(runner.adapter, "is_connected", True):
        return
    if profile is None:
        raise RuntimeError("没有可用的配置，无法连接模拟器。")
    if not await runner.adapter.connect(profile):
        raise RuntimeError("连接模拟器失败，请检查连接设置。")


async def _start_copilot(
    runner: MaaRunnerService,
    request: CopilotStartRequest,
    profile: Profile | None = None,
) -> dict[str, Any]:
    try:
        call = _copilot_append_call(request)
        result = await runner.run_external(profile, call)
        return {
            **result,
            "name": request.name,
            "task_type": call.type,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        return {"ok": False, "message": str(exc), "task_type": request.task_type}


def _legacy_copilot_request(job: CopilotJob) -> CopilotStartRequest:
    return CopilotStartRequest(
        name=job.name,
        filename=job.path,
        loop_times=max(1, job.loop_times),
        formation=job.formation > 0,
        formation_index=job.formation if job.formation > 0 else 0,
    )


def _copilot_append_call(request: CopilotStartRequest) -> AppendCall:
    params = _copilot_params(request)
    task_name = request.name or request.filename or request.task_type
    return AppendCall(task_id=f"copilot-{task_name}", type=request.task_type, params=params)


def _copilot_params(request: CopilotStartRequest) -> dict[str, Any]:
    if request.task_type == "Copilot":
        return _regular_copilot_params(request)
    if request.task_type == "SSSCopilot":
        return _sss_copilot_params(request)
    if request.task_type == "ParadoxCopilot":
        return _paradox_copilot_params(request)
    raise ValueError(f"Unsupported copilot task type: {request.task_type}")


def _regular_copilot_params(request: CopilotStartRequest) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if request.copilot_list:
        params["copilot_list"] = [_compact_dict(item.model_dump(mode="json")) for item in request.copilot_list]
    elif request.filename:
        params["filename"] = request.filename
    else:
        raise ValueError("Copilot requires filename or copilot_list.")
    _add_loop_times(params, request.loop_times)
    if request.use_sanity_potion:
        params["use_sanity_potion"] = True
    if request.formation:
        params["formation"] = True
        _add_positive_int(params, "formation_index", request.formation_index)
    if request.add_trust:
        params["add_trust"] = True
    if request.ignore_requirements:
        params["ignore_requirements"] = True
    _add_positive_int(params, "support_unit_usage", request.support_unit_usage)
    if request.support_unit_name:
        params["support_unit_name"] = request.support_unit_name
    if request.user_additional:
        params["user_additional"] = [
            _compact_dict(item.model_dump(mode="json")) for item in request.user_additional
        ]
    return params


def _sss_copilot_params(request: CopilotStartRequest) -> dict[str, Any]:
    if not request.filename:
        raise ValueError("SSSCopilot requires filename.")
    params: dict[str, Any] = {"filename": request.filename}
    _add_loop_times(params, request.loop_times)
    return params


def _paradox_copilot_params(request: CopilotStartRequest) -> dict[str, Any]:
    if request.paradox_list:
        return {"list": request.paradox_list}
    if request.filename:
        return {"filename": request.filename}
    raise ValueError("ParadoxCopilot requires filename or list.")


def _add_positive_int(params: dict[str, Any], key: str, value: int) -> None:
    if value > 0:
        params[key] = value


def _add_loop_times(params: dict[str, Any], value: int) -> None:
    if value > 1:
        params["loop_times"] = value


def _compact_dict(value: dict[str, Any]) -> dict[str, Any]:
    return {key: item for key, item in value.items() if item not in ("", None, [], {})}


def _resolve_run_profile(request: RunRequest, store: ProfileStore) -> Profile:
    if request.profile is not None:
        return request.profile
    if request.profile_name:
        return store.load(request.profile_name)
    raise ValueError("Either profile or profile_name is required.")


def _resolve_tool_profile(store: ProfileStore, runner: MaaRunnerService, profile_name: str = "") -> Profile | None:
    """小工具/自动战斗要连接模拟器时用哪套配置：优先前端指定，其次运行器当前配置。"""
    name = (profile_name or "").strip()
    if name:
        try:
            return store.load(name)
        except (FileNotFoundError, ValueError):
            pass
    return _resolve_status_profile(store, runner)


def _resolve_status_profile(store: ProfileStore, runner: MaaRunnerService) -> Profile | None:
    profile = runner.profile()
    if profile is not None:
        return profile
    current_name = runner.status().current_profile
    if current_name:
        try:
            return store.load(current_name)
        except (FileNotFoundError, ValueError):
            pass
    names = store.list_names()
    if len(names) != 1:
        return None
    try:
        return store.load(names[0])
    except (FileNotFoundError, ValueError):
        return None


def _inspect_redroid(container: str) -> RedroidStatus:
    name = (container or "redroid").strip() or "redroid"
    try:
        result = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Status}}|{{.State.Running}}", name],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except FileNotFoundError:
        return RedroidStatus(container=name, message="未找到 docker 命令；请确认已安装 Docker。")
    except subprocess.TimeoutExpired:
        return RedroidStatus(container=name, message="docker inspect 超时")
    if result.returncode != 0:
        err = (result.stderr or "").strip()
        if err and "No such object" in err:
            return RedroidStatus(container=name, message=f"容器 {name} 不存在")
        return RedroidStatus(container=name, message=err or "docker inspect 失败")
    state = (result.stdout or "").strip()
    status, _, running = state.partition("|")
    is_running = running.strip().lower() == "true"
    return RedroidStatus(
        container=name,
        available=is_running,
        message=f"容器 {name} 当前状态：{status or 'unknown'}",
    )


def _inspect_adb_status(profile: Profile | None) -> AdbStatus:
    if profile is None:
        return AdbStatus(message="ADB 未配置")
    adb_path = (profile.adb.adb_path or "adb").strip()
    address = (profile.adb.address or "").strip()
    if not address:
        return AdbStatus(message="ADB 未配置")
    try:
        result = subprocess.run(
            [adb_path, "devices"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except FileNotFoundError:
        return AdbStatus(message=f"ADB 不可用：找不到 {adb_path}")
    except subprocess.TimeoutExpired:
        return AdbStatus(message="ADB 检测超时")
    return _adb_status_from_output(address, result.stdout or "", result.stderr or "", result.returncode)


def _adb_status_from_output(address: str, stdout: str, stderr: str, returncode: int) -> AdbStatus:
    devices = _parse_adb_devices(stdout)
    device_labels = [f"{serial} ({state})" for serial, state in devices]
    online = [serial for serial, state in devices if state == "device"]
    if address in online:
        return AdbStatus(available=True, devices=device_labels, message=f"ADB 已连接：{address}")
    if online:
        return AdbStatus(available=True, devices=device_labels, message=f"ADB 可用：{online[0]}")
    if devices:
        return AdbStatus(available=False, devices=device_labels, message="ADB 已发现设备，但没有在线设备")
    error_text = stderr.strip()
    if returncode != 0 and error_text:
        return AdbStatus(message=f"ADB 检测失败：{error_text}")
    return AdbStatus(message="ADB 未连接")


def _parse_adb_devices(output: str) -> list[tuple[str, str]]:
    devices: list[tuple[str, str]] = []
    for line in output.splitlines():
        text = line.strip()
        if not text or text.startswith("List of devices attached") or text.startswith("* "):
            continue
        parts = text.split()
        if len(parts) >= 2:
            devices.append((parts[0], parts[1]))
    return devices


# 常见模拟器的 ADB 端口（雷电 5555/5557、MuMu 7555、夜神 62001、逍遥 21503、蓝叠 5555…）
ADB_PROBE_PORTS = [5555, 5556, 5557, 5558, 7555, 16384, 21503, 21513, 59865, 62001, 62025]


def _detect_adb_devices(profile: Profile | None) -> dict[str, Any]:
    """「自动检测连接」：先看 adb devices，再对常见模拟器端口探测一次。"""
    adb_path = ((profile.adb.adb_path if profile else "") or "adb").strip() or "adb"
    found: list[str] = []
    try:
        listed = subprocess.run(
            [adb_path, "devices"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False,
        )
    except FileNotFoundError:
        return {"ok": False, "devices": [], "message": f"找不到 ADB：{adb_path}"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "devices": [], "message": "adb devices 超时"}
    found.extend(serial for serial, state in _parse_adb_devices(listed.stdout or "") if state == "device")

    for port in ADB_PROBE_PORTS:
        address = f"127.0.0.1:{port}"
        if address in found:
            continue
        try:
            probe = subprocess.run(
                [adb_path, "connect", address],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3, check=False,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            break
        text = (probe.stdout or "") + (probe.stderr or "")
        if "connected to" in text.lower():
            found.append(address)

    if not found:
        return {"ok": False, "devices": [], "message": "未检测到可用的模拟器/设备"}
    return {"ok": True, "devices": found, "address": found[0], "message": f"检测到 {len(found)} 个设备"}


def _tools_state_path(project_root: Path | None) -> Path:
    root = project_root or Path(".")
    return root / "data" / "tools_state.json"


def _read_tools_state(project_root: Path | None) -> dict[str, Any]:
    path = _tools_state_path(project_root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_tools_state(project_root: Path | None, payload: dict[str, Any]) -> dict[str, Any]:
    path = _tools_state_path(project_root)
    current = _read_tools_state(project_root)
    current.update({key: value for key, value in payload.items() if key in TOOLS_STATE_KEYS})
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return current


TOOLS_STATE_KEYS = {"depot", "operbox", "recruit"}
async def events_socket(websocket: WebSocket, events: EventBus) -> None:
    await websocket.accept()
    queue = events.add_subscriber()
    receive_task = asyncio.create_task(websocket.receive())
    event_task = asyncio.create_task(queue.get())
    try:
        for event in events.recent(20):
            await websocket.send_json(event.model_dump(mode="json"))
        while True:
            done, _ = await asyncio.wait(
                {receive_task, event_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if receive_task in done:
                message = receive_task.result()
                if message.get("type") == "websocket.disconnect":
                    break
                receive_task = asyncio.create_task(websocket.receive())
            if event_task in done:
                event = event_task.result()
                await websocket.send_json(event.model_dump(mode="json"))
                event_task = asyncio.create_task(queue.get())
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    finally:
        await _cancel_tasks(receive_task, event_task)
        events.remove_subscriber(queue)


async def _cancel_tasks(*tasks: asyncio.Task[Any]) -> None:
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def peep_socket(websocket: WebSocket, runner: MaaRunnerService) -> None:
    """WebSocket endpoint that streams screenshots as base64 frames.

    Client may send {"fps": N} at any time to adjust the capture rate (1–30).
    The stream runs continuously; the client does not need to send a message
    per frame — only when it wants to change the fps.
    """
    await websocket.accept()
    fps = 2

    async def _receive_fps_updates() -> None:
        nonlocal fps
        while True:
            try:
                msg = await websocket.receive_json()
                new_fps = msg.get("fps")
                if new_fps is not None:
                    fps = max(1, min(30, int(new_fps)))
            except Exception:
                break

    receive_task = asyncio.create_task(_receive_fps_updates())
    try:
        while True:
            interval = 1.0 / fps
            adapter = runner.adapter
            get_image = getattr(adapter, "get_image", None)
            if callable(get_image):
                image_data = await get_image()
                if image_data:
                    frame = await asyncio.to_thread(encode_peep_frame, image_data)
                    await websocket.send_json({
                        "ok": True,
                        "data": base64.b64encode(frame.data).decode("ascii"),
                        "media_type": frame.media_type,
                        "size": len(frame.data),
                        "original_size": len(image_data),
                    })
                else:
                    await websocket.send_json({"ok": False, "message": "截图返回空数据"})
            else:
                await websocket.send_json({"ok": False, "message": "截图接口不可用"})
            await asyncio.sleep(interval)
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    finally:
        if not receive_task.done():
            receive_task.cancel()
        await asyncio.gather(receive_task, return_exceptions=True)
