"""管理页使用的配置快照与保存逻辑。"""

import hashlib
import json
import re
import secrets
from pathlib import Path

from . import routing, sources
from .rss import http_url, words
from .targets import platform_id, platforms, targets

SCHEMA = json.loads(
    (Path(__file__).parents[1] / "_conf_schema.json").read_text("utf-8")
)
SCHEMA = {k: v for k, v in SCHEMA.items() if not k.startswith(("_grp_", "bulk_"))}
SECRETS = {"shortlink_api_key", "rawg_api_key"}


def settings(spec, raw):
    return {
        k: settings(v["items"], raw.get(k, {}))
        if v["type"] == "object"
        else raw.get(k, v["default"])
        for k, v in spec.items()
    }


def check_field(key, spec, value, old, platform):
    if key in SECRETS and value is None:
        return old
    label = spec["description"]
    kind = spec["type"]
    if kind == "bool" and isinstance(value, bool):
        return value
    if kind == "int" and type(value) is int:
        bounds = spec.get("slider", {"min": 1, "max": 100})
        if bounds["min"] <= value <= bounds["max"]:
            return value
        raise ValueError(f"{label} 应在 {bounds['min']} 到 {bounds['max']} 之间。")
    if kind == "list":
        values = words(value)
        if key in {"targets", "paused_targets"}:
            return targets(values, platform)
        return [http_url(url) for url in values]
    if kind == "string" and isinstance(value, str):
        value = value.strip()
        if "options" in spec and value not in spec["options"]:
            raise ValueError(f"请选择有效的{label}。")
        if key == "group_platform" and value and not re.fullmatch(r"[^:\s]+", value):
            raise ValueError("请检查平台 ID。")
        if key in {"api_base_url", "ai_rss_url", "shortlink_api_base"} and value:
            return http_url(value)
        if key in {"schedule", "hot_push_cron"} and value:
            if key == "schedule" and value.lower() in {
                "off",
                "no",
                "none",
                "关",
                "关闭",
                "禁用",
                "停",
                "-",
                "无",
            }:
                return "off"
            from croniter import croniter

            if len(value.split()) != 5 or not croniter.is_valid(value):
                raise ValueError("请填写有效的五段 Cron，例如 0 9 * * *。")
        if (
            key == "daily_push_time"
            and value
            and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)
        ):
            raise ValueError("每日推送时间应为 HH:MM。")
        return value
    raise ValueError(f"请检查{label}。")


def feed_list(data):
    return [
        {
            "key": key,
            "name": f["name"],
            "url": f["url"],
            "enabled": f.get("enabled", True),
            "targets": f["targets"],
            "keywords": f.get("keywords", []),
            "exclude": f.get("exclude", []),
            "filters": f.get("filters", {}),
        }
        for key, f in data.get("feeds", {}).items()
    ]


def revision(config, feeds):
    body = json.dumps([config, feeds], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def rebuild(data, rows, platform):
    if not isinstance(rows, list):
        raise TypeError("RSS 列表缺失，请刷新。")
    old = data.get("feeds", {})
    fresh, renamed = {}, {}
    for row in rows:
        name = row["name"].strip()
        key = name.casefold()
        if not name or len(name) > 100 or key in fresh:
            raise ValueError("RSS 名称不可为空、重复或超过 100 个字符。")
        url = http_url(row["url"].strip())
        previous = row.get("key")
        feed = old.get(previous, {})
        if previous and (previous not in old or previous in renamed):
            raise ValueError("RSS 订阅已变更，请刷新。")
        if feed.get("url") != url:
            feed = {}
        elif previous:
            renamed[previous] = key
        if type(row["enabled"]) is not bool:
            raise ValueError("请检查 RSS 开关。")
        dest = targets(words(row["targets"]), platform)
        overrides = {}
        for umo, rules in row.get("filters", {}).items():
            if umo in dest:
                overrides[umo] = {
                    k: words(rules[k]) for k in ("keywords", "exclude") if k in rules
                }
        fresh[key] = dict(
            feed,
            name=name,
            url=url,
            enabled=row["enabled"],
            targets=dest,
            keywords=words(row["keywords"]),
            exclude=words(row["exclude"]),
            filters=overrides,
        )
    data["feeds"] = fresh
    data["pending"] = [
        {**p, "key": renamed[p["key"]]}
        for p in data.get("pending", [])
        if p.get("key") in renamed and p["umo"] in fresh[renamed[p["key"]]]["targets"]
    ]


def provider_ids(context):
    result = []
    try:
        providers = context.get_all_providers() or []
    except (AttributeError, RuntimeError):
        return []
    for provider in providers:
        try:
            ident = provider.meta().id
            if isinstance(ident, str) and ident:
                result.append(ident)
        except (AttributeError, RuntimeError):
            continue
    return result


class Panel:
    def __init__(self, plugin):
        self.plugin = plugin
        self._undo = None

    def snapshot(self, data):
        config = settings(SCHEMA, self.plugin.config)
        feeds = feed_list(data)
        rev = revision(config, feeds)
        for obj, key in [
            (config, "shortlink_api_key"),
            (config["src_game"], "rawg_api_key"),
        ]:
            if obj[key]:
                obj[key] = None
        return {
            "config": config,
            "feeds": feeds,
            "revision": rev,
            "schema": SCHEMA,
            "providers": provider_ids(self.plugin.context),
            "platforms": [name for name, _ in platforms(self.plugin.context)],
            "sources": [
                {
                    "key": s.key,
                    "name": s.name,
                    "category": s.category,
                    "cadence": s.cadence,
                    "command": s.aliases[0],
                }
                for s in sources.SOURCES
            ],
            "pending": len(data.get("pending", [])),
            "feed_status": {
                key: {"checked": f.get("checked"), "failed": f.get("failed", False)}
                for key, f in data.get("feeds", {}).items()
            },
        }

    async def save(self, payload):
        plugin = self.plugin

        def build(data, old):
            incoming = payload["config"]
            platform = platform_id(plugin.context, incoming["group_platform"])
            new = {}
            for key, spec in SCHEMA.items():
                if spec["type"] == "object":
                    try:
                        new[key] = {
                            **plugin.config.get(key, {}),
                            **{
                                k: check_field(
                                    k, v, incoming[key][k], old[key][k], platform
                                )
                                for k, v in spec["items"].items()
                            },
                        }
                    except ValueError as exc:
                        raise ValueError(f"{spec['description']} · {exc}") from exc
                else:
                    new[key] = check_field(key, spec, incoming[key], old[key], platform)
            rebuild(data, payload["feeds"], platform)
            return new, None

        result = await self._commit(payload, build)
        plugin.apply_settings()
        return result

    async def edit_sessions(self, payload, user):
        def build(data, old):
            platform = platform_id(self.plugin.context, old["group_platform"])
            undoing = payload["action"] == "undo_sessions"
            if undoing:
                undo = self._undo
                if not undo or (
                    undo["user"] != user
                    or undo["platform"] != platform
                    or undo["revision"] != payload["revision"]
                    or undo["token"] != payload.get("token")
                ):
                    raise ValueError("只能撤销最近一次会话修改，请刷新后确认当前设置。")
                change = undo["change"]
            else:
                change = routing.plan(old, data, platform, payload)
            patch, reverse = routing.apply(old, data, platform, change)
            for key in patch:
                if key.startswith("src_"):
                    patch[key] = {**self.plugin.config.get(key, {}), **patch[key]}
            record = None
            if not undoing and reverse.lists:
                record = {
                    "user": user,
                    "platform": platform,
                    "token": secrets.token_urlsafe(18),
                    "change": reverse,
                }
            return patch, record

        # 定时任务发送前会重新读取会话名单。调整名单无需重建计划或触发即时抓取。
        return await self._commit(payload, build)

    async def _commit(self, payload, build):
        plugin = self.plugin
        backup = record = None

        def commit(data):
            nonlocal backup, record
            old = settings(SCHEMA, plugin.config)
            if payload.get("revision") != revision(old, feed_list(data)):
                raise ValueError("配置已被其他页面或聊天指令修改，请刷新后重试。")
            new, record = build(data, old)
            if new:
                backup = dict(plugin.config)
                plugin.config.update(new)
                plugin.cfg.save()
            result = self.snapshot(data)
            if record:
                record["revision"] = result["revision"]
                result["undo_token"] = record["token"]
            return result

        try:
            result = await plugin.rss.store.edit(commit)
        except Exception:
            if backup is not None:
                plugin.config.clear()
                plugin.config.update(backup)
                plugin.cfg.save()
            raise
        self._undo = record
        return result
