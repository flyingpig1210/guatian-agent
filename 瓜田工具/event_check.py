#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
event_check.py —— 任务C：用微博热搜存档数据，核对某几件事“到底够不够火”

这个文件是干什么的：
    用户想知道“蒋欣被设计师突袭亲脖”这件事够不够火，以及后来的“刘涛被袭胸”
    有没有把“明星被袭”这个议题热度抬起来。这个脚本不靠印象，直接把存档里
    所有相关词条捞出来，逐条列出：词条原文、出现日期、每个快照时刻的名次。
    然后按第二阶段的新口径逐项判定：
        跨 ≥2 天？  词条 ≥3 条？  最高名次 ≤10 ？
    三条同时满足才算“够格”。

怎么运行（PowerShell，工作目录先切到脚本所在目录）：
    cd 瓜田工具

    # 最常用：覆盖 10-24 ~ 11-04 全段（会补抓 10-24~10-28 的新数据）
    python event_check.py --start 2026-10-24 --end 2026-11-04

    # 只核对其中一件事
    python event_check.py --start 2026-10-24 --end 2026-11-04 --case 蒋欣

数据从哪来：
    复用第一阶段的 weibo_sources.py（GitHub 存档 + 逐次快照），缓存在 缓存/ 下，
    已经抓过的日期不会重复下载（今天除外）。

会输出到哪里：
    输出/事件核对_蒋欣刘涛_<结束日期>.md   —— 逐条数据证据 + 判定结论
    控制台也会打印同样的要点。

重要说明：
    - 不编造任何数据。存档里没有的，就写“存档未见”。
    - 快照稀疏会低估热度：多数日期每天只有 2~5 次快照，词条可能没被抓到。
    - 名次取自微博链接里的 band_rank；置顶位没有名次，显示为“置顶”。
"""

import argparse
import datetime as dt
import sys
from pathlib import Path
from types import SimpleNamespace

import weibo_sources as src
import hotsearch_parser as parser
from candidate_builder import CandidatePool
from event_cluster import load_rules, classify_type  # 复用第二阶段的规则与类型标签

BEIJING = dt.timezone(dt.timedelta(hours=8))
SCRIPT_DIR = Path(__file__).resolve().parent

# 要核对的两个事件：关键词就是“存档里出现这些字就算相关”，宁可多列，不漏。
# 说明：这些词里“设计师/突袭/被袭”比较泛，会顺带捞到无关词条，脚本会把命中的词标出来，
#       让你自己能判断哪条真属于这件事。
CASES = [
    {
        "key": "蒋欣",
        "name": "蒋欣被设计师突袭亲脖",
        "keywords": ["蒋欣", "亲脖", "亲了脖子", "男设计师", "突袭", "设计师"],
        "phrases": ["亲脖", "亲了脖子", "男设计师", "突袭"],
        "focus_dates": ["2026-10-27", "2026-10-28", "2026-10-29"],
        "focus_note": "用户点名：这是这件事的原始爆发日，重点看这几天存档有没有留痕、名次多少。",
    },
    {
        "key": "刘涛",
        "name": "刘涛被袭胸",
        "keywords": ["刘涛", "袭胸", "咸猪手", "被袭", "遇袭"],
        "phrases": ["揩油", "袭胸", "咸猪手", "被袭", "遇袭", "不是第一个"],
        "focus_dates": [],
        "focus_note": "用来对照：看这件事哪天出现、名次多少、是否跨天，从而判断它有没有把“明星被袭”议题抬起来。",
    },
    {
        "key": "卓晴",
        "name": "卓晴（侯卓成 杨汝晴）官宣分手",
        "keywords": ["卓晴", "侯卓成", "杨汝晴"],
        "phrases": ["官宣分手", "分手", "侯卓成", "杨汝晴"],
        "focus_dates": ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04"],
        "focus_note": "用户点名：这颗是 11.01 官宣、11.02 第 39 位，要确认到底跨了几天、"
                      "有没有第三天留痕——这个事实直接决定“持续性底线取 2 天还是 3 天”。",
    },
]

# 议题扫描用的通用动作词：不带人名，只看“明星被越界接触”这个议题本身在榜上有没有出现、
# 哪几天出现、名次多少。用来回答“刘涛这件事有没有把议题热度抬起来”。
TOPIC_WORDS = ["揩油", "咸猪手", "强吻", "袭胸", "亲脖", "被袭", "遇袭",
               "摸胸", "动手动脚", "被占便宜", "性骚扰", "越界"]


def parse_args():
    """
    做什么：解析命令行参数。
    参数：无（直接读 sys.argv）。
    返回：argparse.Namespace，字段：
        start/end      —— 日期范围（YYYY-MM-DD）
        case           —— 只看某个事件（名字里包含这个字就选，例如 蒋欣）
        out            —— 输出 md 路径（默认 输出/事件核对_蒋欣刘涛_<结束日期>.md）
        refresh        —— 是否忽略缓存强制重下
        verbose        —— 是否打印每个快照的处理细节
    """
    arg = argparse.ArgumentParser(description="用热搜存档核对具体事件的热度（不靠印象）")
    arg.add_argument("--start", type=str, default="2026-10-24", help="起始日期 YYYY-MM-DD")
    arg.add_argument("--end", type=str, default=None, help="结束日期 YYYY-MM-DD，默认今天")
    arg.add_argument("--case", type=str, default="", help="只核对某个事件（按名字包含匹配，如 蒋欣）")
    arg.add_argument("--out", type=str, default="", help="输出 md 路径")
    arg.add_argument("--cache-dir", type=str, default=str(SCRIPT_DIR / "缓存"))
    arg.add_argument("--refresh", action="store_true", help="忽略缓存，强制重下")
    arg.add_argument("--verbose", action="store_true", help="打印每个快照的处理细节")
    return arg.parse_args()


def build_pool(start, end, cache_dir, refresh=False, verbose=False):
    """
    做什么：把指定日期范围的热搜存档抓下来，装进一个 CandidatePool（词条账本）。
    参数：
        start/end —— datetime.date，日期范围（含首含尾）
        cache_dir —— 缓存目录（Path）。已下过的日期直接用缓存，不重复消耗 API
        refresh   —— True 表示忽略缓存强制重下
        verbose   —— True 表示打印每个快照的处理细节
    返回：(pool, days_stats)
        pool       —— CandidatePool，里面每个词条都带首次/末次时间与逐次名次
        days_stats —— 列表，每天一行 {date,status,source,snapshots,items,notes}
    说明：复用第一阶段 process_day 的整套逻辑（含逐次快照还原），所以这里的名次
          就是存档当时真实抓到的名次，不是推算出来的。
    """
    # 伪造一份 args，让 run_pipeline.process_day 能直接用（它只读这几个字段）
    fake_args = SimpleNamespace(
        refresh=refresh,
        source="justjavac",
        fallback="iiecho",
        extra="",
        no_history=False,
        verbose=verbose,
        no_live=True,          # 核对历史事件不需要今天的实时补充快照
        cache_dir=str(cache_dir),
    )
    from run_pipeline import process_day   # 放在函数里导入，避免循环引用

    pool = CandidatePool()
    session = src.make_session()
    rows = []
    cursor = start
    while cursor <= end:
        print("处理 {} …".format(cursor.isoformat()), flush=True)
        try:
            rows.append(process_day(session, cursor, fake_args, pool))
        except Exception as exc:   # 单日失败不整体崩
            print("  [失败] {}：{}".format(cursor.isoformat(), exc), flush=True)
            pool.start_day(cursor.isoformat(), "justjavac", 0, [],
                           note="处理出错：{}".format(exc))
            rows.append({"date": cursor.isoformat(), "status": "出错", "source": "justjavac",
                         "snapshots": 0, "items": 0, "via": "", "notes": [str(exc)]})
        cursor += dt.timedelta(days=1)
    return pool, rows


def build_snapshot_index(cache_dir, provider="justjavac"):
    """
    做什么：把缓存里的“每一次快照的原始文件”逐个读一遍，做成“词条 → 各快照时刻名次”的对照表。
    参数：
        cache_dir —— 缓存根目录（里面应有 raw/justjavac 子目录）
        provider  —— 存档源名字，默认 justjavac
    返回：字典 {词条归一化键: [(时刻, 名次), ...]}，同一时刻同一名次只留一条，按时间排序。
    说明：词条账本里的 rankHistory 只记录“名次发生变化”的时刻（名次没变就不重复记），
          所以核对“每个快照时刻第几名”必须读原始快照文件，
          否则会把“11-02 三次快照都是 #36”显示成一次，容易让人误判。
    """
    index = {}
    folder = Path(cache_dir) / "raw" / provider
    if not folder.exists():
        return index
    for path in sorted(folder.glob("*.md")):
        # _daily.md 是“当天累计文件”，内容等于当天最后一次快照，跳过以免重复
        if path.name.endswith("_daily.md"):
            continue
        try:
            text = path.read_text(encoding="utf-8")
            parsed = parser.parse_archive(text, src.PROVIDERS[provider]["format"])
        except Exception:
            continue      # 单个文件坏了就跳过，不影响整体核对
        when = parsed["last_update"]
        if when is None:
            continue
        for item in parsed["items"]:
            key = parser.normalize_key(item["title"])
            bucket = index.setdefault(key, [])
            pair = (when, item["rank"])
            if pair not in bucket:
                bucket.append(pair)
    for key in index:
        index[key].sort(key=lambda pair: pair[0])
    return index


def exact_rank_text(title, index):
    """
    做什么：给一条词条，拼出“每个快照时刻第几名”的完整文字。
    参数：
        title —— 词条标题
        index —— build_snapshot_index 返回的对照表
    返回：字符串，例如 "10-27 15:23 #22；10-27 22:02 #22"；找不到就返回“（快照文件里未找到）”。
    说明：这里不做任何去重美化——同一个名次在几个快照里出现，就写几次，方便你数“留痕了几次”。
    """
    pairs = index.get(parser.normalize_key(title)) or []
    if not pairs:
        return "（快照文件里未找到）"
    parts = []
    for when, rank in pairs:
        parts.append("{} {}".format(when.strftime("%m-%d %H:%M"),
                                   "置顶" if rank is None else "#" + str(rank)))
    return "；".join(parts)


def exact_by_date(title, index):
    """
    做什么：把一条词条的快照记录按日期分开，方便“某一天第几名”的表格只显示当天的数据。
    参数：
        title —— 词条标题
        index —— build_snapshot_index 返回的对照表
    返回：字典 {日期字符串: "时刻 名次；时刻 名次"}，例如 {"2026-11-02": "04:15 #36；08:18 #36；15:18 #36"}。
    """
    result = {}
    for when, rank in (index.get(parser.normalize_key(title)) or []):
        key = when.strftime("%Y-%m-%d")
        text = "{} {}".format(when.strftime("%H:%M"), "置顶" if rank is None else "#" + str(rank))
        result.setdefault(key, []).append(text)
    return {key: "；".join(values) for key, values in result.items()}


def split_relevant(hits, case):
    """
    做什么：把“关键词命中”的词条分成两类：真属于这件事的、只是提到了人名的。
    参数：
        hits —— find_titles 的返回值 [(记录, 命中关键词)]
        case —— 事件配置（含 phrases：这件事的特征词，例如 亲了脖子/揩油/官宣分手）
    返回：(relevant, related_only, other)
        relevant     —— 真属于这件事（出现特征词，或同时命中 ≥2 个关键词）
        related_only —— 只是提到人名/泛词，跟这件事无关（单独列，不参与判定）
        other        —— 其余（目前恒为空，保留结构方便以后扩展）
    说明：这一步是为了不让“景甜一顿早餐吃了蒋欣两天的饭”这种同名不同事的词条
          把跨天数、词条数虚高，导致判定结论失真。
    """
    relevant = []
    related_only = []
    for record, matched in hits:
        has_phrase = any(phrase in record["title"] for phrase in case.get("phrases", []))
        if has_phrase or len(matched) >= 2:
            relevant.append((record, matched))
        else:
            related_only.append((record, matched))
    return relevant, related_only, []


def find_titles(pool, keywords):
    """
    做什么：从账本里捞出所有“标题包含任一关键词”的词条记录。
    参数：
        pool     —— CandidatePool
        keywords —— 关键词列表，例如 ["蒋欣","亲脖","突袭"]
    返回：列表，每项是 (记录, 命中的关键词列表)，按“最高名次好→差”排序。
    说明：用“包含”判断，宁可多列。命中的关键词会一起返回，方便判断是不是真相关。
    """
    hits = []
    for record in pool.records():
        matched = [word for word in keywords if word in record["title"]]
        if matched:
            hits.append((record, matched))
    hits.sort(key=lambda item: (
        item[0]["maxRank"] is None,
        item[0]["maxRank"] if item[0]["maxRank"] is not None else 999,
        -item[0]["appearances"],
    ))
    return hits


def judge(hits, report):
    """
    做什么：按第二阶段新口径，判定这批词条“够不够格”。
    参数：
        hits   —— find_titles 的返回值
        report —— load_rules 里的上报口径（含跨天数门槛、词条数门槛、名次门槛、冲突词）
    返回：字典 {
        "titles": 不同词条条数,
        "maxRank": 最好名次（没有名次为 None）,
        "days": 跨了几个不同日期,
        "dates": 哪些日期,
        "day_ok"/"count_ok"/"rank_ok"/"conflict_ok": 四条门槛是否满足,
        "pass": 四条是否同时满足,
        "conflictWords": 命中的冲突性信号词
    }
    说明：按最终门槛判四条：持续性（跨 ≥min_days 天，默认 3）、词条数 ≥3、
          最高名次 ≤10、含冲突性信号词；四条全中才算“够格”。
    """
    titles = [h[0] for h in hits]
    ranks = [r["maxRank"] for r in titles if r["maxRank"] is not None]
    max_rank = min(ranks) if ranks else None
    dates = sorted({d for r in titles for d in r.get("dates", [])})
    conflict_words = []
    for word in report["conflict_words"]:
        if word and any(word in r["title"] for r in titles):
            conflict_words.append(word)
    count_ok = len(titles) >= report["main_min_titles"]
    rank_ok = max_rank is not None and max_rank <= report["main_max_rank"]
    day_ok = len(dates) >= report["min_days"]
    conflict_ok = bool(conflict_words) or (not report["require_conflict"])
    return {
        "titles": len(titles),
        "maxRank": max_rank,
        "days": len(dates),
        "dates": dates,
        "count_ok": count_ok,
        "rank_ok": rank_ok,
        "day_ok": day_ok,
        "conflict_ok": conflict_ok,
        "pass": bool(count_ok and rank_ok and day_ok and conflict_ok),
        "conflictWords": conflict_words,
    }


def rank_history_text(record):
    """
    做什么：把一条词条“每次快照抓到的名次”拼成一行文字。
    参数：record —— 一条记录（含 rankHistory，形如 [["11-04 09:56", 9], ...]）
    返回：字符串，例如 "11-01 22:12 #9；11-02 00:12 #2"；没有记录返回“（无逐次记录）”。
    """
    history = record.get("rankHistory") or []
    parts = []
    for when, rank in history:
        parts.append("{} {}".format(when, "置顶" if rank is None else "#" + str(rank)))
    return "；".join(parts) if parts else "（无逐次记录）"


def write_md(path, start, end, days_rows, case_results, topic_hits, rules):
    """
    做什么：把核对结果写成 Markdown（逐条数据证据 + 判定）。
    参数：
        path         —— 输出文件路径
        start/end    —— 日期范围（datetime.date）
        days_rows    —— 每天一行 {date,status,snapshots,items,notes}（用来看快照稀不稀疏）
        case_results —— 每个事件的结果 {case, hits, verdict, focus_rows}
        topic_hits   —— “明星被越界接触”议题词命中的词条 [(记录, 命中词)]
        rules        —— 规则对象（用来算类型标签、中性提示）
    返回：无。
    """
    def hist(record):
        """
        做什么：优先用“原始快照文件里的逐次名次”（record["exact"]），没有再退回账本里的名次变化轨迹。
        参数：record —— 一条记录。
        返回：字符串，例如 "10-27 15:23 #22；10-27 22:02 #22"。
        """
        return record.get("exact") or rank_history_text(record)

    lines = []
    lines.append("# 事件热度核对：{} ~ {}".format(start.isoformat(), end.isoformat()))
    lines.append("")
    lines.append("> 本文件由 event_check.py 自动生成，数据全部来自微博热搜公开存档（GitHub justjavac 仓库），")
    lines.append("> 名次取自词条链接里的 band_rank 参数；置顶位没有名次，写作“置顶”。")
    lines.append("> **不做任何推算、不编造阅读量。** 存档里没出现过的，就写“存档未见”。")
    lines.append("")

    # ---------------- 快照覆盖 ----------------
    lines.append("## 一、快照覆盖情况（先看这里：快照越少，越可能漏抓）")
    lines.append("")
    lines.append("| 日期 | 快照数 | 快照时刻 | 当日词条数 | 状态 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for row in days_rows:
        times = "、".join(row.get("times", [])) if row.get("times") else "—"
        snap = "未知" if row.get("snapshots") is None else row.get("snapshots")
        lines.append("| {} | {} | {} | {} | {} |".format(
            row["date"], snap, times, row.get("items", "—"), row.get("status", "")))
    lines.append("")
    total_snap = sum(r.get("snapshots") or 0 for r in days_rows)
    lines.append("- 本次共 {} 天、合计 {} 次快照（平均每天 {:.1f} 次）。".format(
        len(days_rows), total_snap, total_snap / max(len(days_rows), 1)))
    lines.append("- 存档的“逐次快照”是靠 GitHub 提交记录还原的，不是每小时都有；"
                 "某个词条如果只在两次快照之间短暂上榜，就会被漏掉。")
    lines.append("")

    # ---------------- 逐个事件 ----------------
    lines.append("## 二、逐事件核对")
    lines.append("")
    for index, result in enumerate(case_results, start=1):
        case = result["case"]
        verdict = result["verdict"]
        lines.append("### 2.{}　{}".format(index, case["name"]))
        lines.append("")
        lines.append("检索关键词：{}".format("、".join(case["keywords"])))
        lines.append("")
        if not result["relevant"]:
            lines.append("**存档结果：没有抓到真正属于这件事的词条。**")
            lines.append("")
            lines.append("判定：不够格（跨 {} 天 / 词条 0 条 / 最高名次无）。".format(verdict["days"]))
            lines.append("")
        else:
            lines.append("| # | 词条原文 | 出现日期 | 每个快照时刻的名次 | 最高名次 | 跨天数 | 命中的关键词 | 类型标签 |")
            lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
            for i, (record, matched) in enumerate(result["relevant"], start=1):
                lines.append("| {} | {} | {} | {} | {} | {} | {} | {} |".format(
                    i,
                    record["title"].replace("|", "\\|"),
                    "、".join(record.get("dates", [])),
                    hist(record).replace("|", "\\|"),
                    "置顶" if record["maxRank"] is None else record["maxRank"],
                    record["days"],
                    "、".join(matched),
                    classify_type(record["title"], rules)))
            lines.append("")
            lines.append("**逐项判定（最终门槛：持续性 ≥{} 天 / 词条 ≥{} / 名次 ≤{} / 含冲突信号）**".format(
                rules["report"]["min_days"], rules["report"]["main_min_titles"],
                rules["report"]["main_max_rank"]))
            lines.append("")
            lines.append("| 指标 | 实际值 | 门槛 | 是否满足 |")
            lines.append("| --- | --- | --- | --- |")
            lines.append("| 持续性（跨几个不同日期） | {} 天（{}） | ≥ {} 天 | {} |".format(
                verdict["days"], "、".join(verdict["dates"]) or "无", rules["report"]["min_days"],
                "满足" if verdict["day_ok"] else "不满足"))
            lines.append("| 不同词条条数 | {} 条 | ≥ {} 条 | {} |".format(
                verdict["titles"], rules["report"]["main_min_titles"],
                "满足" if verdict["count_ok"] else "不满足"))
            lines.append("| 在榜前列（最高名次） | {} | ≤ {} | {} |".format(
                "无" if verdict["maxRank"] is None else verdict["maxRank"],
                rules["report"]["main_max_rank"],
                "满足" if verdict["rank_ok"] else "不满足"))
            lines.append("| 冲突性信号词 | {} | 至少命中 1 个 | {} |".format(
                "、".join(verdict["conflictWords"]) or "无",
                "满足" if verdict["conflict_ok"] else "不满足"))
            lines.append("")
            lines.append("**结论：{}**".format("够格（四条门槛全部满足）" if verdict["pass"]
                                              else "不够格（四条门槛未全部满足）"))
            lines.append("")

        # 只提到人名、与本事件无关的词条：单独列，不参与上面的判定
        if result["relatedOnly"]:
            lines.append("**仅提到人名、与本事件无关（不参与判定）**")
            lines.append("")
            lines.append("| 词条原文 | 出现日期 | 每个快照时刻的名次 | 命中的关键词 |")
            lines.append("| --- | --- | --- | --- |")
            for record, matched in result["relatedOnly"]:
                lines.append("| {} | {} | {} | {} |".format(
                    record["title"].replace("|", "\\|"),
                    "、".join(record.get("dates", [])),
                    hist(record).replace("|", "\\|"),
                    "、".join(matched)))
            lines.append("")

        # 重点日期的留痕核对
        if case["focus_dates"]:
            lines.append("**重点日期留痕核对**（{}）".format(case["focus_note"]))
            lines.append("")
            lines.append("| 重点日期 | 该日快照数 | 该日相关词条 | 该日名次 |")
            lines.append("| --- | --- | --- | --- |")
            for date_str in case["focus_dates"]:
                day_row = next((r for r in days_rows if r["date"] == date_str), None)
                snap_text = "—"
                if day_row:
                    snap_text = "缺失" if day_row.get("status") == "缺失" else str(
                        "未知" if day_row.get("snapshots") is None else day_row.get("snapshots"))
                day_hits = [(r, m) for r, m in result["relevant"]
                            if date_str in r.get("dates", [])]
                if day_hits:
                    titles = "；".join("{}（{}）".format(
                        r["title"], "置顶" if r["maxRank"] is None else "最高#" + str(r["maxRank"]))
                        for r, _ in day_hits)
                    ranks = "；".join((r.get("dayExact") or {}).get(date_str, "该日无快照记录")
                                     for r, _ in day_hits)
                else:
                    titles = "存档未见"
                    ranks = "—"
                lines.append("| {} | {} | {} | {} |".format(
                    date_str, snap_text, titles.replace("|", "\\|"),
                    ranks.replace("|", "\\|")))
            lines.append("")
    # ---------------- 议题扫描 ----------------
    lines.append("## 三、议题扫描：不带人名的“越界接触”类词条")
    lines.append("")
    lines.append("> 只看动作词（{}），不看人名。用来判断这个议题本身有没有在榜上出现、"
                 "哪几天出现。".format("、".join(TOPIC_WORDS)))
    lines.append("")
    if not topic_hits:
        lines.append("（本次存档里没有命中任何议题动作词）")
        lines.append("")
    else:
        lines.append("| # | 词条原文 | 出现日期 | 逐次快照名次 | 最高名次 | 跨天数 | 命中的词 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for i, (record, matched) in enumerate(topic_hits, start=1):
            lines.append("| {} | {} | {} | {} | {} | {} | {} |".format(
                i,
                record["title"].replace("|", "\\|"),
                "、".join(record.get("dates", [])),
                hist(record).replace("|", "\\|"),
                "置顶" if record["maxRank"] is None else record["maxRank"],
                record["days"], "、".join(matched)))
        lines.append("")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    """
    做什么：主流程——抓存档 → 按事件捞词条 → 判定 → 写 md → 控制台打印要点。
    参数：无（命令行参数由 parse_args 读取）。
    返回：无。
    """
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    args = parse_args()
    today = dt.datetime.now(BEIJING).date()
    start = dt.date.fromisoformat(args.start)
    end = dt.date.fromisoformat(args.end) if args.end else today
    if start > end:
        raise SystemExit("起始日期晚于结束日期，请检查 --start / --end")

    rules = load_rules(SCRIPT_DIR / "cluster_rules.json")
    cache_dir = Path(args.cache_dir)

    print("=" * 62)
    print("事件热度核对：{} ~ {}".format(start.isoformat(), end.isoformat()))
    print("=" * 62, flush=True)

    pool, days_rows = build_pool(start, end, cache_dir, args.refresh, args.verbose)

    # 用 day_table 补上“快照时刻”，让报告里能看到每天到底哪几个时刻抓过
    table = {row["date"]: row for row in pool.day_table()}
    for row in days_rows:
        info = table.get(row["date"], {})
        row["times"] = info.get("times", [])
        row["items"] = info.get("items", row.get("items", 0))
        row["snapshots"] = info.get("snapshots", row.get("snapshots"))

    # 读一遍原始快照文件，得到“每个快照时刻第几名”的完整对照表
    index = build_snapshot_index(cache_dir)

    case_results = []
    for case in CASES:
        if args.case and args.case not in case["name"] and args.case not in case["key"]:
            continue
        hits = find_titles(pool, case["keywords"])
        for record, _ in hits:
            record["exact"] = exact_rank_text(record["title"], index)
            record["dayExact"] = exact_by_date(record["title"], index)
        relevant, related_only, _ = split_relevant(hits, case)
        verdict = judge(relevant, rules["report"])   # 只用真相关的词条判定，避免同名不同事把数据撑虚
        case_results.append({
            "case": case, "relevant": relevant, "relatedOnly": related_only,
            "verdict": verdict,
        })

        print("-" * 62)
        print("【{}】真相关词条 {} 条；跨 {} 天（{}）；最高名次 {}；冲突信号：{}".format(
            case["name"], verdict["titles"], verdict["days"],
            "、".join(verdict["dates"]) or "无",
            "无" if verdict["maxRank"] is None else verdict["maxRank"],
            "、".join(verdict["conflictWords"]) or "无"))
        for record, matched in relevant:
            print("  · {}｜{}｜{}｜命中的词：{}".format(
                record["title"], "、".join(record.get("dates", [])),
                record["exact"], "、".join(matched)))
        for record, matched in related_only:
            print("  （仅提到人名，不算）{}｜{}".format(
                record["title"], "、".join(record.get("dates", []))))
        print("  判定：{}".format("够格" if verdict["pass"] else "不够格"))

    # 议题扫描：不带人名，只看“越界接触”这个议题本身
    topic_hits = find_titles(pool, TOPIC_WORDS)
    for record, _ in topic_hits:
        record["exact"] = exact_rank_text(record["title"], index)
    print("-" * 62)
    print("【议题扫描】不带人名的越界接触类词条 {} 条".format(len(topic_hits)))
    for record, matched in topic_hits:
        print("  · {}｜{}｜{}｜命中的词：{}".format(
            record["title"], "、".join(record.get("dates", [])),
            record["exact"], "、".join(matched)))

    out_path = Path(args.out) if args.out else (
        SCRIPT_DIR / "输出" / "事件核对_蒋欣刘涛_{}.md".format(end.strftime("%Y%m%d")))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_md(out_path, start, end, days_rows, case_results, topic_hits, rules)
    print("=" * 62)
    print("已写出：{}".format(out_path))


if __name__ == "__main__":
    main()
