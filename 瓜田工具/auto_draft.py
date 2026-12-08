# -*- coding: utf-8 -*-
"""
auto_draft.py —— 跑批后自动生成「待写入面板草案」

它做什么：
    1. 找到最新一期 候选簇_YYYYMMDD.md，读出主档每一簇的实体、词条、名次；
    2. 读 melon-data.js，把已有 20+ 颗瓜的实体（STARS 表 + 瓜名）建成索引；
    3. 用实体把候选簇对到已有瓜上：
         - 对得上且唯一 → 自动拼一条“建议追加的时间线节点”；
         - 对不上 / 对到多个瓜 → 单独列进“需人工判断”，附词条清单；
    4. 把结果写到 输出/待写入草案_YYYYMMDD.md。

它不做什么：
    只读，不修改 melon-data.js、不改面板 HTML、不改任何抓取配置。
    最终写不写、怎么写，仍然由人（或助手）确认。

用法：
    python auto_draft.py                 # 自动找最新一期候选簇
    python auto_draft.py 候选簇_20261207.md   # 指定某一期
"""

import io
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE, "输出")
PANEL = os.path.join(os.path.dirname(BASE), "melon-data.js")

# 人工维护的别名表：候选簇的根实体 → 面板瓜 id。
# 有些簇的名字（比如节目名）不在任何一颗瓜的 STARS 里，但确实属于某颗瓜的时间线，
# 就在这里手工指定。以后出现同类情况，往这里加一行即可。
ALIAS = {
    "后会友期": "g15",   # 节目名，归到以节目为主线的“马天宇张萌删好友”那颗
}


def latest_cluster_file():
    """找到输出目录里日期最新的 候选簇_*.md，返回完整路径；找不到返回 None。"""
    if not os.path.isdir(OUT_DIR):
        return None
    cands = [f for f in os.listdir(OUT_DIR)
             if re.match(r"^候选簇_\d{8}\.md$", f)]
    if not cands:
        return None
    cands.sort(reverse=True)
    return os.path.join(OUT_DIR, cands[0])


def load_panel(path):
    """
    读取 melon-data.js，抽出两颗“索引”：
      pow_ids: {gid: 瓜名}       —— 每颗瓜的 id 和名字
      stars  : {gid: [实体名]}   —— 每颗瓜关联的艺人/事件实体（STARS 表）
    返回 (pow_ids, stars)。
    """
    if not os.path.isfile(path):
        return {}, {}
    src = io.open(path, "r", encoding="utf-8").read()

    # 1) 抓 {id:"gXX", name:"..."}
    name_map = {}
    for gid, name in re.findall(r'\{id:"(g\d+)",\s*name:"([^"]+)"', src):
        name_map[gid] = name

    # 2) 抓 STARS 表（块内形如 g23:["白小纯","青稚"]）
    stars = {}
    m = re.search(r"const\s+STARS\s*=\s*\{(.*?)\n\};", src, re.S)
    if m:
        for gid, body in re.findall(r"(g\d+)\s*:\s*\[([^\]]*)\]", m.group(1)):
            stars[gid] = re.findall(r'"([^"]+)"', body)
    return name_map, stars


def parse_window(md_text):
    """从报告标题里取时间窗口，如 '# 候选簇（2026-12-01 ~ 2026-12-07）'。"""
    m = re.search(r"候选簇（(\d{4}-\d{2}-\d{2})\s*~\s*(\d{4}-\d{2}-\d{2})）", md_text)
    if not m:
        return "", ""
    return m.group(1), m.group(2)


def load_main_clusters(md_text):
    """
    解析“## 八、主档逐簇明细”里的每一簇。

    返回列表，每项形如：
      {
        "root": "白小纯",                 # 簇的代表实体
        "type": "翻车/塌房",              # 报告给的类型标签
        "entities": ["白小纯", "青稚"],   # 涉及的全部实体
        "items": [{"title": "...", "rank": 2, "time": "2026-12-04 22:25"}, ...]
      }
    """
    clusters = []
    cur = None
    for ln in md_text.splitlines():
        # 簇标题：### 主档 2. 白小纯（翻车/塌房）
        m = re.match(r"^### 主档 \d+\.\s*(.+?)（(.+?)）\s*$", ln)
        if m:
            cur = {"root": m.group(1).strip(), "type": m.group(2).strip(),
                   "entities": [], "items": []}
            clusters.append(cur)
            continue

        # 遇到下一个二级标题，说明主档明细结束
        if ln.startswith("## "):
            cur = None
            continue

        if cur is None:
            continue

        # 涉及实体：- 涉及实体 2 个：白小纯、青稚
        m2 = re.match(r"^- 涉及实体 \d+ 个：(.+)$", ln)
        if m2:
            cur["entities"] = [x.strip() for x in m2.group(1).split("、") if x.strip()]
            continue

        # 词条行：  - 白小纯已和好　｜　最高名次 16　｜　2026-12-04 22:25　｜　...
        m3 = re.match(r"^\s+- (.+?)　｜　最高名次 (\d+)　｜　(.+?)　｜", ln)
        if m3:
            cur["items"].append({
                "title": m3.group(1).strip(),
                "rank": int(m3.group(2)),
                "time": m3.group(3).strip(),
            })
    return clusters


def build_index(name_map, stars):
    """
    建立“实体名 → 瓜 id 列表”的反向索引。
    同时把瓜名本身也当实体（比如“青稚崩溃风波与退役传闻”里含“青稚”）。
    """
    idx = {}
    for gid, names in stars.items():
        for nm in names:
            idx.setdefault(nm, set()).add(gid)
    for gid, name in name_map.items():
        idx.setdefault(name, set()).add(gid)
    return idx


def match_cluster(cluster, idx, stars):
    """
    把一簇候选对到面板已有瓜上。

    匹配顺序（从严到宽）：
      1. 人工别名表 ALIAS 里直接指定的，优先；
      2. 簇的“根实体”在 STARS 里命中且唯一 → 直接归入；
      3. 根实体命中多颗瓜时，优先“STARS 第一位就是它”的那颗
         （比如“青稚”同属 g23、g25，但 g25 把青稚排在第一位，就归 g25）；
      4. 根实体完全没命中，才用其它实体兜底；
      5. 仍然多义 → 返回多个，交人工。

    返回：命中的瓜 id 集合（空集=可能是新瓜）。
    """
    root = cluster["root"]
    if root in ALIAS:
        return {ALIAS[root]}

    hits = set(idx.get(root, ()))
    if len(hits) == 1:
        return hits
    if len(hits) > 1:
        primary = {g for g in hits if stars.get(g) and stars[g][0] == root}
        if len(primary) == 1:
            return primary
        return hits

    others = set()
    for nm in cluster["entities"]:
        others |= set(idx.get(nm, ()))
    return others


def suggest_node(cluster, start, end):
    """
    自动拼一条建议追加的时间线节点（只取名次最好的前 4 条词条）。
    返回 (节点代码, 依据说明)，节点代码形如：
      {d:"12.02–12.07",t:"#A# 第2位、#B# 第6位"}
    """
    items = sorted(cluster["items"], key=lambda x: x["rank"])[:4]
    if not items:
        return "", ""
    parts = ["{} 第{}位".format(i["title"], i["rank"]) for i in items]
    tag = ""
    if start and end:
        tag = "{}–{}".format(start[5:].replace("-", "."), end[5:].replace("-", "."))
    code = '{{d:"{}",t:"{}"}}'.format(tag, "、".join(parts))
    detail = "；".join("{}（{}，#{}）".format(i["title"], i["time"], i["rank"])
                      for i in items)
    return code, detail


def main():
    """主流程：找文件 → 读数据 → 分类 → 写草案。"""
    if len(sys.argv) > 1:
        md_path = sys.argv[1]
        if not os.path.isabs(md_path):
            md_path = os.path.join(OUT_DIR, md_path)
    else:
        md_path = latest_cluster_file()

    if not md_path or not os.path.isfile(md_path):
        print("没有找到候选簇报告，请先跑批。")
        return

    md_text = io.open(md_path, "r", encoding="utf-8").read()
    start, end = parse_window(md_text)
    clusters = load_main_clusters(md_text)
    name_map, stars = load_panel(PANEL)
    idx = build_index(name_map, stars)

    auto, manual = [], []
    for c in clusters:
        hits = match_cluster(c, idx, stars)
        if len(hits) == 1:
            auto.append((c, hits.pop()))
        else:
            manual.append((c, sorted(hits)))

    date_tag = re.search(r"(\d{8})", os.path.basename(md_path)).group(1)
    lines = []
    lines.append("# 待写入面板草案 {}".format(date_tag))
    lines.append("")
    lines.append("- 数据窗口：{} ~ {}".format(start or "(未识别)", end or "(未识别)"))
    lines.append("- 来源：{}".format(os.path.basename(md_path)))
    lines.append("- 说明：本文件只是草稿，不写面板；确认后再落到 melon-data.js。")
    lines.append("")

    lines.append("## 一、可自动归入已有瓜（{} 簇）".format(len(auto)))
    lines.append("")
    if not auto:
        lines.append("（无）")
        lines.append("")
    for c, gid in auto:
        code, detail = suggest_node(c, start, end)
        lines.append("### {} → {} {}".format(c["root"], gid, name_map.get(gid, "")))
        lines.append("")
        lines.append("- 类型：{}；实体：{}".format(c["type"], "、".join(c["entities"])))
        lines.append("- 建议追加节点：")
        lines.append("")
        lines.append("```js")
        lines.append(code)
        lines.append("```")
        lines.append("")
        lines.append("- 依据词条：{}".format(detail))
        lines.append("")

    lines.append("## 二、需人工判断（{} 簇）".format(len(manual)))
    lines.append("")
    if not manual:
        lines.append("（无）")
        lines.append("")
    for c, hits in manual:
        reason = "面板里没有对应实体，可能是新瓜" if not hits else \
                 "命中多颗瓜：{}，需判断归到哪颗".format("、".join(hits))
        lines.append("### {}（{}）｜{} 条｜最高 #{}".format(
            c["root"], c["type"], len(c["items"]),
            min([i["rank"] for i in c["items"]]) if c["items"] else "-"))
        lines.append("")
        lines.append("- {}".format(reason))
        lines.append("- 词条：")
        for i in sorted(c["items"], key=lambda x: x["rank"])[:6]:
            lines.append("  - {}（#{}，{}）".format(i["title"], i["rank"], i["time"]))
        lines.append("")

    out_path = os.path.join(OUT_DIR, "待写入草案_{}.md".format(date_tag))
    io.open(out_path, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
    print("草案已生成：{}".format(out_path))
    print("可自动归入 {} 簇，需人工判断 {} 簇".format(len(auto), len(manual)))


if __name__ == "__main__":
    main()
