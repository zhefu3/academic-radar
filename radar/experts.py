# -*- coding: utf-8 -*-
"""教授近期论文（v0.4 E-3 完成态）+ 完整机会画像卡组装。

论文数据源决策（v0.4 迭代包 §2；robots/探针证据在台账与 data/cache）：
- 方案指定的 experts.illinois.edu 兜底被双重封死——robots `Disallow /*?*format=rss`
  禁掉 RSS，HTML 页被 Cloudflare bot challenge 拦截（绕过 bot 检测 = 红线不做）；
- 改走 OpenAlex 公开 API（面向程序访问的开放学术库，免 key，带 mailto 礼貌标识）。

抓取纪律（config.EXPERTS）：只对 digest 中出现且名录匹配的教授按需查询、
单教授单请求、缓存 7 天、间隔 >=1.5s、逐条台账（mode='openalex-api'）、
原始响应归档。绝不做 640 人全量。

消歧（0 错配优先，宁缺毋错）：
1. 单请求取该署名 + work 里任一作者机构=UIUC 的近作 per_page 条；
2. 客户端逐条复核：**该署名作者本人**的机构含 UIUC（API 的机构过滤是
   work 级的，必须复核到人）；
3. 复核通过的按 OpenAlex 作者 id 多数投票，只保留票数最多的 id 的近作
   （同名同校他人混入的残余风险由此压到最低，卡面标注检索口径）。
"""
import hashlib
import json
import logging
import os
import time
import unicodedata
from datetime import datetime, timedelta

import requests

from . import config

log = logging.getLogger("experts")

_last_ts = [0.0]


def _norm(s):
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    for ch in ".,-'’":
        s = s.replace(ch, " ")
    return " ".join(s.lower().split())


def _throttle():
    wait = config.EXPERTS["interval_sec"] - (time.time() - _last_ts[0])
    if wait > 0:
        time.sleep(wait)
    _last_ts[0] = time.time()


def _request(conn, params, note):
    """带节流+台账+归档的单次 OpenAlex 请求（口径与 nsf._request 一致）。"""
    _throttle()
    fetched_at = datetime.now().isoformat(timespec="seconds")
    url = config.EXPERTS["works_api"]
    try:
        resp = requests.get(url, params=params,
                            headers={"User-Agent": config.USER_AGENT}, timeout=40)
        status = resp.status_code
    except requests.RequestException as e:
        conn.execute(
            "INSERT INTO fetch_log(url,source_id,fetched_at,mode,http_status,note) VALUES(?,?,?,?,?,?)",
            (url, "openalex-api", fetched_at, "openalex-api", None,
             "%s | 网络失败: %s" % (note, str(e)[:150])))
        conn.commit()
        raise
    conn.execute(
        "INSERT INTO fetch_log(url,source_id,fetched_at,mode,http_status,note) VALUES(?,?,?,?,?,?)",
        (resp.url, "openalex-api", fetched_at, "openalex-api", status, note))
    conn.commit()
    resp.raise_for_status()
    content = resp.content
    os.makedirs(config.SNAPSHOT_DIR, exist_ok=True)
    ts = fetched_at.replace(":", "").replace("-", "").replace("T", "-")
    path = os.path.join(config.SNAPSHOT_DIR, "%s-openalex.json" % ts)
    with open(path, "wb") as f:
        f.write(content)
    conn.execute(
        "INSERT INTO raw_events(source_id,url,fetched_at,sha256,snapshot_path,note) VALUES(?,?,?,?,?,?)",
        ("openalex-api", resp.url, fetched_at, hashlib.sha256(content).hexdigest(), path, note))
    conn.commit()
    return resp.json(), resp.url, fetched_at


def _strip_tags(s):
    import re
    return re.sub(r"<[^>]+>", "", s or "").strip()


def _cache_row(conn, professor):
    return conn.execute("SELECT * FROM prof_pubs WHERE professor=?", (professor,)).fetchone()


def cache_fresh(row):
    if row is None:
        return False
    try:
        age = datetime.now() - datetime.fromisoformat(row["fetched_at"])
    except ValueError:
        return False
    return age <= timedelta(days=config.EXPERTS["cache_days"])


def fetch_pubs(conn, professor, force=False):
    """查询/刷新一位教授的近期论文缓存（单请求）。返回 prof_pubs 行（Row）。
    缓存 7 天内直接命中不发请求；force=True 忽略缓存（仍受台账/节流约束）。"""
    row = _cache_row(conn, professor)
    if not force and cache_fresh(row):
        return row
    toks = _norm(professor).split()
    want_first, want_last = (toks[0], toks[-1]) if len(toks) >= 2 else ("", "")
    params = {
        "filter": 'raw_author_name.search:"%s",institutions.id:%s'
                  % (professor, config.EXPERTS["uiuc_institution_id"]),
        "sort": "publication_date:desc",
        "per_page": config.EXPERTS["per_page"],
        "select": "id,title,publication_year,publication_date,doi,authorships,primary_location",
        "mailto": config.EXPERTS["mailto"],
    }
    status, detail, author_id, pubs, src_url = "ok", None, None, [], None
    try:
        data, src_url, fetched_at = _request(conn, params,
                                             "E-3 论文查询: %s" % professor)
    except Exception as e:
        log.error("论文查询失败（%s）：%s", professor, e)
        status, detail, fetched_at = "error", str(e)[:180], datetime.now().isoformat(timespec="seconds")
        data = {"results": []}
    if status == "ok":
        # 逐条复核署名 + 本人机构，再按作者 id 投票
        by_author = {}
        for w in data.get("results", []):
            for au in w.get("authorships", []):
                rn = _norm(au.get("raw_author_name") or "")
                rt = rn.split()
                if not rt or rt[-1] != want_last or (want_first and rt[0] and
                                                     rt[0][0] != want_first[0]):
                    continue
                if not any(config.EXPERTS["uiuc_institution_id"] in (i.get("id") or "")
                           for i in au.get("institutions", [])):
                    continue
                aid = ((au.get("author") or {}).get("id") or "unknown")
                by_author.setdefault(aid, []).append(w)
                break
        if not by_author:
            status, detail = "no_data", "OpenAlex 检索 0 条署名+UIUC 复核通过的近作"
        else:
            author_id = max(by_author, key=lambda k: len(by_author[k]))
            # 近期窗口过滤（卡面定位就是"近期论文"；顺带把开放库同名归并噪音里
            # 的陈年他人论文挡在窗外——宁缺毋错）
            cutoff = (datetime.now() - timedelta(days=config.EXPERTS["recent_days"])
                      ).date().isoformat()
            seen_titles = set()
            for w in by_author[author_id]:
                title = _strip_tags(w.get("title"))
                # 去重键规范化：unicode 连字符/空白变体不再骗过去重（Yang Zhao 例）
                key = "".join(c for c in title.lower() if c.isalnum())
                pub_date = w.get("publication_date") or ""
                if not title or key in seen_titles or (pub_date and pub_date < cutoff):
                    continue
                seen_titles.add(key)
                venue = (((w.get("primary_location") or {}).get("source") or {})
                         .get("display_name"))
                pubs.append({"title": title,
                             "date": w.get("publication_date") or str(w.get("publication_year") or ""),
                             "venue": venue,
                             "url": w.get("doi") or w.get("id")})
                if len(pubs) >= config.EXPERTS["max_pubs"]:
                    break
    conn.execute(
        "INSERT OR REPLACE INTO prof_pubs(professor,author_id,pubs_json,status,detail,"
        "source_url,fetched_at,source) VALUES(?,?,?,?,?,?,?,'openalex-api')",
        (professor, author_id, json.dumps(pubs, ensure_ascii=False), status, detail,
         src_url, fetched_at))
    conn.commit()
    return _cache_row(conn, professor)


# ---------- 画像卡组装（论文 + NSF grant + 新 AP 三要素；缺失显式标"无数据"） ----------

def roster_lookup(conn, name):
    """名录精确匹配（首末 token，与 nsf 匹配层同口径）。返回 faculty 行列表（双聘多行）。"""
    toks = _norm(name).split()
    if len(toks) < 2:
        return []
    first, last = toks[0], toks[-1]
    rows = []
    for r in conn.execute("SELECT * FROM faculty WHERE active=1"):
        rt = _norm(r["name"]).split()
        if len(rt) >= 2 and rt[0] == first and rt[-1] == last:
            rows.append(r)
    return rows


def get_card(conn, name):
    """组装完整画像卡 dict；name 可为 digest 抽取名或名录名。
    返回 None = 名录未匹配（不给非名录人员建卡，防错配）。"""
    fac = roster_lookup(conn, name)
    if not fac:
        return None
    display = fac[0]["name"]
    depts = "/".join(sorted({r["dept"] for r in fac}))
    pubs_row = _cache_row(conn, display)
    pubs = json.loads(pubs_row["pubs_json"]) if pubs_row else []
    grants = conn.execute(
        "SELECT * FROM leads WHERE professor=? ORDER BY award_date DESC", (display,)).fetchall()
    new_ap = conn.execute(
        "SELECT 1 FROM events WHERE kind='new_ap' AND title LIKE ? LIMIT 1",
        (display + "%",)).fetchone() is not None
    return {
        "professor": display, "depts": depts,
        "title": fac[0]["title"], "area": fac[0]["area"],
        "profile_url": fac[0]["profile_url"], "email": fac[0]["email"],
        "pubs": pubs,
        "pubs_status": pubs_row["status"] if pubs_row else "no_fetch",
        "pubs_detail": (pubs_row["detail"] if pubs_row else None),
        "pubs_fetched_at": pubs_row["fetched_at"] if pubs_row else None,
        "pubs_source_url": pubs_row["source_url"] if pubs_row else None,
        "grants": grants, "new_ap": new_ap,
    }


def card_summary_line(card):
    """digest 内嵌的画像卡摘要行（三要素 + NSF 盲区固定免责）。"""
    if card["pubs_status"] == "ok" and card["pubs"]:
        p0 = card["pubs"][0]
        pubs_part = "近作《%s》(%s)%s" % (p0["title"][:60], (p0["date"] or "?")[:10],
                                          " 等 %d 篇" % len(card["pubs"])
                                          if len(card["pubs"]) > 1 else "")
    elif card["pubs_status"] == "no_fetch":
        pubs_part = "论文：无数据（本轮未查询）"
    else:
        pubs_part = "论文：无数据（%s）" % (card["pubs_detail"] or card["pubs_status"])
    if card["grants"]:
        g0 = card["grants"][0]
        grant_part = "NSF %s (%s)" % (g0["amount"] or "?", (g0["award_date"] or "?"))
    else:
        grant_part = "NSF：无线索（近90天整扫）"
    ap_part = "新AP：%s" % ("是" if card["new_ap"] else "否")
    return ("画像卡：%s ｜ %s ｜ %s ｜ ⚠️%s"
            % (pubs_part, grant_part, ap_part, config.NSF["disclaimer"]))


def render_card_md(card):
    """完整画像卡 Markdown（card 命令与简报共用）。"""
    L = []
    L.append("**%s**（%s ｜ %s）" % (card["professor"], card["depts"],
                                    card["title"] or "职称未标"))
    L.append("- 名录主页：%s%s" % (card["profile_url"],
                                  " ｜ email: %s" % card["email"] if card["email"] else ""))
    if card["area"] and "待补" not in card["area"]:
        L.append("- 研究方向（名录）：%s" % card["area"])
    L.append("- 新 AP 标记：%s（目录 diff 信号）" % ("🆕 是" if card["new_ap"] else "否"))
    if card["pubs_status"] == "ok" and card["pubs"]:
        L.append("- 近期论文（来源：%s，查询于 %s）：" %
                 (config.EXPERTS["source_note"], (card["pubs_fetched_at"] or "?")[:10]))
        for p in card["pubs"]:
            L.append("  - [%s] %s%s ｜ %s" % ((p["date"] or "?")[:10], p["title"],
                                              "（%s）" % p["venue"] if p["venue"] else "",
                                              p["url"] or "无链接"))
    else:
        why = {"no_fetch": "本轮未查询（按需抓取，教授未出现在 digest 中）",
               "no_data": card["pubs_detail"] or "公开库检索无命中",
               "error": "查询失败：%s" % (card["pubs_detail"] or "")}
        L.append("- 近期论文：**无数据**（%s）" % why.get(card["pubs_status"], card["pubs_status"]))
    if card["grants"]:
        L.append("- NSF grant 线索：")
        for g in card["grants"]:
            L.append("  - %s ｜ %s ｜ award %s / 起始 %s ｜ %s"
                     % (g["amount"] or "?", (g["title"] or "题目未标")[:70],
                        g["award_date"] or "?", g["start_date"] or "?", g["url"]))
    else:
        L.append("- NSF grant 线索：**无数据**（近 %d 天整扫未见该教授新 award）"
                 % config.NSF["window_days"])
    L.append("- ⚠️ %s" % config.NSF["disclaimer"])
    return L


def professors_for_digest(conn, ds):
    """今天 digest 会出现的条目 -> 名录匹配到的教授显示名集合（按需抓取范围）。"""
    names = set()
    for r in conn.execute(
            "SELECT professor FROM opportunities WHERE is_opportunity=1 AND "
            "status IN ('new', ?) AND professor IS NOT NULL", ("digested:" + ds,)):
        for f in roster_lookup(conn, r["professor"]):
            names.add(f["name"])
            break
    for r in conn.execute(
            "SELECT professor_or_org FROM mail_messages WHERE is_opportunity=1 AND "
            "status IN ('new', ?) AND professor_or_org IS NOT NULL", ("digested:" + ds,)):
        for f in roster_lookup(conn, r["professor_or_org"]):
            names.add(f["name"])
            break
    for r in conn.execute(
            "SELECT professor FROM leads WHERE status IN ('new', ?)", ("digested:" + ds,)):
        names.add(r["professor"])
    return sorted(names)


def refresh_for_digest(conn, ds, from_cache=False):
    """run 管线步骤：为将进 digest 的教授按需刷新论文缓存。
    from_cache=True 时 0 网络请求（只用现有缓存）。返回 (查询数, 跳过数)。"""
    profs = professors_for_digest(conn, ds)
    fetched = skipped = 0
    for p in profs:
        if cache_fresh(_cache_row(conn, p)):
            skipped += 1
            continue
        if from_cache:
            skipped += 1
            continue
        if fetched >= config.EXPERTS["max_profs_per_run"]:
            log.warning("本轮论文查询达上限 %d，其余下轮续查",
                        config.EXPERTS["max_profs_per_run"])
            break
        fetch_pubs(conn, p)
        fetched += 1
    return fetched, skipped
