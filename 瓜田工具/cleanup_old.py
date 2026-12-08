# -*- coding: utf-8 -*-
"""
cleanup_old.py —— 自动清理 7 天前的跑批中间产物

只删这些（文件名里带 8 位日期、且日期早于保留期）：
    输出\\候选池_YYYYMMDD.md / .js
    输出\\候选簇_YYYYMMDD.md / .js
    输出\\新增对比_YYYYMMDD.txt
    输出\\运行摘要_YYYYMMDD.txt
    输出\\待写入草案_YYYYMMDD.md
    日志\\pipeline_YYYYMMDD_HHMM.log

绝对不动：
    输出\\入库台账.json         （历史入库记录，删了要重跑很久）
    输出\\_最新结果.txt         （指针文件）
    缓存\\ 整个目录             （历史快照，删了补数据要重抓）
    根目录下所有文件            （melon-data.js、面板 HTML、备份都不碰）

用法：
    python cleanup_old.py          按默认 7 天清理
    python cleanup_old.py 3        只保留最近 3 天
    python cleanup_old.py 7 --dry  只列出会删什么，不真删
"""

import datetime
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE, "输出")
LOG_DIR = os.path.join(BASE, "日志")

# 输出目录里允许清理的文件名（按前缀白名单，避免误删台账）
OUT_PATTERNS = [
    re.compile(r"^候选池_\d{8}\.(md|js)$"),
    re.compile(r"^候选簇_\d{8}\.(md|js)$"),
    re.compile(r"^新增对比_\d{8}\.txt$"),
    re.compile(r"^运行摘要_\d{8}\.txt$"),
    re.compile(r"^待写入草案_\d{8}\.md$"),
]

# 日志目录里允许清理的文件名
LOG_PATTERNS = [
    re.compile(r"^pipeline_\d{8}_\d{4}\.log$"),
]


def file_date(name):
    """
    从文件名里取出 8 位日期（YYYYMMDD）并转成 date 对象。
    取不到就返回 None（这种文件一律不动）。
    """
    m = re.search(r"(\d{8})", name)
    if not m:
        return None
    try:
        return datetime.datetime.strptime(m.group(1), "%Y%m%d").date()
    except ValueError:
        return None


def clean_dir(path, patterns, cutoff, dry):
    """
    清理一个目录里“符合白名单、且日期早于 cutoff”的文件。

    参数：
        path     —— 要清理的目录
        patterns —— 正则白名单列表（只有名字匹配的才可能被删）
        cutoff   —— 日期分界线，早于这一天的删除
        dry      —— True 时只打印不真删

    返回：被删（或将被删）的文件个数。
    """
    if not os.path.isdir(path):
        return 0
    count = 0
    for name in sorted(os.listdir(path)):
        if not any(p.match(name) for p in patterns):
            continue
        d = file_date(name)
        if d is None or d >= cutoff:
            continue
        full = os.path.join(path, name)
        if not os.path.isfile(full):
            continue
        size = os.path.getsize(full)
        print("{} {}  ({} B)".format("[dry] 会删除" if dry else "已删除", name, size))
        if not dry:
            try:
                os.remove(full)
            except OSError as e:
                print("  删除失败：{}".format(e))
                continue
        count += 1
    return count


def main():
    """主流程：解析参数 → 计算日期分界线 → 清理输出和日志两个目录。"""
    keep_days = 7
    dry = "--dry" in sys.argv
    for arg in sys.argv[1:]:
        if arg.isdigit():
            keep_days = int(arg)

    today = datetime.date.today()
    cutoff = today - datetime.timedelta(days=keep_days)

    print("保留最近 {} 天（{} 及以后），删除 {} 之前的批次".format(
        keep_days, cutoff.isoformat(), cutoff.isoformat()))

    n_out = clean_dir(OUT_DIR, OUT_PATTERNS, cutoff, dry)
    n_log = clean_dir(LOG_DIR, LOG_PATTERNS, cutoff, dry)
    print("清理完成：输出 {} 个，日志 {} 个{}".format(
        n_out, n_log, "（dry 模式，未真删）" if dry else ""))


if __name__ == "__main__":
    main()
