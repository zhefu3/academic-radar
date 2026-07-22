# -*- coding: utf-8 -*-
"""E-14（v0.4）：申请窗口日历 .ics 导出。

范围：config.CALENDAR 里全部**确定性时点**（next_date），零抓取零 LLM。
每个项目一个 VEVENT（全天事件）：SUMMARY=项目名，DESCRIPTION=窗口说明+
资格标注（只标注不过滤口径原文照登）+日期依据，URL=官网链接。
UID 按项目名稳定生成——日期变动后重新导出，日历 App 里同一事件被更新而非重复。
老板双击 calendar/学术机会窗口.ics 导入即可。
"""
import os
import re
from datetime import datetime, timedelta

from . import config

PRODID = "-//academic-radar//v0.4//CN"


def _esc(s):
    """RFC 5545 TEXT 转义：反斜杠、分号、逗号、换行。"""
    return (str(s or "").replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\n", "\\n"))


def _fold(line):
    """RFC 5545 行折叠：>75 字节断行，续行以单空格开头（按 UTF-8 字节数、
    不切断多字节字符）。"""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return [line]
    out, cur = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > (75 if not out else 74):
            out.append(cur)
            cur = b""
        cur += b
    if cur:
        out.append(cur)
    return [out[0].decode("utf-8")] + [" " + seg.decode("utf-8") for seg in out[1:]]


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "event"


def build_events():
    """config.CALENDAR -> [(uid, date, summary, description, url)]；
    只收有确定 next_date 的条目（确定性时点）。"""
    out = []
    for c in config.CALENDAR:
        try:
            d = datetime.strptime(c["next_date"], "%Y-%m-%d").date()
        except (KeyError, ValueError):
            continue                     # 无确定日期的不进日历（不瞎猜）
        desc_parts = ["窗口：%s" % c["window"], "下一窗口：%s" % c["next_hint"]]
        if c.get("eligibility"):
            desc_parts.append("资格标注（只标注不过滤）：%s" % c["eligibility"])
        desc_parts.append("日期依据 2026-07-19 调研核实，以官网为准；来源：学术机会雷达")
        uid = "radar-%s@academic-radar.local" % _slug(re.sub(r"[（(].*", "", c["program"]))
        out.append((uid, d, "%s 申请窗口" % c["program"], "\n".join(desc_parts), c["url"]))
    return out


def export(path=None):
    """生成/覆盖 .ics 文件。返回 (路径, 事件数)。"""
    path = path or config.ICS_PATH
    events = build_events()
    now = datetime.now().strftime("%Y%m%dT%H%M%S")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:%s" % PRODID,
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
             "X-WR-CALNAME:学术机会申请窗口（雷达）"]
    for uid, d, summary, desc, url in events:
        lines += [
            "BEGIN:VEVENT",
            "UID:%s" % uid,
            "DTSTAMP:%sZ" % now,
            "DTSTART;VALUE=DATE:%s" % d.strftime("%Y%m%d"),
            "DTEND;VALUE=DATE:%s" % (d + timedelta(days=1)).strftime("%Y%m%d"),
            "SUMMARY:%s" % _esc(summary),
            "DESCRIPTION:%s" % _esc(desc),
            "URL:%s" % url,
        ]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    folded = []
    for l in lines:
        folded.extend(_fold(l))
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("\r\n".join(folded) + "\r\n")
    return path, len(events)
