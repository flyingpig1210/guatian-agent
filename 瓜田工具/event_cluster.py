# -*- coding: utf-8 -*-
r"""
event_cluster.py —— 第二阶段：把候选词条按“明确实体”聚成簇，按新口径分档上报

这个文件是干什么的：
    第一阶段产出的是“一条条散装词条”，看不出哪几条在讲同一颗瓜。
    这个文件把它们按“明确实体”（明星名、节目名、影视作品名、经纪公司名）串成簇，
    然后按用户 2026-11-04 拍板的新口径分档：
        主档       —— 跨≥2 天 且 簇内词条数≥3 且 最高名次≤10 且 含冲突信号词
        资讯宣传区 —— 达标但只是“播出/名单/大会/座位”这类宣传资讯，不是瓜
        次档       —— 跨≥2 天，但“词条≥3”和“名次≤10”只满足其一（另有单日“一锤定音”例外）
        剔除区     —— 仅单日出现，或两条硬指标都不满足（放报告尾部，注明原因）
    另外只打标不删除：
        红线标记   —— 四条伦理/法律红线（灾难事故/未成年人/真实痛苦/无价值谣言）
        中性提示   —— 公关动作/偷拍相关/接触行为（旧的三条性质类排除已作废，只做提示）

    输出：
        输出/候选簇_YYYYMMDD.md   —— 给人看：运行摘要 + 主档 + 资讯宣传区 + 次档 + 红线 + 剔除区 + 明细
        输出/候选簇_YYYYMMDD.js   —— 给面板用 <script src> 引入（window.MELON_CLUSTERS）

怎么被调用：
    不单独运行，由 run_pipeline.py 在生成候选池之后自动调用。
    单独跑一次整条管道的命令（PowerShell，工作目录先切到脚本所在目录）：
        cd 瓜田工具
        python run_pipeline.py --days 7      # 会顺带生成候选簇

重要口径（用户明确要求）：
    - 只按“明确实体”聚类，绝不做“疑似同一事件”的猜测式合并；
      宁可把一颗瓜拆成两簇，也不要错误合并。
    - 真瓜必然留下跨天痕迹：只在单日出现过的簇不进主档。
    - 名次高不代表是瓜：名次只作硬指标之一，真正的判据是“同一事件被写成多条词条、并且跨天还在”。
"""

import json
import re
from pathlib import Path

from entertainment_filter import classify_title, passes_soft_threshold

# 词库里可以用来聚类的分组：明星、作品节目、经纪/制作机构、破圈人物（科技/财经/AI 名人）。
# 注意：平台与机构里很多是“腾讯视频/微博”这种泛平台，会被 cluster_rules.json 的
# “泛平台黑名单”挡掉，避免把不相关词条并成一簇。
ENTITY_GROUPS = ("明星艺人", "影视综艺作品", "平台与机构", "破圈人物")

RANK_NONE = "—"


def load_rules(path):
    """
    做什么：读取第二阶段规则文件 cluster_rules.json，并把正则、集合预先整理好。
    参数：path —— 规则文件路径（通常就是同目录的 cluster_rules.json）。
    返回：字典 {
        "blocklist": 泛平台黑名单（集合，聚簇时跳过这些名字）,
        "patterns": [(模式名, 已编译正则), ...],
        "stopwords": 模式抽取的停用词（集合）,
        "report": 上报口径（跨天数门槛、主档条件、两个开关、冲突/宣传/一锤定音词）,
        "redlines": 四条红线标记组 [{"label","why","words"}],
        "hints": 中性提示组 [{"label","why","words"}]（只提示，不剔除）,
        "type_rules": [{"label","words"}] 类型标签（顺序即优先级）
    }
    说明：正则只编译一次，后面每条词条反复用，省时间。
    注意：cluster_rules.json 里的“剧集破圈判据”一节只用于判断“电视剧/剧集类话题能否算破圈大瓜”，
          不适用于塌房/对撕/恋情/翻车/行业等人物瓜，别当通用门槛套用。本加载器不读这一节（原样留在 raw 里），
          它仅供人工判定使用。
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    patterns = []
    for item in data.get("实体模式", []):
        patterns.append((item.get("名称", "未命名模式"), re.compile(item["正则"])))
    type_rules = []
    for item in data.get("类型标签", []):
        type_rules.append({"label": item["标签"], "words": list(item.get("词", []))})

    # 规则文件里的分组用中文键（标签/说明/词），这里统一转成 label / why / words，
    # 后面的代码只认英文键，改词表时不用动代码。
    def normalize_groups(key):
        """
        做什么：把 JSON 里的一组分组（中文键）转成代码好用的英文键。
        参数：key —— JSON 里的键名，例如 "红线标记"、"中性提示"。
        返回：列表，每项 {"label","why","words"}。
        """
        groups = []
        for item in data.get(key, []):
            groups.append({
                "label": item.get("标签", "未命名标签"),
                "why": item.get("说明", ""),
                "words": list(item.get("词", [])),
            })
        return groups

    # 上报口径：JSON 里少写哪一项都不会崩，这里给一份默认值兜底。
    report_raw = data.get("上报口径", {})
    report = {
        "min_days": int(report_raw.get("硬门槛_跨天数", 3)),
        "main_min_titles": int(report_raw.get("主档_最少词条数", 3)),
        "main_max_rank": int(report_raw.get("主档_最高名次", 10)),
        "require_conflict": bool(report_raw.get("要求冲突信号", True)),
        "conflict_words": list(report_raw.get("冲突信号词", [])),
        "promo_words": list(report_raw.get("宣传信号词", [])),
        # 2026-12-11 用户新增：正面词条和宣传词条一样，不参与簇名次计算
        "positive_words": list(report_raw.get("正面信号词", [])),
        "rank_skip_promo_positive": bool(report_raw.get("名次不计标_宣传正面", True)),
        # 2026-12-11 用户新增：同一档综艺/剧集一周只占一格
        "work_merge": bool(report_raw.get("同一作品只占一格", True)),
        # 大型活动/颁奖礼不参与归并（会把半个内娱的明星事件揉成一坨）
        "work_merge_skip": list(report_raw.get("归并排除的作品", [])),
    }
    return {
        "blocklist": set(data.get("泛平台黑名单", [])),
        "patterns": patterns,
        "stopwords": set(data.get("模式停用词", [])),
        "report": report,
        "redlines": normalize_groups("红线标记"),
        "hints": normalize_groups("中性提示"),
        "type_rules": type_rules,
        "raw": data,
    }


def _lexicon_entities(title, lexicon, rules):
    """
    做什么：从标题里找出“词库里已知的实体”（明星、作品节目、经纪机构）。
    参数：
        title   —— 词条标题，例如“白小纯疑似回应与王子璇传闻”
        lexicon —— load_lexicon() 返回的词库对象
        rules   —— load_rules() 返回的规则对象（这里只用泛平台黑名单）
    返回：列表，每项是 (实体名, 分组名)，例如 [("白小纯","明星艺人"),("王子璇","明星艺人")]
    说明：中文没有空格，直接做“包含判断”；同一个实体只保留一次。
    """
    found = []
    seen = set()
    for term, group in lexicon["include_terms"]:
        if group not in ENTITY_GROUPS:
            continue
        if term in rules["blocklist"]:
            continue
        if not term:
            continue
        if term in title and term not in seen:
            seen.add(term)
            found.append((term, group))
    return found


def _pattern_entities(title, rules):
    """
    做什么：用“X说 / X回应 / X官宣 / X被曝 / X发文 / X工作室”这类明确句式，抽出人名。
    参数：
        title —— 词条标题
        rules —— load_rules() 返回的规则对象（用到 patterns 和 stopwords）
    返回：列表，每项是 (实体名, "句式抽取")，例如 [("霍建华","句式抽取")]
    说明：这是“保守抽取”——只认这几种固定句式，抽到的名字还要过一遍停用词
          （网友、专家、官方、警方、女子……这些显然不是明星名）。
          抽错最多是多一簇，不会把两颗不同的瓜错误合并。
    """
    found = []
    seen = set()
    for pname, pattern in rules["patterns"]:
        for match in pattern.finditer(title):
            name = match.group("name")
            if not name:
                continue
            # 句式抽取只收 2~3 个汉字的名字：词库已经覆盖了绝大多数 4 字艺人（迪丽热巴、欧阳娜娜…），
            # 放宽到 4 字会把“磊徐若晗”“后会友期嘉宾”这类半截词也抽出来（实测踩过坑）。
            if len(name) < 2 or len(name) > 3:
                continue
            # 名字里只要含有“网友/官方/当事人/导演/嘉宾”这类泛称，就不是艺人名，直接丢弃
            if any(word in name for word in rules["stopwords"]) or name in rules["blocklist"]:
                continue
            item = (name, "句式抽取")
            if item not in found:
                found.append(item)
    return found


def extract_entities(title, lexicon, rules):
    """
    做什么：把一条标题里所有“明确实体”都找出来（词库实体 + 句式抽取实体）。
    参数：
        title   —— 词条标题
        lexicon —— 词库对象
        rules   —— 规则对象
    返回：列表，每项 (实体名, 来源说明)，按名字去重。
    说明：这一步只找“名字”，不判断它们是不是同一件事。
    """
    entities = []
    seen_names = set()
    for item in _lexicon_entities(title, lexicon, rules) + _pattern_entities(title, rules):
        name = item[0]
        # 同一个名字可能既被词库命中、又被句式抽到，这里按“名字”去重，只留第一次出现的
        if name in seen_names:
            continue
        seen_names.add(name)
        entities.append(item)
    return entities


def classify_type(title, rules):
    """
    做什么：给单条词条一个粗略类型标签（纯关键词启发式）。
    参数：
        title —— 词条标题
        rules —— 规则对象，type_rules 的顺序就是优先级
    返回：字符串，例如 "对撕/吵架"、"资讯/活动"；都不命中返回 "未分类"
    说明：顺序很关键——“官宣阵容”应该算“资讯/活动”，而不是“官宣/喜讯”，
          所以“资讯/活动”这条规则排在“官宣/喜讯”前面。
    """
    for rule in rules["type_rules"]:
        for word in rule["words"]:
            if word and word in title:
                return rule["label"]
    return "未分类"


def match_groups(title, groups):
    """
    做什么：拿一组“标签词表”去逐条匹配标题，命中就记一个标签（只打标，不删除）。
    参数：
        title  —— 词条标题
        groups —— 标签组列表，每项 {"label","why","words"}
    返回：列表，每项 {"label": 标签名, "word": 命中的词}；没命中就是空列表。
    说明：同一组只记一次（避免“道歉/声明/律师函”三个词刷屏）。
    """
    hits = []
    for group in groups:
        for word in group["words"]:
            if word and word in title:
                hits.append({"label": group["label"], "word": word})
                break
    return hits


def _hit_words(members, wordlist):
    """
    做什么：看这一簇的词条里命中了词表里的哪些词。
    参数：
        members  —— 簇内词条记录列表（每条有 title）
        wordlist —— 要检查的词表，例如冲突信号词表
    返回：列表，命中的词（按词表顺序，去重）。
    说明：用来“显性化”为什么这一簇被算成冲突向 / 宣传向。
    """
    hits = []
    for word in wordlist:
        if not word:
            continue
        for member in members:
            if word in member["title"]:
                hits.append(word)
                break
    return hits


def _record_time(record):
    """
    做什么：给词条挑一个“代表时刻”，用于簇明细里展示。
    参数：record —— 候选池导出的一条记录（含 firstSeen / lastSeen）。
    返回：字符串，例如 "2026-11-03 23:52 至 2026-11-04 09:56"；
          首次和末次相同就只显示一个时间。
    说明：只有这条词条的首次时刻和末次时刻，不做任何推算。
    """
    first, last = record["firstSeen"], record["lastSeen"]
    if first == last:
        return first
    return "{} 至 {}".format(first, last)


def _rank_text(rank):
    """
    做什么：把名次变成好读的文字（没有名次显示“—”）。
    参数：rank —— 整数名次或 None（置顶位没有 band_rank）。
    返回：字符串。
    """
    return RANK_NONE if rank is None else str(rank)


def _rank_history_text(record, limit=6):
    """
    做什么：把“每次快照抓到的名次”拼成一行文字，方便核对“某词条在某时刻第几名”。
    参数：
        record —— 候选池导出的一条记录（含 rankHistory，形如 [["11-04 09:56", 9], ...]）
        limit  —— 最多显示几次，超出的写成“还有 N 次”
    返回：字符串，例如 "11-01 22:12 #9；11-02 00:12 #2"。
    说明：时刻是存档提交时间（北京时间），名次是链接里的 band_rank。
    """
    history = record.get("rankHistory") or []
    parts = []
    for item in history[:limit]:
        when, rank = item[0], item[1]
        parts.append("{} {}".format(when, "#" + str(rank) if rank is not None else "置顶"))
    if len(history) > limit:
        parts.append("还有 {} 次".format(len(history) - limit))
    return "；".join(parts) if parts else "（无逐次记录）"


def build_clusters(records, lexicon, rules):
    """
    做什么：把“候选词条”按明确实体聚成簇，并按新口径分成主档 / 资讯宣传区 / 次档 / 剔除区。
    参数：
        records —— 候选池导出的记录列表（每条含 title/maxRank/days/rankHistory…）
        lexicon —— 词库对象
        rules   —— 规则对象（含 report 上报口径、redlines 红线、hints 中性提示）
    返回：字典 {
        "clusters": 全部簇（已排好序：主档 → 资讯宣传 → 次档 → 剔除）,
        "orphans": 没抽到任何实体的词条（名次≤10 的放报告附录，便于人工抽查）,
        "stats": 各类计数
    }
    说明：聚类规则只有一条——“谁的实体是这条词条的主实体，就归到谁那一簇”。
          不同实体之间不做任何合并，所以一颗瓜可能被拆成“节目一簇 + 主演一簇 + 另一位主演一簇”。
          这是刻意选择的保守做法：宁可拆散，也不把不相干的事混在一起。
    """
    report = rules["report"]

    # 热度门槛（2026-11-07 用户新增）：与 5 维度打分并行，不是替代。
    # 任何瓜要被报为“入选”，必须同时满足 ① 有关联词条进过热搜前 10 名；
    # ② 在榜天数 ≥2 天。这里只打标、只提示，不改变主档/次档的分档逻辑。
    # 数字全部从 cluster_rules.json 的“热度门槛”一节读，代码里不写死。
    heat_cfg = rules.get("热度门槛", {})
    heat_rank_limit = heat_cfg.get("进前10名次", 10)
    heat_min_days = heat_cfg.get("在榜天数", 2)
    # 单日通道（2026-12-02 用户新增）：采样太稀，爆点常只被采到 1 天，
    # 只要当日最高名次进这个数字，也放行交人工判定。
    heat_single_rank = heat_cfg.get("单日通道_最低名次", 5)

    # 先给每条词条打两个标记：是不是“宣传词条”、是不是“正面词条”。
    # 用户 2026-12-11 决定：这两类词条不参与簇的“最高名次”计算，
    # 否则一条“人民日报点名”或“造型绝美”就会把整簇名次抬到很靠前，掩盖真正的争议点。
    promo_words = report["promo_words"]
    positive_words = report.get("positive_words", [])
    skip_rank_flags = report.get("rank_skip_promo_positive", True)
    title_flags = {}
    for record in records:
        title = record["title"]
        is_promo = any(word and word in title for word in promo_words)
        is_positive = any(word and word in title for word in positive_words)
        title_flags[record["key"]] = (is_promo, is_positive)

    # 第一步：每条词条先找实体。这里**不做跨实体合并**——一条标题就算同时出现
    # “文吉儿、王子璇、杨幂”三个人，也只归到它的“主实体”名下。
    # 原因（实测踩过坑）：只要一做“同一标题里出现就合并”，就会出现链式合并——
    # “某综艺嘉宾”把综艺和明星连起来，明星又把完全无关的“婚纱造型/瑜伽课”拖进同一簇，
    # 最后几十条不相干的东西混成一大坨。用户口径是“宁可把一颗瓜拆成两簇，也不要错误合并”，
    # 所以这里选择“只归主实体”，不同实体之间绝不合并。
    title_entities = {}
    for record in records:
        title_entities[record["key"]] = extract_entities(record["title"], lexicon, rules)

    # 第二步：给每条词条挑一个“主实体”，再按主实体装进各自的簇。
    # 主实体的优先级：影视综艺作品（最能代表“这一件事”）> 明星艺人 > 其他。
    def primary_entity(entities):
        """
        做什么：从一条词条的多个实体里挑出“最能代表这条词条”的那个。
        参数：entities —— extract_entities 返回的 [(实体名, 分组或来源), ...]
        返回：第一个元素（(实体名, 分组) 元组）；没有实体时返回 None。
        """
        for preferred in ("影视综艺作品", "明星艺人"):
            for item in entities:
                if item[1] == preferred:
                    return item
        return entities[0] if entities else None

    groups = {}
    no_entity = []
    for record in records:
        entities = title_entities[record["key"]]
        primary = primary_entity(entities)
        if primary is None:
            no_entity.append(record)
            continue
        root = primary[0]
        # root 才是这一簇的主实体，单独存一份：它不一定等于 entities[0]。
        # 例：“后会友期”簇的第一条词条标题是“白小纯…后会友期…”，实体顺序是白小纯在前，
        # 如果不单独存 root，簇的代表名会错成“白小纯”，后面的同作品归并就认不出来。
        groups.setdefault(root, {"root": root, "entities": [], "members": []})
        group = groups[root]
        group["members"].append(record)
        for name, source in entities:
            item = {"name": name, "source": source}
            if item not in group["entities"]:
                group["entities"].append(item)

    # ---- 同作品归并（2026-12-11 用户规则：同一档综艺/剧集一周只占一格）----
    # 场景：一档综艺同时带出“节目名”“嘉宾A”“嘉宾B”好几个簇，把一周的瓜位全占了。
    # 做法：如果某作品簇的标题里出现过某位明星，而这位明星自己又单独成簇，
    #       说明这个明星簇大概率就是这档节目的事，并进作品簇，只占一格。
    # 保守条件：只合并“被唯一一个作品认领”的明星簇；被两个作品同时认领＝有歧义，不合并，交人工。
    merge_records = []
    if report.get("work_merge"):
        name_group = {}
        for term, group in lexicon["include_terms"]:
            name_group.setdefault(term, group)
        work_roots = [root for root in groups
                      if name_group.get(root) == "影视综艺作品"
                      and root not in set(report.get("work_merge_skip", []))]
        claims = {}
        for wroot in work_roots:
            for ent in groups[wroot]["entities"]:
                if name_group.get(ent["name"]) == "明星艺人":
                    claims.setdefault(ent["name"], set()).add(wroot)
        for root in list(groups.keys()):
            if root in work_roots:
                continue
            if name_group.get(root) != "明星艺人":
                continue
            owners = claims.get(root, set())
            if len(owners) != 1:
                continue
            wroot = next(iter(owners))
            moved = groups.pop(root)
            groups[wroot]["members"].extend(moved["members"])
            for ent in moved["entities"]:
                if ent not in groups[wroot]["entities"]:
                    groups[wroot]["entities"].append(ent)
            moved_ranks = [m["maxRank"] for m in moved["members"] if m["maxRank"] is not None]
            merge_records.append({
                "work": wroot,
                "absorbed": root,
                "titles": len(moved["members"]),
                "bestRank": min(moved_ranks) if moved_ranks else None,
            })

    clusters = []
    for group in groups.values():
        members = group["members"]
        # 簇内按“名次好的在前、出现次数多的在前”排，方便一眼看重点
        members.sort(key=lambda r: (
            r["maxRank"] is None,
            r["maxRank"] if r["maxRank"] is not None else 999,
            -r["appearances"],
            r["title"],
        ))
        # 名次计算（2026-12-11）：宣传词条、正面词条不参与，避免正面新闻把整簇名次抬高。
        # 如果整簇都是宣传/正面词条，就回退用全部成员算，否则名次变空会把整簇误剔。
        rank_members = members
        if skip_rank_flags:
            signal_members = []
            for member in members:
                is_promo, is_positive = title_flags.get(member["key"], (False, False))
                if not is_promo and not is_positive:
                    signal_members.append(member)
            if signal_members:
                rank_members = signal_members
        ranks = [m["maxRank"] for m in rank_members if m["maxRank"] is not None]
        max_rank = min(ranks) if ranks else None
        all_ranks = [m["maxRank"] for m in members if m["maxRank"] is not None]
        max_rank_all = min(all_ranks) if all_ranks else None
        # 这一簇涉及哪些“软领域”（体育/财经/科技/社科），供报告标注
        domains = sorted({d for m in members for d in (m.get("domains") or [])})
        dates = sorted({d for m in members for d in m.get("dates", [])})
        first = min(m["firstSeen"] for m in members)
        last = max(m["lastSeen"] for m in members)
        days = len(dates)
        title_count = len(members)

        # ---- 只打标不删除：红线 + 中性提示 ----
        redlines = []
        hints = []
        for member in members:
            for tag in match_groups(member["title"], rules["redlines"]):
                tag["title"] = member["title"]
                if {"label": tag["label"], "word": tag["word"]} not in [
                        {"label": x["label"], "word": x["word"]} for x in redlines]:
                    redlines.append(tag)
            for tag in match_groups(member["title"], rules["hints"]):
                tag["title"] = member["title"]
                if {"label": tag["label"], "word": tag["word"]} not in [
                        {"label": x["label"], "word": x["word"]} for x in hints]:
                    hints.append(tag)

        # ---- 三个信号词表：冲突 / 宣传 ----
        conflict_hits = _hit_words(members, report["conflict_words"])
        promo_hits = _hit_words(members, report["promo_words"])

        # ---- 类型标签（关键词启发式，按标题投票）----
        type_votes = {}
        type_order = {rule["label"]: i for i, rule in enumerate(rules["type_rules"])}
        for member in members:
            label = classify_type(member["title"], rules)
            # “未分类”不参与投票：一簇 20 条词条里只有 1 条命中“提名”，
            # 如果让“未分类”也计票，它会被 19 张“未分类”票压掉，标签就失去意义了。
            if label == "未分类":
                continue
            type_votes[label] = type_votes.get(label, 0) + 1
        if not type_votes:
            type_tag = "未分类"
        else:
            # 票数一样时，按规则表里的先后顺序选（靠前的更“冲突向”）
            type_tag = sorted(
                type_votes.items(),
                key=lambda kv: (-kv[1], type_order.get(kv[0], 99)),
            )[0][0]

        # ---- 最终门槛分档 ----
        # 1) 持续性：必须跨 ≥ min_days 个不同日期（默认 3）。一锤定音特例已取消：
        #    单日出现、哪怕名次第 1，也一律进剔除区——用户口径是“后续无词条＝无热度无二次传播”。
        # 2) 在榜前列：最高名次 ≤ main_max_rank（默认 10）。
        # 3) 热度达标：按方案 A 采信存档数据，不要求官方千万级数字。
        # 4) 冲突性：主档簇内必须含冲突信号词；纯宣传的进“资讯宣传区”。
        strong = title_count >= report["main_min_titles"]      # 词条串够长
        hot = (max_rank is not None and max_rank <= report["main_max_rank"])  # 最高名次够靠前
        conflict_ok = bool(conflict_hits) or (not report["require_conflict"])

        # reject_reason 先给默认空串：主档（main）分支本来没写这条理由，
        # 之前没初值，一旦有簇真正进主档就会在下面 clusters.append 处抛
        # UnboundLocalError（2026-11-07 23:15 那次跑批就是卡在这里）。
        reject_reason = ""

        if days < report["min_days"]:
            bucket = "rejected"
            reason = "持续性不足：只在 {} 天出现（{}），门槛是 ≥{} 天".format(
                days, "、".join(dates), report["min_days"])
            reject_reason = "持续性不足（跨 {} 天 < {}）".format(days, report["min_days"])
        elif strong and hot and conflict_ok:
            bucket = "main"
            reason = "跨 {} 天 / {} 条 / 最高名次 {} / 含冲突信号“{}”".format(
                days, title_count, _rank_text(max_rank), "、".join(conflict_hits))
        elif strong and hot and not conflict_ok and promo_hits:
            bucket = "promo"
            reason = "跨天且名次达标，但只有宣传信号（{}），没有冲突信号".format(
                "、".join(promo_hits[:4]))
            reject_reason = "纯宣传资讯（无冲突信号）"
        elif strong and hot:
            bucket = "secondary"
            reason = "跨天、词条数、名次都达标，但没命中任何冲突信号词，降为次档"
            reject_reason = "缺少冲突信号词"
        elif strong:
            bucket = "secondary"
            reason = "跨 {} 天 / {} 条够长，但最高名次 {} 超过 {}".format(
                days, title_count, _rank_text(max_rank), report["main_max_rank"])
            reject_reason = "名次不够靠前（最高 {} > {}）".format(
                _rank_text(max_rank), report["main_max_rank"])
        elif hot:
            bucket = "secondary"
            reason = "跨 {} 天 / 最高名次 {} 够好，但只有 {} 条词条（不足 {}）".format(
                days, _rank_text(max_rank), title_count, report["main_min_titles"])
            reject_reason = "词条串太短（{} 条 < {}）".format(
                title_count, report["main_min_titles"])
        else:
            bucket = "rejected"
            reason = "两条硬指标都不满足（词条 {} 条 < {}，最高名次 {} > {}）".format(
                title_count, report["main_min_titles"],
                _rank_text(max_rank), report["main_max_rank"])
            reject_reason = "词条数与名次都不达标"

        # 红线降级：命中红线的簇不进主档（用户口径：“排除或降级”，这里做降级并标注复核）
        if redlines and bucket == "main":
            bucket = "secondary"
            reason = "命中红线需复核，已从主档降级；" + reason
            reject_reason = "命中红线（复核后降级）"

        # 热度门槛的两次判定：进前 10（max_rank 为空＝存档里查不到名次，按未达标处理）
        heat_top10 = (max_rank is not None) and (max_rank <= heat_rank_limit)
        heat_days_ok = days >= heat_min_days
        # 单日通道：不足最低天数、但最高名次够硬，也算过热度过门槛
        heat_single_ok = (max_rank is not None) and (max_rank <= heat_single_rank)

        clusters.append({
            "root": group["root"],
            "entities": group["entities"],
            "members": members,
            "maxRank": max_rank,
            # 含宣传/正面词条的全部名次，只作参考展示，不参与分档
            "maxRankAll": max_rank_all,
            "domains": domains,
            "promoTitles": sum(1 for m in members
                               if title_flags.get(m["key"], (False, False))[0]),
            "positiveTitles": sum(1 for m in members
                                  if title_flags.get(m["key"], (False, False))[1]),
            "days": days,
            "dates": dates,
            "firstSeen": first,
            "lastSeen": last,
            "titleCount": title_count,
            "entityCount": len(group["entities"]),
            "redlines": redlines,
            "hints": hints,
            "conflictWords": conflict_hits,
            "promoWords": promo_hits,
            "typeTag": type_tag,
            "bucket": bucket,
            "reason": reason,
            "rejectReason": reject_reason,
            # 热度门槛的两个判据（只认存档的 band_rank 与日期记录，不估算）
            "heatTop10": heat_top10,
            "heatDaysOk": heat_days_ok,
            "heatSingleOk": heat_single_ok,
            "heatPass": heat_top10 and (heat_days_ok or (days < heat_min_days and heat_single_ok)),
        })

    # 排序：主档 → 资讯宣传区 → 次档 → 剔除区；同档内按名次、词条数
    bucket_order = {"main": 0, "promo": 1, "secondary": 2, "rejected": 3}
    clusters.sort(key=lambda c: (
        bucket_order[c["bucket"]],
        c["maxRank"] is None,
        c["maxRank"] if c["maxRank"] is not None else 999,
        -c["titleCount"],
        c["root"],
    ))

    # 没抽到实体的散装词条：名次≤10 的放附录，方便人工抽查（不参与分档）
    # 软领域词条（体育/财经/科技）没抽到实体时，只保留名次 ≤5 的，避免一堆比分、股价塞满附录。
    orphans = [r for r in no_entity
               if r["maxRank"] is not None and r["maxRank"] <= 10
               and not (r.get("level") == "domain" and r["maxRank"] > 5)]

    # 落选理由摘要：按原因归类计数，避免“看起来像漏抓”
    reject_summary = {}
    for cluster in clusters:
        if cluster["bucket"] in ("rejected", "secondary", "promo"):
            key = cluster.get("rejectReason") or cluster["reason"]
            reject_summary[key] = reject_summary.get(key, 0) + 1

    main_count = sum(1 for c in clusters if c["bucket"] == "main")
    stats = {
        "totalTitles": len(records),
        "clusteredTitles": sum(c["titleCount"] for c in clusters),
        "clusters": len(clusters),
        "orphanTitles": len(no_entity),
        "main": main_count,
        "promo": sum(1 for c in clusters if c["bucket"] == "promo"),
        "secondary": sum(1 for c in clusters if c["bucket"] == "secondary"),
        "rejected": sum(1 for c in clusters if c["bucket"] == "rejected"),
        "redlined": sum(1 for c in clusters if c["redlines"]),
        "hinted": sum(1 for c in clusters if c["hints"]),
        "qualified": main_count,
        # 热度门槛统计：并行门槛，只做打标与提示，不参与分档
        "heatRankLimit": heat_rank_limit,
        "heatMinDays": heat_min_days,
        "heatSingleRank": heat_single_rank,
        "heatPassed": sum(1 for c in clusters if c["heatPass"]),
        "heatBlocked": sum(1 for c in clusters if not c["heatPass"]),
        "heatBlockedReportable": [c for c in clusters
                                  if c["bucket"] != "rejected" and not c["heatPass"]],
        "rejectSummary": sorted(reject_summary.items(), key=lambda kv: -kv[1]),
        # 同作品归并：被并进作品簇的明星簇数量（2026-12-11 新增）
        "mergedWorks": len(merge_records),
    }
    return {"clusters": clusters, "orphans": orphans, "stats": stats,
            "merges": merge_records}


def _md_cell(value):
    """
    做什么：把一段文字塞进 Markdown 表格单元格，顺便处理竖线符号。
    参数：value —— 任意值（会被转成字符串）。
    返回：可以安全放进表格的字符串。
    """
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def _write_js(path, meta, clusters):
    """
    做什么：写出给面板用的 js（window.MELON_CLUSTER_META + window.MELON_CLUSTERS）。
    参数：
        path     —— 输出文件路径
        meta     —— 运行信息字典
        clusters —— 排好序的簇列表
    返回：无。
    说明：用 .js 而不是 .json，是为了面板用 <script src> 直接引入，
          绕开本地 file:// 打开时的 CORS 限制。
    """
    payload = []
    for index, cluster in enumerate(clusters, start=1):
        payload.append({
            "id": index,
            "bucket": cluster["bucket"],
            "bucketName": {"main": "主档", "promo": "资讯宣传区",
                           "secondary": "次档", "rejected": "剔除区"}[cluster["bucket"]],
            "reason": cluster["reason"],
            "rejectReason": cluster["rejectReason"],
            "entities": [e["name"] for e in cluster["entities"]],
            "maxRank": cluster["maxRank"],
            "maxRankAll": cluster.get("maxRankAll"),
            "domains": cluster.get("domains", []),
            "promoTitles": cluster.get("promoTitles", 0),
            "positiveTitles": cluster.get("positiveTitles", 0),
            "days": cluster["days"],
            "dates": cluster["dates"],
            "titleCount": cluster["titleCount"],
            "entityCount": cluster["entityCount"],
            "firstSeen": cluster["firstSeen"],
            "lastSeen": cluster["lastSeen"],
            "typeTag": cluster["typeTag"],
            "conflictWords": cluster["conflictWords"],
            "promoWords": cluster["promoWords"],
            "redlines": cluster["redlines"],
            "hints": cluster["hints"],
            # evidence 就是“证据出处”：每条的原始微博搜索链接，供之后生成卡片时标出处。
            # 只作资料展示，不参与判定（用户已把“实锤”从门槛里删掉）。
            "evidence": [{"title": m["title"], "url": m["url"]} for m in cluster["members"]],
            "titles": [{
                "title": m["title"],
                "url": m["url"],
                "maxRank": m["maxRank"],
                "appearances": m["appearances"],
                "dates": m["dates"],
                "firstSeen": m["firstSeen"],
                "lastSeen": m["lastSeen"],
                "rankHistory": m["rankHistory"],
            } for m in cluster["members"]],
        })
    body = [
        "// 本文件由 run_pipeline.py + event_cluster.py 自动生成，请勿手改（改了下次会覆盖）。",
        "window.MELON_CLUSTER_META = " + json.dumps(meta, ensure_ascii=False, indent=2) + ";",
        "window.MELON_CLUSTERS = " + json.dumps(payload, ensure_ascii=False, indent=2) + ";",
    ]
    path.write_text("\n".join(body) + "\n", encoding="utf-8")


def _write_md(path, meta, clusters, orphans, stats):
    """
    做什么：写出供人阅读的候选簇报告（Markdown 表格 + 每簇明细）。
    参数：
        path     —— 输出 .md 文件路径
        meta     —— 运行信息（覆盖日期、每日快照数、生成时间、备注）
        clusters —— 簇列表（已排序：主档 → 资讯宣传 → 次档 → 剔除）
        orphans  —— 没抽到实体但名次≤10 的散装词条（附录）
        stats    —— build_clusters 的统计数字
    返回：无。
    说明：报告结构就按用户口径：主档在最前，剔除区放最后。
    """
    report = meta["report"]
    lines = []
    lines.append("# 候选簇（{}）".format(meta["range"]["start"] + " ~ " + meta["range"]["end"]))
    lines.append("")
    lines.append("> 生成时间：{}　｜　本文件由脚本自动生成，请勿手改。".format(meta["generatedAt"]))
    lines.append(">")
    lines.append("> **这不是判定结论。** 聚类只按“明确实体”串词条，类型标签是关键词启发式；")
    lines.append("> 是否成瓜、是否有实锤，仍要人来判断。")
    lines.append("")

    # ---------------- 一、运行摘要 ----------------
    lines.append("## 一、运行摘要")
    lines.append("")
    lines.append("| 项目 | 数值 |")
    lines.append("| --- | --- |")
    lines.append("| 覆盖日期 | {} ~ {}（共 {} 天）|".format(
        meta["range"]["start"], meta["range"]["end"], len(meta["dayTable"])))
    lines.append("| 候选词条总数 | {} |".format(stats["totalTitles"]))
    lines.append("| 已聚进簇的词条 | {} |".format(stats["clusteredTitles"]))
    lines.append("| 总簇数 | {} |".format(stats["clusters"]))
    lines.append("| **主档（合格瓜）簇数** | **{} 簇** |".format(stats["qualified"]))
    lines.append("| 资讯宣传区 | {} 簇 |".format(stats["promo"]))
    lines.append("| **次档（低优先）** | **{} 簇** |".format(stats["secondary"]))
    lines.append("| 剔除区（报告尾部） | {} 簇 |".format(stats["rejected"]))
    lines.append("| 命中红线的簇（需复核） | {} 簇 |".format(stats["redlined"]))
    lines.append("| 带中性提示的簇 | {} 簇 |".format(stats["hinted"]))
    lines.append("| **过热度门槛（进前 {} 名 且 在榜 ≥ {} 天，或单日进前 {} 名）** | **{} 簇** |".format(
        stats["heatRankLimit"], stats["heatMinDays"], stats["heatSingleRank"], stats["heatPassed"]))
    lines.append("| 被热度门槛拦下（只能列“观察”） | {} 簇 |".format(stats["heatBlocked"]))
    lines.append("| 未抽到实体的散装词条（不进本报告） | {} 条 |".format(stats["orphanTitles"]))
    lines.append("")

    # 数量不设上下限：唯一入选规则是 5 维度打分制（每项 0~2 分，总分 ≥6 入选），
    # 这里只如实列出主档/次档，不再输出任何数量区间的提示。

    lines.append("**本次生效的口径**")
    lines.append("")
    lines.append("- 持续性（核心）：簇必须跨 ≥ {} 个不同日期在榜留痕；这个数字在 "
                 "cluster_rules.json 的“硬门槛_跨天数”里，改一处即可（默认 3）。".format(
                     report["min_days"]))
    lines.append("- 在榜前列：簇内最高名次 ≤ {}。".format(report["main_max_rank"]))
    lines.append("- 热度达标：按方案 A 采信存档数据，不要求官方千万级数字。")
    lines.append("- 冲突性要求：**{}**（{}）".format(
        "开启" if report["require_conflict"] else "关闭",
        "主档簇内必须含冲突信号词，纯宣传词条归入资讯宣传区" if report["require_conflict"]
        else "不检查冲突信号"))
    lines.append("- “一锤定音”特例：**已取消**。单日出现不再一律剔除；"
                 "单日但最高名次进前 {} 名的，走“单日通道”交人工判定，其余进剔除区。".format(
                     stats["heatSingleRank"]))
    lines.append("- “实锤”不作为门槛（不做来源 A/B/C 分级）；每簇仍保留“证据出处”链接，仅作资料展示。")
    lines.append("- 红线只打标不删除；旧的性质类排除（骚扰/偷拍/声明辟谣）已全部作废。")
    lines.append("- **热度门槛（2026-11-07 新增，与 5 维度打分并行；2026-12-02 加单日通道）**："
                 "入选须 ① 有关联词条进过热搜前 {} 名；② 在榜 ≥ {} 天；"
                 "**或** 只采到 1 天但最高名次进前 {} 名（单日通道，交人工判定）。"
                 "除单日通道外，不满足只能列为“观察”。名次与天数只认存档的 "
                 "band_rank 与日期记录，查不到写“未能核实”，不估算。".format(
                     stats["heatRankLimit"], stats["heatMinDays"], stats["heatSingleRank"]))
    lines.append("- **剧集破圈判据（2026-11-08 新增，见 cluster_rules.json）**："
                 "只用于电视剧/剧集类话题，不适用塌房/对撕/恋情等人物瓜；四项（多日进前10、单日多条且跨天、"
                 "二创衍生、量级可核实）须全中才算破圈，人工判定，本报告不自动套用。")
    soft_th = stats.get("softThreshold") or {}
    lines.append("- **软领域不再一刀切剔除（2026-12-11 新增）**：体育 / 财经 / 科技数码 / 社科言论"
                 "也会冒出传播很广的“广义瓜”，所以改为“命中后先留作候选，热度够才算数”："
                 "最高名次 ≤ {} 或 在榜 ≥ {} 天才保留。时政、军事、灾害、种族宗教仍硬剔除；"
                 "完整词表在 lexicon_娱乐词库.json 的“软领域词”里。".format(
                     soft_th.get("进榜名次", 10), soft_th.get("在榜天数", 2)))
    lines.append("- **名次口径（2026-12-11 新增）**：算“最高名次”时，宣传词条（播出/名单/收视/红毯…）"
                 "和正面词条（喜讯/获奖/夺冠/好评…）不参与，避免正面新闻把整簇名次抬高；"
                 "若整簇都是这两类，回退用全部词条算。")
    lines.append("- **同作品只占一格（2026-12-11 新增）**：同一档综艺/剧集的多个簇，一周只占一格；"
                 "本次把 {} 个明星簇并进了作品簇，明细见“八·补、同作品归并记录”。".format(
                     stats.get("mergedWorks", 0)))
    lines.append("")

    # 落选理由摘要：让用户一眼看到“为什么剩下的不够格”，避免看起来像漏抓
    lines.append("**落选理由摘要（为什么剩下的不够格）**")
    lines.append("")
    lines.append("| 落选原因 | 簇数 |")
    lines.append("| --- | --- |")
    for reason_text, count in stats["rejectSummary"]:
        lines.append("| {} | {} |".format(_md_cell(reason_text), count))
    lines.append("")

    lines.append("**每日快照覆盖（快照越少，漏词条的可能性越大）**")
    lines.append("")
    lines.append("| 日期 | 快照数 | 快照时刻 | 词条数 | 状态 | 备注 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for row in meta["dayTable"]:
        note = "；".join(row.get("notes", [])) or ""
        lines.append("| {} | {} | {} | {} | {} | {} |".format(
            row["date"],
            "未知" if row["snapshots"] is None else row["snapshots"],
            "、".join(row["times"]) or "—",
            row["items"], row["status"], _md_cell(note)))
    lines.append("")

    def marks(cluster):
        """
        做什么：把一簇的红线标记、中性提示拼成一个小字符串，供表格里显示。
        参数：cluster —— 一个簇。
        返回：字符串，例如 "红线·未成年人（小学生）；公关动作提示（声明）"；都没有就 "—"。
        """
        parts = ["{}（{}）".format(t["label"], t["word"]) for t in cluster["redlines"]]
        parts += ["{}（{}）".format(t["label"], t["word"]) for t in cluster["hints"]]
        return "；".join(parts) if parts else "—"

    def multi_table(items, title, intro, empty_text):
        """
        做什么：把一批簇画成 Markdown 表格（主档/资讯宣传/次档/剔除区共用）。
        参数：
            items      —— 簇列表
            title      —— 小节标题
            intro      —— 标题下面的一段说明（可空字符串）
            empty_text —— 这批为空时显示的提示语
        返回：无（直接往 lines 里追加）。
        """
        lines.append("## {}".format(title))
        lines.append("")
        if intro:
            lines.append(intro)
            lines.append("")
        if not items:
            lines.append(empty_text)
            lines.append("")
            return
        lines.append("| # | 簇（代表实体）| 涉及实体 | 词条串长度 | 最高名次 | 进前10 | 在榜天数 | 类型标签 | 领域 | 红线 / 提示 | 判定依据 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for index, cluster in enumerate(items, start=1):
            names = "、".join(e["name"] for e in cluster["entities"])
            lines.append("| {} | {} | {} 个（{}）| {} 条 | {} | {} | {} 天 | {} | {} | {} | {} |".format(
                index,
                _md_cell(cluster["root"]),
                cluster["entityCount"], _md_cell(names),
                cluster["titleCount"],
                _rank_text(cluster["maxRank"]),
                "是" if cluster["heatTop10"] else "否",
                cluster["days"],
                _md_cell(cluster["typeTag"]),
                _md_cell("、".join(cluster.get("domains") or []) or "—"),
                _md_cell(marks(cluster)),
                _md_cell(cluster["reason"])))
        lines.append("")
        lines.append("> “词条串长度”= 簇内词条条数；“涉及实体数”可粗略看作“几个不同侧面”"
                     "（同一件事被写成多少种说法）。")
        lines.append("> “进前10”与“在榜天数”是 2026-11-07 新增的热度门槛判据："
                     "两项都满足才算过门槛，否则只能列“观察”。")
        lines.append("")

    main_items = [c for c in clusters if c["bucket"] == "main"]
    promo_items = [c for c in clusters if c["bucket"] == "promo"]
    secondary_items = [c for c in clusters if c["bucket"] == "secondary"]
    rejected_items = [c for c in clusters if c["bucket"] == "rejected"]

    multi_table(
        main_items, "二、主档（自动上报）",
        "> 入选条件：跨 ≥ {} 天 **且** 词条数 ≥ {} **且** 最高名次 ≤ {} **且** 含冲突信号词。".format(
            report["min_days"], report["main_min_titles"], report["main_max_rank"])
        + "\n>\n> 主档的意思不是“这就是真瓜”，而是“同一件事被写成多条词条、并且跨天还在榜，值得优先人工看”。",
        "（本次没有符合主档条件的簇）")

    multi_table(
        promo_items, "三、资讯宣传区（名次可能很高，但不是瓜）",
        "> 用户明确说过：“披荆斩棘成团名单”“微博视界大会座位”这类是泛娱乐资讯/活动话题，根本不是瓜。"
        "\n> 这里装的就是“三条硬指标都达标、但只有宣传信号词、没有冲突信号词”的簇，单独放一边。",
        "（本次没有资讯宣传簇）")

    multi_table(
        secondary_items, "四、次档（低优先：跨天但硬指标没全中）",
        "> 跨 ≥ {} 天，但“词条 ≥ {}”“名次 ≤ {}”“含冲突信号”这三项里有一项没满足。".format(
            report["min_days"], report["main_min_titles"], report["main_max_rank"])
        + "\n> 单日出现的簇不会出现在这里——那条“一锤定音”的缝已经按用户要求取消。",
        "（本次没有次档簇）")

    # ---------------- 热度门槛拦截清单 ----------------
    # 分档够格（主档/资讯宣传/次档）但热度不达标的簇：按用户 2026-11-07 口径，
    # 这些只能列“观察”，不得报为入选，所以单独列出来，避免它们混在正常档位里被误报。
    lines.append("## 五、被热度门槛拦下的簇（分档够格，但只能列“观察”）")
    lines.append("")
    lines.append("> 门槛：① 有关联词条进过热搜前 {} 名；② 在榜 ≥ {} 天。两项缺一即为“观察”。".format(
        stats["heatRankLimit"], stats["heatMinDays"]))
    lines.append("")
    heat_blocked = stats.get("heatBlockedReportable") or []
    if not heat_blocked:
        lines.append("（本次没有被拦下的簇）")
        lines.append("")
    else:
        lines.append("| 簇 | 当前档位 | 最高名次 | 进前10 | 在榜天数 | 卡在哪一条 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        bucket_name = {"main": "主档", "promo": "资讯宣传区",
                       "secondary": "次档", "rejected": "剔除区"}
        for cluster in heat_blocked:
            fail = []
            if not cluster["heatTop10"]:
                fail.append("未进前 {}（最高 {}）".format(
                    stats["heatRankLimit"], _rank_text(cluster["maxRank"])))
            if not cluster["heatDaysOk"]:
                fail.append("在榜不足 {} 天（实测 {} 天）".format(
                    stats["heatMinDays"], cluster["days"]))
            lines.append("| {} | {} | {} | {} | {} | {} |".format(
                _md_cell(cluster["root"]), bucket_name[cluster["bucket"]],
                _rank_text(cluster["maxRank"]),
                "是" if cluster["heatTop10"] else "否",
                cluster["days"], _md_cell("；".join(fail))))
        lines.append("")

    # ---------------- 红线清单（只标不删） ----------------
    lines.append("## 六、红线复核清单（只打标不删除）")
    lines.append("")
    lines.append("> 四条红线：灾难事故 / 未成年人 / 真实痛苦 / 无价值谣言。")
    lines.append("> 命中红线的簇若原本够主档，会被**降级到次档**并保留在这里，由人决定排除还是照常看。")
    lines.append("")
    red_hits = [c for c in clusters if c["redlines"]]
    if not red_hits:
        lines.append("（本次没有命中红线的簇）")
        lines.append("")
    else:
        lines.append("| 簇 | 红线 | 命中的词 | 词条示例 | 当前档位 |")
        lines.append("| --- | --- | --- | --- | --- |")
        bucket_name = {"main": "主档", "promo": "资讯宣传区",
                       "secondary": "次档", "rejected": "剔除区"}
        for cluster in red_hits:
            for tag in cluster["redlines"]:
                lines.append("| {} | {} | {} | {} | {} |".format(
                    _md_cell(cluster["root"]), tag["label"], tag["word"],
                    _md_cell(tag.get("title", ""))[:60], bucket_name[cluster["bucket"]]))
        lines.append("")

    lines.append("### 中性提示（不构成剔除理由）")
    lines.append("")
    lines.append("> 公关动作提示 / 偷拍相关提示 / 接触行为提示只是提示“这条词条涉及什么”。"
                 "\n> 用户已纠正：旧的三条性质类排除作废，真正的淘汰理由是“不够火”，不是“性质不宜”。")
    lines.append("")
    hint_hits = [c for c in clusters if c["hints"]]
    if not hint_hits:
        lines.append("（本次没有中性提示）")
        lines.append("")
    else:
        lines.append("| 簇 | 提示 | 命中的词 | 词条示例 |")
        lines.append("| --- | --- | --- | --- |")
        for cluster in hint_hits[:60]:
            for tag in cluster["hints"]:
                lines.append("| {} | {} | {} | {} |".format(
                    _md_cell(cluster["root"]), tag["label"], tag["word"],
                    _md_cell(tag.get("title", ""))[:60]))
        if len(hint_hits) > 60:
            lines.append("| … | 还有 {} 簇未列出 | — | — |".format(len(hint_hits) - 60))
        lines.append("")

    # ---------------- 高热度但持续性不足（优先人工清单之二） ----------------
    # 2026-12-02 用户新增：进过前 10、但因为“跨天 < 3”被剔的簇单独列出，
    # 避免单日/两日爆点（如恋情官宣）被埋进剔除区。不改变分档，只做提示。
    heat_short = [c for c in rejected_items if c["heatTop10"]]
    lines.append("## 六·补、高热度但持续性不足（进过前 10、跨天 < 3，建议人工看一眼）")
    lines.append("")
    lines.append("> 这些簇名次够硬（进过前 10），只是没撑满 3 天，按现有硬门槛进了剔除区。"
                 "单独列出，方便判断是不是“一夜爆红”的新瓜。")
    lines.append("")
    if not heat_short:
        lines.append("（无）")
        lines.append("")
    else:
        lines.append("| 簇 | 最高名次 | 在榜天数 | 类型标签 | 剔除原因 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for cluster in heat_short:
            lines.append("| {} | {} | {} | {} | {} |".format(
                _md_cell(cluster["root"]), _rank_text(cluster["maxRank"]),
                cluster["days"], _md_cell(cluster.get("typeTag", "")),
                _md_cell(cluster["reason"])))
        lines.append("")

    # ---------------- 剔除区（尾部） ----------------
    lines.append("## 七、剔除区（放报告尾部，保留可查，不进主档）")
    lines.append("")
    lines.append("> 只单日出现过的、或“词条≥3”与“名次≤10”两条硬指标都不满足的簇。"
                 "\n> 保留在这里只是方便你回头查；按用户口径它们不算真瓜。")
    lines.append("")
    if not rejected_items:
        lines.append("（无）")
        lines.append("")
    else:
        lines.append("| 簇 | 词条数 | 最高名次 | 进前10 | 在榜天数 | 剔除原因 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for cluster in rejected_items:
            lines.append("| {} | {} | {} | {} | {} | {} |".format(
                _md_cell(cluster["root"]), cluster["titleCount"],
                _rank_text(cluster["maxRank"]),
                "是" if cluster["heatTop10"] else "否",
                cluster["days"], _md_cell(cluster["reason"])))
        lines.append("")

    # ---------------- 未抽到实体的散装词条 ----------------
    # 优先清单（2026-12-02 用户新增）：词库认不出实体、但名次已进前 5 的词条，
    # 单独列在最前面，避免新瓜因为“词库没人名”而隐形。补词库后会自动归簇。
    priority_orphans = [r for r in orphans
                        if r["maxRank"] is not None and r["maxRank"] <= 5]
    rest_orphans = [r for r in orphans if r not in priority_orphans]

    lines.append("### 附录 A：优先人工判定（未抽到实体，但名次 ≤ 5）")
    lines.append("")
    lines.append("> 词库里没有对应人名/事件名，程序认不出实体，进不了簇；"
                 "但名次已进前 5，值得人工看一眼是不是新瓜。补进词库后会自动归类。")
    lines.append("")
    if not priority_orphans:
        lines.append("（无）")
        lines.append("")
    else:
        lines.append("| 词条 | 最高名次 | 跨天数 | 首次 / 末次 |")
        lines.append("| --- | --- | --- | --- |")
        for record in priority_orphans:
            lines.append("| {} | {} | {} | {} |".format(
                _md_cell(record["title"]), _rank_text(record["maxRank"]),
                record["days"], _record_time(record)))
        lines.append("")

    lines.append("### 附录 B：其余未抽到实体的词条（名次 6–10）")
    lines.append("")
    if not rest_orphans:
        lines.append("（无）")
        lines.append("")
    else:
        lines.append("| 词条 | 最高名次 | 跨天数 | 首次 / 末次 |")
        lines.append("| --- | --- | --- | --- |")
        for record in rest_orphans[:40]:
            lines.append("| {} | {} | {} | {} |".format(
                _md_cell(record["title"]), _rank_text(record["maxRank"]),
                record["days"], _record_time(record)))
        if len(rest_orphans) > 40:
            lines.append("| … | 还有 {} 条未列出 | — | — |".format(len(rest_orphans) - 40))
        lines.append("")

    # ---------------- 主档逐簇明细 ----------------
    lines.append("## 八、主档逐簇明细（簇内原始词条：词条名 + 名次 + 时刻）")
    lines.append("")
    if not main_items:
        lines.append("（本次没有主档簇）")
        lines.append("")
    for index, cluster in enumerate(main_items, start=1):
        names = "、".join(e["name"] for e in cluster["entities"])
        lines.append("### 主档 {}. {}（{}）".format(index, cluster["root"], cluster["typeTag"]))
        lines.append("")
        lines.append("- 涉及实体 {} 个：{}".format(cluster["entityCount"], names))
        rank_note = ""
        if cluster.get("maxRankAll") is not None and cluster.get("maxRankAll") != cluster["maxRank"]:
            rank_note = "（含宣传/正面词条时是 {}）".format(_rank_text(cluster.get("maxRankAll")))
        lines.append("- 词条串长度：{} 条；最高名次 {}{}；跨 {} 天（{}）".format(
            cluster["titleCount"], _rank_text(cluster["maxRank"]), rank_note,
            cluster["days"], "、".join(cluster["dates"])))
        lines.append("- 首次 {}；末次 {}".format(cluster["firstSeen"], cluster["lastSeen"]))
        lines.append("- 判入主档的依据：{}".format(cluster["reason"]))
        if cluster["hints"]:
            lines.append("- 中性提示：{}".format(
                "、".join("{}（命中“{}”）".format(t["label"], t["word"]) for t in cluster["hints"])))
        lines.append("")
        for member in cluster["members"]:
            lines.append("  - {}　｜　最高名次 {}　｜　{}　｜　出现 {} 次　｜　逐次名次：{}"
                         "　｜　出处：[微博原链接]({})".format(
                             member["title"], _rank_text(member["maxRank"]),
                             _record_time(member), member["appearances"],
                             _rank_history_text(member), member["url"]))
        lines.append("")

    # ---------------- 同作品归并记录 ----------------
    merges = stats.get("merges") or []
    lines.append("## 八·补、同作品归并记录（同一档综艺/剧集一周只占一格）")
    lines.append("")
    lines.append("> 2026-12-11 用户规则：同一档综艺/剧集的多个簇，一周只占一格，把位置让给别的瓜。")
    lines.append("> 下表的明星簇已并进对应作品簇，不再单独占一个瓜位。若发现并错了，"
                 "把 cluster_rules.json 里的“同一作品只占一格”改成 false 即可关闭。")
    lines.append("")
    if not merges:
        lines.append("（本次没有触发归并）")
        lines.append("")
    else:
        lines.append("| 作品簇 | 并入的明星簇 | 并入词条数 | 该明星簇原最高名次 |")
        lines.append("| --- | --- | --- | --- |")
        for item in merges:
            lines.append("| {} | {} | {} 条 | {} |".format(
                _md_cell(item["work"]), _md_cell(item["absorbed"]),
                item["titles"], _rank_text(item["bestRank"])))
        lines.append("")

    # ---------------- 已知局限 ----------------
    lines.append("## 九、已知局限与口径说明")
    lines.append("")
    for note in meta["notes"]:
        lines.append("- " + note)
    lines.append("")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_cluster_outputs(pool, lexicon, meta, out_dir, date_tag, rules_path):
    """
    做什么：第二阶段的总入口——先把候选词条聚成簇，再写出 md / js 两个文件。
    参数：
        pool       —— 第一阶段的 CandidatePool 对象（词条账本）
        lexicon    —— 词库对象（load_lexicon 的返回值）
        meta       —— 第一阶段生成的信息字典（覆盖日期、每日快照、备注等，会被复用并补充）
        out_dir    —— 输出目录（Path）
        date_tag   —— 文件名里的日期串，如 "20261104"
        rules_path —— cluster_rules.json 的路径
    返回：统计字典（见 build_clusters 的 stats，另外补上 files 列表）。
    说明：只有“未被剔除”的候选词条参与聚类；被剔除词条不会出现在候选簇里。
    """
    rules = load_rules(rules_path)
    records = pool.records()

    candidates = []
    for record in records:
        verdict = classify_title(record["title"], lexicon)
        if verdict["level"] == "excluded":
            continue
        # 软领域（体育/财经/科技/社科）要够热才参与聚类，口径与第一阶段一致
        if verdict["level"] == "domain" and not passes_soft_threshold(record, lexicon):
            continue
        item = dict(record)
        item["level"] = verdict["level"]
        item["domains"] = verdict.get("soft_domain", [])
        candidates.append(item)

    built = build_clusters(candidates, lexicon, rules)
    stats = built["stats"]
    # 把“同作品归并记录”和“软领域门槛”塞进 stats，写报告时直接取用（不改函数签名）
    stats["merges"] = built.get("merges", [])
    stats["softThreshold"] = lexicon.get("soft_threshold", {})
    stats["files"] = []

    cluster_meta = {
        "dateTag": date_tag,
        "generatedAt": meta["generatedAt"],
        "range": meta["range"],
        "dayTable": meta["dayTable"],
        "stats": stats,
        "report": rules["report"],
        "redlineGroups": [{"label": g["label"], "why": g["why"], "words": g["words"]}
                          for g in rules["redlines"]],
        "hintGroups": [{"label": g["label"], "why": g["why"], "words": g["words"]}
                       for g in rules["hints"]],
        "typeRules": [{"label": r["label"], "words": r["words"]} for r in rules["type_rules"]],
        "notes": list(meta["notes"]) + [
            "本文件是第二阶段输出：只负责“按明确实体把词条串起来 + 分档 + 机械打标 + 粗略类型标签”，不做选瓜判定。",
            "最终口径（2026-11-04 第二次修订）：持续性=跨 ≥{} 天（配置文件可改）；在榜前列=簇内最高名次 ≤{}；"
            "热度按方案 A 采信存档数据，不要求官方千万级数字；主档簇内必须含冲突性信号词。".format(
                rules["report"]["min_days"], rules["report"]["main_max_rank"]),
            "“一锤定音（单日但名次≤3 可进次档）”这条缝已按用户要求取消：一锤子砸完后续无词条＝无热度无二次传播，不算瓜。",
            "“实锤”已从门槛删除（不做来源 A/B/C 分级）；每簇仍保留“证据出处/原链接”，仅作资料展示，不参与判定。",
            "纯宣传词条（播出/名单/收视/票房/开播/定档/预约/造型/大会/座位…）单独归“资讯宣传区”，不进主档。",
            "2026-12-11 新增：体育/财经/科技数码/社科言论改为“软领域”——不直接剔除，够热（进前 10 或在榜 ≥2 天）才算候选；时政/军事/灾害/种族宗教仍硬剔除。",
            "2026-12-11 新增：计算簇名次时，宣传词条与正面词条不参与，避免正面新闻抬高整簇名次。",
            "2026-12-11 新增：同一档综艺/剧集的多个簇，一周只占一格（明星簇并入作品簇），明细见“八·补”。",
            "四条伦理红线（灾难事故/未成年人/真实痛苦/无价值谣言）只打标不删除；命中且原本够主档的会降级到次档并标注“红线复核”。",
            "旧的性质类排除（骚扰/偷拍/声明辟谣）已全部作废——真正的淘汰理由是“不够火”，不是“性质不宜”。",
            "聚类只按明确实体（词库人名/节目/作品/机构 + X说/X回应/X官宣 等句式），不同实体之间不做合并；一颗瓜可能被拆成节目一簇、主演各一簇。",
            "类型标签（对撕/翻车/恋情/资讯活动…）是关键词启发式，不是判定结论。",
            "快照稀疏会低估热度：存档多数日期每天只有 2~5 次快照，词条可能没被抓到，跨天数与词条数都可能偏低，持续性门槛因此可能误杀。",
            "没有抽到任何实体的词条不会进簇；名次 ≤10 的放在附录里供人工抽查（其中名次 ≤5 的单列为附录 A 优先清单），其余仍保留在第一阶段候选池里。",
        ],
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / "候选簇_{}.md".format(date_tag)
    js_path = out_dir / "候选簇_{}.js".format(date_tag)
    _write_md(md_path, cluster_meta, built["clusters"], built["orphans"], stats)
    _write_js(js_path, cluster_meta, built["clusters"])

    stats["files"].append(str(md_path))
    stats["files"].append(str(js_path))
    return stats
