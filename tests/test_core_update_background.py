from __future__ import annotations

import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import BadZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import create_api_router
from app.events import EventBus
from app.runner import DryRunMaaAdapter, MaaRunnerService
from app.storage import ProfileStore
from app.update_service import UpdateService


class CoreUpdateBackgroundTest(unittest.TestCase):
    def test_resource_api_does_not_wait_or_start_a_second_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = make_service(root)
            started, release = threading.Event(), threading.Event()

            def download(*_):
                started.set()
                if not release.wait(4):
                    raise TimeoutError("request did not return before download")
                return {"ok": True, "message": "done", "version": "new"}

            service._update_resource_sync = Mock(side_effect=download)
            app = FastAPI()
            app.include_router(create_api_router(
                ProfileStore(root / "profiles"), service._runner, EventBus(), update_service=service,
            ))
            with TestClient(app) as client:
                try:
                    response = client.post("/api/update/resource", json={})
                    self.assertEqual(response.status_code, 202)
                    self.assertTrue(started.wait(2))
                    job = response.json()
                    self.assertEqual(job["state"], "running")
                    duplicate = client.post("/api/update/resource", json={}).json()
                    self.assertTrue(duplicate["existing"])
                    self.assertEqual(duplicate["job_id"], job["job_id"])
                    self.assertFalse(client.post("/api/update/core", json={}).json()["accepted"])
                    self.assertEqual(client.get("/api/update/state").json()["resource_action"]["state"], "running")
                finally:
                    release.set()
                client.portal.call(service.stop)
                finished = client.get("/api/update/state").json()["resource_action"]
                self.assertEqual((finished["job_id"], finished["state"]), (job["job_id"], "completed"))
                self.assertFalse(client.post("/api/update/resource", json={}).json()["accepted"])
                service._update_resource_sync.assert_called_once()

    def test_failed_resource_job_is_visible_and_can_be_retried(self):
        async def run(root):
            service = make_service(root)
            service._update_resource_sync = Mock(side_effect=[
                BadZipFile("secret-url"), {"ok": False, "message": "未返回下载链接"}, {"ok": True, "message": "done"},
            ])
            first = await service.update_resource()
            self.assertEqual(first["state"], "failed")
            self.assertIn("BadZipFile", first["message"])
            self.assertNotIn("secret-url", first["message"])
            second = await service.update_resource()
            self.assertEqual(second["state"], "failed")
            self.assertEqual(second["message"], "未返回下载链接")
            self.assertNotEqual(first["job_id"], second["job_id"])
            self.assertEqual((await service.update_resource())["state"], "completed")
            self.assertEqual(service.state["resource_action"]["message"], "done")

        with tempfile.TemporaryDirectory() as directory:
            asyncio.run(run(Path(directory)))

    def test_stop_drains_resource_download_after_startup_is_cancelled(self):
        async def run(root):
            service = make_service(root)
            started, release = threading.Event(), threading.Event()

            def download(*_):
                started.set()
                return {"ok": release.wait(3), "message": "download"}

            service._update_resource_sync = download
            service._startup_task = asyncio.create_task(service.update_resource())
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            stopping = asyncio.create_task(service.stop())
            try:
                await asyncio.gather(service._startup_task, return_exceptions=True)
                self.assertFalse(stopping.done())
                self.assertFalse(service.start_resource_update()["accepted"])
            finally:
                release.set()
            await stopping
            self.assertEqual(service.state["resource_action"]["state"], "completed")

        with tempfile.TemporaryDirectory() as directory:
            asyncio.run(run(Path(directory)))

    def test_linux_startup_download_does_not_install_or_restart_without_auto_install(self):
        with tempfile.TemporaryDirectory() as directory, patch("app.update_service.platform.system", return_value="Linux"):
            root = Path(directory)
            service = make_service(root)
            service._runner.adapter._core_dir = root
            (root / "resource").mkdir()
            service._config.auto_install_update_package = False
            service._download_file = Mock(side_effect=lambda *_: setattr(service._config, "auto_install_update_package", True))
            service._install_core_package = Mock()
            checked = {"core": {"has_update": True, "asset": {"name": "../core.tar.gz", "browser_download_url": "https://example.test/core"}}}
            with patch("app.update_service.start_updater") as updater:
                result = asyncio.run(service.update_core(checked=checked, manual=False))
                updater.assert_not_called()
            self.assertTrue(result["ok"])
            service._download_file.assert_called_once_with("https://example.test/core", root / "cache" / "core.tar.gz")
            service._install_core_package.assert_not_called()

    def test_pending_restart_rejects_new_update_jobs(self):
        async def run(root):
            service = make_service(root)
            service._update_core_sync = Mock(return_value={"ok": True, "restart_scheduled": True})
            self.assertEqual((await service.update_core())["state"], "restarting")
            self.assertFalse(service.start_resource_update()["accepted"])
            self.assertFalse(service.start_core_update()["accepted"])
            self.assertIsNone(service._resource_update_task)

        with tempfile.TemporaryDirectory() as directory:
            asyncio.run(run(Path(directory)))

    def test_core_update_starts_in_background_and_joins_duplicate_work(self):
        async def run() -> tuple[dict, dict, dict, int]:
            with tempfile.TemporaryDirectory() as directory:
                service = make_service(Path(directory))
                release = asyncio.Event()
                started = 0

                async def run_core_update(_client_type: str, _checked: dict | None, _manual: bool) -> None:
                    nonlocal started
                    started += 1
                    await release.wait()

                service._run_core_update = run_core_update

                accepted = service.start_core_update("Official")
                await asyncio.sleep(0)
                running = service.state["core_action"]
                duplicate = service.start_core_update("Official")

                release.set()
                await service._core_update_task
                return accepted, running, duplicate, started

        accepted, running, duplicate, started = asyncio.run(run())

        self.assertTrue(accepted["accepted"])
        self.assertEqual(running["state"], "running")
        self.assertTrue(duplicate["accepted"])
        self.assertTrue(duplicate["existing"])
        self.assertEqual(started, 1)

    def test_core_update_failure_is_exposed_in_state(self):
        async def run() -> dict:
            with tempfile.TemporaryDirectory() as directory:
                service = make_service(Path(directory))

                def update_core(_client_type: str, _checked: dict | None, _manual: bool) -> dict:
                    raise KeyError("unexpected failure")

                service._update_core_sync = update_core
                service.start_core_update("Official")
                await asyncio.gather(service._core_update_task, return_exceptions=True)
                return service.state["core_action"]

        action = asyncio.run(run())

        self.assertFalse(action["ok"])
        self.assertEqual(action["state"], "failed")
        self.assertIn("unexpected failure", action["message"])

    def test_automatic_update_joins_existing_manual_update(self):
        async def run() -> tuple[int, dict]:
            with tempfile.TemporaryDirectory() as directory:
                service = make_service(Path(directory))
                release = asyncio.Event()
                started = 0

                async def run_core_update(_client_type: str, _checked: dict | None, _manual: bool) -> None:
                    nonlocal started
                    started += 1
                    await release.wait()
                    service._set_core_action({"ok": True, "state": "completed", "message": "done"})

                service._run_core_update = run_core_update
                service.start_core_update("Official")
                automatic = asyncio.create_task(service.update_core("Official", checked={"core": {}}, manual=False))
                await asyncio.sleep(0)
                release.set()
                result = await automatic
                return started, result

        started, result = asyncio.run(run())

        self.assertEqual(started, 1)
        self.assertEqual(result["state"], "completed")

    def test_stop_waits_for_active_core_update(self):
        async def run() -> tuple[bool, bool]:
            with tempfile.TemporaryDirectory() as directory:
                service = make_service(Path(directory))
                release = asyncio.Event()

                async def run_core_update(_client_type: str, _checked: dict | None, _manual: bool) -> None:
                    await release.wait()

                service._run_core_update = run_core_update
                service.start_core_update("Official")
                stopping = asyncio.create_task(service.stop())
                await asyncio.sleep(0)
                waited = not stopping.done()
                release.set()
                await stopping
                return waited, service._core_update_task.done()

        waited, completed = asyncio.run(run())

        self.assertTrue(waited)
        self.assertTrue(completed)

    def test_stop_cancels_startup_update_before_it_can_create_core_work(self):
        async def run() -> tuple[bool, dict]:
            with tempfile.TemporaryDirectory() as directory:
                service = make_service(Path(directory))
                service._config.startup_update_check = True
                started = asyncio.Event()
                attempted: dict = {}

                async def startup_update(_client_type: str, *, reason: str) -> dict:
                    started.set()
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        attempted.update(service.start_core_update("Official"))
                        raise

                service.check_and_auto_update = startup_update
                service.start()
                await started.wait()
                await service.stop()
                return service._startup_task is None, attempted

        producer_stopped, attempted = asyncio.run(run())

        self.assertTrue(producer_stopped)
        self.assertFalse(attempted["accepted"])
        self.assertIn("服务正在停止", attempted["message"])

    def test_core_update_api_returns_accepted_without_waiting_for_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = make_service(root)
            service.start_core_update = Mock(return_value={
                "ok": True,
                "accepted": True,
                "state": "running",
                "message": "核心更新已开始",
            })
            app = FastAPI()
            app.include_router(create_api_router(
                ProfileStore(root / "profiles"),
                service._runner,
                EventBus(),
                project_root=root,
                update_service=service,
            ))

            response = TestClient(app).post("/api/update/core", json={"client_type": "Official"})

        self.assertEqual(response.status_code, 202)
        self.assertTrue(response.json()["accepted"])


def make_service(root: Path) -> UpdateService:
    events = EventBus()
    runner = MaaRunnerService(DryRunMaaAdapter(), events)
    return UpdateService(root / "data" / "update_config.json", root / "cache", runner, events)


if __name__ == "__main__":
    unittest.main()
