#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
candidate_builder.py —— 把每天的词条汇总成“候选池”，并写出三种文件

这个文件是干什么的：
    1) 用一个“池子”把跨天、跨快照、跨数据源的同一个词条合并成一条；
    2) 记录最高名次、在榜天数、快照出现次数、首次/末次出现时间；
    3) 对每个词条做娱乐相关性初筛（娱乐词/破圈人物 → 保留；软领域 → 够热才留；硬排除 → 剔除）；
    4) 输出：
         输出/候选池_YYYYMMDD.js   —— 给面板用 <script src> 引入（window.MELON_CANDIDATES）
         输出/候选池_YYYYMMDD.md   —— 给人看的表格版 + 运行摘要
         输出/运行摘要_YYYYMMDD.txt —— 纯文本运行摘要（每天抓到几个快照，一眼看出缺哪几天）

怎么被调用：
    不单独运行，由 run_pipeline.py 导入使用。
"""

import json
import datetime as dt
from pathlib import Path

from entertainment_filter import classify_title, passes_soft_threshold
from hotsearch_parser import clean_title, normalize_key

LEVEL_TEXT = {"hit": "词库命中", "unknown": "待人工判定", "excluded": "已剔除",
              "domain": "软领域候选"}


class CandidatePool:
    """
    候选池（一个“账本”）。

    它记两样东西：
      self.items     —— 词条账本：key（去重指纹）→ 这条词条的全部统计信息
      self.day_stats —— 每天账本：日期 → 当天抓到几个快照、几个词条、数据源、备注
    """

    def __init__(self):
        """做什么：初始化一个空的候选池。参数：无。返回：无。"""
        self.items = {}
        self.day_stats = {}

    def start_day(self, date_str, source, snapshots, times, note=""):
        """
        做什么：为某一天登记“基础信息”（抓到几个快照、快照时刻分别是什么）。
        参数：
            date_str  —— 日期字符串，如 "2026-11-03"
            source    —— 数据源 key，如 "justjavac"
            snapshots —— 当天快照数量（int）；不知道就传 None
            times     —— 快照时间列表，每项是 datetime（北京时间）
            note      —— 备注（比如“该日无存档，已跳过”）
        返回：无（结果写在 self.day_stats 里）。
        """
        row = self.day_stats.setdefault(date_str, {
            "source": source,
            "snapshots": snapshots,
            "times": [],
            "keys": set(),
            "notes": [],
        })
        row["source"] = source
        if snapshots is not None:
            row["snapshots"] = snapshots
        row["times"] = list(times or [])
        if note:
            row["notes"].append(note)

    def observe(self, title, url, when, date_str, source, rank=None, hot=None,
                mode="history", approximate=False):
        """
        做什么：登记“某个词条在某个时刻出现在榜单上”这一次观察。
        参数：
            title    —— 词条标题（原始，函数内部会清洗和生成去重指纹）
            url      —— 词条链接（微博搜索链接）
            when     —— 观察时间（datetime，北京时间）
            date_str —— 这是哪一天的数据
            source   —— 来自哪个数据源（用来标出处/可信度）
            rank     —— 榜位名次（1 最好）；置顶位没有名次就传 None
            hot      —— 热度值（只有实时接口有，没有就传 None）
            mode     —— "history"：来自提交历史还原的快照，名次没变化就不重复计数；
                        "snapshot"：独立的一次快照（每日累计文件/备用源/实时接口），每次都计数
        返回：无（结果累加进 self.items）。
        说明：跨天跨源合并靠 normalize_key 生成的“指纹”，空格/#号差异不会拆成两条。
        """
        key = normalize_key(title)
        if not key:
            return
        display = clean_title(title)
        record = self.items.get(key)
        is_new = record is None
        if approximate:
            # 没有逐次快照的数据（比如备用源的每日累计文件），统计值只能算近似
            if record is not None:
                record["approx"] = True

        if is_new:
            record = {
                "key": key,
                "title": display,
                "url": url or "",
                "dates": set(),
                "sources": set(),
                "max_rank": None,
                "appearances": 0,
                "first_seen": when,
                "last_seen": when,
                "rank_history": [],
                "last_rank": None,
                "hot_max": None,
                # 只要有一条数据来自“没有逐次快照的累计文件”，就标记为近似
                "approx": approximate,
            }
            self.items[key] = record
        else:
            # 标题取更完整的那一个（有的源会把话题写成 "#话题#"）
            if len(display) > len(record["title"]):
                record["title"] = display
            if url:
                record["url"] = url

        record["dates"].add(date_str)
        record["sources"].add(source)
        if when < record["first_seen"]:
            record["first_seen"] = when
        if hot:
            record["hot_max"] = hot if record["hot_max"] is None else max(record["hot_max"], hot)
        if rank is not None:
            record["max_rank"] = rank if record["max_rank"] is None else min(record["max_rank"], rank)

        # 当天词条计数（跨快照去重）
        day = self.day_stats.setdefault(date_str, {
            "source": source, "snapshots": None, "times": [], "keys": set(), "notes": []
        })
        day["keys"].add(key)

        if mode == "snapshot":
            # 每一次独立快照都算一次“出现”
            record["appearances"] += 1
            record["last_seen"] = when if when > record["last_seen"] else record["last_seen"]
            record["rank_history"].append([_fmt(when), rank])
            record["last_rank"] = rank
        else:
            # history 模式：名次没有变化，说明很可能一直挂在榜上但被抓到的信息没更新，
            # 为了避免重复计数，只在“首次出现 / 名次变化”时记一次
            if is_new or record["last_rank"] != rank:
                record["appearances"] += 1
                record["last_seen"] = when
                record["rank_history"].append([_fmt(when), rank])
                record["last_rank"] = rank

    def records(self):
        """
        做什么：把账本整理成“导出用的记录列表”，并排好顺序。
        参数：无。
        返回：列表，每项是字典（字段已改成面板友好的驼峰命名），排序规则：
              最高名次靠前（没有名次的排最后）→ 在榜天数多→ 出现次数多。
        """
        result = []
        for record in self.items.values():
            result.append({
                "key": record["key"],
                "title": record["title"],
                "url": record["url"],
                "maxRank": record["max_rank"],
                "days": len(record["dates"]),
                "appearances": record["appearances"],
                "firstSeen": _fmt(record["first_seen"]),
                "lastSeen": _fmt(record["last_seen"]),
                "sources": sorted(record["sources"]),
                "hotMax": record["hot_max"],
                "rankHistory": record["rank_history"],
                "approx": record["approx"],
                "dates": sorted(record["dates"]),
            })
        result.sort(key=lambda r: (
            r["maxRank"] is None,
            r["maxRank"] if r["maxRank"] is not None else 999,
            -r["days"],
            -r["appearances"],
            r["title"],
        ))
        return result

    def day_table(self):
        """
        做什么：整理“每天抓到多少快照/多少词条”的表格数据，供运行摘要使用。
        参数：无。
        返回：列表（按日期升序），每项 {date, source, snapshots, times, items, notes,
              status, samples, firstTime, lastTime, spanHours, representative, coverage}
        说明：按“当日代表快照取当天最晚一次”的规则额外算出：
              - representative：当天最后一次采样的时刻（即代表快照时刻）
              - spanHours：当天首末两次采样的时间跨度（小时），不是全天覆盖时长
              - coverage：人话说明，明确标出“几次采样、跨度多少”，
                只有 1 次采样时直接写明“不代表全天”，避免把半天数据当全天。
        """
        rows = []
        for date_str in sorted(self.day_stats):
            row = self.day_stats[date_str]
            snapshots = row["snapshots"]
            times = sorted(row["times"])
            first = times[0] if times else None
            last = times[-1] if times else None
            span_h = round((last - first).total_seconds() / 3600, 1) if first and last else 0.0
            rep = last.strftime("%H:%M") if last else "—"

            if snapshots is None:
                status = "未知（未取到快照记录）"
                coverage = "未取到快照记录，无法判断覆盖时长"
            elif snapshots <= 0:
                status = "缺失"
                coverage = "无快照"
            elif snapshots == 1:
                # 用户规则：至少要两次独立采样；只有一次时必须如实标注
                status = "单次采样"
                coverage = "仅 {} 一次采样，只代表这一个时点、不代表全天".format(rep)
            elif snapshots <= 2:
                status = "稀疏"
                coverage = "{}–{}（跨度 {:.1f} 小时，{} 次采样，代表快照取最晚 {}）".format(
                    first.strftime("%H:%M"), rep, span_h, snapshots, rep)
            else:
                status = "正常"
                coverage = "{}–{}（跨度 {:.1f} 小时，{} 次采样，代表快照取最晚 {}）".format(
                    first.strftime("%H:%M"), rep, span_h, snapshots, rep)

            rows.append({
                "date": date_str,
                "source": row["source"],
                "snapshots": snapshots,
                "times": [t.strftime("%H:%M") for t in row["times"]],
                "items": len(row["keys"]),
                "notes": row["notes"],
                "status": status,
                "samples": snapshots,
                "firstTime": first.strftime("%H:%M") if first else "—",
                "lastTime": rep,
                "spanHours": span_h,
                "representative": rep,
                "coverage": coverage,
            })
        return rows


def _fmt(moment):
    """
    做什么：把 datetime 格式化成 "YYYY-MM-DD HH:MM"，没时间就返回 "—"。
    参数：moment —— datetime 或 None。
    返回：字符串。
    """
    if moment is None:
        return "—"
    return moment.strftime("%Y-%m-%d %H:%M")


def _md_cell(text):
    """
    做什么：把可能破坏 Markdown 表格的字符（竖线、换行）替换掉。
    参数：text —— 任意文本。
    返回：可以直接放进表格单元格的字符串。
    """
    return str(text).replace("|", "｜").replace("\n", " ")


def _write_js(path, meta, candidates):
    """
    做什么：写出面板可以直接 <script src> 引入的 js 文件。
    参数：
        path       —— 输出文件路径（Path）
        meta       —— 运行信息（日期段、快照覆盖情况等）
        candidates —— 候选词条列表
    返回：无。
    说明：用 window.MELON_CANDIDATES 的原因：file:// 下用 fetch 读 json 会被 CORS 拦，
          而 <script src> 不受限制。
    """
    lines = [
        "// ============================================================",
        "// 吃瓜复盘面板 · 第一阶段候选池（自动生成，请勿手改）",
        "// 生成时间：{}".format(meta["generatedAt"]),
        "// 覆盖日期：{} ~ {}".format(meta["range"]["start"], meta["range"]["end"]),
        "// 生成脚本：瓜田工具/run_pipeline.py",
        "// 说明：这里只完成“把可能的热搜词条捞出来”，没有做选瓜门槛判定，需人工复核。",
        "// ============================================================",
        "window.MELON_META = {};".format(json.dumps(meta, ensure_ascii=False, indent=2)),
        "window.MELON_CANDIDATES = {};".format(
            json.dumps(candidates, ensure_ascii=False, indent=2)),
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def _write_md(path, meta, candidates, excluded, stats):
    """
    做什么：写出人可读的 Markdown：运行摘要 + 候选表格 + 被剔除清单 + 已知局限。
    参数：
        path       —— 输出路径
        meta       —— 运行信息
        candidates —— 保留的候选（含命中信息和判定等级）
        excluded   —— 被剔除的词条（仅标题，用于核对有没有错杀）
        stats      —— 汇总数字
    返回：无。
    """
    out = []
    out.append("# 吃瓜复盘面板 · 第一阶段候选池（{}）".format(meta["dateTag"]))
    out.append("")
    out.append("> 自动生成，生成时间：{}（北京时间）".format(meta["generatedAt"]))
    out.append("> 覆盖日期：{} ~ {}".format(meta["range"]["start"], meta["range"]["end"]))
    out.append("> 说明：本表只完成“捞出可能的热搜词条”，**没有**做选瓜门槛判定（实锤/量化热度/排除项），需人工复核。")
    out.append("")

    # ---------------- 运行摘要 ----------------
    out.append("## 一、运行摘要")
    out.append("")
    out.append("| 日期 | 数据源 | 抓到的快照数 | 快照时刻 | 当日去重词条 | 覆盖状态 | 采样覆盖说明 |")
    out.append("| --- | --- | --- | --- | --- | --- | --- |")
    for row in meta["dayTable"]:
        out.append("| {} | {} | {} | {} | {} | {} | {} |".format(
            row["date"],
            row["source"],
            "未知" if row["snapshots"] is None else row["snapshots"],
            "、".join(row["times"]) if row["times"] else "—",
            row["items"],
            row["status"],
            row.get("coverage", "—"),
        ))
    out.append("")
    out.append("- 去重后总词条：**{}** 条".format(stats["total"]))
    out.append("- 筛后候选：**{}** 条（词库命中 {} 条，软领域 {} 条，待人工判定 {} 条）".format(
        stats["kept"], stats["hit"], stats["domain"], stats["unknown"]))
    out.append("- 被排除词剔除：**{}** 条（清单见文末，便于核对是否错杀）".format(stats["excluded"]))
    out.append("")

    sparse_days = [r["date"] for r in meta["dayTable"]
                   if r["status"] in ("稀疏", "单次采样", "缺失", "未知（未取到快照记录）")]
    if sparse_days:
        out.append("> **快照稀疏提醒**：{} 的快照覆盖不足（有的日期只有 2 次甚至 1 次采样，"
                   "代表快照只能取当天最晚那一次）。这些日期的“在榜天数/出现次数”会偏低，"
                   "不能当作完整榜单使用；具体覆盖时长见上表最后一列。".format("、".join(sparse_days)))
        out.append("")

    # ---------------- 候选表格 ----------------
    out.append("## 二、候选词条")
    out.append("")
    out.append("| # | 词条 | 最高名次 | 在榜天数 | 快照出现次数 | 首次出现 | 末次出现 | 判定 | 出处 |")
    out.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for index, item in enumerate(candidates, start=1):
        rank = "—" if item["maxRank"] is None else str(item["maxRank"])
        level = LEVEL_TEXT[item["matchLevel"]]
        if item["matchLevel"] == "domain" and item.get("domains"):
            level = "软领域候选（{}）".format("、".join(item["domains"]))
        note = ""
        if item["approx"]:
            note = "（名次/次数为近似）"
        out.append("| {} | {} | {} | {} | {}{} | {} | {} | {} | {} |".format(
            index,
            _md_cell(item["title"]),
            rank,
            item["days"],
            item["appearances"],
            note,
            item["firstSeen"],
            item["lastSeen"],
            level,
            "[微博]({})".format(item["url"]) if item["url"] else "—",
        ))
    out.append("")
    out.append("> 名词说明：**最高名次**=历次快照里看到过的最好名次；**快照出现次数**=有记录的观察次数"
               "（名次长期不变时可能偏低，属保守估计）；**在榜天数**=该词条出现在几天里。")
    out.append("> 词库命中原因（前 5 个词）：见下方“命中词”一栏。")

    # 命中词明细（放进一个小表，避免主表太宽）
    out.append("")
    out.append("### 命中词明细（为什么保留）")
    out.append("")
    out.append("| 词条 | 命中词 | 同时命中的排除词 |")
    out.append("| --- | --- | --- |")
    for item in candidates:
        if item["matchLevel"] == "hit":
            out.append("| {} | {} | {} |".format(
                _md_cell(item["title"]),
                _md_cell("、".join(item["matchedTerms"]) or "—"),
                _md_cell("、".join(item["excludedBy"]) or "—"),
            ))
    out.append("")

    # ---------------- 被剔除清单 ----------------
    out.append("## 三、被排除词剔除的词条（供核对，防止错杀）")
    out.append("")
    if excluded:
        for item in excluded:
            out.append("- {}　（命中：{}）".format(
                _md_cell(item["title"]),
                "、".join(item["excludedBy"]) or item.get("excludeReason", "—")))
    else:
        out.append("（本次没有被剔除的词条）")
    out.append("")

    # ---------------- 已知局限 ----------------
    out.append("## 四、已知局限")
    out.append("")
    for note in meta["notes"]:
        out.append("- " + note)
    out.append("")

    path.write_text("\n".join(out), encoding="utf-8")


def _write_summary_txt(path, meta, stats):
    """
    做什么：写出纯文本运行摘要（方便直接 cat / 贴到聊天里）。
    参数：path —— 输出路径；meta —— 运行信息；stats —— 汇总数字。
    返回：无。
    """
    lines = [
        "吃瓜复盘面板 · 第一阶段运行摘要",
        "生成时间：{}（北京时间）".format(meta["generatedAt"]),
        "覆盖日期：{} ~ {}".format(meta["range"]["start"], meta["range"]["end"]),
        "",
        "每天抓到的快照数（快照少 = 可能漏词条）：",
    ]
    for row in meta["dayTable"]:
        lines.append("  {}  快照 {}  时刻 {}  当日词条 {}  状态 {}  覆盖 {}".format(
            row["date"],
            "未知" if row["snapshots"] is None else row["snapshots"],
            "、".join(row["times"]) if row["times"] else "—",
            row["items"],
            row["status"],
            row.get("coverage", "—"),
        ))
    lines.extend([
        "",
        "去重后总词条：{}".format(stats["total"]),
        "筛后候选：{}（词库命中 {}，软领域 {}，待人工判定 {}）".format(
            stats["kept"], stats["hit"], stats["domain"], stats["unknown"]),
        "被剔除：{}".format(stats["excluded"]),
        "",
        "备注：",
    ])
    for note in meta["notes"]:
        lines.append("  - " + note)
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def build_outputs(pool, lexicon, meta, out_dir, date_tag, only_hit=False):
    """
    做什么：对池子里的词条做娱乐初筛，并一次写出 js / md / txt 三个文件。
    参数：
        pool      —— CandidatePool 对象
        lexicon   —— load_lexicon() 返回的词典
        meta      —— 运行信息字典（含 dateTag / generatedAt / range / dayTable / notes）
        out_dir   —— 输出目录（Path）
        date_tag  —— 文件名里的日期，如 "20261104"
        only_hit  —— True 表示只把“词库命中”的写进候选池（默认 False，待判定的也留）
    返回：字典，含统计数字 {total, kept, hit, unknown, excluded, files}
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    records = pool.records()

    kept = []
    excluded = []
    for record in records:
        verdict = classify_title(record["title"], lexicon)
        record["level"] = verdict["level"]
        record["matched"] = verdict["matched"]
        record["excludedBy"] = verdict["excluded_by"]
        record["domains"] = verdict.get("soft_domain", [])
        # 软领域（体育/财经/科技/社科）不再直接剔除，但要够热才留下；
        # 不够热的仍按“已剔除”处理，并写清原因，方便核对有没有错杀。
        if verdict["level"] == "domain" and not passes_soft_threshold(record, lexicon):
            record["excludeReason"] = "软领域（{}）但热度不足：最高名次 {}、在榜 {} 天".format(
                "、".join(record["domains"]) or "—",
                record["maxRank"] if record["maxRank"] is not None else "—",
                record["days"])
            excluded.append(record)
            continue
        if verdict["level"] == "excluded":
            record["excludeReason"] = "命中硬排除词（时政/灾害/种族宗教等）"
            excluded.append(record)
        else:
            if only_hit and verdict["level"] != "hit":
                continue
            kept.append(record)

    # 候选排序：词库命中的排前面，其次软领域，再待人工判定，然后按最高名次
    kept.sort(key=lambda r: (
        {"hit": 0, "domain": 1}.get(r["level"], 2),
        r["maxRank"] is None,
        r["maxRank"] if r["maxRank"] is not None else 999,
        -r["days"],
        -r["appearances"],
        r["title"],
    ))

    stats = {
        "total": len(records),
        "kept": len(kept),
        "hit": sum(1 for r in kept if r["level"] == "hit"),
        "domain": sum(1 for r in kept if r["level"] == "domain"),
        "unknown": sum(1 for r in kept if r["level"] == "unknown"),
        "excluded": len(excluded),
        "files": [],
    }

    # 面板用的字段（去掉内部字段，补上序号）
    candidates = []
    for index, record in enumerate(kept, start=1):
        candidates.append({
            "id": index,
            "title": record["title"],
            "maxRank": record["maxRank"],
            "days": record["days"],
            "appearances": record["appearances"],
            "firstSeen": record["firstSeen"],
            "lastSeen": record["lastSeen"],
            "sources": record["sources"],
            "url": record["url"],
            "matchLevel": record["level"],
            "matchedTerms": record["matched"],
            "excludedBy": record["excludedBy"],
            "domains": record.get("domains", []),
            "hotMax": record["hotMax"],
            "rankHistory": record["rankHistory"],
            "approx": record["approx"],
        })

    today = date_tag
    js_path = out_dir / "候选池_{}.js".format(today)
    md_path = out_dir / "候选池_{}.md".format(today)
    txt_path = out_dir / "运行摘要_{}.txt".format(today)

    meta_full = dict(meta)
    meta_full["candidateCount"] = len(candidates)
    meta_full["stats"] = stats
    _write_js(js_path, meta_full, candidates)
    _write_md(md_path, meta_full, candidates, excluded, stats)
    _write_summary_txt(txt_path, meta_full, stats)

    stats["files"] = [str(js_path), str(md_path), str(txt_path)]
    return stats
