#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
run_pipeline.py —— 第一阶段主入口：抓微博热搜存档 → 合并去重 → 娱乐初筛 → 输出候选池

这个文件是干什么的：
    按你指定的日期范围，逐日去 GitHub 拉微博热搜存档；
    再用提交记录还原“这一天被抓了几次、每次大概什么时间”；
    然后合并同一词条、算最高名次/在榜天数/出现次数/首末时间；
    最后按娱乐词库做初筛，输出 3 个文件到 输出/ 目录：
        候选池_YYYYMMDD.js     （给面板 <script src> 用）
        候选池_YYYYMMDD.md     （给人看的表格 + 运行摘要）
        运行摘要_YYYYMMDD.txt   （纯文本摘要，重点看每天抓到几个快照）
    另外默认还会跑第二阶段（event_cluster.py），多输出 2 个文件：
        候选簇_YYYYMMDD.md     （按明确实体聚成的簇 + 主档/资讯宣传区/次档/剔除区 + 红线打标 + 类型标签）
        候选簇_YYYYMMDD.js     （给面板 <script src> 用：window.MELON_CLUSTERS）

怎么运行（在 PowerShell 里，工作目录先切到脚本所在目录）：
    cd 瓜田工具

    # 最常用：回抓最近 7 天（截至昨天 24:00，D-6 ~ D），只把新增入库
    python run_pipeline.py --days 7

    # 指定起止日期（老用法不变）
    python run_pipeline.py --start 2026-10-25 --end 2026-11-04

    # 想连今天一起抓（才会补 60s 实时快照）
    python run_pipeline.py --days 7 --end 今天日期

    # 只看“词库命中”的（不输出待人工判定的词条）
    python run_pipeline.py --days 7 --only-hit

    # 不想消耗 GitHub API 查询提交记录（速度快、但拿不到首末时间和出现次数）
    python run_pipeline.py --days 7 --no-history

    # 额外合并备用源 iiecho 的词条（覆盖面更广，但混入近似统计）
    python run_pipeline.py --days 7 --extra iiecho

    # 忽略本地缓存强制重下（当天数据默认就会强制刷新）
    python run_pipeline.py --days 7 --refresh

    # 看看有哪些数据源可用
    python run_pipeline.py --list-sources

会输出到哪里：
    输出/候选池_<结束日期>.js
    输出/候选池_<结束日期>.md
    输出/运行摘要_<结束日期>.txt
    缓存/ 目录存下载过的原始文件（下次运行不用重复下载，也不会多消耗 GitHub API 次数）
"""

import argparse
import datetime as dt
import json
import sys
import traceback
from pathlib import Path

import weibo_sources as src
import hotsearch_parser as parser
from candidate_builder import CandidatePool, build_outputs, classify_title
from entertainment_filter import load_lexicon
from hotsearch_parser import normalize_key

BEIJING = dt.timezone(dt.timedelta(hours=8))
SCRIPT_DIR = Path(__file__).resolve().parent


def parse_args():
    """
    做什么：解析命令行参数（就是 python run_pipeline.py 后面跟的那些开关）。
    参数：无（直接读 sys.argv）。
    返回：argparse.Namespace 对象，里面每个字段对应一个开关。
    """
    arg = argparse.ArgumentParser(
        description="微博热搜存档 → 娱乐候选池（第一阶段：只捞词条，不做选瓜判定）",
    )
    arg.add_argument("--days", type=int, default=7,
                     help="回抓最近 N 天（截至昨天 24:00，D-6 ~ D），默认 7")
    arg.add_argument("--start", type=str, default=None,
                     help="起始日期，格式 YYYY-MM-DD（和 --days 二选一）")
    arg.add_argument("--end", type=str, default=None,
                     help="结束日期，格式 YYYY-MM-DD（默认昨天，即数据只取到前一天 24:00）")
    arg.add_argument("--source", type=str, default="justjavac",
                     help="主数据源 key，默认 justjavac")
    arg.add_argument("--fallback", type=str, default="iiecho",
                     help="主源某天缺失时的备用源，多个用逗号分隔，默认 iiecho")
    arg.add_argument("--extra", type=str, default="",
                     help="额外合并的数据源，多个用逗号分隔（默认不合并，如 iiecho）")
    arg.add_argument("--no-history", action="store_true",
                     help="不查提交记录（拿不到逐次快照，首末时间/出现次数会变成近似值）")
    arg.add_argument("--no-live", action="store_true",
                     help="不抓今天的实时热搜快照（默认会抓一次补充）")
    arg.add_argument("--refresh", action="store_true",
                     help="忽略本地缓存，强制重新下载")
    arg.add_argument("--only-hit", action="store_true",
                     help="只输出词库命中的词条，不输出待人工判定的")
    arg.add_argument("--out-dir", type=str, default=str(SCRIPT_DIR / "输出"),
                     help="输出目录，默认是脚本旁边的 输出/")
    arg.add_argument("--cache-dir", type=str, default=str(SCRIPT_DIR / "缓存"),
                     help="缓存目录，默认是脚本旁边的 缓存/")
    arg.add_argument("--lexicon", type=str, default=str(SCRIPT_DIR / "lexicon_娱乐词库.json"),
                     help="娱乐词库文件路径")
    arg.add_argument("--no-clusters", action="store_true",
                     help="不生成第二阶段的“候选簇”（默认会生成）")
    arg.add_argument("--cluster-rules", type=str,
                     default=str(SCRIPT_DIR / "cluster_rules.json"),
                     help="第二阶段规则文件（聚类黑名单/打标词/类型标签词）路径")
    arg.add_argument("--list-sources", action="store_true", help="列出数据源后退出")
    arg.add_argument("--verbose", action="store_true", help="打印每个快照的处理细节")
    return arg.parse_args()


def resolve_dates(args):
    """
    做什么：根据 --days 或 --start/--end 算出要抓的日期列表。
    参数：args —— parse_args() 的结果。
    返回：按时间升序的 datetime.date 列表。
    说明：--start/--end 优先级更高；都不给就默认“回抓最近 --days 天，截至昨天 24:00”
          （按用户口径，抓取只取到前一天 24 时，不追求实时）。
    """
    today = dt.datetime.now(BEIJING).date()
    if args.start:
        start = dt.date.fromisoformat(args.start)
        end = dt.date.fromisoformat(args.end) if args.end else today
    else:
        # 默认终点＝昨天（今天的数据还没过完，不纳入统计）
        default_end = today - dt.timedelta(days=1)
        end = dt.date.fromisoformat(args.end) if args.end else default_end
        start = end - dt.timedelta(days=max(args.days, 1) - 1)
    if start > end:
        raise SystemExit("起始日期晚于结束日期，请检查 --start / --end")
    days = []
    cursor = start
    while cursor <= end:
        days.append(cursor)
        cursor += dt.timedelta(days=1)
    return days


def end_of_day(date):
    """
    做什么：给“只有每日累计文件、没有精确时刻”的数据，约定一个当天结束时间（23:59）。
    参数：date —— datetime.date。
    返回：带北京时区的 datetime。
    """
    return dt.datetime.combine(date, dt.time(23, 59), tzinfo=BEIJING)


def add_note(pool, date_str, text):
    """
    做什么：往某一天的备注里追加一条说明（会出现在运行摘要和 Markdown 里）。
    参数：pool —— CandidatePool；date_str —— 日期字符串；text —— 说明文字。
    返回：无。
    """
    row = pool.day_stats.setdefault(date_str, {
        "source": "未知", "snapshots": None, "times": [], "keys": set(), "notes": []
    })
    row["notes"].append(text)


def load_ledger(out_dir):
    """
    做什么：读取“入库台账”（记录哪些候选词条已经入过库，用于区分新增/既有）。
    参数：out_dir —— 输出目录（Path）。
    返回：(ledger, existed, writable)
        ledger   —— 字典，结构 {"items": {去重指纹: {...}}, "updatedAt": ...}
        existed  —— 本次运行前台账是否已存在（首次运行 False，此时全部算新增）
        writable —— 台账是否可安全回写（文件损坏时返回 False，避免覆盖坏文件）
    """
    path = Path(out_dir) / "入库台账.json"
    if not path.exists():
        return {"items": {}}, False, True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data.get("items"), dict):
            raise ValueError("items 字段不是对象")
        return data, True, True
    except Exception as exc:
        print("  ! 入库台账读取失败（{}），本次按首次运行处理，且不回写台账".format(exc), flush=True)
        return {"items": {}}, False, False


def split_new_and_existing(pool, lexicon, ledger):
    """
    做什么：把本次跑的候选词条分成“新增”和“既有”两组。
    参数：
        pool    —— CandidatePool（本次回抓窗口的词条账本）
        lexicon —— 娱乐词库
        ledger  —— 入库台账
    返回：(new_items, old_items)，每项是精简后的字典，按最高名次排序。
    说明：只统计未被排除的词条；判断依据是去重指纹是否已存在于台账。
    """
    new_items, old_items = [], []
    for record in pool.records():
        verdict = classify_title(record["title"], lexicon)
        if verdict["level"] == "excluded":
            continue
        row = {
            "key": record["key"],
            "title": record["title"],
            "maxRank": record["maxRank"],
            "days": record["days"],
            "appearances": record["appearances"],
            "firstSeen": record["firstSeen"],
            "level": verdict["level"],
            "url": record["url"],
        }
        if record["key"] in ledger["items"]:
            old_items.append(row)
        else:
            new_items.append(row)

    def sort_key(r):
        """新增/既有清单统一排序：词库命中优先、名次靠前优先。"""
        return (0 if r["level"] == "hit" else 1,
                r["maxRank"] is None,
                r["maxRank"] if r["maxRank"] is not None else 999,
                -r["days"],
                r["title"])

    new_items.sort(key=sort_key)
    old_items.sort(key=sort_key)
    return new_items, old_items


def update_ledger(ledger, new_items, meta):
    """
    做什么：把本次的“新增”词条追加进台账（既有词条不重复登记，遵守“只把新增入库”）。
    参数：ledger —— 台账字典；new_items —— 新增清单；meta —— 本次运行信息。
    返回：无（就地修改 ledger）。
    """
    now = meta["generatedAt"]
    for row in new_items:
        ledger["items"][row["key"]] = {
            "title": row["title"],
            "maxRank": row["maxRank"],
            "days": row["days"],
            "firstSeen": row["firstSeen"],
            "level": row["level"],
            "firstIngested": now,
        }
    ledger["updatedAt"] = now
    ledger["lastRange"] = meta["range"]


def write_ledger(out_dir, ledger):
    """
    做什么：把台账安全地写回磁盘（先写临时文件再改名，避免写一半坏掉）。
    参数：out_dir —— 输出目录；ledger —— 台账字典。
    返回：写入的文件路径。
    """
    path = Path(out_dir) / "入库台账.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return path


def write_compare_report(out_dir, date_tag, meta, new_items, old_items, ledger_existed, ledger_size):
    """
    做什么：写一份“新增 vs 既有”对照报告，方便一眼看出这次真正的新东西。
    参数：
        out_dir       —— 输出目录
        date_tag      —— 文件名日期，如 20261104
        meta          —— 本次运行信息
        new_items     —— 新增清单
        old_items     —— 既有清单
        ledger_existed—— 运行前台账是否存在
        ledger_size   —— 运行前台账里已有多少条
    返回：报告文件路径。
    """
    lines = [
        "吃瓜复盘面板 · 新增/既有对照（{}）".format(meta["generatedAt"]),
        "回抓窗口：{} ~ {}（{} 天，终点＝昨天 24:00）".format(
            meta["range"]["start"], meta["range"]["end"],
            len(meta["dayTable"])),
        "入库台账：{}".format(
            "已有 {} 条".format(ledger_size) if ledger_existed
            else "首次建立（本次全部按新增登记，从下一次起才有真正的“既有”参照）"),
        "",
        "本次候选 {} 条：新增 {} 条，既有 {} 条".format(
            len(new_items) + len(old_items), len(new_items), len(old_items)),
        "",
        "—— 新增入库（{} 条）——".format(len(new_items)),
    ]
    if not new_items:
        lines.append("（本次没有新增）")
    for i, row in enumerate(new_items, start=1):
        lines.append("{}. {}｜最高名次 {}｜在榜 {} 天｜{}｜首次 {}".format(
            i, row["title"],
            "—" if row["maxRank"] is None else row["maxRank"],
            row["days"],
            "词库命中" if row["level"] == "hit" else "待人工判定",
            row["firstSeen"]))
    lines.extend(["", "—— 既有（{} 条，只列标题）——".format(len(old_items))])
    if not old_items:
        lines.append("（无）")
    else:
        lines.append("；".join(row["title"] for row in old_items))
    path = Path(out_dir) / "新增对比_{}.txt".format(date_tag)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def process_day(session, date, args, pool):
    """
    做什么：处理“一天”的完整流程（下载 → 解析 → 还原快照 → 登记词条）。
    参数：
        session —— requests 会话
        date    —— 要处理的 datetime.date
        args    —— 命令行参数
        pool    —— CandidatePool 候选池
    返回：字典 {date, status, source, snapshots, items, via, notes}，用于最后汇总。
    说明：任何一天出错都不会让整个程序崩掉，只会记录原因并继续处理下一天。
    """
    date_str = date.isoformat()
    today = dt.datetime.now(BEIJING).date()
    refresh = args.refresh or (date == today)

    # ---------- 1. 下载主源（失败就按 --fallback 依次回退） ----------
    text = None
    used_key = None
    via = ""
    problems = []
    fallback_keys = [k.strip() for k in args.fallback.split(",") if k.strip()]
    candidates_keys = [args.source] + [k for k in fallback_keys if k != args.source]

    for key in candidates_keys:
        if key not in src.PROVIDERS:
            problems.append("未知数据源：{}".format(key))
            continue
        try:
            data = src.fetch_daily(session, key, date, args.cache_dir, refresh=refresh)
            text, used_key, via = data["text"], key, data["via"]
            if key != args.source:
                problems.append("主源 {} 的 {} 无可用存档，已回退到 {}".format(
                    args.source, date_str, key))
            break
        except src.SourceNotFound:
            problems.append("{}：{} 没有存档文件".format(key, date_str))
        except src.SourceError as exc:
            problems.append("{}：下载失败（{}）".format(key, exc))

    if text is None:
        pool.start_day(date_str, args.source, 0, [], note="该日无存档，已跳过：" + "；".join(problems))
        print("  [跳过] {} 无存档（{}）".format(date_str, "；".join(problems)), flush=True)
        return {"date": date_str, "status": "缺失", "source": args.source,
                "snapshots": 0, "items": 0, "via": "", "notes": problems}

    # ---------- 2. 解析文件 ----------
    fmt = src.PROVIDERS[used_key]["format"]
    parsed = parser.parse_archive(text, fmt)
    items = parsed["items"]
    if parsed["date_hint"] and parsed["date_hint"] != date_str:
        problems.append("文件头日期是 {}，与请求日期 {} 不一致".format(
            parsed["date_hint"], date_str))
    if not items:
        pool.start_day(date_str, used_key, 0, [], note="文件解析后没有词条，已跳过")
        print("  [跳过] {} 文件里没有解析到词条".format(date_str), flush=True)
        return {"date": date_str, "status": "缺失", "source": used_key,
                "snapshots": 0, "items": 0, "via": via, "notes": problems}

    if parsed["declared_count"] and parsed["declared_count"] != len(items):
        problems.append("文件自称共 {} 条，实际解析出 {} 条".format(
            parsed["declared_count"], len(items)))

    # ---------- 3. 查提交记录，还原逐次快照 ----------
    use_history = (not args.no_history) and src.PROVIDERS[used_key]["supports_history"]
    commits = None
    covered = set()
    if use_history:
        try:
            commits = src.list_commits(session, used_key, date, args.cache_dir, refresh=refresh)
        except src.RateLimitHit as exc:
            problems.append("快照历史不可用：{}".format(exc))
            commits = None
        except (src.SourceNotFound, src.SourceError) as exc:
            problems.append("快照历史查询失败：{}".format(exc))
            commits = None

    if commits:
        pool.start_day(date_str, used_key, len(commits), [c["time"] for c in commits])
        failed_versions = 0
        for commit in commits:
            if args.verbose:
                print("      快照 {}…".format(commit["time"].strftime("%H:%M")), flush=True)
            try:
                version_text = src.fetch_at_sha(session, used_key, date, commit["sha"],
                                                args.cache_dir)
            except src.SourceError as exc:
                failed_versions += 1
                problems.append("提交 {} 的文件下载失败：{}".format(commit["sha"][:8], exc))
                continue
            version = parser.parse_archive(version_text, fmt)
            for item in version["items"]:
                pool.observe(item["title"], item["url"], commit["time"], date_str,
                             used_key, rank=item["rank"], mode="history")
                covered.add(normalize_key(item["title"]))
        if failed_versions:
            problems.append("有 {} 个快照版本下载失败，已用当日累计文件补漏".format(failed_versions))
    else:
        # 没有提交记录：只能用“当日累计文件”，此时时间/次数都是近似值
        pool.start_day(date_str, used_key, None, [],
                       note="未取得逐次快照记录，只有每日累计文件（统计值为近似）")
        when = parsed["last_update"] or end_of_day(date)
        for item in items:
            pool.observe(item["title"], item["url"], when, date_str, used_key,
                         rank=item["rank"], mode="snapshot", approximate=True)

    # ---------- 4. 补漏：累计文件里有、但快照历史没覆盖到的词条 ----------
    if commits:
        supplement = 0
        when = parsed["last_update"] or end_of_day(date)
        for item in items:
            key = normalize_key(item["title"])
            if key in covered:
                continue
            pool.observe(item["title"], item["url"], when, date_str, used_key,
                         rank=item["rank"], mode="snapshot", approximate=True)
            supplement += 1
        if supplement:
            problems.append("有 {} 条词条只在累计文件里出现，按近似处理".format(supplement))

    # ---------- 5. 额外合并的备用源 ----------
    for key in [k.strip() for k in args.extra.split(",") if k.strip()]:
        if key == used_key:
            continue
        if key not in src.PROVIDERS:
            problems.append("未知数据源：{}".format(key))
            continue
        try:
            extra = src.fetch_daily(session, key, date, args.cache_dir, refresh=refresh)
        except (src.SourceNotFound, src.SourceError) as exc:
            problems.append("额外源 {} 未取到：{}".format(key, exc))
            continue
        extra_parsed = parser.parse_archive(extra["text"], src.PROVIDERS[key]["format"])
        when = extra_parsed["last_update"] or end_of_day(date)
        for item in extra_parsed["items"]:
            pool.observe(item["title"], item["url"], when, date_str, key,
                         rank=item["rank"], mode="snapshot", approximate=True)
        add_note(pool, date_str, "已合并额外源 {}（{} 条，累计文件口径，统计近似）".format(
            key, len(extra_parsed["items"])))

    # ---------- 6. 今天的实时快照（可选） ----------
    if date == today and not args.no_live:
        try:
            payload = src.fetch_live_hot(session)
            now = dt.datetime.now(BEIJING)
            live = parser.parse_live_json(payload, now)
            for item in live["items"]:
                pool.observe(item["title"], item["url"], now, date_str, "live60s",
                             rank=item["rank"], hot=item["hot"], mode="snapshot")
            # 注意：实时快照是"额外补充"，不计入"存档快照数"，
            # 因此这里不往 row["times"] 里追加，只在备注里写明时刻，避免口径不一致。
            add_note(pool, date_str, "已补充 60s 实时快照 {}（{} 条，带热度值）".format(
                now.strftime("%H:%M"), len(live["items"])))
        except (src.SourceError, ValueError) as exc:
            problems.append("实时快照未取到：{}".format(exc))

    # 备注写回当天
    for note in problems:
        add_note(pool, date_str, note)

    row = pool.day_stats[date_str]
    print("  [完成] {} 源={} 快照={} 当日词条={}".format(
        date_str, used_key,
        "未知" if row["snapshots"] is None else row["snapshots"],
        len(row["keys"]), flush=True), end="")
    print("  方式={}".format(via), flush=True)

    return {
        "date": date_str,
        "status": "正常",
        "source": used_key,
        "snapshots": row["snapshots"],
        "items": len(row["keys"]),
        "via": via,
        "notes": problems,
    }


def main():
    """
    做什么：主流程：算日期 → 逐日抓取 → 汇总 → 初筛 → 写文件 → 打印结果。
    参数：无（命令行参数由 parse_args 读取）。
    返回：无。程序结束码 0 表示跑完（个别日期失败不算致命错误）。
    """
    # Windows 控制台默认可能不是 UTF-8，这里强制输出 UTF-8，避免中文乱码
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    args = parse_args()

    if args.list_sources:
        print("可用数据源：")
        for line in src.describe_providers():
            print("  " + line)
        return

    dates = resolve_dates(args)
    out_dir = Path(args.out_dir)
    cache_dir = Path(args.cache_dir)
    lexicon = load_lexicon(args.lexicon)
    pool = CandidatePool()
    session = src.make_session()

    print("=" * 62)
    print("吃瓜复盘面板 · 第一阶段：抓取微博热搜存档 → 生成候选池")
    print("日期范围：{} ~ {}（共 {} 天）".format(dates[0], dates[-1], len(dates)))
    print("主源：{}；备用：{}；额外合并：{}".format(
        args.source, args.fallback or "无", args.extra or "无"))
    print("=" * 62, flush=True)

    # 先看一眼 API 配额：查提交记录每天要 1 次，未登录每小时只有 60 次
    rate = src.check_rate_limit(session)
    if rate:
        print("GitHub API 剩余次数：{}（{} 重置）".format(rate["remaining"], rate["reset"]), flush=True)
        if not args.no_history and rate["remaining"] < min(len(dates), 10):
            print("  ! 剩余次数可能不够查询全部日期的提交记录；"
                  "如被限流会自动降级为“每日累计文件”模式。", flush=True)

    day_results = []
    for date in dates:
        print("处理 {} …".format(date.isoformat()), flush=True)
        try:
            day_results.append(process_day(session, date, args, pool))
        except Exception as exc:  # 兜底：任何意外都不让整批任务崩掉
            add_note(pool, date.isoformat(), "处理出错：{}".format(exc))
            pool.start_day(date.isoformat(), args.source, 0, [],
                           note="处理出错：{}".format(exc))
            print("  [失败] {}：{}".format(date.isoformat(), exc), flush=True)
            if args.verbose:
                traceback.print_exc()

    # ---------------- 汇总并写文件 ----------------
    now = dt.datetime.now(BEIJING)
    notes = [
        "数据源与快照：主源 justjavac 是“当天累计去重”存档，逐次快照时间靠 GitHub 提交记录还原；"
        "官方号称每小时抓一次，实测多数日期每天只有 3~5 次，词条可能漏抓。",
        "名次取自微博链接里的 band_rank 参数；置顶位没有名次，最高名次显示为 —。",
        "快照出现次数是保守估计：某词条名次连续多个快照不变时，无法从存档判断它是否仍在榜，故不重复计数。",
        "备用源 iiecho 只提供每日累计文件，没有逐次快照；由它补充进来的词条在表格里标注“近似”。",
        "备用源实测：iiecho1 活跃（2026-11-04 仍有更新）；huqi-pr/trending-in-one 自 2025-04 后停更，无法覆盖近期。",
        "本阶段不做选瓜门槛判定（实锤、量化热度、排除项），候选池仅供人工挑选。",
    ]
    if args.no_history:
        notes.insert(1, "本次使用了 --no-history：所有词条的首次/末次时间与出现次数均为近似值。")

    # 默认口径（没手写 --start/--end）＝回抓近 7 天、截至昨天 24:00
    if not args.start and not args.end:
        notes.append("本次按默认口径回抓近 {} 天（{} ~ {}，截至昨天 24:00）做参照，"
                     "只把新增词条登记入库；既有词条不重复登记。".format(
                         len(dates), dates[0].isoformat(), dates[-1].isoformat()))

    ledger, ledger_existed, ledger_writable = load_ledger(out_dir)
    if not ledger_existed:
        notes.append("首次建立“入库台账”：本次全部按新增登记，真正的“既有”参照从下一次运行开始生效。")
    elif not ledger_writable:
        notes.append("入库台账读取异常：本次按首次运行比对，且不回写台账（原文件保持不变）。")

    meta = {
        "dateTag": dates[-1].strftime("%Y%m%d"),
        "generatedAt": now.strftime("%Y-%m-%d %H:%M"),
        "range": {"start": dates[0].isoformat(), "end": dates[-1].isoformat()},
        "dayTable": pool.day_table(),
        "notes": notes,
    }

    stats = build_outputs(pool, lexicon, meta, out_dir, meta["dateTag"],
                          only_hit=args.only_hit)

    # ---------------- 新增/既有比对（回抓近 7 天做参照，只把新增入库） ----------------
    ledger_size = len(ledger["items"])
    new_items, old_items = split_new_and_existing(pool, lexicon, ledger)
    if ledger_writable:
        update_ledger(ledger, new_items, meta)
        write_ledger(out_dir, ledger)
    compare_path = write_compare_report(out_dir, meta["dateTag"], meta, new_items, old_items,
                                        ledger_existed, ledger_size)

    # ---------------- 第二阶段：把候选词条聚成“候选簇” ----------------
    cluster_stats = None
    if not args.no_clusters:
        from event_cluster import build_cluster_outputs
        cluster_stats = build_cluster_outputs(pool, lexicon, meta, out_dir,
                                              meta["dateTag"], args.cluster_rules)

    # ---------------- 打印最终结果 ----------------
    print("=" * 62)
    print("运行完成")
    for row in meta["dayTable"]:
        print("  {}  快照{}  词条{}  {}".format(
            row["date"],
            "未知" if row["snapshots"] is None else row["snapshots"],
            row["items"], row["status"]))
    print("-" * 62)
    print("总词条 {} 条；候选 {} 条（词库命中 {}，待人工判定 {}）；剔除 {} 条".format(
        stats["total"], stats["kept"], stats["hit"], stats["unknown"], stats["excluded"]))
    print("入库比对：新增 {} 条，既有 {} 条（运行前台账 {} 条{}）".format(
        len(new_items), len(old_items), ledger_size,
        "" if ledger_existed else "，首次建立"))
    if new_items:
        print("  新增前 5 条：")
        for row in new_items[:5]:
            print("    {}｜最高名次 {}｜在榜 {} 天".format(
                row["title"],
                "—" if row["maxRank"] is None else row["maxRank"],
                row["days"]))
    print("  对照报告：" + str(compare_path))
    print("输出文件：")
    for path in stats["files"]:
        print("  " + path)
    if cluster_stats is not None:
        print("-" * 62)
        print("候选簇：总簇 {} 个；主档（合格瓜）{} 簇；资讯宣传区 {} 簇；次档 {} 簇；"
              "剔除区 {} 簇；命中红线 {} 簇".format(
                  cluster_stats["clusters"],
                  cluster_stats["main"],
                  cluster_stats["promo"], cluster_stats["secondary"],
                  cluster_stats["rejected"], cluster_stats["redlined"]))
        print("热度门槛（进前 {} 名 且 在榜 ≥ {} 天）：通过 {} 簇 / 拦下 {} 簇"
              "（拦下的只能列“观察”，不得报为入选）".format(
                  cluster_stats["heatRankLimit"], cluster_stats["heatMinDays"],
                  cluster_stats["heatPassed"], cluster_stats["heatBlocked"]))
        for reason_text, count in cluster_stats["rejectSummary"][:8]:
            print("  落选原因：{} —— {} 簇".format(reason_text, count))
        print("第二阶段输出：")
        for path in cluster_stats["files"]:
            print("  " + path)
    print("=" * 62)


if __name__ == "__main__":
    main()
