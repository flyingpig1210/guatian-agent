# -*- coding: utf-8 -*-
r"""
文件名：probe_summary_access.py
用途：实测微博官方榜单页 https://s.weibo.com/top/summary 能不能“匿名”抓到。
     本脚本只做探测，不写任何业务数据；目的是给用户一个基于真实状态码的结论，
     而不是凭猜测说“应该能抓”。

怎么运行（先在 PowerShell 里进入脚本所在目录）：
    cd 瓜田工具
    python probe_summary_access.py

限流纪律（脚本内部已强制遵守，不会打爆对方服务器）：
    - 总请求数固定 5 次（远低于用户要求的 15 次上限）
    - 任意两次请求之间强制等待 20 秒
    - 每次请求超时 20 秒，失败最多重试 0 次（探测阶段不要重试，避免误判为“被封”）

输出：
    只在终端打印结果，不落盘。若要保留，请自行重定向：
    python probe_summary_access.py > 探测结果_榜单页.txt 2>&1
"""

import sys
import time

import requests

# 被测地址：微博“实时热搜”总榜。
TARGET_URL = "https://s.weibo.com/top/summary"

# 常见浏览器 User-Agent。微博对没有 UA 的脚本请求通常更严格，所以对比测试。
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 两次请求之间的强制间隔（秒）。用户要求不少于 20 秒。
INTERVAL_SECONDS = 20

# 判断响应体特征的“关键词指纹”：
#   出现登录/验证字样 → 说明被要求登录或人机验证；
#   出现榜单结构字样 → 说明拿到了正常榜单 HTML。
FINGERPRINTS = {
    "登录引导": ["passport.weibo.com", "登录", "login"],
    "验证/拦截": ["验证码", "验证", "captcha", "访问过于频繁", "异常请求", "Sina Visitor System"],
    "榜单结构": ["<table", "band_rank", "实时热搜", "文娱榜", "热搜榜"],
}


def describe_body(text):
    """
    功能：把一段 HTML 响应体“体检”一下，用关键词判断它是正常榜单还是登录/验证页。
    参数 text：响应体全文（字符串）。
    返回值：一个字典，包含命中过哪些指纹、以及前 200 个字符的摘要（方便人工一眼判定）。
    """
    hits = {}
    for group, words in FINGERPRINTS.items():
        found = [w for w in words if w in text]
        if found:
            hits[group] = found
    # 把换行和连续空白压掉，避免打印出一大坨换行看不清。
    head = " ".join(text[:200].split())
    return {"hits": hits, "head": head}


def run_case(session, name, headers):
    """
    功能：发一次请求并打印“这次实验”的完整观测结果。
    参数 session：requests.Session，复用连接（更接近真实浏览器行为）。
    参数 name：这次实验的名字，例如“只用默认 UA”。
    参数 headers：这次请求要带的请求头字典。
    返回值：字典，含状态码、耗时、响应长度、跳转地址、指纹命中情况，供最后汇总判断。
    """
    started = time.time()
    try:
        resp = session.get(TARGET_URL, headers=headers, timeout=20, allow_redirects=False)
    except requests.RequestException as exc:
        # 网络层失败（超时、DNS、连接被重置）也算一种观测结果，不能直接崩。
        cost = time.time() - started
        print("[{}] 网络异常：{}（耗时 {:.1f}s）".format(name, exc, cost))
        return {"case": name, "error": str(exc), "status": None, "seconds": cost}

    cost = time.time() - started
    body = resp.text or ""
    info = describe_body(body)
    print("[{}] 状态码={} 耗时={:.1f}s 长度={} 跳转={}".format(
        name, resp.status_code, cost, len(body), resp.headers.get("Location", "-")
    ))
    print("    Set-Cookie 条数={}，Content-Type={}".format(
        len(resp.headers.get("Set-Cookie", "")), resp.headers.get("Content-Type", "-")
    ))
    print("    指纹命中={}".format(info["hits"] if info["hits"] else "无"))
    print("    开头 200 字：{}".format(info["head"]))
    return {
        "case": name,
        "status": resp.status_code,
        "seconds": cost,
        "length": len(body),
        "location": resp.headers.get("Location", ""),
        "hits": info["hits"],
        "session_cookies": list(session.cookies.keys()),
        "head": info["head"],
    }


def main():
    """
    功能：按“逐步加请求头”的顺序做 5 次受控实验，最后给出能否匿名抓取的结论。
    参数：无。
    返回值：无（结果打印到终端）。
    """
    # Windows 的 PowerShell 默认可能不是 UTF-8，这里强制 UTF-8，避免中文变乱码。
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    session = requests.Session()
    results = []

    cases = [
        ("1-裸请求（requests 默认 UA，无 Cookie）", {}),
        ("2-只加浏览器 UA", {"User-Agent": BROWSER_UA}),
        ("3-UA + Referer(weibo.com)", {
            "User-Agent": BROWSER_UA,
            "Referer": "https://weibo.com/",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }),
        ("4-UA + Referer + 更完整浏览器头", {
            "User-Agent": BROWSER_UA,
            "Referer": "https://s.weibo.com/top/summary",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "same-origin",
        }),
        ("5-复用同一会话再来一次（看稳定性/是否升级拦截）", {
            "User-Agent": BROWSER_UA,
            "Referer": "https://weibo.com/",
        }),
    ]

    for index, (name, headers) in enumerate(cases):
        if index > 0:
            print("\n--- 等待 {} 秒（遵守限流纪律）---".format(INTERVAL_SECONDS))
            time.sleep(INTERVAL_SECONDS)
        print()
        results.append(run_case(session, name, headers))

    print("\n================ 汇总 ================")
    for item in results:
        if item.get("error"):
            print("{} → 网络异常：{}".format(item["case"], item["error"]))
            continue
        hit_groups = list(item["hits"].keys())
        print("{} → HTTP {}，长度 {}，命中 {}".format(
            item["case"], item["status"], item["length"], hit_groups or ["无"]
        ))

    # 结论只依据“最近一次带完整浏览器头的请求”，避免早期失败干扰判断。
    usable = [r for r in results if r.get("status") == 200 and "榜单结构" in r.get("hits", {})]
    blocked = [r for r in results if r.get("status") in (403, 418) or "验证/拦截" in r.get("hits", {})]
    print("\n初步判断：正常榜单命中 {} 次；疑似拦截 {} 次".format(len(usable), len(blocked)))
    print("（最终结论请看对话中的说明，脚本不做结论输出。）")


if __name__ == "__main__":
    main()
