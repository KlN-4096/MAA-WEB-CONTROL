from __future__ import annotations

import json
import re
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Any

from .models import AppendCall, Profile, TaskDefinition
from .options import CLIENT_TIMEZONE_OFFSETS, EXCLUDED_DROP_IDS, stage_availability
from .resource_paths import resolve_maa_root
from .inventory import CORE_UNLIMITED_TIMES


SUPPORTED_TASK_TYPES = {
    "StartUp",
    "Fight",
    "Infrast",
    "Recruit",
    "Mall",
    "Award",
    "SwitchTheme",
    "Roguelike",
    "Copilot",
    "SSSCopilot",
    "CloseDown",
    "Depot",
    "OperBox",
    "OperProgress",
    "DepotMaintain",
    "Reclamation",
    "Custom",
    "UserDataUpdate",
}

UNLIMITED_TASK_TIMES = 99999
# 原版 StageManager 对已从活动表移除的两字母关卡按过期处理。
ACTIVITY_STAGE_CODE = re.compile(r"[a-zA-Z]{2}-[0-9]{1,2}")
HIDDEN_PERMANENT_STAGES = {"OF-1", "OF-F3"}

STARTUP_CLIENT_TYPES = {
    "官服": "Official",
    "B服": "Bilibili",
    "Bilibili服": "Bilibili",
    "国际服 (YostarEN)": "YoStarEN",
    "日服 (YostarJP)": "YoStarJP",
    "韩服 (YostarKR)": "YoStarKR",
    "繁中服 (txwy)": "txwy",
}

STAGE_VALUE_ALIASES = {
    "当前/上次": "",
    "当前": "",
    "上次": "",
    "CurrentStage": "",
    "CE": "CE-6",
    "龙门币": "CE-6",
    "龙门币-6/5": "CE-6",
    "LS": "LS-6",
    "经验": "LS-6",
    "经验-6/5": "LS-6",
    "狗粮": "LS-6",
    "CA": "CA-5",
    "技能": "CA-5",
    "技能-5": "CA-5",
    "AP": "AP-5",
    "红票": "AP-5",
    "红票-5": "AP-5",
    "SK": "SK-5",
    "碳": "SK-5",
    "碳-5": "SK-5",
    "炭": "SK-5",
    "AN": "Annihilation",
    "剿灭": "Annihilation",
    "剿灭模式": "Annihilation",
    "当期剿灭": "Annihilation",
    "Chernobog": "Chernobog@Annihilation",
    "切尔诺伯格": "Chernobog@Annihilation",
    "LungmenOutskirts": "LungmenOutskirts@Annihilation",
    "龙门外环": "LungmenOutskirts@Annihilation",
    "LungmenDowntown": "LungmenDowntown@Annihilation",
    "龙门市区": "LungmenDowntown@Annihilation",
    "奶/盾芯片": "PR-A-1",
    "奶/盾芯片组": "PR-A-2",
    "术/狙芯片": "PR-B-1",
    "术/狙芯片组": "PR-B-2",
    "先/辅芯片": "PR-C-1",
    "先/辅芯片组": "PR-C-2",
    "近/特芯片": "PR-D-1",
    "近/特芯片组": "PR-D-2",
}

INFRAST_MODE_VALUES = {
    "常规模式": 0,
    "自定义基建配置": 10000,
    "队列轮换": 20000,
}

INFRAST_FACILITY_VALUES = {
    "制造站": "Mfg",
    "贸易站": "Trade",
    "控制中枢": "Control",
    "发电站": "Power",
    "会客室": "Reception",
    "办公室": "Office",
    "宿舍": "Dorm",
    "加工站": "Processing",
    "训练室": "Training",
    "回收站": "Recycle",
    "更换助理": "AssistantChange",
}

INFRAST_DRONE_VALUES = {
    "不使用无人机": "_NotUse",
    "_NotUse": "_NotUse",
    "贸易站-龙门币": "Money",
    "贸易站-合成玉": "SyntheticJade",
    "制造站-经验书": "CombatRecord",
    "制造站-赤金": "PureGold",
    "制造站-源石碎片": "OriginStone",
    "制造站-芯片组": "Chip",
}

MALL_DROP_FALLBACK = "不选择"
ROGUELIKE_THEME_VALUES = {
    "傀影": "Phantom",
    "水月": "Mizuki",
    "萨米": "Sami",
    "萨卡兹": "Sarkaz",
    "界园": "JieGarden",
    "黑流树海": "BlackFlow",
}
# MaaCore RoguelikeMode (Task/Roguelike/RoguelikeConfig.h)：2 已移除、3(Ending) 未开放，
# is_valid_mode 只接受 0/1/4/6/7 以及主题专属的 5(萨米) / 10001(萨卡兹) / 20001(界园)。
ROGUELIKE_STRATEGY_MODE_VALUES = {
    "刷等级": 0,
    "刷源石锭": 1,
    "刷开局": 4,
    "刷坍缩范式": 5,
    "刷月度小队": 6,
    "刷深入调查": 7,
    "刷常乐节点": 20001,
    "黑流树海刷开局": 30003,
}
ROGUELIKE_COLLECTIBLE_MODE = 4
ROGUELIKE_CLP_PDS_MODE = 5
ROGUELIKE_FAST_PASS_MODE = 10001
ROGUELIKE_FIND_PLAYTIME_MODE = 20001
ROGUELIKE_COMMON_MODES = {0, 1, 4, 6, 7}
ROGUELIKE_THEME_ONLY_MODES = {
    ROGUELIKE_CLP_PDS_MODE: "Sami",
    ROGUELIKE_FAST_PASS_MODE: "Sarkaz",
    ROGUELIKE_FIND_PLAYTIME_MODE: "JieGarden",
    30001: "BlackFlow",
    30003: "BlackFlow",
}
BLACKFLOW_ANIMALS = {"swaddled_cat", "swaddled_dog", "swaddled_cerberus", "swaddled_feathered_serpent"}
BLACKFLOW_REWARDS = {
    "unnumbered_item", "survey_advance", "space_lease", "regression_compensation",
    "forest_ride", "nest_parasitism", "pegasus", "hippogriff", "dragon", "hydra", "bai_ze", "golden_crow",
}
# MaaCore RoguelikeCustomStartTaskPlugin::load_params 只认这些固定英文键。
ROGUELIKE_COLLECTIBLE_AWARD_KEYS = {
    "热水壶": "hot_water",
    "热水": "hot_water",
    "hot_water": "hot_water",
    "护盾": "shield",
    "盾": "shield",
    "shield": "shield",
    "源石锭": "ingot",
    "ingot": "ingot",
    "希望": "hope",
    "hope": "hope",
    "随机": "random",
    "random": "random",
    "钥匙": "key",
    "key": "key",
    "骰子": "dice",
    "dice": "dice",
    "思绪": "ideas",
    "构想": "ideas",
    "ideas": "ideas",
    "入场券": "ticket",
    "ticket": "ticket",
}
RECLAMATION_THEME_VALUES = {
    "沙洲遗闻": "Tales",
    "沙中之火": "Fire",
    "沙中之火（活动未开放）": "Fire",
    "重启锚点": "RelaunchAnchor",
}
RECLAMATION_STRATEGY_MODE_VALUES = {
    "无存档": 0,
    "有存档": 1,
}
RECLAMATION_INCREMENT_MODE_VALUES = {
    "连点": 0,
    "长按": 1,
}

TOUCH_MODE_VALUES = {
    "Minitouch（默认）": "minitouch",
    "MaaTouch（实验功能）": "maatouch",
    "ADB Input（不推荐使用）": "adb",
    "MaaFramework（实验功能）": "maaframework",
}


class TaskMappingError(ValueError):
    """Raised when a web task cannot be translated to a MaaCore append call."""


def task_to_append_call(task: TaskDefinition) -> AppendCall | None:
    calls = task_to_append_calls(task)
    return calls[0] if calls else None


def task_to_append_calls(task: TaskDefinition) -> list[AppendCall]:
    """一个 Web 任务可能展开成多个 MaaCore 任务（如 UserDataUpdate → Depot + OperBox）。"""
    if not task.enabled:
        return []
    if task.type == "UserDataUpdate":
        return _userdata_update_calls(task)
    call = _single_append_call(task)
    return [call] if call is not None else []


def _userdata_update_calls(task: TaskDefinition) -> list[AppendCall]:
    """MaaCore 没有 UserDataUpdate 任务类型，原版是在 GUI 层展开成 Depot 与 OperBox。"""
    params = deepcopy(task.params)
    calls: list[AppendCall] = []
    if bool(params.get("update_depot", True)):
        calls.append(AppendCall(task_id=f"{task.id}:depot", type="Depot", params={"enable": True}))
    if bool(params.get("update_oper_box", True)):
        calls.append(AppendCall(task_id=f"{task.id}:operbox", type="OperBox", params={"enable": True}))
    return calls


def _single_append_call(
    task: TaskDefinition,
    *,
    availability: dict[str, bool] | None = None,
    report_stage: Callable[[str], None] | None = None,
) -> AppendCall | None:
    if task.type not in SUPPORTED_TASK_TYPES:
        raise TaskMappingError(f"Unsupported task type: {task.type}")

    params = deepcopy(task.params)
    _normalize_common_fields(params)

    mapped_type = task.type
    if task.type == "Fight":
        if availability is None:
            availability = stage_availability(
                resolve_maa_root(), params.get("client_type") or "Official", datetime.now(timezone.utc),
            )
        if not _select_fight_stage(params, availability, report_stage):
            return None
        _map_fight(params)
    elif task.type == "StartUp":
        _map_startup(params)
    elif task.type == "Recruit":
        _map_recruit(params)
    elif task.type == "Infrast":
        _map_infrast(params)
    elif task.type == "Mall":
        _map_mall(params)
    elif task.type == "Award":
        _map_award(params)
    elif task.type == "SwitchTheme":
        themes = params.get("themes", [])
        if not isinstance(themes, list) or any(not isinstance(theme, str) for theme in themes):
            raise TaskMappingError("更换主题的 themes 必须是字符串列表。")
        params = {
            "themes": [name for theme in themes if (name := theme.strip())],
            "enable": params.get("enable", True),
        }
    elif task.type == "OperProgress":
        _map_oper_progress(params)
    elif task.type == "DepotMaintain":
        rows = params.get("targets", [])
        if not isinstance(rows, list) or not rows or len(rows) > 100:
            raise TaskMappingError("库存保持需要 1–100 项材料目标。")
        targets = []
        for row in rows:
            if not isinstance(row, dict):
                raise TaskMappingError("库存目标必须包含材料 ID、目标数量、关卡。")
            item_id = str(row.get("item_id", "")).strip()
            stage = _normalize_stage_str(str(row.get("stage", "")).strip())
            target = row.get("quantity")
            if not item_id or not stage or type(target) is not int or not 1 <= target <= 999999:
                raise TaskMappingError("库存保持的材料/关卡不能为空，目标数量须为 1–999999 的整数。")
            if not item_id.isdigit() or item_id in EXCLUDED_DROP_IDS:
                raise TaskMappingError("该材料不能作为库存保持的作战掉落目标。")
            target_row = {"item_id": item_id, "stage": stage, "quantity": target}
            for key in ("medicine", "stone"):
                amount = row.get(key, 0)
                if type(amount) is not int or not 0 <= amount <= 999:
                    raise TaskMappingError("药剂/源石数量须为 0–999。")
                target_row[key] = amount
                target_row[f"use_{key}"] = row.get(f"use_{key}") is True
            targets.append(target_row)
        max_times = params.get("max_times", CORE_UNLIMITED_TIMES)
        if type(max_times) is not int or not 1 <= max_times <= CORE_UNLIMITED_TIMES:
            raise TaskMappingError("库存保持场次上限必须为正整数。")
        # 库存保持由 runner 执行；绝不直接传入 MaaCore。
        flags = {key: params.get(key) is True for key in ("sort_by_progress", "only_first", "count_dual_chips", "use_auto_series", "use_medicine", "use_stone", "use_expiring_medicine", "skip_during_activity", "skip_during_resource_collection")}
        params = {"targets": targets, "max_times": max_times, "update_depot": params.get("update_depot", True) is True, **flags}
    elif task.type == "Roguelike":
        _map_roguelike(params)
    elif task.type == "Reclamation":
        _map_reclamation(params)
    elif task.type == "Custom":
        _map_custom(params)
    elif task.type == "CloseDown":
        _map_closedown(params)

    params.setdefault("enable", True)
    return AppendCall(task_id=task.id, type=mapped_type, params=params)


def profile_to_append_calls(
    profile: Profile,
    *,
    state_path: Path | None = None,
    source_dir: Path | None = None,
    report_stage: Callable[[str], None] | None = None,
) -> list[AppendCall]:
    state = _load_interval_state(state_path) if state_path else {}
    calls: list[AppendCall] = []
    today = datetime.now().date()
    now = datetime.now(timezone.utc)
    weekday = (now + timedelta(hours=CLIENT_TIMEZONE_OFFSETS.get(profile.adb.client_type, 8) - 4)).weekday()
    availability = None
    state_changed = False
    for task in profile.tasks:
        if task.enabled and task.type == "Reclamation" and task.params.get("theme") in {"重启锚点", "RelaunchAnchor"} and profile.adb.client_type == "txwy":
            raise TaskMappingError("重启锚点尚未适配繁中服。")
        if task.enabled and task.type == "Roguelike" and task.params.get("theme") in {"黑流树海", "BlackFlow"} and profile.adb.client_type not in {"Official", "Bilibili"}:
            raise TaskMappingError("黑流树海目前仅适配官服和 B 服。")
        if task.enabled and task.type == "Fight" and task.params.get("weekly_schedule"):
            plan = task.params.get("weekly_plan", {})
            stages = plan.get(str(weekday), []) if isinstance(plan, dict) else []
            if not isinstance(stages, list) or any(not isinstance(stage, str) for stage in stages):
                raise TaskMappingError("周计划须为每日关卡列表。")
            if not stages:
                continue
            task = task.model_copy(deep=True)
            task.params.update(stage_plan=stages, stage=stages[0])
        if task.enabled and task.type == "Fight":
            if availability is None:
                availability = stage_availability(source_dir or resolve_maa_root(), profile.adb.client_type, now)
            call = _single_append_call(task, availability=availability, report_stage=report_stage)
            if call is not None:
                calls.append(call)
            continue
        if task.enabled and task.type == "UserDataUpdate":
            interval = _userdata_interval(task.params)
            if state_path is not None and _interval_already_satisfied(state.get(task.id), interval, today):
                continue
            expanded = task_to_append_calls(task)
            if expanded and state_path is not None:
                state[task.id] = today.isoformat()
                state_changed = True
            calls.extend(expanded)
            continue
        calls.extend(task_to_append_calls(task))
    if state_path is not None and state_changed:
        _save_interval_state(state_path, state)
    return calls


def _interval_already_satisfied(last_iso: Any, interval: str, today: Any) -> bool:
    if not isinstance(last_iso, str) or not last_iso:
        return False
    try:
        last_date = datetime.fromisoformat(last_iso).date()
    except ValueError:
        return False
    if interval == "Daily":
        return last_date == today
    if interval == "Weekly":
        return last_date.isocalendar()[:2] == today.isocalendar()[:2]
    return False


def _load_interval_state(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, FileNotFoundError):
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items()}


def _save_interval_state(path: Path, state: dict[str, str]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _normalize_common_fields(params: dict[str, Any]) -> None:
    if "account_name" not in params and isinstance(params.get("account"), str):
        params["account_name"] = params["account"]
    if "client_type" in params:
        params["client_type"] = _normalize_client_type(params.get("client_type"))


def _map_startup(params: dict[str, Any]) -> None:
    _normalize_common_fields(params)
    if "touch_mode" in params:
        mode = str(params.get("touch_mode", ""))
        params["touch_mode"] = TOUCH_MODE_VALUES.get(mode, mode)


def _map_fight(params: dict[str, Any]) -> None:
    _apply_custom_annihilation(params)
    _map_fight_resources(params)
    _map_fight_reporting(params)


def _apply_custom_annihilation(params: dict[str, Any]) -> None:
    if not bool(params.pop("custom_annihilation", False)):
        params.pop("annihilation_stage", None)
        return
    target = str(params.pop("annihilation_stage", "") or "").strip()
    if not target or target == "Annihilation":
        return
    canonical = _normalize_stage_str(target)
    if params.get("stage") == "Annihilation":
        params["stage"] = canonical
    plan = params.get("stage_plan")
    if isinstance(plan, list):
        params["stage_plan"] = [canonical if stage == "Annihilation" else stage for stage in plan]


def _map_fight_resources(params: dict[str, Any]) -> None:
    if "use_medicine" in params:
        params["medicine"] = _int_or_default(params.get("medicine"), 0) if params.get("use_medicine") else 0
    if "use_stone" in params:
        params["stone"] = _int_or_default(params.get("stone"), 0) if params.get("use_stone") else 0
    if "has_times_limited" in params:
        params["times"] = (
            _int_or_default(params.get("times"), UNLIMITED_TASK_TIMES)
            if params.get("has_times_limited")
            else UNLIMITED_TASK_TIMES
        )
    params["series"] = int(params.get("series", 0))
    params["DrGrandet"] = bool(params.get("DrGrandet", params.get("dr_grandet", False)))
    # MaaCore FightTask::set_params 优先读 medicine_expire_days，只有该键缺失时才回退到
    # 已废弃的 expiring_medicine（且只区分 0/非 0）。原版 WPF 也只下发 medicine_expire_days。
    params["medicine_expire_days"] = _medicine_expire_days(params)
    params.pop("expiring_medicine", None)

    drops = _build_drops(params)
    if drops:
        params["drops"] = drops


def _map_fight_reporting(params: dict[str, Any]) -> None:
    if "report_to_penguin" in params:
        params["report_to_penguin"] = bool(params.get("report_to_penguin", False))
    if "penguin_id" in params:
        params["penguin_id"] = str(params.get("penguin_id", ""))
    if "report_to_yituliu" in params:
        params["report_to_yituliu"] = bool(params.get("report_to_yituliu", False))
    if "yituliu_id" in params:
        params["yituliu_id"] = str(params.get("yituliu_id", ""))
    if "server" in params:
        params["server"] = str(params.get("server", "CN"))
    if "client_type" in params:
        params["client_type"] = _normalize_client_type(params.get("client_type"))
    if "use_remaining_sanity_stage" in params:
        params["use_remaining_sanity_stage"] = bool(params.get("use_remaining_sanity_stage", False))
    if "remaining_sanity_stage" in params:
        params["remaining_sanity_stage"] = _normalize_stage_str(str(params.get("remaining_sanity_stage", "")))


def _map_recruit(params: dict[str, Any]) -> None:
    select = _recruit_levels_from_list(params.get("select"))
    confirm = _recruit_levels_from_list(params.get("confirm"))
    # 旧字段 reserve_level_1 与 skip_robot 是同一个语义（原版 NotChooseLevel1）。
    legacy_reserve = params.pop("reserve_level_1", None)
    skip_robot = bool(params.get("skip_robot", True if legacy_reserve is None else legacy_reserve))
    if confirm is None:
        confirm = _recruit_confirm_levels(params)
    if select is None:
        # 原版只把 4/5 星加进 SelectList（RecruitSettingsUserControlModel.cs:298-308），
        # 3 星只确认不主动点选。
        select = [level for level in confirm if level in RECRUIT_SELECTABLE_LEVELS]
    preserve = params.get("preserve_tags", ["支援机械"] if skip_robot else [])
    params["preserve_tags"] = _normalize_string_list(preserve)
    params.pop("skip_robot", None)
    params["level3_recruitment_permit_reserve"] = _require_int(
        params.get("level3_recruitment_permit_reserve", 0), 0, 99999, "三星招聘许可保留数量"
    )
    params["select"] = select
    params["confirm"] = confirm
    params["first_tags"] = _split_tags(params.get("extra_tags", params.get("first_tags", [])))
    params["extra_tags_mode"] = int(params.get("extra_tags_mode", 0))
    params["times"] = int(params.get("max_times", params.get("times", 0)))
    params["set_time"] = bool(params.get("set_time", True))
    params["expedite"] = bool(params.get("expedite", params.get("auto_expedited", False)))
    params["expedite_times"] = int(params.get("expedite_times", params.get("times", params["times"])))
    params["refresh"] = bool(params.get("refresh", False))
    # force_refresh = 无招聘许可时继续尝试刷新 Tags，与 refresh / skip_robot 相互独立。
    params["force_refresh"] = bool(params.get("force_refresh", True))
    if "server" in params:
        params["server"] = str(params.get("server", "CN"))
    if "report_to_penguin" in params:
        params["report_to_penguin"] = bool(params.get("report_to_penguin", False))
    if "penguin_id" in params:
        params["penguin_id"] = str(params.get("penguin_id", ""))
    if "report_to_yituliu" in params:
        params["report_to_yituliu"] = bool(params.get("report_to_yituliu", False))
    if "yituliu_id" in params:
        params["yituliu_id"] = str(params.get("yituliu_id", ""))
    params["recruitment_time"] = {
        str(level): _recruitment_minutes(params.get(f"time{level}", "09:00"))
        for level in (3, 4, 5, 6)
    }


def _map_infrast(params: dict[str, Any]) -> None:
    params["mode"] = _normalize_infrast_mode(params.get("mode", 0))
    params["facility"] = _normalize_facilities(params.get("facilities", params.get("facility", [])))
    params["drones"] = _normalize_drone(params.get("drone", params.get("drones", "_NotUse")))
    params["threshold"] = _normalize_threshold(params.get("mood", params.get("threshold", 30)))
    params["dorm_trust_enabled"] = bool(params.get("dorm_trust_enabled", params.get("dorm_trust", False)))
    params["dorm_notstationed_enabled"] = bool(params.get("dorm_notstationed_enabled", params.get("skip_entered", False)))
    params["reception_message_board"] = bool(params.get("reception_message_board", params.get("collect_credit", True)))
    params["reception_clue_exchange"] = bool(params.get("reception_clue_exchange", params.get("clue_exchange", True)))
    params["reception_send_clue"] = bool(params.get("reception_send_clue", params.get("send_clue", True)))
    params["replenish"] = bool(params.get("replenish", params.get("stone_fragment", False)))
    params["continue_training"] = bool(params.get("continue_training", False))
    if "filename" in params:
        params["filename"] = str(params.get("filename", ""))
    elif "custom_infrast_file" in params:
        params["filename"] = str(params.get("custom_infrast_file", ""))
    if "plan_index" in params:
        params["plan_index"] = _int_or_default(params.get("plan_index"), 0)


def _map_mall(params: dict[str, Any]) -> None:
    params["visit_friends"] = bool(params.get("visit_friends", True))
    params["visit_friends_once"] = bool(params.get("visit_friends_once", params.get("visit_once", False)))
    params["shopping"] = bool(params.get("shopping", True))
    params["buy_first"] = _split_tags(params.get("buy_first", []))
    params["blacklist"] = _split_tags(params.get("blacklist", []))
    params["force_shopping_if_credit_full"] = bool(params.get("force_shopping_if_credit_full", params.get("overflow_blacklist", False)))
    params["only_buy_discount"] = bool(params.get("only_buy_discount", params.get("discount_only", False)))
    params["reserve_max_credit"] = bool(params.get("reserve_max_credit", params.get("stop_if_low", False)))
    params["credit_fight"] = bool(params.get("credit_fight", False))
    params["credit_fight_once"] = bool(params.get("credit_fight_once", params.get("mall_fight_once", False)))
    params["formation_index"] = int(params.get("formation_index", 0))


def _map_award(params: dict[str, Any]) -> None:
    params["award"] = bool(params.get("award", params.get("daily", True)))
    params["mail"] = bool(params.get("mail", False))
    params["recruit"] = bool(params.get("recruit", params.get("free_gacha", False)))
    params["orundum"] = bool(params.get("orundum", False))
    params["mining"] = bool(params.get("mining", params.get("limited_orundum", False)))
    params["specialaccess"] = bool(params.get("specialaccess", params.get("monthly_card", False)))
    params["signinevent"] = bool(params.get("signinevent", False))


def _require_int(value: Any, minimum: int, maximum: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise TaskMappingError(f"{label} 必须是 {minimum}–{maximum} 的整数。")
    return value


def _map_oper_progress(params: dict[str, Any]) -> None:
    plans = params.get("plans", [])
    if not isinstance(plans, list):
        raise TaskMappingError("干员培养 plans 必须是列表。")
    normalized = []
    for index, plan in enumerate(plans, 1):
        if not isinstance(plan, dict) or not isinstance(plan.get("name"), str) or not plan["name"].strip():
            raise TaskMappingError(f"培养计划第 {index} 行缺少干员名。")
        item: dict[str, Any] = {"name": plan["name"].strip()}
        if plan.get("role"):
            if plan["role"] not in {"Caster", "Medic", "Pioneer", "Sniper", "Special", "Support", "Tank", "Warrior"}:
                raise TaskMappingError(f"培养计划第 {index} 行职业无效。")
            item["role"] = plan["role"]
        for key, low, high in (("elite", 1, 2), ("skill_level", 2, 7)):
            if key in plan:
                item[key] = _require_int(plan[key], low, high, key)
        if "skill_mastery" in plan:
            values = plan["skill_mastery"]
            if not isinstance(values, list) or len(values) != 3:
                raise TaskMappingError("技能专精目标必须包含三个技能的等级。")
            item["skill_mastery"] = [_require_int(value, 0, 3, "技能专精") for value in values]
        normalized.append(item)
    enabled = params.get("enable", True)
    params.clear()
    params.update(plans=normalized, enable=enabled)


def _map_roguelike(params: dict[str, Any]) -> None:
    if "theme" in params:
        theme = str(params.get("theme", ""))
        params["theme"] = ROGUELIKE_THEME_VALUES.get(theme, theme)
    if "difficulty" in params:
        difficulty = params.get("difficulty")
        params["difficulty"] = 2147483647 if str(difficulty).startswith("MAX") else _normalize_int_choice(difficulty)
    if "mode" in params:
        params["mode"] = _normalize_int_choice(params.get("mode"))
    elif "strategy" in params:
        mode = _mode_from_prefix(params.get("strategy"), ROGUELIKE_STRATEGY_MODE_VALUES)
        if mode is not None:
            params["mode"] = mode
    _validate_roguelike_mode(params)
    if params.get("theme") == "BlackFlow":
        _map_blackflow(params)

    # Squad and roles
    if "squad" in params:
        params["squad"] = str(params.get("squad", ""))
    if "roles" in params:
        params["roles"] = _normalize_roguelike_roles(params.get("roles"))
    if "core_char" in params or "operator" in params:
        params["core_char"] = str(params.get("core_char", params.get("operator", "")))
    for key in ("core_char_list", "collectible_mode_core_char_list"):
        if key in params:
            value = params[key]
            if value is None and key == "collectible_mode_core_char_list":
                params.pop(key)
                continue
            if not isinstance(value, list) or len(value) > 3:
                raise TaskMappingError("开局干员最多三位，必须是列表。")
            if any(not isinstance(item, dict) or not isinstance(item.get("name"), str) for item in value):
                raise TaskMappingError("开局干员需要中文姓名。")
            params[key] = [{"name": item["name"].strip(), "use_support": bool(item.get("use_support", False))}
                           for item in value if item["name"].strip()]
            names = [item["name"] for item in params[key]]
            if len(names) != len(set(names)):
                raise TaskMappingError("开局干员不能重复。")
            path = resolve_maa_root() / "resource" / "battle_data.json"
            if path.is_file():
                try:
                    battle_data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise TaskMappingError("无法读取干员职业数据。") from exc
                roles = {oper.get("name"): oper.get("profession") for oper in battle_data.get("chars", {}).values() if isinstance(oper, dict)}
                selected_roles = [roles[name] for name in names if roles.get(name)]
                if len(selected_roles) != len(set(selected_roles)):
                    raise TaskMappingError("开局干员职业不能重复。")
    if not params.get("collectible_mode_roles"):
        params.pop("collectible_mode_roles", None)

    # Run count
    if "starts_count" in params:
        params["starts_count"] = _int_or_default(params.get("starts_count"), 999999)

    # Investment
    if "investment_enabled" in params:
        params["investment_enabled"] = bool(params.get("investment_enabled", True))
    if "investments_count" in params or "invest_count" in params:
        # MaaCore RoguelikeInvestTaskPlugin 默认 INT_MAX，0 表示「一次都不投」而不是「不限制」。
        count = _int_or_default(params.get("investments_count", params.get("invest_count")), 0)
        params.pop("invest_count", None)
        if count > 0:
            params["investments_count"] = count
        else:
            params.pop("investments_count", None)
    if "investment_with_more_score" in params or "invest_with_more_score" in params:
        params["investment_with_more_score"] = bool(
            params.get("investment_with_more_score", params.get("invest_with_more_score", False))
        )
        params.pop("invest_with_more_score", None)
    if "stop_when_investment_full" in params or "stop_when_deposit_full" in params:
        params["stop_when_investment_full"] = bool(
            params.get("stop_when_investment_full", params.get("stop_when_deposit_full", False))
        )

    # Stop conditions
    if "stop_at_final_boss" in params:
        params["stop_at_final_boss"] = bool(params.get("stop_at_final_boss", False))
    if "stop_at_max_level" in params or "stop_when_level_max" in params:
        params["stop_at_max_level"] = bool(
            params.get("stop_at_max_level", params.get("stop_when_level_max", False))
        )

    # Support
    if "use_support" in params or "use_support_unit" in params:
        params["use_support"] = bool(params.get("use_support", params.get("use_support_unit", False)))
    if "use_nonfriend_support" in params:
        params["use_nonfriend_support"] = bool(params.get("use_nonfriend_support", False))

    # Seed：MaaCore RoguelikeInputSeedTaskPlugin 直接把 start_with_seed 当种子字符串读，
    # 留空即不启用；不存在 seed 这个键。
    _map_roguelike_seed(params)

    # Monthly squad
    if "monthly_squad_auto_iterate" in params:
        params["monthly_squad_auto_iterate"] = bool(params.get("monthly_squad_auto_iterate", True))
    if "monthly_squad_check_comms" in params:
        params["monthly_squad_check_comms"] = bool(params.get("monthly_squad_check_comms", True))

    # Deep exploration
    if "deep_exploration_auto_iterate" in params:
        params["deep_exploration_auto_iterate"] = bool(params.get("deep_exploration_auto_iterate", True))

    # Sami foldartal：first_floor_foldartal 是「期望的密文板名」字符串，
    # 生活队开局密文板列表的官方键是 start_foldartal_list。
    _map_roguelike_foldartal(params)

    # Collectible mode
    _map_roguelike_elite_two(params)
    if params.get("start_with_elite_two") and params.get("core_char_list") and params["core_char_list"][0].get("use_support"):
        raise TaskMappingError("第一顺位借助战不能与凹精二直升同时启用。")
    if "collectible_mode_shopping" in params:
        params["collectible_mode_shopping"] = bool(params.get("collectible_mode_shopping", False))
    if "collectible_mode_squad" in params:
        params["collectible_mode_squad"] = str(params.get("collectible_mode_squad", ""))
        if not params["collectible_mode_squad"].strip():
            params.pop("collectible_mode_squad")
    if "collectible_mode_start_list" in params:
        params["collectible_mode_start_list"] = _normalize_collectible_awards(
            params.get("collectible_mode_start_list")
        )

    # CLP_PDS paradigms
    if "expected_collapsal_paradigms" in params:
        val = params.get("expected_collapsal_paradigms", "")
        params["expected_collapsal_paradigms"] = (
            _split_tags(val) if isinstance(val, str) else _normalize_string_list(val)
        )
    if "check_collapsal_paradigms" in params:
        params["check_collapsal_paradigms"] = bool(params.get("check_collapsal_paradigms", False))
    if "double_check_collapsal_paradigms" in params:
        params["double_check_collapsal_paradigms"] = bool(
            params.get("double_check_collapsal_paradigms", False)
        )

    # Foldartal toggle (independent of first_floor_foldartal)
    if "use_foldartal" in params:
        params["use_foldartal"] = bool(params.get("use_foldartal", False))

    # JieGarden 常乐节点 target：MaaCore 只在 mode=20001 时读取，且必须是 1~3 的整数，
    # 缺失或越界会让 verify_and_load_params 直接拒掉整个任务。
    if params.get("mode") == ROGUELIKE_FIND_PLAYTIME_MODE:
        target = params.get("find_playTime_target")
        value = 1 if target in (True, None) else _int_or_default(target, 1)
        params["find_playTime_target"] = min(3, max(1, value))
    else:
        params.pop("find_playTime_target", None)

    # Refresh shop with dice
    if "refresh_trader_with_dice" in params:
        params["refresh_trader_with_dice"] = bool(params.get("refresh_trader_with_dice", False))


def _validate_roguelike_mode(params: dict[str, Any]) -> None:
    mode = params.get("mode")
    if not isinstance(mode, int):
        return
    theme = str(params.get("theme", "Sami"))
    if theme == "BlackFlow" and mode not in {0, 1, 30001, 30003}:
        raise TaskMappingError("黑流树海仅支持刷等级、刷源石锭或黑流树海刷开局。")
    if mode in ROGUELIKE_COMMON_MODES:
        return
    required_theme = ROGUELIKE_THEME_ONLY_MODES.get(mode)
    if required_theme is None:
        raise TaskMappingError(f"自动肉鸽策略 mode={mode} 不被 MaaCore 支持，请重新选择策略。")
    if theme != required_theme:
        raise TaskMappingError(
            f"自动肉鸽策略 mode={mode} 仅支持 {required_theme} 主题，当前主题为 {theme or '未设置'}。"
        )


def _map_blackflow(params: dict[str, Any]) -> None:
    mode = params.get("mode", 0)
    if mode == 30001:
        params.setdefault("blackflow_strategy", "baby_animal")
    elif mode == 0:
        params.setdefault("blackflow_strategy", "ending1")
    elif mode == 1:
        params["blackflow_strategy"] = "investment"
    if params.get("blackflow_fast_pass") and mode in {0, 30003}:
        prefix = "collectible_mode_" if mode == 30003 else ""
        params[f"{prefix}squad"] = "特勤分队"
        params[f"{prefix}roles"] = "稳扎稳打"
        params[f"{prefix}core_char_list"] = [{"name": "机械师", "use_support": False}]
        params.pop("blackflow_strategy", None)
    elif mode == 0 and params.get("blackflow_strategy") not in {"ending1", "ending2", "ending3", "burn", "burn_with_investment"}:
        raise TaskMappingError("黑流树海刷等级策略无效。")
    if mode == 30003:
        animals = params.get("blackflow_start_animals", [])
        if not isinstance(animals, list) or len(animals) > 2:
            raise TaskMappingError("开局最多携带两只动物。")
        if any(not isinstance(value, str) or value not in BLACKFLOW_ANIMALS for value in animals):
            raise TaskMappingError("开局动物必须是猫、犬、三头犬或羽蛇。")
        if animals.count("swaddled_feathered_serpent") > 1:
            raise TaskMappingError("开局最多携带一只羽蛇。")
        params["blackflow_start_animals"] = animals
        params["blackflow_start_rewards"] = _require_int(params.get("blackflow_start_rewards", 0), 0, 4095, "开局奖励")
        if params.get("blackflow_start_utopia"):
            if params.get("difficulty", -1) < 6:
                raise TaskMappingError("凹实托邦的目标难度必须至少为 6。")
            rewards = params.get("blackflow_start_reward_priority", [])
            if (not isinstance(rewards, list) or not rewards
                    or any(not isinstance(value, str) or value not in BLACKFLOW_REWARDS for value in rewards)
                    or len(set(rewards)) != len(rewards)):
                raise TaskMappingError("凹实托邦需要非空的奖励优先级。")


def _normalize_roguelike_roles(value: Any) -> str:
    """UI 展示「稳扎稳打（重装、术师、狙击）」，MaaCore OCR 只认短名「稳扎稳打」。"""
    text = str(value or "").strip()
    for separator in ("（", "("):
        index = text.find(separator)
        if index > 0:
            return text[:index].strip()
    return text


def _map_roguelike_seed(params: dict[str, Any]) -> None:
    raw = params.pop("start_with_seed", None)
    seed = str(params.pop("seed", "") or "").strip()
    if isinstance(raw, str) and raw.strip():
        seed = raw.strip()
        enabled = True
    else:
        enabled = bool(raw)
    if enabled and seed:
        params["start_with_seed"] = seed


def _map_roguelike_foldartal(params: dict[str, Any]) -> None:
    raw = params.pop("first_floor_foldartal", params.pop("sami_first_floor_foldartal", None))
    name = str(params.pop("first_floor_foldartal_name", "") or "").strip()
    if isinstance(raw, str) and raw.strip():
        name = raw.strip()
        enabled = True
    else:
        enabled = bool(raw)
    if enabled and name and params.get("mode") == ROGUELIKE_COLLECTIBLE_MODE:
        params["first_floor_foldartal"] = name

    if "start_foldartal_list" in params or "first_floor_foldartals" in params or "sami_first_floor_foldartals" in params:
        value = params.pop("first_floor_foldartals", None)
        if value is None:
            value = params.pop("sami_first_floor_foldartals", None)
        if value is None:
            value = params.get("start_foldartal_list")
        items = _split_tags(value) if isinstance(value, str) else _normalize_string_list(value)
        params.pop("start_foldartal_list", None)
        if items:
            params["start_foldartal_list"] = items


def _map_roguelike_elite_two(params: dict[str, Any]) -> None:
    """MaaCore 在 mode != 4 时收到 start_with_elite_two=true 会直接拒绝整个任务。"""
    if "start_with_elite_two" not in params and "only_start_with_elite_two" not in params:
        return
    start = bool(params.pop("start_with_elite_two", False))
    only = bool(params.pop("only_start_with_elite_two", False))
    if params.get("mode") != ROGUELIKE_COLLECTIBLE_MODE:
        return
    params["start_with_elite_two"] = start
    params["only_start_with_elite_two"] = only and start


def _normalize_collectible_awards(value: Any) -> dict[str, bool]:
    if isinstance(value, dict):
        pairs = [(key, bool(flag)) for key, flag in value.items()]
    elif isinstance(value, str):
        pairs = [(item, True) for item in _split_tags(value)]
    elif isinstance(value, list):
        pairs = [(str(item), True) for item in value if str(item)]
    else:
        return {}
    awards: dict[str, bool] = {}
    for name, flag in pairs:
        key = ROGUELIKE_COLLECTIBLE_AWARD_KEYS.get(str(name).strip())
        if key:
            awards[key] = flag
    return awards


def _map_reclamation(params: dict[str, Any]) -> None:
    if "theme" in params:
        theme = str(params.get("theme", ""))
        params["theme"] = RECLAMATION_THEME_VALUES.get(theme, theme)
    if params.get("theme") == "Fire":
        raise TaskMappingError("沙中之火已关闭，请改用沙洲遗闻或重启锚点。")
    if params.get("theme") == "RelaunchAnchor":
        mode = _normalize_int_choice(params.get("mode", 16))
        if mode not in {16, 32, 48}:
            raise TaskMappingError("重启锚点仅支持 RA-1、RA-15、RA-4。")
        params["mode"] = mode
        for key in ("tools_to_craft", "tool_to_craft", "increment_mode", "num_craft_batches", "max_craft_count", "clear_store", "strategy"):
            params.pop(key, None)
        return
    if "mode" in params:
        params["mode"] = _normalize_int_choice(params.get("mode"))
    elif "strategy" in params:
        mode = _mode_from_prefix(params.get("strategy"), RECLAMATION_STRATEGY_MODE_VALUES)
        if mode is not None:
            params["mode"] = mode
    if "tools_to_craft" in params:
        params["tools_to_craft"] = _normalize_string_list(params.get("tools_to_craft"))
    elif "tool_to_craft" in params:
        params["tools_to_craft"] = _normalize_string_list(params.get("tool_to_craft"))
    if "num_craft_batches" in params:
        params["num_craft_batches"] = _int_or_default(params.get("num_craft_batches"), 0)
    elif "max_craft_count" in params:
        params["num_craft_batches"] = _int_or_default(params.get("max_craft_count"), 0)
    if "increment_mode" in params:
        params["increment_mode"] = _normalize_increment_mode(params.get("increment_mode"))
    if "clear_store" in params:
        params["clear_store"] = bool(params.get("clear_store", True))
    if params.get("mode") == 1:
        params.setdefault("tools_to_craft", [])
        params.setdefault("increment_mode", 0)
        params.setdefault("num_craft_batches", 16)


def _map_closedown(params: dict[str, Any]) -> None:
    client_type = _normalize_client_type(params.get("client_type") or "Official")
    params.clear()
    params["client_type"] = client_type


USERDATA_TRIGGER_INTERVALS = {"EveryTime", "Daily", "Weekly"}


def _userdata_interval(params: dict[str, Any]) -> str:
    interval = str(params.get("trigger_interval", "EveryTime"))
    return interval if interval in USERDATA_TRIGGER_INTERVALS else "EveryTime"


def _map_custom(params: dict[str, Any]) -> None:
    task_names = params.get("task_names", params.get("custom_tasks", []))
    params["task_names"] = _split_tags(task_names) if isinstance(task_names, str) else _normalize_string_list(task_names)
    if not params["task_names"]:
        raise TaskMappingError("Custom 任务未填写任务名（task_names），请在任务配置中填写至少一个任务名。")


def _select_fight_stage(
    params: dict[str, Any], availability: dict[str, bool], report: Callable[[str], None] | None,
) -> bool:
    plan = params.get("stage_plan")
    if isinstance(plan, list):
        candidates = [_normalize_stage_str(str(value).strip()) for value in plan if value is not None]
        if params.get("use_alternate_stage") is False and not params.get("weekly_schedule"):
            candidates = candidates[:1]
        params["stage_plan"] = candidates
    else:
        candidates = [_normalize_stage_str(str(params.get("stage", "")).strip())]
    for index, stage in enumerate(candidates):
        # 空字符串是用户明确选择的“当前/上次”，不能用它代表“没有开放关卡”。
        if stage in availability:
            if not availability[stage]:
                continue
        elif ACTIVITY_STAGE_CODE.fullmatch(stage) and stage not in HIDDEN_PERMANENT_STAGES:
            continue
        params["stage"] = stage
        if index and report:
            report(f"关卡 {'、'.join(candidates[:index])} 未开放，改用 {stage or '当前/上次'}。")
        return True
    if report:
        report(f"没有开放的候选关卡（{'、'.join(candidates) or '空计划'}），跳过本项作战。")
    return False


def _normalize_stage_str(stage: str) -> str:
    return STAGE_VALUE_ALIASES.get(stage, stage)


def _normalize_client_type(value: Any) -> str:
    text = str(value or "")
    return STARTUP_CLIENT_TYPES.get(text, text)


def _normalize_infrast_mode(value: Any) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return INFRAST_MODE_VALUES.get(str(value), 0)


def _normalize_facilities(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    facilities: list[str] = []
    for value in values:
        mapped = INFRAST_FACILITY_VALUES.get(str(value), str(value))
        if mapped:
            facilities.append(mapped)
    return facilities


def _normalize_drone(value: Any) -> str:
    return INFRAST_DRONE_VALUES.get(str(value), str(value or "_NotUse"))


def _normalize_threshold(value: Any) -> float:
    try:
        threshold = float(value)
    except (TypeError, ValueError):
        threshold = 30.0
    return threshold / 100 if threshold > 1 else threshold


RECRUIT_SELECTABLE_LEVELS = {4, 5, 6}


def _recruit_confirm_levels(params: dict[str, Any]) -> list[int]:
    return [level for level in (6, 5, 4, 3) if params.get(f"confirm_{level}", False)]


def _recruit_levels_from_list(value: Any) -> list[int] | None:
    if not isinstance(value, list):
        return None
    return [_int_or_default(item, 0) for item in value if str(item).isdigit()]


def _normalize_int_choice(value: Any) -> Any:
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.lstrip("-").isdigit():
        return int(text)
    start = text.rfind("(")
    end = text.rfind(")")
    if start != -1 and end > start:
        inner = text[start + 1 : end].strip()
        if inner.lstrip("-").isdigit():
            return int(inner)
    return value


def _mode_from_prefix(value: Any, mapping: dict[str, int]) -> int | None:
    text = str(value)
    for prefix, mode in mapping.items():
        if text.startswith(prefix):
            return mode
    return None


def _normalize_string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item)]
    if value:
        return [str(value)]
    return []


def _normalize_increment_mode(value: Any) -> Any:
    normalized = _normalize_int_choice(value)
    if isinstance(normalized, int):
        return normalized
    return RECLAMATION_INCREMENT_MODE_VALUES.get(str(value), value)


def _int_or_default(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _split_tags(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if not isinstance(value, str):
        return []
    normalized = value.replace("；", ";").replace("，", ";").replace(",", ";")
    return [part.strip() for part in normalized.split(";") if part.strip()]


def _recruitment_minutes(value: Any) -> int:
    text = str(value or "09:00")
    if ":" in text:
        hours, minutes = text.split(":", 1)
        try:
            return int(hours) * 60 + int(minutes)
        except ValueError:
            return 540
    try:
        return int(text)
    except ValueError:
        return 540


def _medicine_expire_days(params: dict[str, Any]) -> int:
    if not bool(params.get("use_expiring_medicine", True)):
        return 0
    value = params.get("medicine_expire_days")
    if isinstance(value, int):
        return value
    raw = str(params.get("medicine_expire_hours", "48h")).lower().replace("小时", "h")
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not digits:
        return 2
    hours = int(digits)
    return max(hours // 24, 0)


_drop_map_cache: dict[str, str] | None = None
_drop_map_mtime: float = 0.0
_drop_map_path: Path | None = None
_drop_map_lock = Lock()


def _drop_name_to_id_map() -> dict[str, str]:
    global _drop_map_cache, _drop_map_mtime, _drop_map_path
    path = resolve_maa_root() / "resource" / "item_index.json"
    try:
        current_mtime = path.stat().st_mtime
    except OSError:
        return _drop_map_cache or {}
    with _drop_map_lock:
        if _drop_map_cache is not None and current_mtime == _drop_map_mtime and path == _drop_map_path:
            return _drop_map_cache
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return _drop_map_cache or {}
        if not isinstance(data, dict):
            return _drop_map_cache or {}
        result: dict[str, str] = {}
        for item_id, item in data.items():
            if not str(item_id).isdigit() or str(item_id) in EXCLUDED_DROP_IDS:
                continue
            name = item.get("name") if isinstance(item, dict) else None
            if name:
                result[str(name)] = str(item_id)
        _drop_map_cache = result
        _drop_map_mtime = current_mtime
        _drop_map_path = path
        return result


def _build_drops(params: dict[str, Any]) -> dict[str, int]:
    if isinstance(params.get("drops"), dict):
        return {str(key): int(value) for key, value in params["drops"].items()}
    if not bool(params.get("use_drops", False)):
        return {}

    drop = params.get("drop", MALL_DROP_FALLBACK)
    drop_count = _int_or_default(params.get("drop_count", params.get("drop_quantity", 1)), 1)

    # Support list of drops
    if isinstance(drop, list):
        result: dict[str, int] = {}
        name_map = _drop_name_to_id_map()
        for item in drop:
            if isinstance(item, dict):
                name = str(item.get("name", ""))
                count = _int_or_default(item.get("count", item.get("quantity", 1)), 1)
            else:
                name = str(item)
                count = drop_count
            if name and name != MALL_DROP_FALLBACK:
                item_id = name_map.get(name, name if name.isdigit() else "")
                if item_id:
                    result[item_id] = count
        return result

    drop_name = str(drop or MALL_DROP_FALLBACK)
    if drop_name == MALL_DROP_FALLBACK:
        return {}

    item_id = _drop_name_to_id_map().get(drop_name, drop_name if drop_name.isdigit() else "")
    if not item_id:
        return {}
    return {item_id: drop_count}
