#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hotsearch_parser.py —— 微博热搜存档文件的“解析器”

这个文件是干什么的：
    把下载下来的 Markdown 文本，拆成一条条词条：标题、链接、榜位名次、热度值。
    目前支持两种真实格式：
      1) numbered_md（主源 justjavac / 镜像 huqi）：每行形如
         "1. [标题](https://s.weibo.com//weibo?q=...&band_rank=3&Refer=top)"
      2) plus_md（备用源 iiecho）：每行形如
         "+ [标题](https://s.weibo.com/weibo?q=...&band_rank=3&Refer=top)"
    另外还支持 60s 实时接口的 JSON（补充“今天的实时快照”）。

怎么被调用：
    不单独运行，由 run_pipeline.py / candidate_builder.py 导入使用。
"""

import datetime as dt
import re

# 每行：1. [标题](链接)   —— 主源格式（注意微博链接里可能有双斜杠 //weibo）
_NUMBERED_LINE = re.compile(r"^\s*\d+\.\s*\[(.+?)\]\((https?://[^)\s]+)\)\s*$")
# 每行：+ [标题](链接)    —— iiecho 格式
_PLUS_LINE = re.compile(r"^\s*\+\s*\[(.+?)\]\((https?://[^)\s]+)\)\s*$")
# 主源文件里的“最后更新时间”注释：
# <!-- 最后更新时间 Wed Nov 04 2026 09:55:59 GMT+0800 (China Standard Time) -->
_LAST_UPDATE = re.compile(
    r"最后更新时间\s+\S+\s+(\w{3})\s+(\d{1,2})\s+(\d{4})\s+"
    r"(\d{2}):(\d{2}):(\d{2})\s+GMT([+-])(\d{2})(\d{2})"
)
# 榜单名次藏在链接参数里：band_rank=3
_BAND_RANK = re.compile(r"[?&]band_rank=(\d+)")
# 日期标题：主源 "# 2026-11-03"，备用源 "### 2026-11-03"
_DATE_TITLE = re.compile(r"^#+\s*(\d{4}-\d{2}-\d{2})\s*$", re.M)
# 主源开头的“共 N 条”
_DECLARED_COUNT = re.compile(r"共\s*(\d+)\s*条")

_MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


def parse_last_update(text):
    """
    做什么：从主源文件里解析“最后更新时间”那一行注释，转成北京时间。
    参数：text —— 整个 Markdown 文件的文本。
    返回：datetime（带时区）；文件里没有这行就返回 None。
    说明：不依赖系统语言环境（Windows 中文系统下 strptime 的 %a/%b 可能失效，所以手写解析）。
    """
    match = _LAST_UPDATE.search(text)
    if not match:
        return None
    month_name, day, year, hour, minute, second, sign, tz_hour, tz_minute = match.groups()
    month = _MONTHS.get(month_name)
    if month is None:
        return None
    offset = dt.timedelta(hours=int(tz_hour), minutes=int(tz_minute))
    if sign == "-":
        offset = -offset
    tz = dt.timezone(offset)
    return dt.datetime(int(year), month, int(day), int(hour), int(minute),
                       int(second), tzinfo=tz)


def extract_rank(url):
    """
    做什么：从微博链接里取出榜位名次（band_rank）。
    参数：url —— 词条链接，例如 "https://s.weibo.com//weibo?q=xx&band_rank=7&Refer=top"。
    返回：整数名次；链接里没有 band_rank（比如置顶位）就返回 None。
    """
    match = _BAND_RANK.search(url)
    return int(match.group(1)) if match else None


def clean_title(title):
    """
    做什么：把词条标题整理成“好看的样子”：去掉首尾的 # 号、合并多余空白。
    参数：title —— 原始标题，可能带着 "#话题#" 或全角空格。
    返回：整理后的标题字符串（用于展示）。
    用途：不同源对同一个话题可能写成 "#嫁金钗#" 或 "嫁金钗"，展示时统一去壳。
    """
    text = title.replace("\u3000", " ").replace("\xa0", " ").strip()
    text = text.strip("#").strip("＃").strip()
    text = re.sub(r"\s+", " ", text)
    return text


def normalize_key(title):
    """
    做什么：生成“去重用的指纹”。同一话题在不同快照/不同源里可能有空格、# 号差异。
    参数：title —— 原始标题。
    返回：全小写、去掉所有空白和 # 号的字符串，用来判断两个词条是不是同一个。
    """
    text = clean_title(title)
    text = text.replace("＃", "").replace("#", "")
    text = re.sub(r"\s+", "", text)
    return text.casefold()


def _parse_lines(text, pattern):
    """
    做什么：按给定的行格式正则，把文件里所有词条行抽出来。
    参数：
        text    —— 文件全文
        pattern —— 行格式正则（_NUMBERED_LINE 或 _PLUS_LINE）
    返回：列表，每项 {"title": 展示用标题, "url": 链接, "rank": 名次或 None, "hot": None}
    """
    items = []
    for line in text.splitlines():
        match = pattern.match(line)
        if not match:
            continue
        raw_title, url = match.group(1), match.group(2)
        # 微博链接有时是 //weibo?q= 这种双斜杠写法，统一成标准地址
        url = url.replace("https://s.weibo.com//weibo?", "https://s.weibo.com/weibo?")
        items.append({
            "title": clean_title(raw_title),
            "url": url,
            "rank": extract_rank(url),
            "hot": None,
        })
    return items


def parse_archive(text, fmt):
    """
    做什么：解析一天的存档文件（自动按格式选择行正则）。
    参数：
        text —— 文件全文
        fmt  —— "numbered_md" 或 "plus_md"
    返回：字典 {
        "date_hint": 文件头写着的日期（字符串，可能为 None）,
        "declared_count": 文件头“共 N 条”里的 N（可能为 None）,
        "last_update": 最后更新时间（datetime 或 None）,
        "items": 词条列表
    }
    """
    pattern = _PLUS_LINE if fmt == "plus_md" else _NUMBERED_LINE
    date_match = _DATE_TITLE.search(text)
    count_match = _DECLARED_COUNT.search(text)
    return {
        "date_hint": date_match.group(1) if date_match else None,
        "declared_count": int(count_match.group(1)) if count_match else None,
        "last_update": parse_last_update(text),
        "items": _parse_lines(text, pattern),
    }


def parse_live_json(payload, now):
    """
    做什么：解析 60s 实时接口返回的 JSON（用于给“今天”补一次真实快照）。
    参数：
        payload —— 接口返回的 Python 对象，形如 {"data": [{"title": ..., "hot_value": ..., "link": ...}]}
        now     —— 这次抓取的时间（北京时间 datetime），记到快照里
    返回：字典 {"last_update": now, "items": 词条列表}；数据结构不认识就抛 ValueError。
    说明：接口里没有名次字段，按数组顺序当作名次（第 1 个就是第 1 名）。
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("实时接口返回结构不认识")
    items = []
    for index, row in enumerate(payload["data"], start=1):
        title = clean_title(str(row.get("title", "")))
        url = str(row.get("link") or "").replace(
            "https://s.weibo.com//weibo?", "https://s.weibo.com/weibo?")
        if not title:
            continue
        hot = row.get("hot_value")
        items.append({
            "title": title,
            "url": url,
            "rank": index,
            "hot": int(hot) if isinstance(hot, (int, float)) else None,
        })
    return {"last_update": now, "items": items}
