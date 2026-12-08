#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
weibo_sources.py —— 微博热搜「存档数据源」适配层

这个文件是干什么的：
    负责“去哪儿下载微博热搜的历史存档文件”，并且准备好几条备用道路：
      1) 首选走 GitHub 镜像代理 ghproxy.net（国内直连 raw.githubusercontent.com 经常超时）
      2) 代理不通就走 GitHub API（返回原始文件内容）
      3) 最后才直连 raw 地址
    另外负责查询某一天存档文件“被提交过几次”（每次提交 = 一次抓取快照），
    用来还原“每天到底存了几个快照、分别在什么时刻”。

怎么被调用：
    不单独运行，由 run_pipeline.py 导入使用。

对外提供的主要东西：
    PROVIDERS            数据源清单（主源 / 备用源，含路径规则和格式标记）
    make_session()       创建一个带超时重试的 requests 会话
    fetch_daily()        下载“某一天”的存档文件（带本地缓存）
    list_commits()       列出“某一天存档文件”的提交记录（= 快照时间列表）
    fetch_at_sha()       按某个提交号下载那一天的存档版本（用于还原快照）
"""

import datetime as dt
import json
import time
from pathlib import Path
from urllib.parse import quote

import requests

# 北京时间（UTC+8）。GitHub 提交时间是 UTC，要转成北京时间和“哪一天”对齐
BEIJING = dt.timezone(dt.timedelta(hours=8))

# 国内访问 GitHub 原始文件常用镜像，实测可用；如果哪天失效，改这里即可
GH_PROXY = "https://ghproxy.net/"
API_ROOT = "https://api.github.com"
RAW_ROOT = "https://raw.githubusercontent.com"


# ----------------------------------------------------------------------------
# 数据源清单
# ----------------------------------------------------------------------------
# path 是一个“函数”：输入日期（datetime.date），输出仓库里的相对路径。
# format 决定用哪个解析器：numbered_md = "1. [标题](链接)" 格式；plus_md = "+ [标题](链接)" 格式。
PROVIDERS = {
    "justjavac": {
        "label": "justjavac/weibo-trending-hot-search（主源）",
        "repo": "justjavac/weibo-trending-hot-search",
        "branch": "master",
        "format": "numbered_md",
        # 只有主源支持“提交历史还原快照”，备用源大多是累计文件、没有逐次快照
        "supports_history": True,
        "note": "每小时抓取一次按天归档；文件是“当天累计去重”的结果，逐次快照要靠提交记录还原",
        "path": lambda d: "archives/{}.md".format(d.isoformat()),
    },
    "iiecho": {
        "label": "iiecho1/hot_searches_for_apps（备用源·独立爬虫）",
        "repo": "iiecho1/hot_searches_for_apps",
        "branch": "master",
        "format": "plus_md",
        "supports_history": False,
        "note": "32 个平台按天归档，微博文件放在 archives/微博/年/月/ 下；与主源是不同爬虫，可交叉补充",
        "path": lambda d: "archives/微博/{}/{}/{}.md".format(
            d.strftime("%Y"), d.strftime("%m"), d.isoformat()
        ),
    },
    "huqi": {
        "label": "huqi-pr/trending-in-one（历史镜像，2025-04 后停更）",
        "repo": "huqi-pr/trending-in-one",
        "branch": "master",
        "format": "numbered_md",
        "supports_history": False,
        "note": "与主源同一套代码的镜像，实测 2025-04 之后不再更新，只能补旧日期",
        "path": lambda d: "archives/weibo-search/{}.md".format(d.isoformat()),
    },
}


# ----------------------------------------------------------------------------
# 异常类型（用异常把“文件不存在 / 被限流 / 其他失败”区分开，方便上层分别处理）
# ----------------------------------------------------------------------------
class SourceNotFound(Exception):
    """某一天的存档文件确实不存在（所有下载方式都返回 404）。"""


class SourceError(Exception):
    """下载失败，但不是“文件不存在”（比如超时、500、格式异常）。"""


class RateLimitHit(Exception):
    """GitHub API 被限流（未登录每小时 60 次）。"""


# ----------------------------------------------------------------------------
# 基础网络工具
# ----------------------------------------------------------------------------
def make_session():
    """
    做什么：创建一个 requests 会话，统一带上 UA（有些站点会拒绝默认 python-requests 的 UA）。
    参数：无。
    返回：requests.Session 对象，后面所有下载都用它，能复用连接、更快。
    """
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
    )
    return session


def _get_text(session, url, headers=None, timeout=20, retries=2):
    """
    做什么：下载一个网址并返回纯文本；失败会自动重试。
    参数：
        session  —— make_session() 建出来的会话对象
        url      —— 要下载的完整网址
        headers  —— 额外请求头（比如 GitHub API 需要 Accept: application/vnd.github.raw）
        timeout  —— 单次请求最多等多少秒
        retries  —— 失败后再重试几次
    返回：网页/文件的文本内容（已按 UTF-8 解码）。
    说明：文件不存在抛 SourceNotFound，被限流抛 RateLimitHit，其他问题抛 SourceError。
    """
    last_detail = ""
    for attempt in range(retries + 1):
        try:
            resp = session.get(url, headers=headers, timeout=timeout)
            if resp.status_code == 200:
                # GitHub 返回的内容是 UTF-8，但 requests 有时会猜错编码，这里强制指定
                resp.encoding = "utf-8"
                return resp.text
            if resp.status_code == 404:
                raise SourceNotFound(url)
            if resp.status_code in (403, 429):
                reset = resp.headers.get("X-RateLimit-Reset")
                raise RateLimitHit(
                    "GitHub API 访问次数用完了（未登录每小时最多 60 次）。重置时间：{}".format(
                        _fmt_reset(reset)
                    )
                )
            last_detail = "HTTP {} {}".format(resp.status_code, url)
        except RateLimitHit:
            # 限流必须立刻上报，重试没有意义
            raise
        except SourceNotFound:
            # 不存在也立刻上报，重试没有意义
            raise
        except requests.RequestException as exc:
            last_detail = "{}: {}".format(type(exc).__name__, url)
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise SourceError(last_detail or ("下载失败：" + url))


def _fmt_reset(reset_seconds):
    """
    做什么：把 GitHub 返回的“限流重置时间戳”（秒）转成北京时间字符串，方便人看。
    参数：reset_seconds —— 字符串形式的秒级时间戳，可能是 None。
    返回：像 "13:05" 这样的字符串；拿不到就返回 "未知"。
    """
    if not reset_seconds:
        return "未知"
    try:
        moment = dt.datetime.fromtimestamp(int(reset_seconds), BEIJING)
        return moment.strftime("%H:%M")
    except (ValueError, TypeError, OSError):
        return "未知"


def _raw_url(provider, ref, date):
    """
    做什么：拼出“GitHub 原始文件”地址（raw.githubusercontent.com 风格）。
    参数：
        provider —— PROVIDERS 里的某个数据源字典
        ref      —— 分支名（master）或提交号（sha）
        date     —— datetime.date，决定仓库里的路径
    返回：完整网址字符串。
    """
    path = provider["path"](date)
    # 中文路径（备用源 iiecho 的“微博”目录）必须做 URL 编码，斜杠要保留
    return "{}/{}/{}/{}".format(RAW_ROOT, provider["repo"], ref, quote(path, safe="/"))


def _proxy_url(provider, ref, date):
    """
    做什么：在原始地址前面套一层 GitHub 镜像代理，解决国内直连超时的问题。
    参数：同 _raw_url。
    返回：完整网址字符串。
    """
    return GH_PROXY + _raw_url(provider, ref, date)


def _api_url(provider, ref, date):
    """
    做什么：拼出 GitHub API 的“取文件内容”地址（返回原始文本，不是 JSON 包装）。
    参数：同 _raw_url。
    返回：完整网址字符串。
    """
    path = provider["path"](date)
    return "{}/repos/{}/contents/{}?ref={}".format(
        API_ROOT, provider["repo"], quote(path, safe="/"), ref
    )


def _api_headers():
    """
    做什么：GitHub API 拿“原始文件内容”必须带这个 Accept 头，否则回的是带 base64 的 JSON。
    参数：无。
    返回：请求头字典。
    """
    return {"Accept": "application/vnd.github.raw"}


def _cache_path(cache_dir, provider_key, date, ref):
    """
    做什么：算出本地缓存文件的路径。
    参数：
        cache_dir    —— 缓存根目录（Path）
        provider_key —— 数据源名字，比如 "justjavac"
        date         —— 日期
        ref          —— 分支名或提交号；分支名统一用 "daily" 存，避免分支名变化影响缓存
    返回：Path 对象。
    """
    folder = Path(cache_dir) / "raw" / provider_key
    folder.mkdir(parents=True, exist_ok=True)
    safe_ref = "daily" if ref == PROVIDERS[provider_key]["branch"] else ref
    return folder / "{}_{}.md".format(date.isoformat(), safe_ref)


# ----------------------------------------------------------------------------
# 对外：下载某一天的存档
# ----------------------------------------------------------------------------
def fetch_daily(session, provider_key, date, cache_dir, refresh=False):
    """
    做什么：下载“某一天”的存档文件，依次尝试 镜像代理 → GitHub API → 直连。
    参数：
        session      —— make_session() 建出来的会话
        provider_key —— 数据源名字，比如 "justjavac" / "iiecho" / "huqi"
        date         —— datetime.date，要哪一天
        cache_dir    —— 缓存目录（Path 或字符串），下载成功后会存一份，下次直接读
        refresh      —— True 表示忽略缓存强制重新下载（当天数据建议用 True，保证最新）
    返回：字典 {"text": 文件内容, "via": 走的哪条路, "from_cache": 是否来自缓存}
    说明：文件不存在抛 SourceNotFound；全部失败抛 SourceError。
    """
    provider = PROVIDERS[provider_key]
    cache_file = _cache_path(cache_dir, provider_key, date, provider["branch"])

    if cache_file.exists() and not refresh:
        return {
            "text": cache_file.read_text(encoding="utf-8"),
            "via": "本地缓存",
            "from_cache": True,
        }

    errors = []
    not_found = 0
    # 三条路依次试；每条路都带重试
    for name, url, headers in (
        ("镜像代理 ghproxy", _proxy_url(provider, provider["branch"], date), None),
        ("GitHub API", _api_url(provider, provider["branch"], date), _api_headers()),
        ("直连 raw", _raw_url(provider, provider["branch"], date), None),
    ):
        try:
            text = _get_text(session, url, headers=headers)
            cache_file.write_text(text, encoding="utf-8")
            return {"text": text, "via": name, "from_cache": False}
        except SourceNotFound:
            not_found += 1
            errors.append("{}：文件不存在".format(name))
        except RateLimitHit as exc:
            errors.append("{}：{}".format(name, exc))
        except SourceError as exc:
            errors.append("{}：{}".format(name, exc))

    if not_found >= 2:
        raise SourceNotFound("{} 没有 {}.md（已试 3 种下载方式）".format(
            provider_key, date.isoformat()))
    raise SourceError("；".join(errors))


def fetch_at_sha(session, provider_key, date, sha, cache_dir):
    """
    做什么：下载“某一次提交时”的那一天存档版本（用来还原当时的榜单快照）。
    参数：
        session      —— 会话
        provider_key —— 数据源名字（只有 supports_history=True 的源支持）
        date         —— 日期
        sha          —— 提交号（GitHub 上的长串哈希）
        cache_dir    —— 缓存目录
    返回：文件内容字符串。
    """
    provider = PROVIDERS[provider_key]
    cache_file = _cache_path(cache_dir, provider_key, date, sha)
    if cache_file.exists():
        return cache_file.read_text(encoding="utf-8")

    errors = []
    for name, url, headers in (
        ("镜像代理 ghproxy", _proxy_url(provider, sha, date), None),
        ("GitHub API", _api_url(provider, sha, date), _api_headers()),
        ("直连 raw", _raw_url(provider, sha, date), None),
    ):
        try:
            text = _get_text(session, url, headers=headers)
            cache_file.write_text(text, encoding="utf-8")
            return text
        except RateLimitHit as exc:
            errors.append("{}：{}".format(name, exc))
        except SourceNotFound:
            errors.append("{}：文件不存在".format(name))
        except SourceError as exc:
            errors.append("{}：{}".format(name, exc))
    raise SourceError("按提交 {} 取文件失败：{}".format(sha[:8], "；".join(errors)))


# ----------------------------------------------------------------------------
# 对外：查询“某一天被提交过几次”（= 快照时间列表）
# ----------------------------------------------------------------------------
def list_commits(session, provider_key, date, cache_dir, refresh=False):
    """
    做什么：列出“某一天存档文件”的提交记录。存档每被抓取一次就会提交一次，
    所以提交记录的时间点，就是这一天的“快照时间”。
    参数：
        session      —— 会话
        provider_key —— 数据源名字
        date         —— 日期
        cache_dir    —— 缓存目录（提交记录会存成 json，避免重复消耗 API 次数）
        refresh      —— True 表示忽略缓存
    返回：按时间从早到晚排好的列表，每项 {"sha": 提交号, "time": 北京时间 datetime}。
          备用源（supports_history=False）直接返回 None。
    """
    provider = PROVIDERS[provider_key]
    if not provider["supports_history"]:
        return None

    cache_file = Path(cache_dir) / "commits" / "{}_{}.json".format(
        provider_key, date.isoformat())
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    if cache_file.exists() and not refresh:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
    else:
        url = "{}/repos/{}/commits".format(API_ROOT, provider["repo"])
        params = {"path": provider["path"](date), "per_page": 100}
        # GitHub 查提交记录偶尔会抽风：返回 422 “查询太慢”或 5xx 服务器错误。
        # 这类错误隔几秒重试基本都能成功，所以这里最多试 3 次（1 次正常 + 2 次重试）。
        resp = None
        last_error = ""
        for attempt in range(3):
            try:
                resp = session.get(url, params=params, timeout=25)
            except requests.RequestException as exc:
                last_error = str(exc)
                time.sleep(1 + attempt * 2)   # 等 1 秒、3 秒再试
                continue
            if resp.status_code in (422, 500, 502, 503, 504):
                last_error = "HTTP {} {}".format(resp.status_code, resp.text[:80])
                # 422 的官方说明是“请求处理太久”，隔几秒再来通常就好了；
                # 给足等待时间（4 秒、12 秒），避免刚失败就重试又撞上同一堵墙。
                time.sleep(4 + attempt * 8)
                continue
            break
        if resp is None:
            raise SourceError("查询提交记录失败（已重试 3 次）：{}".format(last_error))
        if resp.status_code in (422, 500, 502, 503, 504):
            raise SourceError("查询提交记录失败（已重试 3 次）：{}".format(last_error))
        if resp.status_code in (403, 429):
            raise RateLimitHit(
                "GitHub API 访问次数用完了，无法查询提交记录。重置时间：{}".format(
                    _fmt_reset(resp.headers.get("X-RateLimit-Reset"))
                )
            )
        if resp.status_code == 404:
            raise SourceNotFound("{} 没有 {}".format(provider["repo"], date.isoformat()))
        if resp.status_code != 200:
            raise SourceError("查询提交记录失败：HTTP {} {}".format(
                resp.status_code, resp.text[:80]))
        try:
            payload = resp.json()
        except ValueError:
            raise SourceError("提交记录不是合法 JSON")
        if not isinstance(payload, list):
            raise SourceError("提交记录格式异常：{}".format(str(payload)[:80]))
        raw = {"commits": [{"sha": c["sha"],
                            "utc": c["commit"]["committer"]["date"]}
                           for c in payload]}
        cache_file.write_text(json.dumps(raw, ensure_ascii=False, indent=2),
                              encoding="utf-8")

    result = []
    for item in raw.get("commits", []):
        moment = dt.datetime.fromisoformat(item["utc"].replace("Z", "+00:00"))
        result.append({"sha": item["sha"], "time": moment.astimezone(BEIJING)})
    result.sort(key=lambda x: x["time"])
    return result


def check_rate_limit(session):
    """
    做什么：查一下 GitHub API 还剩多少次配额。/rate_limit 这个接口本身不消耗次数。
    参数：session —— 会话。
    返回：字典 {"remaining": 剩余次数, "reset": 重置时间的北京时间字符串}；
          查询失败返回 None（不影响主流程）。
    """
    try:
        resp = session.get(API_ROOT + "/rate_limit", timeout=15)
        if resp.status_code != 200:
            return None
        data = resp.json()["rate"]
        reset = dt.datetime.fromtimestamp(data["reset"], BEIJING).strftime("%H:%M")
        return {"remaining": data["remaining"], "reset": reset}
    except (requests.RequestException, ValueError, KeyError):
        return None


def fetch_live_hot(session, timeout=20):
    """
    做什么：从第三方接口 60s 拉“此刻的微博热搜”（JSON），用来给运行当天补一次真实快照。
    参数：
        session —— 会话
        timeout —— 超时秒数
    返回：接口返回的 Python 对象（dict，里面有 data 数组）。
    说明：这个接口不是存档仓库，只覆盖“现在”，历史日期拿不到；失败会抛 SourceError。
    """
    url = "https://60s.viki.moe/v2/weibo"
    try:
        resp = session.get(url, timeout=timeout)
    except requests.RequestException as exc:
        raise SourceError("实时热搜接口失败：{}".format(exc))
    if resp.status_code != 200:
        raise SourceError("实时热搜接口失败：HTTP {}".format(resp.status_code))
    try:
        return resp.json()
    except ValueError:
        raise SourceError("实时热搜接口返回的不是合法 JSON")


def describe_providers():
    """
    做什么：把数据源清单整理成“人看的文字”，写进运行摘要里。
    参数：无。
    返回：字符串列表，每项形如 "- 主源：xxx（说明）"。
    """
    lines = []
    for key, provider in PROVIDERS.items():
        lines.append("- {}（key={}）：{}".format(provider["label"], key, provider["note"]))
    return lines
