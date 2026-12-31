"""面板配置备份。只导出可恢复的设置，密钥和运行数据不进入备份。"""

import json
import re
from copy import deepcopy
from urllib.parse import parse_qsl, urlsplit

NAME = "astrbot_plugin_feed_hub"
FORMAT = 1
MAX_BYTES = 4 * 1024 * 1024
_PRIVATE = re.compile(
    r"token|auth|secret|password|passcode|key|sign|credential|session|cookie",
    re.IGNORECASE,
)
_URLS = ("api_base_url", "ai_rss_url", "shortlink_api_base")


def _redact(value):
    parsed = urlsplit(value)
    if (
        parsed.username is not None
        or _PRIVATE.search(parsed.fragment)
        or any(
            _PRIVATE.search(k)
            for k, _ in parse_qsl(parsed.query, keep_blank_values=True)
        )
    ):
        return None
    return value


def _limit(archive):
    if (
        len(json.dumps(archive, ensure_ascii=False, separators=(",", ":")).encode())
        > MAX_BYTES
    ):
        raise ValueError("配置备份不能超过 4 MB。")


def export(view):
    config = deepcopy(view["config"])
    feeds = deepcopy(view["feeds"])
    config.pop("shortlink_api_key", None)
    config["src_game"].pop("rawg_api_key", None)
    for key in _URLS:
        config[key] = _redact(config[key])
    if any(_redact(url) is None for url in config["api_fallback_hosts"]):
        config["api_fallback_hosts"] = None
    for feed in feeds:
        feed["url"] = _redact(feed["url"])
    archive = {
        "plugin": NAME,
        "format": FORMAT,
        "config": config,
        "feeds": feeds,
        "ui": deepcopy(view["ui"]),
    }
    _limit(archive)
    return archive


def unpack(archive, old, current_feeds):
    if (
        not isinstance(archive, dict)
        or archive.get("plugin") != NAME
        or type(archive.get("format")) is not int
        or archive.get("format") != FORMAT
    ):
        raise ValueError("请选择每日资讯导出的配置备份。")
    _limit(archive)
    config = deepcopy(archive["config"])
    feeds = deepcopy(archive["feeds"])
    if (
        not isinstance(config, dict)
        or not isinstance(feeds, list)
        or not isinstance(archive.get("ui"), dict)
    ):
        raise TypeError("配置备份不完整。")
    # 忽略手工插入的密钥，保留当前 AstrBot 上的密钥。
    # 兼容 v1.0 导出的备份。旧版本没有 Steam 来源，不替旧会话开启新榜单。
    config.setdefault("src_steam", {**old["src_steam"], "targets": []})
    config["shortlink_api_key"] = None
    config["src_game"]["rawg_api_key"] = None
    for key in (*_URLS, "api_fallback_hosts"):
        if config[key] is None:
            config[key] = old[key]
    # 避免导入备份后把本机保留的短链密钥发到另一个服务。
    if old["shortlink_api_key"]:
        config["shortlink_api_base"] = old["shortlink_api_base"]
    current = {f["key"]: f for f in current_feeds}
    for feed in feeds:
        key = feed["name"].strip().casefold()
        if feed["url"] is None:
            if key not in current:
                raise ValueError(
                    "备份中有受保护的 RSS 地址，请先在此设备配置同名订阅。"
                )
            feed["url"] = current[key]["url"]
        if key in current:
            feed["key"] = key
        else:
            feed.pop("key", None)
    return config, feeds, archive["ui"]


def describe(config, feeds, ui, old_feeds):
    def active(cfg, subscriptions):
        result = {
            v for k, src in cfg.items() if k.startswith("src_") for v in src["targets"]
        }
        result.update(v for f in subscriptions for v in f["targets"])
        result.update(ui.get("watches", {}))
        return result - set(cfg["paused_targets"])

    return {
        "active": len(active(config, feeds)),
        "feeds": len(feeds),
        "removed": len({v["key"] for v in old_feeds} - {v["key"] for v in feeds}),
        "plans": len(ui["plans"]),
        "watches": sum(map(len, ui.get("watches", {}).values())),
        "groups": len(ui.get("groups", [])),
        "push": config["push_enabled"],
    }
