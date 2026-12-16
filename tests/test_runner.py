import asyncio
import platform
import tempfile
import unittest
from pathlib import Path

from app.events import EventBus
from app.models import AppendCall, PostAction, Profile, TaskDefinition
from app.runner import MaaRunnerService


class FakeRunnerAdapter:
    def __init__(self, final_status="Completed", append_error=None, wait_for_stop=False):
        self._task_chain_status = final_status
        self.append_error = append_error
        self.wait_for_stop = wait_for_stop
        self.started = asyncio.Event()
        self.stop_called = False
        self.appended: list[AppendCall] = []
        self.start_calls = 0
        self.connect_calls = 0

    @property
    def task_chain_status(self):
        return self._task_chain_status

    async def connect(self, profile):
        self.connect_calls += 1
        return True

    async def append_task(self, call: AppendCall):
        self.appended.append(call)
        if self.append_error:
            raise self.append_error
        return 100

    async def start(self, wait: bool = True):
        self.start_calls += 1
        self.started.set()
        while self.wait_for_stop and not self.stop_called:
            await asyncio.sleep(0)
        return True

    async def stop(self):
        self.stop_called = True
        self._task_chain_status = "Stopped"
        return True


class SequenceStatusAdapter(FakeRunnerAdapter):
    def __init__(self, statuses):
        super().__init__("Completed")
        self.statuses = list(statuses)

    async def start(self, wait: bool = True):
        await super().start()
        if self.statuses:
            self._task_chain_status = self.statuses.pop(0)
        return True


def profile_with_task():
    return Profile(name="daily", tasks=[TaskDefinition(id="award", type="Award")])


def profile_with_startup_retry():
    return Profile(name="daily", tasks=[
        TaskDefinition(
            id="startup",
            type="StartUp",
            params={
                "start_game_enabled": True,
                "startup_retry_times": 3,
                "startup_retry_command_a": "docker stop redroid",
                "startup_retry_wait_a_seconds": 7,
                "startup_retry_command_b": "docker start redroid",
                "startup_retry_wait_b_seconds": 11,
            },
        ),
        TaskDefinition(id="award", type="Award"),
    ])


def _extract_card_text(card) -> str:
    if not isinstance(card, dict):
        return ""
    return "\n".join(item.get("content", "") for item in card.get("items", []))


class RunnerStateTest(unittest.IsolatedAsyncioTestCase):
    async def test_expired_fight_is_logged_and_does_not_block_later_tasks(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeRunnerAdapter()
            adapter._core_dir = Path(directory)
            runner = MaaRunnerService(adapter, EventBus())
            profile = Profile(name="daily", tasks=[
                TaskDefinition(id="fight", type="Fight", params={"stage_plan": ["DS-6", "LS-6", "1-7"]}),
                TaskDefinition(id="closed", type="Fight", params={"stage": "DS-6"}),
                TaskDefinition(id="award", type="Award"),
            ])
            await runner.run(profile)
            result = await runner.wait_for_completion()
            self.assertEqual(result.state, "Completed")
            self.assertEqual([c.task_id for c in adapter.appended], ["fight", "award"])
            self.assertEqual(adapter.appended[0].params["stage"], "LS-6")
            messages = "\n".join(_extract_card_text(c) for c in runner.log_service.cards())
            self.assertIn("DS-6 未开放，改用 LS-6", messages)
            self.assertIn("跳过本项作战", messages)

    async def test_only_closed_fight_does_not_connect_or_start(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeRunnerAdapter()
            adapter._core_dir = Path(directory)
            runner = MaaRunnerService(adapter, EventBus())
            runner.set_post_action(PostAction(type="exit_game"))
            await runner.run(Profile(name="daily", tasks=[
                TaskDefinition(id="fight", type="Fight", params={"stage": "DS-6"}),
            ]))
            self.assertEqual((await runner.wait_for_completion()).state, "Stopped")
            self.assertEqual((adapter.connect_calls, adapter.start_calls), (0, 0))
            self.assertFalse(adapter.stop_called)

    async def test_completed_callback_status_finishes_completed(self):
        events = EventBus()
        runner = MaaRunnerService(FakeRunnerAdapter("Completed"), events)

        await runner.run(profile_with_task())
        await runner._task

        self.assertEqual(runner.status().state, "Completed")
        self.assertEqual(events.recent()[-1].type, "runner.completed")

    async def test_run_event_callback_fires_on_complete(self):
        events = EventBus()
        captured: list[tuple[str, dict]] = []

        async def callback(event_type: str, payload: dict) -> None:
            captured.append((event_type, payload))

        runner = MaaRunnerService(FakeRunnerAdapter("Completed"), events, run_event_callback=callback)
        await runner.run(profile_with_task())
        await runner._task

        self.assertEqual([event for event, _ in captured], ["start", "complete"])
        self.assertEqual(captured[-1][1]["profile"], "daily")
        self.assertEqual(captured[-1][1]["state"], "Completed")

    async def test_run_event_callback_fires_on_timeout(self):
        events = EventBus()
        captured: list[tuple[str, dict]] = []

        async def callback(event_type: str, payload: dict) -> None:
            captured.append((event_type, payload))

        class HangingAdapter(FakeRunnerAdapter):
            async def start(self, wait: bool = True):
                await asyncio.sleep(60)
                return True

        runner = MaaRunnerService(HangingAdapter("Completed"), events, run_event_callback=callback)
        runner.set_task_timeout_minutes(0)
        runner._task_timeout_minutes = 0
        # Force the timeout window short by patching internal field
        runner._task_timeout_minutes = 1 / 600  # ~100ms in minutes for test purposes

        await runner.run(profile_with_task())
        await runner._task

        self.assertEqual([event for event, _ in captured], ["start", "timeout"])
        self.assertEqual(runner.status().state, "Failed")

    async def test_post_action_run_command_executes_shell(self):
        events = EventBus()
        runner = MaaRunnerService(FakeRunnerAdapter("Completed"), events)
        if platform.system() == "Windows":
            command = 'cmd /c "echo hello-from-post-action"'
        else:
            command = "echo hello-from-post-action"
        runner.set_post_action(PostAction(type="run_command", command=command, command_timeout_seconds=10))

        await runner.run(profile_with_task())
        await runner._task

        log_text = "\n".join(_extract_card_text(card) for card in runner.log_service.cards("current"))
        self.assertIn("hello-from-post-action", log_text)
        event_types = [event.type for event in events.recent()]
        self.assertNotIn("runner.post_action.error", event_types)

    async def test_post_action_run_command_reports_failure(self):
        events = EventBus()
        runner = MaaRunnerService(FakeRunnerAdapter("Completed"), events)
        if platform.system() == "Windows":
            command = "cmd /c exit 7"
        else:
            command = "sh -c 'exit 7'"
        runner.set_post_action(PostAction(type="run_command", command=command, command_timeout_seconds=10))

        await runner.run(profile_with_task())
        await runner._task

        event_types = [event.type for event in events.recent()]
        self.assertIn("runner.post_action.error", event_types)

    async def test_post_action_run_command_skips_when_empty(self):
        events = EventBus()
        runner = MaaRunnerService(FakeRunnerAdapter("Completed"), events)
        runner.set_post_action(PostAction(type="run_command", command="   "))

        await runner.run(profile_with_task())
        await runner._task

        event_types = [event.type for event in events.recent()]
        self.assertNotIn("runner.post_action.error", event_types)

    async def test_run_event_callback_fires_on_chain_failure(self):
        events = EventBus()
        captured: list[tuple[str, dict]] = []

        async def callback(event_type: str, payload: dict) -> None:
            captured.append((event_type, payload))

        runner = MaaRunnerService(FakeRunnerAdapter("Failed"), events, run_event_callback=callback)
        await runner.run(profile_with_task())
        await runner._task

        self.assertEqual([event for event, _ in captured], ["start", "error"])
        self.assertEqual(captured[-1][1]["state"], "Failed")

    async def test_error_callback_status_finishes_failed(self):
        events = EventBus()
        runner = MaaRunnerService(FakeRunnerAdapter("Failed"), events)

        await runner.run(profile_with_task())
        await runner._task

        self.assertEqual(runner.status().state, "Failed")
        self.assertEqual(events.recent()[-1].type, "runner.failed")

    async def test_stopped_callback_status_finishes_stopped(self):
        events = EventBus()
        runner = MaaRunnerService(FakeRunnerAdapter("Stopped"), events)

        await runner.run(profile_with_task())
        await runner._task

        self.assertEqual(runner.status().state, "Stopped")
        self.assertEqual(events.recent()[-1].type, "runner.stopped")

    async def test_stop_after_start_does_not_publish_completed(self):
        events = EventBus()
        adapter = FakeRunnerAdapter(wait_for_stop=True)
        runner = MaaRunnerService(adapter, events)

        await runner.run(profile_with_task())
        await adapter.started.wait()
        await runner.stop()
        await runner._task

        event_types = [event.type for event in events.recent()]
        self.assertEqual(runner.status().state, "Stopped")
        self.assertIn("runner.stopped", event_types)
        self.assertNotIn("runner.completed", event_types)

    async def test_shutdown_stops_running_task_before_returning(self):
        events = EventBus()
        adapter = FakeRunnerAdapter(wait_for_stop=True)
        runner = MaaRunnerService(adapter, events)

        await runner.run(profile_with_task())
        await adapter.started.wait()
        await runner.shutdown()

        self.assertTrue(adapter.stop_called)
        self.assertTrue(runner._task.done())
        self.assertEqual(runner.status().state, "Stopped")

    async def test_append_failure_publishes_error_log(self):
        events = EventBus()
        runner = MaaRunnerService(FakeRunnerAdapter(append_error=RuntimeError("append failed")), events)

        await runner.run(profile_with_task())
        await runner._task

        self.assertEqual(runner.status().state, "Failed")
        self.assertEqual(events.recent()[-1].type, "runner.failed")
        self.assertIn("append failed", events.recent()[-1].message)

    async def test_startup_retry_runs_commands_between_failed_attempts(self):
        events = EventBus()
        adapter = SequenceStatusAdapter(["Failed", "Completed", "Completed"])
        actions: list[str] = []

        async def command_runner(command: str, timeout_seconds: int) -> tuple[str, str, int]:
            actions.append(f"cmd:{command}:{timeout_seconds}")
            return "", "", 0

        async def sleep(seconds: float) -> None:
            actions.append(f"sleep:{int(seconds)}")

        runner = MaaRunnerService(adapter, events, command_runner=command_runner, sleep=sleep)

        await runner.run(profile_with_startup_retry())
        await runner._task

        self.assertEqual(runner.status().state, "Completed")
        self.assertEqual([call.type for call in adapter.appended], ["StartUp", "StartUp", "Award"])
        self.assertEqual(adapter.start_calls, 3)
        self.assertEqual(adapter.connect_calls, 3)
        self.assertEqual(actions, [
            "cmd:docker stop redroid:60",
            "sleep:7",
            "cmd:docker start redroid:60",
            "sleep:11",
        ])

    async def test_startup_retry_exhausted_continues_remaining_tasks(self):
        events = EventBus()
        adapter = SequenceStatusAdapter(["Failed", "Failed", "Failed", "Completed"])
        runner = MaaRunnerService(adapter, events, command_runner=lambda command, timeout: None, sleep=lambda seconds: None)

        await runner.run(profile_with_startup_retry())
        await runner._task

        self.assertEqual(runner.status().state, "Completed")
        self.assertEqual([call.type for call in adapter.appended], ["StartUp", "StartUp", "StartUp", "Award"])
        self.assertEqual(adapter.start_calls, 4)
        self.assertEqual(adapter.connect_calls, 4)


if __name__ == "__main__":
    unittest.main()
