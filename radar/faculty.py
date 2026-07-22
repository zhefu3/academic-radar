# -*- coding: utf-8 -*-
"""四系 faculty 目录：解析 -> 入库 -> diff 出新 AP 信号 -> 导出 Markdown 名录。

解析约定：
- 每系一个解析器，返回 [{name, title, area, profile_url, email}]。
- 解析失败/缺字段的条目记日志跳过，不硬填（宁缺毋滥）。
- 目录页不提供研究方向的系（Siebel/ECE/Stat），area 统一记 '待补（目录页未提供）'。
"""
import logging
from datetime import datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from . import config

log = logging.getLogger("faculty")

AREA_MISSING = "待补（目录页未提供）"


def _clean(s):
    return " ".join((s or "").split())


# ---------- 各系解析器 ----------

def parse_siebel(html, base_url):
    """siebelschool.illinois.edu/about/people/all-faculty — div.person 卡片。"""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for p in soup.select("div.person"):
        a = p.select_one("div.name a[href]")
        if not a:
            log.warning("siebel: 条目缺姓名链接，跳过: %s", _clean(p.get_text())[:80])
            continue
        title = p.select_one("div.title")
        email_el = p.select_one("div.email[data-value]")
        out.append({
            "name": _clean(a.get_text()),
            "title": _clean(title.get_text()) if title else "",
            "area": AREA_MISSING,
            "profile_url": urljoin(base_url, a["href"]),
            "email": (email_el.get("data-value") or "") if email_el else "",
        })
    return out


def parse_ece(html, base_url):
    """ece.illinois.edu/about/directory/faculty — 与 Siebel 同款目录组件 div.person。"""
    return parse_siebel(html, base_url)


def parse_stat(html, base_url):
    """stat.illinois.edu/directory/faculty — Drupal article.profile-card。"""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for card in soup.select("article.profile-card"):
        a = card.select_one("a.profile-card__link[href]")
        name_el = card.select_one(".field-name-field-dircore-display-name .field__item")
        if not a or not name_el:
            log.warning("stat: 条目缺链接或姓名，跳过")
            continue
        title_el = card.select_one(".field-name-field-dircore-appt-title .field__item")
        email_el = card.select_one(".field-name-field-dircore-email .field__item")
        out.append({
            "name": _clean(name_el.get_text()),
            "title": _clean(title_el.get_text()) if title_el else "",
            "area": AREA_MISSING,
            "profile_url": urljoin(base_url, a["href"]),
            "email": _clean(email_el.get_text()) if email_el else "",
        })
    return out


def parse_ischool(html, base_url):
    """ischool.illinois.edu/people/faculty — div.profile-teaser，含 Research focus。"""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for t in soup.select("div.profile-teaser"):
        a = t.select_one("a.profile-teaser__link[href]")
        if not a:
            log.warning("ischool: 条目缺姓名链接，跳过")
            continue
        title_el = t.select_one(".profile-teaser__title")
        area = AREA_MISSING
        dl = t.select_one("dl.profile-teaser__list")
        if dl:
            labels = dl.select("dt.profile-teaser__list-label")
            defs = dl.select("dd.profile-teaser__list-definition")
            for lab, d in zip(labels, defs):
                if "research" in lab.get_text().lower():
                    area = _clean(d.get_text())
                    break
        out.append({
            "name": _clean(a.get_text()),
            "title": _clean(title_el.get_text()) if title_el else "",
            "area": area,
            "profile_url": urljoin(base_url, a["href"]),
            "email": "",
        })
    return out


PARSERS = {"siebel": parse_siebel, "ece": parse_ece, "stat": parse_stat, "ischool": parse_ischool}


# ---------- 入库 + diff ----------

def ingest_dept(conn, dept, entries, fetched_at, raw_event_id):
    """全量解析结果入库；与上一轮对比，返回新增名单（新 AP 信号候选）。

    首轮（该系无历史 run）只建基线，不报新增。
    """
    prev_runs = conn.execute(
        "SELECT COUNT(*) c FROM faculty_runs WHERE dept=?", (dept,)
    ).fetchone()["c"]
    known = {
        r["profile_url"]
        for r in conn.execute("SELECT profile_url FROM faculty WHERE dept=?", (dept,))
    }
    now = datetime.now().isoformat(timespec="seconds")
    new_people = []
    for e in entries:
        if e["profile_url"] in known:
            conn.execute(
                "UPDATE faculty SET last_seen=?, name=?, title=?, area=?, email=?, active=1 "
                "WHERE dept=? AND profile_url=?",
                (fetched_at, e["name"], e["title"], e["area"], e["email"], dept, e["profile_url"]),
            )
        else:
            conn.execute(
                "INSERT INTO faculty(dept,name,title,area,profile_url,email,first_seen,last_seen) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (dept, e["name"], e["title"], e["area"], e["profile_url"], e["email"],
                 fetched_at, fetched_at),
            )
            if prev_runs > 0:
                new_people.append(e)
    # 本轮消失的条目标记 inactive（不删除，原始记录不丢）
    seen = {e["profile_url"] for e in entries}
    for r in conn.execute("SELECT profile_url FROM faculty WHERE dept=? AND active=1", (dept,)):
        if r["profile_url"] not in seen:
            conn.execute("UPDATE faculty SET active=0 WHERE dept=? AND profile_url=?",
                         (dept, r["profile_url"]))
    conn.execute(
        "INSERT INTO faculty_runs(dept,run_at,entry_count,raw_event_id) VALUES(?,?,?,?)",
        (dept, now, len(entries), raw_event_id),
    )
    # 新增 -> new_ap 事件
    for e in new_people:
        conn.execute(
            "INSERT INTO events(kind,dept,title,detail,url,fetched_at,created_at) "
            "VALUES('new_ap',?,?,?,?,?,?)",
            (dept, "%s（%s）" % (e["name"], e["title"] or "职称未标"),
             "目录 diff 检出新增条目；研究方向: %s" % e["area"],
             e["profile_url"], fetched_at, now),
        )
    conn.commit()
    return new_people


def export_roster_md(conn, path=None):
    """导出人类可读 Markdown 名录（按系分组）。"""
    path = path or config.ROSTER_MD
    lines = ["# UIUC 四系教授名录（学术机会雷达底库）", ""]
    lines.append("- 生成时间：%s" % datetime.now().isoformat(timespec="seconds"))
    lines.append("- 来源：四系官方 faculty 目录（URL 见各分组标题）；"
                 "研究方向标'待补'的系其目录页不提供该字段，不瞎填。")
    lines.append("")
    src_url = {s["dept"]: s["url"] for s in config.FACULTY_SOURCES}
    for dept in [s["dept"] for s in config.FACULTY_SOURCES]:
        rows = conn.execute(
            "SELECT * FROM faculty WHERE dept=? AND active=1 ORDER BY name", (dept,)
        ).fetchall()
        run = conn.execute(
            "SELECT run_at FROM faculty_runs WHERE dept=? ORDER BY id DESC LIMIT 1", (dept,)
        ).fetchone()
        lines.append("## %s（%d 人）" % (dept, len(rows)))
        lines.append("")
        lines.append("- 目录页：%s" % src_url.get(dept, ""))
        if run:
            lines.append("- 最近抓取轮：%s" % run["run_at"])
        lines.append("")
        lines.append("| 姓名 | 职称 | 研究方向 | 主页 |")
        lines.append("|---|---|---|---|")
        for r in rows:
            lines.append("| %s | %s | %s | %s |"
                         % (r["name"], r["title"] or "", r["area"] or "", r["profile_url"]))
        lines.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path
