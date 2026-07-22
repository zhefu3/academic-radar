# -*- coding: utf-8 -*-
"""礼貌抓取器。

强制纪律（违反直接抛异常，宁可不抓不许超限）：
- FORBIDDEN_HOSTS 内的主机 0 次请求（含 HEAD）。
- 每 URL 每日 live 抓取 <= MAX_FETCH_PER_DAY（查 fetch_log 台账）。
- 每次抓取原文落盘 data/snapshots/ 并记 raw_events（不丢原始记录）。
- 开发/复跑用 --from-cache：读 data/cache/ 已落盘文件，0 网络请求。
"""
import hashlib
import os
import time
from datetime import datetime
from urllib.parse import urlparse

import requests

from . import config


class FetchRefused(Exception):
    pass


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _assert_allowed(url):
    host = urlparse(url).netloc.lower()
    if host in config.FORBIDDEN_HOSTS:
        raise FetchRefused("禁抓清单主机，拒绝请求: %s" % url)


def _today_live_count(conn, url):
    """今日对该 URL 的真实网络请求数（live GET 和 head-check 都算，cache-import 不算）。"""
    today = datetime.now().strftime("%Y-%m-%d")
    row = conn.execute(
        "SELECT COUNT(*) c FROM fetch_log WHERE url=? AND mode IN ('live','head-check') "
        "AND fetched_at LIKE ?",
        (url, today + "%"),
    ).fetchone()
    return row["c"]


def _store_snapshot(conn, source_id, url, content, fetched_at, mode, note=""):
    """快照落盘 + raw_events 归档。
    v0.2 修 P-1-2/P-3-1：① 文件名带 mode 后缀，cache-import 不再覆盖 live 同名快照；
    ② cache-import 若与该源最近一次归档 sha 相同则不重复插行（复用既有归档行）；
    live 永远逐次归档——它是审计事实，即使内容未变也各记一行。"""
    os.makedirs(config.SNAPSHOT_DIR, exist_ok=True)
    sha = hashlib.sha256(content).hexdigest()
    if mode == "cache-import":
        prev = conn.execute(
            "SELECT id FROM raw_events WHERE source_id=? AND sha256=? ORDER BY id DESC LIMIT 1",
            (source_id, sha)).fetchone()
        if prev:
            return prev["id"]          # 内容未变，沿用既有归档行（宁多勿丢≠重复灌行）
    ts = fetched_at.replace(":", "").replace("-", "").replace("T", "-")
    path = os.path.join(config.SNAPSHOT_DIR, "%s-%s-%s.html" % (ts, source_id, mode))
    with open(path, "wb") as f:
        f.write(content)
    conn.execute(
        "INSERT INTO raw_events(source_id,url,fetched_at,sha256,snapshot_path,note) VALUES(?,?,?,?,?,?)",
        (source_id, url, fetched_at, sha, path, note or mode),
    )
    conn.commit()
    return conn.execute("SELECT last_insert_rowid() i").fetchone()["i"]


def fetch(conn, source_id, url, cache_name, from_cache=False, max_per_day=None):
    """返回 (html_bytes, fetched_at_iso, raw_event_id)。
    max_per_day：单源更严上限（如 Reddit 每日 1 次），缺省用全局 MAX_FETCH_PER_DAY。"""
    _assert_allowed(url)
    cap = max_per_day or config.MAX_FETCH_PER_DAY
    cache_path = os.path.join(config.CACHE_DIR, cache_name)

    if from_cache:
        if not os.path.exists(cache_path):
            raise FetchRefused("--from-cache 但缓存不存在: %s" % cache_path)
        content = open(cache_path, "rb").read()
        # 缓存文件的 mtime 即真实抓取时间
        fetched_at = datetime.fromtimestamp(os.path.getmtime(cache_path)).isoformat(timespec="seconds")
        conn.execute(
            "INSERT INTO fetch_log(url,source_id,fetched_at,mode,http_status,note) VALUES(?,?,?,?,?,?)",
            (url, source_id, _now(), "cache-import", 200, "0 网络请求，读 " + cache_name),
        )
        conn.commit()
        rid = _store_snapshot(conn, source_id, url, content, fetched_at, "cache-import")
        return content, fetched_at, rid

    n = _today_live_count(conn, url)
    if n >= cap:
        raise FetchRefused("今日该源已抓 %d 次，达上限 %d，拒绝: %s" % (n, cap, url))

    time.sleep(config.FETCH_INTERVAL_SEC)
    fetched_at = _now()
    try:
        resp = requests.get(url, headers={"User-Agent": config.USER_AGENT}, timeout=40)
    except requests.RequestException as e:
        # P-2-3：网络失败（拒连/超时）也记台账——请求可能已达服务器，必须计入每日上限
        conn.execute(
            "INSERT INTO fetch_log(url,source_id,fetched_at,mode,http_status,note) VALUES(?,?,?,?,?,?)",
            (url, source_id, fetched_at, "live", None, "网络失败: %s" % str(e)[:180]),
        )
        conn.commit()
        raise
    conn.execute(
        "INSERT INTO fetch_log(url,source_id,fetched_at,mode,http_status,note) VALUES(?,?,?,?,?,?)",
        (url, source_id, fetched_at, "live", resp.status_code, ""),
    )
    conn.commit()
    resp.raise_for_status()
    content = resp.content
    with open(cache_path, "wb") as f:      # 更新缓存供开发复用
        f.write(content)
    rid = _store_snapshot(conn, source_id, url, content, fetched_at, "live")
    return content, fetched_at, rid


def head_check(conn, url):
    """digest 链接可达性检查（验收 e）。禁抓主机直接跳过不发请求；
    HEAD 也计入每源每日请求上限，超限跳过不发。"""
    host = urlparse(url).netloc.lower()
    if host in config.FORBIDDEN_HOSTS:
        return ("SKIP", "禁抓清单，不发请求")
    if _today_live_count(conn, url) >= config.MAX_FETCH_PER_DAY:
        return ("SKIP", "今日该源请求已达上限 %d，跳过检查" % config.MAX_FETCH_PER_DAY)
    time.sleep(2)

    def _account(status, note):
        """P-2-2/P-2-3 口径：每一次真实网络请求（含 405 回退的 GET、含失败）各记一行台账。"""
        conn.execute(
            "INSERT INTO fetch_log(url,source_id,fetched_at,mode,http_status,note) VALUES(?,?,?,?,?,?)",
            (url, "link-check", _now(), "head-check", status, note),
        )
        conn.commit()

    try:
        resp = requests.head(url, headers={"User-Agent": config.USER_AGENT},
                             timeout=30, allow_redirects=True)
        status = resp.status_code
        if status == 405:  # 有些站不支持 HEAD -> 回退 GET，是第二次请求，单独记账
            _account(405, "HEAD 不被支持，回退 GET（本行只记 HEAD 这一次）")
            if _today_live_count(conn, url) >= config.MAX_FETCH_PER_DAY:
                return (405, "HEAD 405 且今日额度不足以回退 GET，无法确认")
            resp = requests.get(url, headers={"User-Agent": config.USER_AGENT},
                                timeout=30, stream=True)
            status = resp.status_code
            resp.close()
            _account(status, "405 回退的 GET（第二次请求，独立记账）")
            return (status, "经 405->GET 回退确认")
    except requests.RequestException as e:
        _account(None, str(e)[:200])
        return ("ERR", str(e)[:120])
    _account(status, "")
    return (status, "")
