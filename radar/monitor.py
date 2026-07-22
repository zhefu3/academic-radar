# -*- coding: utf-8 -*-
"""机会页监控 diff 引擎（urlwatch 思路的轻量自研，替代 changedetection.io——
本机 Docker daemon 未运行，按开工方案备选路线执行，理由记 v0.1 迭代包）。

流程：抓取 -> CSS 圈定正文 -> 切块规范化 -> 块级 hash 与上次快照比对 ->
新块交 LLM 判定。首轮全部块视为新块（首份 digest 全算新）。

v0.3：① 切块器统一返回 (heading, text, url)——url=None 用源页 URL，
Reddit 等逐条有独立链接的源用条目自己的 permalink（底线 7 可溯源）；
② source_state 健康跟踪 + 陈旧源自动降级（交付物④）。
"""
import hashlib
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from bs4 import BeautifulSoup

from . import config


def _norm(s):
    return " ".join((s or "").split())


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


# ---------- 切块器（统一契约：返回 [(heading, text, url_or_None)]） ----------

def split_ece_opps(html):
    """ECE 机会明细页：#opportunities_list 下每教授一个 div.item。
    无正文的空条目（只有名字）跳过。
    """
    soup = BeautifulSoup(html, "html.parser")
    blocks = []
    for it in soup.select("#opportunities_list > div.item"):
        h2 = it.find("h2")
        heading = _norm(h2.get_text()) if h2 else ""
        body = _norm(it.get_text(" ", strip=True))
        content = body.replace(heading, "", 1).replace(
            "Undergraduate Research Opportunities", "", 1).strip()
        if len(content) < 40:      # 教授在列但未挂机会描述，无可判定内容
            continue
        blocks.append((heading, "%s :: %s" % (heading, content), None))
    return blocks


def split_main_sections(html):
    """通用：main 正文按 h2/h3 切小节。跳过站点导航等短块。"""
    soup = BeautifulSoup(html, "html.parser")
    main = soup.select_one("main") or soup.body
    blocks = []
    cur_head, cur_parts = None, []

    def flush():
        if cur_head is None and not cur_parts:
            return
        text = _norm(" ".join(cur_parts))
        if len(text) < 60:         # 导航/空节
            return
        blocks.append((cur_head or "(页首)", "%s :: %s" % (cur_head or "(页首)", text), None))

    for el in main.find_all(["h2", "h3", "p", "li"]):
        if el.name in ("h2", "h3"):
            # 跳过全站导航区（其 h2 是 About/Admissions 等且在 nav/header 内）
            if el.find_parent(["nav", "header", "footer"]):
                continue
            flush()
            cur_head, cur_parts = _norm(el.get_text()), []
        else:
            if el.find_parent(["nav", "header", "footer"]):
                continue
            t = _norm(el.get_text(" ", strip=True))
            if t:
                cur_parts.append(t)
    flush()
    return blocks


_ATOM = "{http://www.w3.org/2005/Atom}"


def split_reddit_rss(content):
    """Reddit 原生 .rss（Atom feed）：逐帖切块 + 关键词过滤（research/RA/lab 类）。
    每帖用自己的 permalink 作溯源 URL。当前源 enabled=False（robots 待拍板），
    切块器先行实现并配单元自测，拍板放行即用。"""
    if isinstance(content, bytes):
        content = content.decode("utf-8", "replace")
    root = ET.fromstring(content)
    kw = re.compile(config.REDDIT_KEYWORDS, re.I)
    blocks = []
    for entry in root.findall(_ATOM + "entry"):
        title = _norm((entry.findtext(_ATOM + "title") or ""))
        link_el = entry.find(_ATOM + "link")
        url = link_el.get("href") if link_el is not None else None
        content_el = entry.findtext(_ATOM + "content") or ""
        body = _norm(BeautifulSoup(content_el, "html.parser").get_text(" ", strip=True))
        if not kw.search(title + " " + body):
            continue                     # 关键词不命中不入块（长尾源降噪）
        blocks.append((title, "%s :: %s" % (title, body[:1500]), url))
    return blocks


SPLITTERS = {"ece_opps": split_ece_opps, "main_sections": split_main_sections,
             "reddit_rss": split_reddit_rss}


# ---------- diff ----------

def diff_source(conn, source_id, html, splitter_name):
    """切块 -> 与库中已知块比对。返回 (new_blocks, is_first_run)。
    new_blocks: [(heading, text, block_hash, url_or_None)]
    """
    blocks = SPLITTERS[splitter_name](html)
    known = {
        r["block_hash"]
        for r in conn.execute("SELECT block_hash FROM monitor_blocks WHERE source_id=?",
                              (source_id,))
    }
    is_first = len(known) == 0
    now = datetime.now().isoformat(timespec="seconds")
    new_blocks = []
    for heading, text, url in blocks:
        h = _hash(text)
        if h in known:
            conn.execute(
                "UPDATE monitor_blocks SET last_seen=? WHERE source_id=? AND block_hash=?",
                (now, source_id, h),
            )
        else:
            conn.execute(
                "INSERT OR IGNORE INTO monitor_blocks(source_id,block_hash,heading,text,first_seen,last_seen) "
                "VALUES(?,?,?,?,?,?)",
                (source_id, h, heading, text, now, now),
            )
            new_blocks.append((heading, text, h, url))
    conn.commit()
    return new_blocks, is_first


# ---------- 源健康 / 陈旧源自动降级（v0.3 交付物④） ----------

def touch_source(conn, source_id, changed):
    """每轮检查后更新 source_state；changed=有新块（实质更新）。
    降级源出现实质更新 -> 自动复活（demoted=0，记 note）。"""
    now = datetime.now().isoformat(timespec="seconds")
    row = conn.execute("SELECT * FROM source_state WHERE source_id=?", (source_id,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO source_state(source_id,first_tracked_at,last_checked_at,last_change_at) "
            "VALUES(?,?,?,?)", (source_id, now, now, now if changed else None))
    else:
        conn.execute("UPDATE source_state SET last_checked_at=? WHERE source_id=?",
                     (now, source_id))
        if changed:
            conn.execute(
                "UPDATE source_state SET last_change_at=?, demoted=0, demoted_at=NULL, "
                "note=CASE WHEN demoted=1 THEN '曾降级，' || ? || ' 检出实质更新自动复活' "
                "ELSE note END WHERE source_id=?", (now, now[:10], source_id))
    conn.commit()


def evaluate_demotions(conn, today=None):
    """连续 DEMOTE_AFTER_DAYS 天无实质更新的监控源 -> 标'降级候选'。
    返回本次新标记的 source_id 列表。基准：last_change_at（从未有更新则 first_tracked_at）。"""
    today = today or datetime.now().date()
    cutoff = (datetime.combine(today, datetime.min.time())
              - timedelta(days=config.DEMOTE_AFTER_DAYS)).isoformat(timespec="seconds")
    newly = []
    for r in conn.execute("SELECT * FROM source_state WHERE demoted=0"):
        basis = r["last_change_at"] or r["first_tracked_at"]
        if basis and basis <= cutoff:
            conn.execute(
                "UPDATE source_state SET demoted=1, demoted_at=?, note=? WHERE source_id=?",
                (datetime.now().isoformat(timespec="seconds"),
                 "连续 %d 天无实质更新（最后更新 %s），自动标降级候选"
                 % (config.DEMOTE_AFTER_DAYS, basis[:10]), r["source_id"]))
            newly.append(r["source_id"])
    conn.commit()
    return newly


def source_due(conn, source_id, today=None):
    """本源今天该不该抓：未降级=每天；降级候选=只在每周观察日（周一）低频观察。"""
    today = today or datetime.now().date()
    row = conn.execute("SELECT demoted FROM source_state WHERE source_id=?",
                       (source_id,)).fetchone()
    if row is None or not row["demoted"]:
        return True
    return today.weekday() == config.WEEKLY_OBS_WEEKDAY


def health_rows(conn, today=None):
    """源健康周报数据：[(source_id, 状态, 最后实质更新, 距今天数, 备注)]。"""
    today = today or datetime.now().date()
    out = []
    for r in conn.execute("SELECT * FROM source_state ORDER BY demoted DESC, source_id"):
        basis = r["last_change_at"] or r["first_tracked_at"]
        try:
            days = (today - datetime.fromisoformat(basis).date()).days
        except (ValueError, TypeError):
            days = -1
        out.append((r["source_id"], "降级候选" if r["demoted"] else "正常",
                    (basis or "?")[:10], days, r["note"] or ""))
    return out
