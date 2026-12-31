"""Steam 国区商店现价与小黑盒变价记录。对外的金额统一为整数分。"""

import asyncio
import html
import json
import re
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import aiohttp

from .log import logger

STORE = "https://store.steampowered.com"
HISTORY_URL = "https://api.xiaoheihe.cn/game/get_game_prices/history/v2"
CN = timezone(timedelta(hours=8))
MODES = {"hot": "热门折扣", "low": "史低", "new": "新史低"}
BOARD_KEYS = {f"steam:{mode}": mode for mode in MODES}
TAGS = {
    "new": "新史低",
    "equal": "平史低",
    "low": "史低",
    "sale": "折扣",
    "regular": "原价",
    "free": "免费",
    "none": "暂无售价",
}
LOW_TAGS = {"new", "low", "equal"}


class SteamError(ValueError):
    """可以直接显示给用户的查价错误，不附带网络请求详情。"""


def app_id(value):
    """仅把数字、带前缀的编号及 Steam 官方 App 链接解释为编号。"""
    raw = str(value).strip()
    if "://" in raw or raw.lower().startswith("store.steampowered.com/"):
        url = urlsplit(raw if "://" in raw else "https://" + raw)
        match = re.fullmatch(r"/app/(\d+)(?:/.*)?", url.path)
        if (
            not match
            or url.scheme not in {"http", "https"}
            or url.netloc.lower() != "store.steampowered.com"
        ):
            raise SteamError("请使用 Steam 商店的 /app/ 游戏链接，或直接输入 AppID。")
        raw = match[1]
    match = re.fullmatch(r"(?i)(?:(?:steam|appid)[:： ]*)?([1-9][0-9]{0,9})", raw)
    if match and int(match[1]) <= 4294967295:
        return int(match[1])
    if raw.isdecimal() or raw.lower().startswith(("appid:", "steam:")):
        raise SteamError("Steam AppID 无效。")
    return None


def money(value):
    if value is None:
        return "暂无售价"
    return "¥" + f"{value // 100}.{value % 100:02}".rstrip("0").rstrip(".")


def cents(value):
    """小黑盒返回人民币元，拒绝 NaN、负数、分以下金额。"""
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not 0 <= amount <= 1000000:
            return None
        n = amount * 100
        return int(n) if n == n.to_integral_value() else None
    except (ValueError, InvalidOperation, OverflowError):
        return None


def clean_name(value):
    return " ".join(str(value or "").split())[:180]


def _offer(id_, name, *, base=None, price=None, discount=0, free=False, expires=None):
    if free and price is None:
        price = 0
    if type(price) is not int or not 0 <= price <= 100000000:
        price = None
    if type(base) is not int or price is None or not price <= base <= 100000000:
        base = price
    if price is None or base == price:
        discount = 0
    elif type(discount) is not int or not 1 <= discount <= 100:
        discount = max(1, round((base - price) * 100 / base))
    tag = (
        "none"
        if price is None
        else "sale"
        if discount
        else "regular"
        if price
        else "free"
    )
    return {
        "id": id_,
        "name": clean_name(name),
        "price": price,
        "base": base,
        "discount": discount,
        "tag": tag,
        "low": None,
        "prior": None,
        "low_date": "",
        "expires": expires
        if type(expires) is int and 0 < expires < 4102444800
        else None,
        "url": f"{STORE}/app/{id_}/",
    }


def _day(stamp):
    try:
        return datetime.fromtimestamp(int(stamp), CN).date().isoformat()
    except (ValueError, TypeError, OSError, OverflowError):
        return ""


def with_history(offer, result, *, include_changes=False):
    """历史底价优先核对全时段字段。比较的是本轮之前的最低价，不是末条采样。"""
    price = offer["price"]
    if not isinstance(result, dict) or price is None or offer["tag"] == "free":
        return offer
    # 同一次活动往往有多条相同的价格样本，必须整段剔除后再判定新低。
    history = {}
    raw = result.get("prices")
    for row in raw if isinstance(raw, list) else []:
        if not isinstance(row, dict) or row.get("currency") != "CNY":
            continue
        value = cents(row.get("price"))
        day = _day(row.get("date"))
        if value is not None and day:
            history[day] = value
    if not history:
        return offer
    series = sorted(history.items())
    if include_changes:
        # 去掉同价的连续采样，只展示真实记录到的日期与价格。
        changes = [
            (day, value)
            for index, (day, value) in enumerate(series)
            if not index or series[index - 1][1] != value
        ]
        offer = {**offer, "changes": changes[-6:][::-1]}
    reported = result.get("lowest_info")
    reported = reported if isinstance(reported, dict) else {}
    floor = cents(reported.get("price"))
    first = str(reported.get("date", ""))
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", first):
        first = ""
    # 短期窗口或本地采样不能证明是历史最低。不把 lowest_info_v2 的近期统计当成全时段值。
    if floor is None or reported.get("currency", "CNY") != "CNY":
        return offer
    recorded = min(floor, min(history.values()))
    start = ""
    while series and series[-1][1] == price:
        start = series.pop()[0]
    prior = min((value for _, value in series), default=None)
    if floor != price or (start and first and first < start):
        prior = min(floor, prior) if prior is not None else floor
    tag = offer["tag"]
    if offer["discount"] and price <= recorded:
        if (
            prior is not None
            and price < prior
            and (price < recorded or (first and start and first == start))
        ):
            tag = "new"
        elif prior == price:
            tag = "equal"
        else:
            tag = "low"
    low = min(price, recorded)
    dates = [day for day, value in history.items() if value == low]
    if floor == low and first:
        dates.append(first)
    return {
        **offer,
        "low": low,
        "prior": prior,
        "low_date": min(dates, default=""),
        "tag": tag,
    }


def parse_details(data, id_):
    app = data.get(str(id_)) or {}
    item = app.get("data") if isinstance(app, dict) and app.get("success") else None
    if (
        not isinstance(item, dict)
        or item.get("steam_appid") != id_
        or not item.get("name")
    ):
        raise SteamError("未找到该游戏，可能已下架或国区不可用。请检查 AppID。")
    info = item.get("price_overview") or {}
    if not isinstance(info, dict) or (info and info.get("currency") != "CNY"):
        raise SteamError("Steam 未返回人民币价格，已忽略其他地区的报价。")
    return _offer(
        id_,
        item["name"],
        base=info.get("initial"),
        price=info.get("final"),
        discount=info.get("discount_percent"),
        free=item.get("is_free") is True,
    )


def parse_hot(data):
    """按 Steam 的国区热销优惠排序，排除捆绑包和非人民币报价。"""
    raw = data.get("results_html")
    if not isinstance(raw, str):
        return []
    games = {}
    for block in raw.split("</a>"):
        app = re.search(r'data-ds-appid="([1-9]\d{0,9})"', block)
        name = re.search(r'<span class="title">(.*?)</span>', block, re.DOTALL)
        amount = re.search(r'data-price-final="(\d{1,9})"', block)
        off = re.search(r'data-discount="(\d{1,3})"', block)
        original = re.search(
            r'class="discount_original_price">\s*[¥￥]\s*([\d,.]+)', block
        )
        if (
            not (app and name and amount and off and original)
            or "data-ds-bundleid=" in block
            or "data-ds-packageid=" in block
        ):
            continue
        base = cents(original[1].replace(",", ""))
        price = int(amount[1])
        if not base or price >= base or not 0 < int(off[1]) <= 100:
            continue
        id_ = int(app[1])
        label = html.unescape(re.sub("<[^>]*>", "", name[1]))
        games.setdefault(
            id_, _offer(id_, label, base=base, price=price, discount=int(off[1]))
        )
    return list(games.values())


def featured(data):
    games = {}
    for group in ("top_sellers", "specials"):
        category = data.get(group)
        if not isinstance(category, dict) or not isinstance(
            category.get("items"), list
        ):
            continue
        for item in category["items"]:
            if (
                not isinstance(item, dict)
                or item.get("type") != 0
                or item.get("currency") != "CNY"
                or type(item.get("id")) is not int
                or not 0 < item["id"] <= 4294967295
            ):
                continue
            game = _offer(
                item["id"],
                item.get("name"),
                base=item.get("original_price"),
                price=item.get("final_price"),
                discount=item.get("discount_percent"),
                expires=item.get("discount_expiration"),
            )
            if game["discount"] and game["name"]:
                games.setdefault(game["id"], game)
    return list(games.values())


def select_board(raw, mode="hot"):
    if mode not in MODES:
        raise SteamError("请选择热门折扣、史低或新史低。")
    items = raw["items"]
    if mode == "low":
        items = [g for g in items if g["tag"] in LOW_TAGS]
    elif mode == "new":
        items = [g for g in items if g["tag"] == "new"]
    return {**raw, "mode": mode, "items": items}


def format_game(game, *, detail=False):
    value = money(game["price"])
    if game["discount"]:
        value = f"{money(game['base'])} → {value}（-{game['discount']}%）"
    lines = [f"{game['name']}  {value}"]
    if game["tag"] in LOW_TAGS:
        lines[0] += " · " + TAGS[game["tag"]]
    elif game["tag"] == "free":
        lines[0] += " · 免费"
    if game["low"] is not None:
        if detail:
            lines.append(
                "国区史低 "
                + money(game["low"])
                + (" · " + game["low_date"] if game["low_date"] else "")
            )
            if game["tag"] == "new" and game["prior"] is not None:
                lines.append("上次最低 " + money(game["prior"]))
        elif game["tag"] not in LOW_TAGS:
            lines[0] += " · 史低 " + money(game["low"])
    elif game["tag"] not in {"free", "none"}:
        lines.append("暂无可核实的国区历史价格。" if detail else "史低待核实")
    if detail:
        if game["expires"]:
            lines.append(
                "优惠截至 "
                + datetime.fromtimestamp(game["expires"], CN).strftime("%m-%d %H:%M")
                + "（北京时间）"
            )
        lines.extend([f"AppID {game['id']}", game["url"]])
    return ("\n" if detail else " · ").join(lines)


def board_note(board):
    title = (
        f"国区热销优惠前 {board['scanned']} 款"
        if not board.get("fallback")
        else f"国区精选优惠 {board['scanned']} 款"
    )
    missing = board.get("missing", 0)
    if missing:
        title += f" · {missing} 款史低待核实"
    return title


class SteamStore:
    """只请求固定商店和价格接口。相同请求在多个会话之间共享短期缓存。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.http = None
        self.cache = OrderedDict()
        self.locks = [asyncio.Lock() for _ in range(64)]
        self.gate = asyncio.Semaphore(4)
        self.cooldown = {}

    async def close(self):
        if self.http:
            await self.http.close()
            self.http = None
        self.cache.clear()

    async def _request(self, url, params):
        if not self.http or self.http.closed:
            self.http = aiohttp.ClientSession(
                headers={
                    "User-Agent": "AstrBot-Feed-Hub/1.1",
                    "Accept": "application/json",
                },
                cookie_jar=aiohttp.DummyCookieJar(),
                trust_env=True,
            )
        host = urlsplit(url).hostname
        timeout = min(15, max(3, self.cfg.int("request_timeout")))
        async with self.gate:
            if self.cooldown.get(host, 0) > time.monotonic():
                raise SteamError("游戏价格接口暂时限流，请稍后再试。")
            async with self.http.get(
                url,
                params=params,
                timeout=aiohttp.ClientTimeout(total=timeout),
                allow_redirects=False,
            ) as response:
                if response.status == 429:
                    self.cooldown[host] = time.monotonic() + 180
                    raise SteamError("游戏价格接口暂时限流，请稍后再试。")
                if response.status != 200:
                    raise SteamError("游戏价格接口暂时不可用，请稍后再试。")
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body) > 2 * 1024 * 1024:
                        raise SteamError("游戏价格接口返回内容过大。")
                data = json.loads(body)
                if not isinstance(data, dict):
                    raise SteamError("游戏价格接口返回格式已更改。")
                return data

    async def _get(self, endpoint, ttl, *, stamp=None, **params):
        if endpoint == "history":
            url = HISTORY_URL
        else:
            url = STORE + endpoint
            params.update(cc="cn", l="schinese")
        key = (endpoint, stamp, *sorted(params.items()))
        async with self.locks[hash(key) % len(self.locks)]:
            cached = self.cache.get(key)
            if cached and cached[0] > time.monotonic():
                self.cache.move_to_end(key)
                if cached[1] is None:
                    raise SteamError("游戏价格接口暂时不可用，请稍后再试。")
                return cached[1]
            try:
                response = await self._request(url, params)
            except (aiohttp.ClientError, TimeoutError, ValueError, UnicodeError) as exc:
                self.cache[key] = (time.monotonic() + 45, None)
                if isinstance(exc, SteamError):
                    raise
                raise SteamError("暂时无法连接游戏价格服务，请稍后再试。") from exc
            else:
                if endpoint == "history" and not response.get("result"):
                    ttl = 180
                self.cache[key] = (time.monotonic() + ttl, response)
                return response
            finally:
                while len(self.cache) > 320:
                    self.cache.popitem(last=False)

    async def enrich(self, game, *, include_changes=False):
        if game["price"] is None or game["tag"] == "free":
            return game
        try:
            data = await self._get(
                "history",
                1800,
                stamp=game["price"],
                appid=game["id"],
                platf="steam",
                cc="cn",
                days=720,
            )
            if data.get("status") == "ok":
                return with_history(
                    game, data.get("result"), include_changes=include_changes
                )
        except (SteamError, KeyError, TypeError, AttributeError):
            pass
        return game

    async def details(self, id_):
        id_ = app_id(id_)
        if not id_:
            raise SteamError("请输入游戏的 AppID 或 Steam 商店链接。")
        data = await self._get(
            "/api/appdetails", 300, appids=id_, filters="basic,price_overview"
        )
        return await self.enrich(parse_details(data, id_), include_changes=True)

    async def search(self, query):
        if not isinstance(query, str) or not query.strip() or len(query) > 512:
            raise SteamError("请输入游戏名、Steam AppID 或商店链接。")
        query = query.strip()
        id_ = app_id(query)
        if id_:
            return {"game": await self.details(id_)}
        if len(query) > 100:
            raise SteamError("游戏名过长，可改用 AppID。")
        data = await self._get("/api/storesearch/", 300, term=query)
        matches = {}
        items = data.get("items")
        for item in items if isinstance(items, list) else []:
            if (
                not isinstance(item, dict)
                or item.get("type") != "app"
                or not item.get("name")
                or type(item.get("id")) is not int
                or not 0 < item["id"] <= 4294967295
            ):
                continue
            info = item.get("price") or {}
            if not isinstance(info, dict) or info.get("currency") != "CNY":
                info = {}
            matches[item["id"]] = _offer(
                item["id"],
                item["name"],
                base=info.get("initial"),
                price=info.get("final"),
            )
        if not matches:
            raise SteamError("Steam 国区没有找到匹配的游戏，可改用英文名或 AppID。")
        exact = [
            g for g in matches.values() if g["name"].casefold() == query.casefold()
        ]
        if len(exact) == 1 or len(matches) == 1:
            return {
                "game": await self.details((exact or list(matches.values()))[0]["id"])
            }
        return {"choices": list(matches.values())[:8]}

    async def board(self):
        opts = self.cfg.src("steam")
        count = min(50, max(10, int(opts.get("scan_count", 30))))
        games = []
        try:
            games = parse_hot(
                await self._get(
                    "/search/results/",
                    600,
                    filter="topsellers",
                    specials=1,
                    category1=998,
                    count=count,
                    infinite=1,
                    json=1,
                )
            )
        except SteamError:
            logger.debug("[feed_hub] Steam 热销榜不可用，读取商店精选")
        fallback = not games
        if fallback:
            games = featured(await self._get("/api/featuredcategories/", 600))
        games = games[:count]
        if not games:
            raise SteamError("暂时无法读取 Steam 国区折扣，请稍后再试。")
        # 历史来源异常时照常返回 Steam 现价，限制慢请求对整张榜单的影响。
        tasks = [asyncio.create_task(self.enrich(g)) for g in games]
        try:
            await asyncio.wait(
                tasks, timeout=min(15, max(4, self.cfg.int("request_timeout")))
            )
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)
        items = [
            row if isinstance(row, dict) else game
            for row, game in zip(results, games, strict=True)
        ]
        return {
            "mode": "hot",
            "scanned": len(games),
            "fallback": fallback,
            "missing": sum(g["low"] is None for g in items),
            "items": items,
        }
