#!/usr/bin/env python3
"""把「面板 HTML + melon-data.js」合并成一个自包含的便携版 HTML。

用途：日常维护继续用双文件；要发给别人时跑本脚本，生成一个单文件副本，
对方只拿到一个 .html 双击就能打开，不需要同时发送数据文件。

只用 Python 标准库；绝不修改两个源文件；失败即停，不产生半成品。
"""
import hashlib
import os
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
HTML_PATH = os.path.join(BASE, "吃瓜复盘面板-7天动态版.html")
DATA_PATH = os.path.join(BASE, "melon-data.js")
TAG = '<script src="melon-data.js"></script>'
MARK = "/* ==== 便携版：数据已内联"


def md5_of(path):
    """算文件的 MD5（小写十六进制），用于写前写后核对源文件没被改动。"""
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def die(msg):
    """打印错误并以非零码退出，保证调用方（bat）能识别失败。"""
    print("[失败] " + msg, file=sys.stderr)
    sys.exit(1)


def read_text(path):
    """按 UTF-8 读文本，保留原始换行符，避免 CRLF/LF 被改写。"""
    with open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def main():
    # 1) 前置检查：两个源文件必须存在、非空
    if not os.path.isfile(HTML_PATH):
        die("找不到面板文件：" + HTML_PATH)
    if not os.path.isfile(DATA_PATH):
        die("找不到数据文件：melon-data.js（便携版必须与它放在同一目录）")
    if os.path.getsize(HTML_PATH) == 0 or os.path.getsize(DATA_PATH) == 0:
        die("源文件为空，已停止")

    md5_html_before = md5_of(HTML_PATH)
    md5_data_before = md5_of(DATA_PATH)
    html = read_text(HTML_PATH)
    data = read_text(DATA_PATH)

    # 2) 结构检查：输入必须是「双文件版」；若已是便携版则拒绝，防止套娃
    if MARK in html or "const RAW = [" in html:
        die("输入文件里已经含有内联数据（可能本身就是便携版），拒绝重复合并")
    n_tag = html.count(TAG)
    if n_tag == 0:
        die("找不到数据引入标签 <script src=\"melon-data.js\"></script>，无法合并")
    if n_tag != 1:
        die("数据引入标签出现了 %d 次（应为 1 次），结构异常，已停止" % n_tag)
    for need in ("const RAW", "const HEAT =", "const HEAT_NOTE =", "const KEY =",
                 "const STARS =", "const BIG_ANCHOR ="):
        if need not in data:
            die("数据文件缺少必要内容：" + need + "，已停止")

    # 3) 组装内联脚本：把外部引用标签原地替换为一段普通 script
    #    数据文件的开头注释里出现过“</script>”字样，内联时必须转义，
    #    否则浏览器会在这里提前闭合脚本块，导致整段数据与面板逻辑全部失效。
    data_inline = data.rstrip("\n").replace("</script", "<\\/script")
    inline = ('<script>\n' + MARK + '（由 build_portable.py 生成，本副本不要直接编辑） ==== */\n'
              + data_inline + '\n</script>')
    portable = html.replace(TAG, inline, 1)

    # 4) 写临时文件再改名，避免中途失败留下半个文件
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    out_path = os.path.join(BASE, "吃瓜复盘面板-便携版_%s.html" % stamp)
    tmp_path = out_path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="") as f:
            f.write(portable)
        os.replace(tmp_path, out_path)
    except Exception as e:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        die("写入失败：%s，未生成任何文件" % e)

    # 5) 写后核对：两个源文件必须一字未动
    md5_html_after = md5_of(HTML_PATH)
    md5_data_after = md5_of(DATA_PATH)
    if md5_html_after != md5_html_before or md5_data_after != md5_data_before:
        os.remove(out_path)
        die("源文件在运行期间被改动，已删除生成件、停止")

    # 6) 结果自检：生成件里不应再残留「单独成行」的外部数据引用
    #    （数据文件开头的手动维护说明里提到过这个标签名，属注释文字，不能误判为外部引用）
    out_text = read_text(out_path)
    if out_text.count(MARK) != 1 or ("\n" + TAG) in out_text:
        os.remove(out_path)
        die("生成件结构异常（仍含外部引用或内联标记异常），已删除生成件、停止")

    print("[完成] 已生成便携版：" + out_path)
    print("       大小 %.1f KB（%.2f MB）" % (os.path.getsize(out_path) / 1024,
                                            os.path.getsize(out_path) / 1024 / 1024))
    print("       源文件未改动：HTML %s / 数据 %s" % (md5_html_before, md5_data_before))
    print("       直接把这一个 HTML 发给别人即可，双击打开即可使用。")


if __name__ == "__main__":
    main()
