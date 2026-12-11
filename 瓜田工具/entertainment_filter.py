#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
entertainment_filter.py —— 娱乐相关性“初筛”

这个文件是干什么的：
    热搜里混着体育比分、财经、时政、灾害新闻……这些和“吃瓜”无关，先做一轮粗筛。
    规则全部放在同目录的 lexicon_娱乐词库.json 里（要加明星、加剧名、加排除词，
    只改那个 json 文件，不用动代码）。

判定逻辑（宁可多留，不可错杀；2026-12-11 修订）：
    1) 命中“娱乐词库”（明星 / 影视综艺 / 平台 / 娱乐关键词 / 破圈人物）→ 标为 hit（候选）
    2) 没命中娱乐词库，但命中“排除词”（时政、军事、灾害、种族宗教、民生、公益）→ 标为 excluded（剔除）
    3) 没命中娱乐词库、也没命中硬排除词，但命中“软领域词”（体育 / 财经 / 科技数码 / 社科言论）
       → 标为 domain（软领域候选）。这些领域也会冒出传播很广的“广义瓜”，所以不直接剔除，
         但要求够热（名次靠前或在榜够久）才真正留下，门槛见词库末尾的“软领域门槛”。
    4) 三类都没命中 → 标为 unknown（待人工判定），默认仍然保留在候选池里

怎么被调用：
    不单独运行，由 candidate_builder.py / run_pipeline.py 导入使用。
"""

import json
import re
from pathlib import Path

# 词库里算“娱乐相关”的分组。新增的“破圈人物”放科技/财经/AI 名人（黄仁勋、马斯克、OpenAI 等），
# 他们的事件常常不是传统娱乐，但传播热度很高，属于“广义瓜”。
INCLUDE_GROUPS = ("明星艺人", "影视综艺作品", "平台与机构", "娱乐关键词", "破圈人物")


def load_lexicon(path):
    """
    做什么：读取词库 JSON，并把词分成三类：娱乐词、硬排除词、软领域词。
    参数：path —— 词库文件路径（通常是 瓜田工具/lexicon_娱乐词库.json）。
    返回：字典 {
        "include_terms": [(词, 分组名), ...]  娱乐相关词，命中就算候选,
        "exclude_terms": [(词, 分组名), ...]  硬排除词（时政/灾害/种族宗教等），命中就剔除,
        "soft_terms":    [(词, 分组名), ...]  软领域词（体育/财经/科技/社科），命中只打领域标，热度够才留,
        "soft_threshold": {"maxRank": 10, "minDays": 2}  软领域的“够热门槛”,
        "meta": 原始 JSON
    }
    说明：返回的是“列表 + 分组名”，方便后面在报告里说明“因为哪个词命中/被剔除”。
          以“_”开头的键（比如 _说明）是给人看的注释，不参与匹配。
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    include_terms = []
    for group in INCLUDE_GROUPS:
        for term in data.get(group, []):
            include_terms.append((term, group))

    def flatten(section):
        """
        做什么：把“分组 → 词列表”的字典压平成一个列表。
        参数：section —— 例如 data["排除词"]。
        返回：[(词, 分组名), ...]；跳过 _ 开头的说明键。
        """
        result = []
        for group, words in section.items():
            if group.startswith("_"):
                continue
            for term in words:
                result.append((term, group))
        return result

    exclude_terms = flatten(data.get("排除词", {}))
    soft_terms = flatten(data.get("软领域词", {}))
    threshold_raw = data.get("软领域门槛", {})
    soft_threshold = {
        "maxRank": int(threshold_raw.get("进榜名次", 10)),
        "minDays": int(threshold_raw.get("在榜天数", 2)),
    }
    return {
        "include_terms": include_terms,
        "exclude_terms": exclude_terms,
        "soft_terms": soft_terms,
        "soft_threshold": soft_threshold,
        "meta": data,
    }


def _hit(text, term):
    """
    做什么：判断一个词是否出现在标题里。
    参数：
        text —— 已转小写的词条标题
        term —— 词库里的词（中文词或英文缩写）
    返回：True / False
    说明：英文/数字词（比如 WTT、NBA、iPhone）按“整词”匹配，避免 "AI" 命中 "said" 这类误伤；
          中文词直接做子串匹配（中文没有空格分词，子串匹配最稳）。
    """
    if not term:
        return False
    lowered = term.casefold()
    # 全是英文/数字/空格的词，用单词边界匹配
    if re.fullmatch(r"[0-9a-zA-Z][0-9a-zA-Z .&+-]*", term):
        pattern = r"(?<![0-9a-zA-Z])" + re.escape(lowered) + r"(?![0-9a-zA-Z])"
        return re.search(pattern, text) is not None
    return lowered in text


def classify_title(title, lexicon):
    """
    做什么：给一个词条判定“和娱乐吃瓜的相关程度”。
    参数：
        title   —— 词条标题（会先转小写再匹配，英文不区分大小写）
        lexicon —— load_lexicon() 返回的词典对象
    返回：字典 {
        "level": "hit"（娱乐词命中）/ "excluded"（硬排除词命中）/ "domain"（软领域命中）/ "unknown"（都没中）,
        "matched": 命中的娱乐词列表（最多 5 个，用于说明为什么保留）,
        "excluded_by": 命中的硬排除词列表（最多 5 个，用于说明为什么剔除）,
        "soft_domain": 命中的软领域名列表（如 ["体育赛事"]，最多 5 个，用于打领域标）
    }
    说明：优先级是 娱乐词 > 硬排除词 > 软领域 > 待人工。
          同时命中娱乐词和排除词时，以娱乐词优先（宁多留），level 仍是 hit，
          但 excluded_by 也会记录下来，方便人工复核。
    """
    text = title.casefold()
    matched = []
    for term, group in lexicon["include_terms"]:
        if _hit(text, term):
            matched.append("{}（{}）".format(term, group))
            if len(matched) >= 5:
                break
    excluded_by = []
    for term, group in lexicon["exclude_terms"]:
        if _hit(text, term):
            excluded_by.append("{}（{}）".format(term, group))
            if len(excluded_by) >= 5:
                break

    # 软领域只记“命中哪个领域”，不记具体词，避免报告太长
    soft_domain = []
    for term, group in lexicon.get("soft_terms", []):
        if group not in soft_domain and _hit(text, term):
            soft_domain.append(group)
            if len(soft_domain) >= 5:
                break

    if matched:
        level = "hit"
    elif excluded_by:
        level = "excluded"
    elif soft_domain:
        level = "domain"
    else:
        level = "unknown"

    return {"level": level, "matched": matched, "excluded_by": excluded_by,
            "soft_domain": soft_domain}


def passes_soft_threshold(record, lexicon):
    """
    做什么：判断一条“软领域”词条够不够热，够热才允许留在候选池里。
    参数：
        record  —— 候选池里的一条词条记录，至少有 maxRank（最好名次）和 days（在榜天数）
        lexicon —— load_lexicon() 返回的词典对象（用到 soft_threshold）
    返回：True（够热，保留）/ False（不够热，按剔除处理）。
    说明：满足任意一条就算够热——① 最高名次 ≤ 门槛名次；② 在榜天数 ≥ 门槛天数。
          这样既不会放进来一堆第 40 名的股价新闻，也不会把“只上榜一天但冲到第 3”的爆点误杀。
    """
    threshold = lexicon.get("soft_threshold") or {}
    max_rank = threshold.get("maxRank", 10)
    min_days = threshold.get("minDays", 2)
    rank = record.get("maxRank")
    days = record.get("days", 0) or 0
    if rank is not None and rank <= max_rank:
        return True
    return days >= min_days
