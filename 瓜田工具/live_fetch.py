# -*- coding: utf-8 -*-
r"""
live_fetch.py —— “跑一次就抓一次”的热搜快照器（解决存档快照太稀疏的补充手段）

【重要背景：为什么不用微博官方榜单页】
    实测微博官方榜单页 https://s.weibo.com/top/summary 匿名抓不到：
        - 不带 UA：HTTP 432（拒绝访问），响应体为空
        - 带浏览器 UA / Referer：HTTP 302，跳转到 passport.weibo.com 的
          “Sina Visitor System”验证页，最终只拿到 9KB 验证页，没有榜单 HTML
    所以本脚本不去碰微博官方页（也不走任何需要登录态的接口），
    而是改用已实测可用、可匿名访问的第三方公开接口：
        https://60s.viki.moe/v2/weibo
    它是聚合站，返回 JSON（标题 + 热度值 + 链接），不带微博原始 band_rank，
    本脚本按数组顺序记名次（第 1 条=1）。

【这个文件干什么】
    每次运行抓一次当前热搜，把“原始 JSON + 便于人看的 Markdown”存到：
        缓存/live/YYYYMMDD_HHMM.json
        缓存/live/YYYYMMDD_HHMM.md
    这样以后就能回答“某词条在某个时刻排第几”，补上存档只有 3~5 个快照的缺口。
    脚本不做常驻、不定时，是否每小时跑一次由你自己决定（Windows 任务计划也行）。

【怎么运行】
    cd 瓜田工具
    python live_fetch.py                 # 抓一次；距上次快照不足 60 分钟会跳过
    python live_fetch.py --force         # 不管间隔，立刻抓一次
    python live_fetch.py --interval 30   # 把“最小间隔”改成 30 分钟
    python live_fetch.py --dir D:\别的目录

【输出】
    缓存/live/ 目录下的 .json 与 .md 快照文件（UTF-8）。
"""

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

import requests

# 北京时间（UTC+8）。所有快照时间都按北京时间记，避免和存档时间对不上。
BEIJING = dt.timezone(dt.timedelta(hours=8))

# 已实测可匿名访问的第三方聚合接口（不是微博官方接口）。
API_URL = "https://60s.viki.moe/v2/weibo"

# 默认最小间隔：60 分钟。用户要求“默认保守”。
DEFAULT_INTERVAL_MINUTES = 60

SCRIPT_DIR = Path(__file__).resolve().parent


def fetch_hot_list(timeout=20, retries=3):
    """
    做什么：调用公开接口抓“当前微博热搜”，失败会等一会再试。
    参数：
        timeout —— 单次请求最多等多少秒（默认 20 秒）
        retries —— 最多尝试几次（默认 3 次，含第 1 次）
    返回：列表，每项 {"rank": 名次, "title": 词条, "hot": 热度值, "link": 链接}
    说明：接口返回的数组顺序就是当前榜位顺序，所以第 1 条记名次 1。
          该接口没有微博原始 band_rank，置顶位也分不出来，这一点在文件头已说明。
    """
    last_error = ""
    for attempt in range(retries):
        try:
            resp = requests.get(API_URL, timeout=timeout,
                                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            if resp.status_code != 200:
                last_error = "HTTP {}：{}".format(resp.status_code, resp.text[:120])
                raise ValueError(last_error)
            data = resp.json()
            items = data.get("data") or data.get("list") or []
            if not isinstance(items, list) or not items:
                raise ValueError("接口返回里没有找到热搜数组（可能接口改了）")
            result = []
            for index, item in enumerate(items, start=1):
                title = str(item.get("title") or "").strip()
                if not title:
                    continue
                result.append({
                    "rank": index,
                    "title": title,
                    "hot": item.get("hot_value") or item.get("hot") or item.get("num"),
                    "link": item.get("url") or item.get("link") or "",
                })
            return result
        except (requests.RequestException, ValueError) as exc:
            last_error = str(exc)
            if attempt < retries - 1:
                wait = 3 * (attempt + 1)   # 退避：等 3 秒、6 秒再试
                print("  抓取失败（{}），{} 秒后重试…".format(last_error, wait))
                time.sleep(wait)
    raise SystemExit("抓取失败（已重试 {} 次）：{}".format(retries, last_error))


def latest_snapshot_age_minutes(folder):
    """
    做什么：看这个目录里最近一次快照是几分钟前抓的，用来遵守“最小间隔”。
    参数：folder —— 快照目录（Path）。
    返回：分钟数（浮点数）；一条快照都没有时返回 None。
    """
    files = sorted(folder.glob("*.json"))
    if not files:
        return None
    newest = max(files, key=lambda p: p.stat().st_mtime)
    return (time.time() - newest.stat().st_mtime) / 60.0


def save_snapshot(items, folder, now):
    """
    做什么：把这次抓到的榜单写成 .json（原始数据）和 .md（方便人看）两个文件。
    参数：
        items  —— fetch_hot_list 返回的列表
        folder —— 存放快照的目录
        now    —— 抓取时刻（datetime，北京时间）
    返回：写出的两个文件路径（元组）。
    说明：文件名精确到分钟，同一分钟重复运行会覆盖同名文件（避免生成大量重复快照）。
    """
    folder.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d_%H%M")
    json_path = folder / "{}.json".format(stamp)
    md_path = folder / "{}.md".format(stamp)

    payload = {
        "capturedAt": now.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "60s.viki.moe（第三方聚合，非微博官方）",
        "note": "名次按接口数组顺序；无微博原始 band_rank，置顶位无法单独识别。",
        "items": items,
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# 实时热搜快照 {}".format(now.strftime("%Y-%m-%d %H:%M")),
        "",
        "- 来源：60s.viki.moe（第三方聚合，非微博官方；微博官方页匿名抓取被 432/访客验证拦截）",
        "- 名次：接口数组顺序；无 band_rank，置顶位无法单独识别",
        "- 共 {} 条".format(len(items)),
        "",
        "| 名次 | 词条 | 热度值 |",
        "| --- | --- | --- |",
    ]
    for item in items:
        lines.append("| {} | {} | {} |".format(
            item["rank"],
            item["title"].replace("|", "\\|"),
            item["hot"] if item["hot"] is not None else "—"))
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path


def main():
    """
    做什么：命令行入口——检查间隔、抓一次、落盘、打印结果。
    参数：无（从命令行读 --interval / --force / --dir）。
    返回：无。
    """
    parser = argparse.ArgumentParser(description="抓一次当前微博热搜快照（第三方公开接口）")
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL_MINUTES,
                        help="最小间隔（分钟），默认 60；距上次快照不足这个时间就跳过")
    parser.add_argument("--force", action="store_true", help="忽略最小间隔，立刻抓一次")
    parser.add_argument("--dir", type=str, default=str(SCRIPT_DIR / "缓存" / "live"),
                        help="快照存放目录，默认 缓存/live/")
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    folder = Path(args.dir)
    now = dt.datetime.now(BEIJING)

    # 频率保护：避免手滑连续运行把对方接口打爆，也避免生成一堆同分钟的重复快照。
    age = latest_snapshot_age_minutes(folder)
    if not args.force and age is not None and age < args.interval:
        print("上次快照是 {:.0f} 分钟前抓的，未达到最小间隔 {} 分钟。".format(age, args.interval))
        print("如果确实要现在再抓一次，加 --force。")
        return

    print("正在抓取当前热搜（来源：60s.viki.moe 公开接口）…")
    items = fetch_hot_list()
    json_path, md_path = save_snapshot(items, folder, now)
    print("抓取成功：{} 条".format(len(items)))
    print("  " + str(json_path))
    print("  " + str(md_path))
    print("提示：本脚本只抓一次；要每小时自动跑，请自己用 Windows 任务计划调用它。")


if __name__ == "__main__":
    main()
