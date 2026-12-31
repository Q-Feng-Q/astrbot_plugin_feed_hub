"""会话分组、显式关联的方案和定时设置。实际收件名单仍由各来源维护。"""

import re

from . import game_watch, routing, sources, steam
from .rss import words
from .targets import target, targets


def clock(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[01]\d|2[0-3]):[0-5]\d", value
    ):
        raise ValueError("请使用 24 小时时间，例如 08:30。")
    return value


def _names(rows, kind):
    if not isinstance(rows, list):
        raise TypeError(f"请检查{kind}列表。")
    names = set()
    for row in rows:
        name = row["name"].strip()
        if (
            not name
            or len(name) > 40
            or name.casefold() in names
            or not name.isprintable()
        ):
            raise ValueError(f"{kind}名称不能为空、重复或超过 40 个字符。")
        names.add(name.casefold())
        yield name, row


def plans(rows, data):
    available = {"src_" + s.key for s in sources.SOURCES} | {
        "rss:" + k for k in data.get("feeds", {})
    }
    result = []
    for name, row in _names(rows, "方案"):
        items = words(row["items"])
        if not items or set(items) - available:
            raise ValueError("请选择有效的方案来源。")
        result.append({"name": name, "items": items})
    return result


def groups(rows, platform):
    return [
        {"name": name, "targets": targets(words(row["targets"]), platform)}
        for name, row in _names(rows, "分组")
    ]


def rule(raw, available):
    if not isinstance(raw, dict):
        raise TypeError("请检查会话设置。")
    value = {}
    plan = raw.get("plan", "")
    if plan:
        if plan not in available:
            raise ValueError("关联的推送方案已不存在，请重新选择。")
        value["plan"] = plan
    board = raw.get("steam", "hot")
    if board not in steam.MODES:
        raise ValueError("请选择有效的 Steam 折扣榜。")
    if board != "hot":
        value["steam"] = board
    mode = raw.get("mode", "default")
    if mode not in ("default", "fixed", "digest"):
        raise ValueError("请选择默认、独立定时或合并早报。")
    if mode != "default":
        value.update(mode=mode, time=clock(raw.get("time")))
    quiet = raw.get("quiet")
    if quiet is not None:
        start, end = clock(quiet["start"]), clock(quiet["end"])
        if start == end or quiet.get("action") not in ("skip", "delay"):
            raise ValueError("免打扰的开始、结束时间不能相同，请选择跳过或延后。")
        value["quiet"] = {"start": start, "end": end, "action": quiet["action"]}
    return value


def compact(ui):
    """保留旧版界面数据格式，空设置不影响修订号。"""
    ui["rules"] = {k: v for k, v in ui.get("rules", {}).items() if v}
    for key in ("rules", "groups", "watches"):
        if not ui.get(key):
            ui.pop(key, None)
    return ui


def clean_links(ui, data, config, platform):
    """用户在来源页或聊天指令中改变名单后，以手动选择为准。"""
    linked = {k: v for k, v in ui.get("rules", {}).items() if v.get("plan")}
    if not linked:
        return compact(ui)
    available = {p["name"]: set(p["items"]) for p in ui["plans"]}
    selected = {k: set() for k in linked}
    for key, values in routing.source_lists(config, data).items():
        if key == "paused_targets":
            continue
        for umo in targets(values, platform, strict=False):
            if umo in linked:
                selected[umo].add(key)
    for umo, prefs in linked.items():
        if available.get(prefs["plan"]) != selected[umo]:
            prefs.pop("plan", None)
    return compact(ui)


def checked_ui(raw, data, config, platform):
    if not isinstance(raw, dict) or not isinstance(raw.get("rules", {}), dict):
        raise TypeError("备份中的界面设置无效。")
    named = plans(raw.get("plans", []), data)
    available = {p["name"] for p in named}
    ui = {
        "plans": named,
        "pinned": targets(words(raw.get("pinned", [])), platform),
        "groups": groups(raw.get("groups", []), platform),
        "watches": game_watch.checked(raw.get("watches", {}), platform),
        "rules": {
            target(k, platform): rule(v, available)
            for k, v in raw.get("rules", {}).items()
        },
    }
    return clean_links(ui, data, config, platform)


def update_session(ui, body, platform):
    """只变更指定会话。关联方案和订阅名单在同一个事务中更新。"""
    values = targets(words(body["targets"]), platform)
    if not values:
        raise ValueError("请先选择会话。")
    overrides = body.get("options", {})
    if not isinstance(overrides, dict):
        raise TypeError("会话设置无效。")
    named = {p["name"]: p["items"] for p in ui["plans"]}
    rules = ui.setdefault("rules", {})
    mode = body.get("mode", "switch")
    if overrides.get("plan"):
        if overrides["plan"] not in named:
            raise ValueError("关联方案不存在。")
        body = {**body, "mode": "replace", "items": named[overrides["plan"]]}
    for umo in values:
        if mode == "forget":
            rules.pop(umo, None)
            ui.get("watches", {}).pop(umo, None)
            continue
        current = {**rules.get(umo, {}), **overrides}
        if mode in ("add", "remove", "replace") and "plan" not in overrides:
            current.pop("plan", None)
        rules[umo] = rule(current, named)
    if "memberships" in body or mode == "forget":
        selected = set(words(body.get("memberships", [])))
        if selected - {g["name"] for g in ui.get("groups", [])}:
            raise ValueError("分组不存在，请刷新后重新选择。")
        for group in ui.get("groups", []):
            if group["name"] in selected:
                group["targets"] = list(dict.fromkeys(group["targets"] + values))
            else:
                group["targets"] = [
                    id_ for id_ in group["targets"] if id_ not in values
                ]
    if mode == "forget":
        ui["pinned"] = [v for v in ui["pinned"] if v not in values]
    compact(ui)
    return body


def sync_plans(ui, previous, config, data, platform, rename=None):
    """仅对显式关联且内容发生变更的方案重新套用，保留各会话的暂停状态。"""
    new = {p["name"]: p["items"] for p in ui["plans"]}
    old = {p["name"]: p["items"] for p in previous["plans"]}
    if rename and (
        rename["from"] not in old or rename["to"] not in new or rename["from"] in new
    ):
        raise ValueError("方案改名信息无效。")
    affected = {}
    for umo, opts in ui.get("rules", {}).items():
        name = opts.get("plan")
        if not name:
            continue
        updated = rename["to"] if rename and rename["from"] == name else name
        if updated not in new:
            opts.pop("plan", None)
        else:
            opts["plan"] = updated
            if set(new[updated]) != set(old.get(name, [])):
                affected.setdefault(updated, []).append(umo)
    compact(ui)
    patch = {}
    for name, members in affected.items():
        working = {**config, **patch}
        changes = routing.plan(
            working,
            data,
            platform,
            {"mode": "replace", "targets": members, "items": new[name]},
        )
        delta, _ = routing.apply(working, data, platform, changes)
        patch.update(delta)
    return patch
