#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
entertainment_filter.py —— 娱乐相关性“初筛”

这个文件是干什么的：
    热搜里混着体育比分、财经、时政、灾害新闻……这些和“吃瓜”无关，先做一轮粗筛。
    规则全部放在同目录的 lexicon_娱乐词库.json 里（要加明星、加剧名、加排除词，
    只改那个 json 文件，不用动代码）。

判定逻辑（宁可多留，不可错杀）：
    1) 命中“娱乐词库”（明星 / 影视综艺 / 平台 / 娱乐关键词）→ 标为 hit（候选）
    2) 没命中娱乐词库，但命中“排除词”（体育、财经、时政等）→ 标为 excluded（剔除）
    3) 两边都没命中 → 标为 unknown（待人工判定），默认仍然保留在候选池里

怎么被调用：
    不单独运行，由 candidate_builder.py / run_pipeline.py 导入使用。
"""

import json
import re
from pathlib import Path


def load_lexicon(path):
    """
    做什么：读取词库 JSON，并把“排除词”的各个分组压平成一个列表。
    参数：path —— 词库文件路径（通常是 瓜田工具/lexicon_娱乐词库.json）。
    返回：字典 {
        "include_terms": [(词, 分组名), ...]  娱乐相关词，命中就算候选,
        "exclude_terms": [(词, 分组名), ...]  明显无关词，命中就剔除,
        "meta": 原始 JSON
    }
    说明：返回的是“列表 + 分组名”，方便后面在报告里说明“因为哪个词命中/被剔除”。
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    include_terms = []
    for group in ("明星艺人", "影视综艺作品", "平台与机构", "娱乐关键词"):
        for term in data.get(group, []):
            include_terms.append((term, group))
    exclude_terms = []
    for group, words in data.get("排除词", {}).items():
        for term in words:
            exclude_terms.append((term, group))
    return {"include_terms": include_terms, "exclude_terms": exclude_terms, "meta": data}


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
        "level": "hit"（命中娱乐词库）/ "excluded"（命中排除词）/ "unknown"（两边都没中）,
        "matched": 命中的娱乐词列表（最多 5 个，用于说明为什么保留）,
        "excluded_by": 命中的排除词列表（最多 5 个，用于说明为什么剔除）
    }
    说明：如果同时命中娱乐词和排除词，以娱乐词优先（宁多留），level 仍是 hit，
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

    if matched:
        level = "hit"
    elif excluded_by:
        level = "excluded"
    else:
        level = "unknown"

    return {"level": level, "matched": matched, "excluded_by": excluded_by}
