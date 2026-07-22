# -*- coding: utf-8 -*-
"""NSF Award Search API 线索腿（v0.3 交付物②）。

依据（02-调研 §1.6，2026-07-19 核实）：公开免费、无需 key、JSON、
支持 awardeeName / pdPIName / 日期范围，每页上限 25 条。
文档：https://resources.research.gov/common/webapi/awardapisearch-v1.htm

策略（技术决策，理由记 v0.3 迭代包 §2）：
- sweep()：按机构 + 近 90 天窗口整扫（awardeeName + dateStart/dateEnd 翻页），
  再与四系名录本地匹配 —— 每日 ~5-10 次请求，比逐教授 pdPIName 查 640 次
  礼貌两个数量级；命中即入 leads 表（award_id 去重，重复整扫零成本）。
- check_name()：单教授 pdPIName 查询，供验收 b 手查基准（A6 用）。
礼貌纪律：请求间隔 >= NSF["interval_sec"]（任务红线 >=2s）；单批 25 条/页按
文档翻页；每次请求逐条记 fetch_log（mode='nsf-api'）；原始响应落
data/snapshots/*.json + raw_events（不丢原始记录）。
线索卡固定免责标注：NSF 只覆盖 NSF 资助（DARPA/DOE/NIH 不在内），见 config.NSF。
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

log = logging.getLogger("nsf")

_last_request_ts = [0.0]


def _throttle():
    wait = config.NSF["interval_sec"] - (time.time() - _last_request_ts[0])
    if wait > 0:
        time.sleep(wait)
    _last_request_ts[0] = time.time()


def _url_with_params(url, params):
    from urllib.parse import urlencode
    return url + "?" + urlencode(params)


def _request(conn, params, note):
    """带节流 + 台账 + 原始响应归档的单次 API 请求。返回 (awards, fetched_at)。"""
    _throttle()
    fetched_at = datetime.now().isoformat(timespec="seconds")
    url = config.NSF["base"]
    try:
        resp = requests.get(url, params=params,
                            headers={"User-Agent": config.USER_AGENT}, timeout=40)
        status = resp.status_code
    except requests.RequestException as e:
        # 台账口径与 fetcher P-2-3 一致：失败的真实请求也逐条记账
        conn.execute(
            "INSERT INTO fetch_log(url,source_id,fetched_at,mode,http_status,note) VALUES(?,?,?,?,?,?)",
            (_url_with_params(url, params), "nsf-api", fetched_at, "nsf-api", None,
             "%s | 网络失败: %s" % (note, str(e)[:150])))
        conn.commit()
        raise
    conn.execute(
        "INSERT INTO fetch_log(url,source_id,fetched_at,mode,http_status,note) VALUES(?,?,?,?,?,?)",
        (resp.url, "nsf-api", fetched_at, "nsf-api", status, note))
    conn.commit()
    resp.raise_for_status()
    content = resp.content
    # 原始响应归档（同 fetcher 快照口径，扩展名 .json）
    os.makedirs(config.SNAPSHOT_DIR, exist_ok=True)
    ts = fetched_at.replace(":", "").replace("-", "").replace("T", "-")
    path = os.path.join(config.SNAPSHOT_DIR, "%s-nsf-api.json" % ts)
    with open(path, "wb") as f:
        f.write(content)
    conn.execute(
        "INSERT INTO raw_events(source_id,url,fetched_at,sha256,snapshot_path,note) VALUES(?,?,?,?,?,?)",
        ("nsf-api", resp.url, fetched_at, hashlib.sha256(content).hexdigest(), path, note))
    conn.commit()
    data = resp.json()
    return data.get("response", {}).get("award", []) or [], fetched_at


# ---------- 名录匹配 ----------

def _norm(s):
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    for ch in ".,-'’":
        s = s.replace(ch, " ")
    return " ".join(s.lower().split())


def roster_index(conn):
    """四系名录 -> 匹配索引。exact: (first,last)；initial: (f[0],last)。
    值为 {规范化全名: (显示名, [系1,系2,...])}——双聘教授在多系名录重复出现，
    同名合并为同一人（系别拼接），不因多系而判为歧义漏匹配。
    姓名取首末 token（中间名/缩写不参与，NSF 侧同样只取首 token 比对）。"""
    exact, initial = {}, {}
    for r in conn.execute("SELECT dept, name FROM faculty WHERE active=1 ORDER BY dept"):
        norm_full = _norm(r["name"])
        toks = norm_full.split()
        if len(toks) < 2:
            continue
        first, last = toks[0], toks[-1]
        for idx, key in ((exact, (first, last)), (initial, (first[0], last))):
            person = idx.setdefault(key, {}).setdefault(norm_full, (r["name"], []))
            if r["dept"] not in person[1]:
                person[1].append(r["dept"])
    return exact, initial


def _unique_person(bucket):
    """桶内恰好一个「人」（同名多系已合并）才算命中，否则视为歧义。"""
    if bucket and len(bucket) == 1:
        name, depts = next(iter(bucket.values()))
        return name, "/".join(depts)
    return None


def match_pi(exact, initial, pi_first, pi_last):
    """NSF PI 名 -> 名录教授。返回 (tier, dept, name) 或 None。
    tier: exact=名姓全同；last+initial=同姓+首字母唯一命中（近似，卡面标注）。"""
    f_toks, l_toks = _norm(pi_first).split(), _norm(pi_last).split()
    if not f_toks or not l_toks:
        return None
    f, l = f_toks[0], l_toks[-1]
    hit = _unique_person(exact.get((f, l)))
    if hit:
        return ("exact", hit[1], hit[0])
    hit = _unique_person(initial.get((f[0], l)))
    if hit:
        return ("last+initial", hit[1], hit[0])
    return None


def _amount(a):
    v = a.get("estimatedTotalAmt") or a.get("fundsObligatedAmt")
    try:
        return "$%s" % format(int(float(v)), ",")
    except (TypeError, ValueError):
        return str(v) if v else "金额未标"


def _is_uiuc(a):
    return "urbana-champaign" in (a.get("awardeeName") or "").lower()


def _window():
    end = datetime.now().date()
    start = end - timedelta(days=config.NSF["window_days"])
    return start.strftime("%m/%d/%Y"), end.strftime("%m/%d/%Y")


# ---------- 整扫主流程 ----------

def sweep(conn):
    """机构 + 近 90 天双窗口整扫 -> 名录匹配 -> leads 入库。返回 summary dict。

    双窗口（2026-07-20 参数探针实证，两窗口集合有差集，取并集提召回）：
    ① award 日期在窗口内（新签发的 award）；② 项目起始日期在窗口内（现在开始
    到账的经费——可能数月前签发，同样是"手头新钱≈可能招人"信号）。
    award_id 去重，重复整扫零成本。"""
    ds, de = _window()
    exact, initial = roster_index(conn)
    summary = {"pages": 0, "awards": 0, "uiuc": 0, "matched": 0, "new_leads": 0}
    passes = [
        ({"dateStart": ds, "dateEnd": de}, "award日期窗口"),
        ({"startDateStart": ds, "startDateEnd": de}, "项目起始窗口"),
    ]
    for date_params, pass_name in passes:
        offset = 1
        for page in range(config.NSF["max_pages"]):
            params = {"awardeeName": config.NSF["awardee_name"],
                      "printFields": config.NSF["print_fields"],
                      "rpp": config.NSF["rpp"], "offset": offset}
            params.update(date_params)
            awards, fetched_at = _request(
                conn, params, "sweep %s 近%d天 第%d页"
                % (pass_name, config.NSF["window_days"], page + 1))
            summary["pages"] += 1
            summary["awards"] += len(awards)
            for a in awards:
                if not _is_uiuc(a):
                    continue           # 防机构词匹配漏进他校，客户端按 awardeeName 精滤
                summary["uiuc"] += 1
                m = match_pi(exact, initial, a.get("piFirstName", ""), a.get("piLastName", ""))
                if m is None:
                    continue           # 非四系名录教授（其他学院），不进线索
                tier, dept, name = m
                summary["matched"] += 1
                aid = str(a.get("id", "")).strip()
                if not aid:
                    continue
                cur = conn.execute(
                    "INSERT OR IGNORE INTO leads(lead_type,award_id,professor,dept,pi_name,"
                    "match_tier,title,amount,start_date,award_date,url,fetched_at,source,note) "
                    "VALUES('nsf_award',?,?,?,?,?,?,?,?,?,?,?,'nsf-api',?)",
                    (aid, name, dept,
                     "%s %s" % (a.get("piFirstName", ""), a.get("piLastName", "")),
                     tier, a.get("title"), _amount(a), a.get("startDate"), a.get("date"),
                     config.NSF["award_link"] % aid, fetched_at,
                     config.NSF["disclaimer"]))
                if cur.rowcount:
                    summary["new_leads"] += 1
                    log.info("💰 新经费线索: [%s] %s — %s（%s）", dept, name,
                             (a.get("title") or "")[:60], _amount(a))
            conn.commit()
            if len(awards) < config.NSF["rpp"]:
                break                  # 本窗口最后一页
            offset += config.NSF["rpp"]
    return summary


def check_id(conn, award_id):
    """单 award id 查询（验收 b 逐条复核硬通道；id 参数查询与整扫查询路径互相独立）。
    背景（2026-07-20 探针，原始响应归档）：API 的 pdPIName 名字搜索部分失灵——
    04-07 月多条已确认存在的 award 按名查不到（Liao 例外可查到），按 id 查全部
    可靠返回；A6 复核请用本命令或浏览器打开 award 链接。"""
    params = {"id": str(award_id),
              "printFields": config.NSF["print_fields"]}
    awards, _ = _request(conn, params, "nsf-check-id 单条复核: %s" % award_id)
    return [a for a in awards]


def check_name(conn, prof_name):
    """验收 b 手查基准：单教授 pdPIName 查询（A6 独立复核用）。

    API 行为（2026-07-20 探针实证，原始响应在 data/snapshots/*nsf-api.json）：
    - pdPIName 内部格式为 "Last, First"，且只做 token 词匹配（不支持引号短语，
      查 "Zhang, Tong" 会返回全美所有 Zhang/Tong）；
    - pdPIName 与 awardeeName 组合会漏结果（同一 award 单参能中、双参 0 条）。
    因此：pdPIName 词查 + 翻页 + 客户端精确过滤（UIUC + 名/姓首末 token 相等，
    规范化口径与 sweep 的名录匹配层一致）。窗口定义与 sweep 一致（双窗口并集）。
    返回该教授的 UIUC award 列表（各条带 _window 标记命中窗口）。"""
    ds, de = _window()
    toks = _norm(prof_name).split()
    if len(toks) < 2:
        return []
    want_first, want_last = toks[0], toks[-1]
    seen, out = set(), []
    for date_params, pass_name in [({"dateStart": ds, "dateEnd": de}, "award日期窗口"),
                                   ({"startDateStart": ds, "startDateEnd": de}, "项目起始窗口")]:
        offset = 1
        for _page in range(config.NSF["max_pages"]):
            params = {"pdPIName": "%s, %s" % (prof_name.split()[-1],
                                              " ".join(prof_name.split()[:-1])),
                      "printFields": config.NSF["print_fields"],
                      "rpp": config.NSF["rpp"], "offset": offset}
            params.update(date_params)
            awards, _ = _request(conn, params, "nsf-check 手查基准(%s) 第%d页: %s"
                                 % (pass_name, _page + 1, prof_name))
            for a in awards:
                if not _is_uiuc(a) or a.get("id") in seen:
                    continue
                pf, pl = _norm(a.get("piFirstName", "")).split(), _norm(a.get("piLastName", "")).split()
                if pf and pl and pf[0] == want_first and pl[-1] == want_last:
                    seen.add(a.get("id"))
                    a["_window"] = pass_name
                    out.append(a)
            if len(awards) < config.NSF["rpp"]:
                break
            offset += config.NSF["rpp"]
    return out
