"""群聊面板只修改指定会话的订阅，按源的配置仍是唯一数据源。"""

from dataclasses import dataclass, field

from .sources import SOURCE_MAP
from .targets import target, targets


@dataclass
class Changes:
    """只保留一次操作涉及的名单和被移除的 RSS 数据，不保存密钥或轮询游标。"""

    lists: dict = field(default_factory=dict)
    filters: dict = field(default_factory=dict)
    pending: list = field(default_factory=list)


def _canonical(value, platform):
    try:
        return target(value, platform)
    except ValueError:
        # 旧配置中可能有暂时无法确定平台的裸群号，不能因此丢弃其他会话。
        return None


def source_lists(config, data):
    return {
        **{f"src_{key}": config[f"src_{key}"]["targets"] for key in SOURCE_MAP},
        **{
            f"rss:{key}": feed["targets"] for key, feed in data.get("feeds", {}).items()
        },
        "paused_targets": config["paused_targets"],
    }


def plan(config, data, platform, payload):
    """生成一次批量修改。未配置的会话只有明确开启时才开始接收推送。"""
    raw = payload.get("targets")
    if not isinstance(raw, list) or not raw or not all(isinstance(v, str) for v in raw):
        raise ValueError("请先选择会话。")
    recipients = targets(raw, platform)
    mode = payload.get("mode", "switch")
    if mode not in ("switch", "replace", "add", "remove", "forget"):
        raise ValueError("未知的订阅操作。")
    enabled = payload.get("enabled")
    if ("enabled" in payload or mode == "switch") and type(enabled) is not bool:
        raise ValueError("请指定推送开关。")

    lists = source_lists(config, data)
    available = set(lists) - {"paused_targets"}
    watched = set(data.get("ui", {}).get("watches", {}))
    selected = payload.get("items", [])
    if mode in ("replace", "add", "remove") and (
        not isinstance(selected, list)
        or (not selected and not (mode == "replace" and set(recipients) <= watched))
        or not all(isinstance(key, str) and key in available for key in selected)
    ):
        raise ValueError("请至少选择一个有效的资讯源。")

    # 先按会话计算订阅集合，再按来源一次性回写。批量操作不按群反复扫描名单。
    current = {umo: set() for umo in recipients}
    canonical = {}
    for key, values in lists.items():
        if not isinstance(values, list):
            raise TypeError("订阅名单格式异常，请先检查配置。")
        canonical[key] = [_canonical(v, platform) for v in values]
        for umo in canonical[key]:
            if umo in current:
                current[umo].add(key)
    for umo, items in current.items():
        paused = "paused_targets" in items
        items.discard("paused_targets")
        if mode == "forget":
            items.clear()
            continue
        if mode == "switch" and not items and umo in watched:
            # 只关注游戏的会话恢复提醒时，不要误订全部资讯。
            if not enabled:
                items.add("paused_targets")
            continue
        if mode == "switch":
            if enabled and not items:
                items.update(available)
            elif not items:
                if paused:
                    items.add("paused_targets")
                continue
        elif mode == "replace":
            paused = paused or (not items and umo not in watched)
            items.clear()
            items.update(selected)
        elif mode == "add":
            items.update(selected)
        else:
            items.difference_update(selected)
        if (items or umo in watched) and (paused if enabled is None else not enabled):
            items.add("paused_targets")

    change = Changes()
    for key, values in lists.items():
        existing = set(canonical[key])
        wanted = {umo for umo, items in current.items() if key in items}
        removed = (existing & current.keys()) - wanted
        added = [umo for umo in recipients if umo in wanted and umo not in existing]
        if removed or added:
            change.lists[key] = [
                v
                for v, umo in zip(values, canonical[key], strict=True)
                if umo not in removed
            ] + added
    return change


def apply(config, data, platform, change):
    """返回待写的配置卡与逆向操作。撤销也经过这里，保留操作后产生的其他 RSS 任务。"""
    lists = source_lists(config, data)
    reverse = Changes()
    patch = {}
    removed = set()
    for key, values in change.lists.items():
        previous = reverse.lists[key] = lists[key]
        if key == "paused_targets":
            patch[key] = values
        elif key.startswith("src_"):
            patch[key] = {**config[key], "targets": values}
        else:
            name = key[4:]
            feed = data["feeds"][name]
            feed["targets"] = values
            gone = {_canonical(v, platform) for v in previous} - {
                _canonical(v, platform) for v in values
            }
            gone.discard(None)
            removed.update((name, umo) for umo in gone)
            filters = feed.get("filters", {})
            for umo in list(filters):
                if _canonical(umo, platform) in gone:
                    reverse.filters.setdefault(name, {})[umo] = filters.pop(umo)
    if removed:
        keep = []
        for job in data.get("pending", []):
            pair = (job["key"], _canonical(job["umo"], platform))
            (reverse.pending if pair in removed else keep).append(job)
        if reverse.pending:
            data["pending"] = keep
    for name, rules in change.filters.items():
        data["feeds"][name].setdefault("filters", {}).update(rules)
    if change.pending:
        queue = data.setdefault("pending", [])
        ids = {job.get("id") for job in queue}
        queue.extend(
            job for job in change.pending if not job.get("id") or job["id"] not in ids
        )
    return patch, reverse
