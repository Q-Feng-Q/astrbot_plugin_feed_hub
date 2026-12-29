"""按会话和按源管理同一份订阅名单，暂停状态独立于来源选择。"""

from .config import Config
from .targets import target, targets


def conf_key(source_key: str) -> str:
    return f"src_{source_key}"


class SubscriptionStore:
    def __init__(self, cfg: Config, all_keys: list[str], platform=lambda: ""):
        self.platform = platform
        self.cfg = cfg
        self._all_keys = list(all_keys)

    def targets_of(self, key: str) -> list[str]:
        """查看全部订阅者，包含已暂停会话。"""
        values = self.cfg.src(key).get("targets")
        if not isinstance(values, list):
            return []
        return targets(values, self.platform(), strict=False)

    def delivery_targets(self, key: str) -> list[str]:
        """实际发送时同时检查会话开关。"""
        paused = self.cfg.paused_targets(self.platform())
        return [umo for umo in self.targets_of(key) if umo not in paused]

    def list_for_umo(self, umo: str) -> list[str]:
        umo = target(umo, self.platform())
        return [key for key in self._all_keys if umo in self.targets_of(key)]

    def is_paused(self, umo: str) -> bool:
        platform = self.platform()
        return target(umo, platform) in self.cfg.paused_targets(platform)

    def _commit(self, changes: dict) -> None:
        """整组来源只保存一次，写入失败时恢复内存中的订阅。"""
        if not changes:
            return
        config = self.cfg.raw
        old = {k: config[k] for k in changes if k in config}
        config.update(changes)
        try:
            self.cfg.save()
        except Exception:
            for key in changes:
                if key not in old:
                    config.pop(key, None)
            config.update(old)
            raise

    def _membership(self, values, umo: str, include: bool):
        """只改指定会话，保留其他平台暂时不可解析的旧记录。"""
        platform = self.platform()
        values = values if isinstance(values, list) else []
        if (umo in targets(values, platform, strict=False)) == include:
            return None
        if include:
            return [*values, umo]
        return [v for v in values if umo not in targets([v], platform, strict=False)]

    def set_paused(self, umo: str, paused: bool) -> None:
        umo = target(umo, self.platform())
        values = self._membership(self.cfg.get("paused_targets"), umo, paused)
        if values is not None:
            self._commit({"paused_targets": values})

    def _set_membership(self, umo: str, states: dict[str, bool]) -> int:
        umo = target(umo, self.platform())
        changes = {}
        for key, include in states.items():
            if key not in self._all_keys:
                raise ValueError("未知资讯源，请检查名称。")
            card = self.cfg.src(key)
            values = self._membership(card.get("targets"), umo, include)
            if values is not None:
                changes[conf_key(key)] = {**card, "targets": values}
        self._commit(changes)
        return len(changes)

    def set_for_umo(self, umo: str, keys=None) -> int:
        """替换该会话的内置源选择。省略表示全部，空列表表示全部退订。"""
        selected = set(self._all_keys if keys is None else keys)
        if selected.difference(self._all_keys):
            raise ValueError("未知资讯源，请检查名称。")
        return self._set_membership(umo, {k: k in selected for k in self._all_keys})

    def add(self, umo: str, key: str) -> bool:
        return bool(self._set_membership(umo, {key: True}))

    def remove(self, umo: str, key: str) -> bool:
        return bool(self._set_membership(umo, {key: False}))

    def add_all(self, umo: str) -> int:
        return self.set_for_umo(umo)

    def remove_all(self, umo: str) -> int:
        return self.set_for_umo(umo, [])
