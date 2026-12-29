"""解析 AstrBot 会话，纯群号仅在平台明确时展开。"""

import asyncio
import re

from .log import logger


def platforms(context):
    for adapter in (
        getattr(getattr(context, "platform_manager", None), "platform_insts", ()) or ()
    ):
        try:
            meta = adapter.meta()
            if meta.id and meta.name == "aiocqhttp":
                yield str(meta.id), adapter
        except (AttributeError, RuntimeError):
            continue


def platform_id(context, configured=""):
    if configured:
        return configured.strip()
    ids = {name for name, _ in platforms(context)}
    return ids.pop() if len(ids) == 1 else ""


def target(value, platform):
    value = str(value).strip()
    if re.fullmatch(r"[1-9][0-9]*", value):
        if not platform:
            raise ValueError(
                "请在通用设置指定群号对应的平台，或填写 /sid 获取的完整会话。"
            )
        value = f"{platform}:GroupMessage:{value}"
    if not re.fullmatch(
        r"[^:\s]+:(GroupMessage|FriendMessage|OtherMessage):\S+", value
    ):
        raise ValueError("目标格式有误，请填写群号或 /sid 返回的完整会话。")
    return value


def targets(values, platform, *, strict=True):
    result = {}
    for value in values:
        try:
            result[target(value, platform)] = None
        except ValueError:
            if strict:
                raise
            logger.warning("[feed_hub] 已跳过无法确定平台或格式有误的推送目标")
    return list(result)


async def recent_sessions(context):
    """仅请求会话标识与别名，不读取历史消息。"""
    directory = {}

    async def conversations():
        manager = (
            getattr(context, "conversations", None) or context.conversation_manager
        )
        rows, _ = await manager.get_filtered_conversations(
            page=1,
            page_size=80,
            include_history=False,
        )
        return [(row.user_id, "") for row in rows]

    async def senders():
        rows = await context.get_db().get_umo_senders(limit=100)
        result = []
        for sender, alias in rows:
            value = sender.umo
            name = getattr(alias, "user_alias", None) or getattr(
                alias, "auto_name", None
            )
            if not name and ":FriendMessage:" in value:
                name = getattr(sender, "sender_name", None)
            result.append((value, str(name or "")[:80]))
        return result

    results = await asyncio.gather(
        asyncio.wait_for(conversations(), 2),
        asyncio.wait_for(senders(), 2),
        return_exceptions=True,
    )
    for rows in results:
        if not isinstance(rows, list):
            continue
        for value, label in rows:
            if not isinstance(value, str) or value.lower().startswith("webchat"):
                continue
            try:
                umo = target(value, "")
            except ValueError:
                continue
            if label or umo not in directory:
                directory[umo] = label
    return [{"umo": key, "name": name} for key, name in directory.items()]


async def groups(context):
    async def read(name, adapter):
        try:
            bot = adapter.get_client()
            call = getattr(getattr(bot, "api", None), "call_action", None) or getattr(
                bot, "call_action", None
            )
            request = call("get_group_list") if call else bot.get_group_list()
            rows = await asyncio.wait_for(request, timeout=5)
            if isinstance(rows, dict):
                rows = rows.get("data")
            return [
                {
                    "umo": target(row["group_id"], name),
                    "name": str(row.get("group_name") or "")[:100],
                }
                for row in rows
                if isinstance(row, dict)
                and re.fullmatch(r"[1-9][0-9]*", str(row.get("group_id")))
            ]
        except Exception as exc:  # noqa: BLE001 - 单个平台失败不影响其他平台和手动录入。
            logger.warning("[feed_hub] 群列表读取失败 %s", type(exc).__name__)
            return None

    results, recent = await asyncio.gather(
        asyncio.gather(*(read(*pair) for pair in platforms(context))),
        recent_sessions(context),
    )
    return {
        "groups": [row for rows in results if rows for row in rows],
        "recent": recent,
        "failed": results.count(None),
    }
