# -*- coding: utf-8 -*-
"""E-11 macOS 本地通知（v0.5）。

对「本轮 digest 里新出现且匹配分达阈值」的机会条目发 macOS 系统通知，让老板不必
主动打开 digest 也能被高分机会提醒。

边界（03-方案底线 3 + 任务书）：
- **本地通知，不是对外发消息**：只读本地机会库 + osascript `display notification`，
  0 网络请求、0 外发消息，不碰 E-2 否决线。
- 规则：只对「A 档」或「B 档且分数 >= NOTIFY['b_threshold']」的条目发；资格冲突条目
  恒为 C 档（match.CONFLICT_CAP 封顶），永不触发。
- **本轮新增去重**：用 notified 表去重，已通知过的条目不再重复轰炸。
- **数量保护**：单轮通知数封顶 NOTIFY['max_per_run']，超出合并成一条汇总通知
  （"今日 N 条高分机会，见 digest"），仍逐条记入 notified 表防下轮再弹。
- 通知不绑定点击动作（plain display notification，点击不做任何危险操作）。
"""
import logging
import subprocess
from datetime import date, datetime

from . import config, match

log = logging.getLogger("notify")

# 三类可通知条目：(item_type, 表名)。status='digested:<ds>' = 本轮 digest 已收录。
_ITEM_TABLES = [("opportunity", "opportunities"),
                ("mail", "mail_messages"),
                ("lead", "leads")]


def qualifies(sc, cfg=None):
    """匹配分是否达通知阈值：A 档必发；B 档需分数 >= b_threshold；C 档不发。"""
    cfg = cfg or config.NOTIFY
    if sc is None:
        return False
    if sc["tier"] == "A":
        return True
    if sc["tier"] == "B" and (sc["score"] or 0) >= cfg["b_threshold"]:
        return True
    return False


def _already_notified(conn, item_type, item_id):
    return conn.execute(
        "SELECT 1 FROM notified WHERE item_type=? AND item_id=?",
        (item_type, item_id)).fetchone() is not None


def _title_and_line(conn, item_type, row, sc):
    """通知用的（标题=教授/机会名，一句话）。一句话取匹配理由，退回方向/主题。"""
    reason = (sc["reason"] or "").split(" · ")[0].strip() if sc else ""
    if item_type == "opportunity":
        name = row["professor"] or (row["area"] or "新机会")
        line = reason or (("方向：%s" % row["area"]) if row["area"] else "新科研机会")
    elif item_type == "mail":
        name = row["professor_or_org"] or (row["subject"] or "邮箱机会")
        line = reason or (row["subject"] or "邮箱机会")
    else:  # lead
        name = row["professor"] or "新经费线索"
        line = reason or (row["title"] or "NSF 新经费线索（可能要招人）")
    return name[:80], line[:90]


def collect(conn, for_date=None, cfg=None):
    """收集本轮 digest（status=digested:<ds>）中达阈值且未通知过的条目。
    返回按分数降序的候选 dict 列表。0 网络。"""
    cfg = cfg or config.NOTIFY
    ds = (for_date or date.today()).isoformat()
    out = []
    for item_type, table in _ITEM_TABLES:
        rows = conn.execute(
            "SELECT * FROM %s WHERE status=?" % table, ("digested:" + ds,)).fetchall()
        for r in rows:
            sc = match.get_score(conn, item_type, r["id"])
            if not qualifies(sc, cfg):
                continue
            if _already_notified(conn, item_type, r["id"]):
                continue
            name, line = _title_and_line(conn, item_type, r, sc)
            out.append({"item_type": item_type, "item_id": r["id"],
                        "tier": sc["tier"], "score": sc["score"],
                        "name": name, "line": line})
    out.sort(key=lambda c: -(c["score"] or 0))
    return out


def _escape(s):
    return (s or "").replace("\\", "\\\\").replace('"', '\\"')


def osascript_notify(title, subtitle, message, sound=""):
    """真弹一条 macOS 通知（plain display notification，点击无危险动作）。返回 True/False。"""
    script = 'display notification "%s" with title "%s"' % (_escape(message), _escape(title))
    if subtitle:
        script += ' subtitle "%s"' % _escape(subtitle)
    if sound:
        script += ' sound name "%s"' % _escape(sound)
    try:
        subprocess.run(["osascript", "-e", script], check=True,
                       capture_output=True, timeout=10)
        return True
    except Exception as e:                      # noqa: BLE001 通知失败不阻断主流程
        log.error("osascript 通知失败（不影响 digest）: %s", e)
        return False


def build_payloads(cands, cfg=None):
    """把候选转成实际发送负载。<=max_per_run 则逐条；超出合并成一条汇总。
    返回 (payloads, merged_bool)。payload=dict(title,subtitle,message)。"""
    cfg = cfg or config.NOTIFY
    cap = cfg["max_per_run"]
    if not cands:
        return [], False
    if len(cands) <= cap:
        payloads = [{"title": "学术机会雷达",
                     "subtitle": "[%s %d] %s" % (c["tier"], c["score"], c["name"]),
                     "message": "%s · 详见今日 digest" % c["line"]}
                    for c in cands]
        return payloads, False
    n_a = sum(1 for c in cands if c["tier"] == "A")
    return ([{"title": "学术机会雷达",
              "subtitle": "今日 %d 条高分机会（A 档 %d）" % (len(cands), n_a),
              "message": "达阈值条目较多，已合并；详见今日 digest"}], True)


def run(conn, for_date=None, cfg=None, sender=None, dry_run=False):
    """E-11 主流程：收集 -> 组装 -> 发送 -> 记 notified。
    sender: 可注入的发送函数（自测用假发送）；默认真 osascript。
    dry_run: 只打印负载、**不发送也不写 notified 表**（可重复跑）。
    返回统计 dict。"""
    cfg = cfg or config.NOTIFY
    ds = (for_date or date.today()).isoformat()
    if not cfg.get("enabled"):
        log.info("E-11 通知已关闭（config.NOTIFY['enabled']=False）")
        return {"enabled": False, "candidates": 0, "sent": 0, "merged": False}
    cands = collect(conn, for_date, cfg)
    payloads, merged = build_payloads(cands, cfg)
    sender = sender or (lambda p: osascript_notify(
        p["title"], p["subtitle"], p["message"], cfg.get("sound", "")))

    sent = 0
    for p in payloads:
        if dry_run:
            print("[DRY-RUN 通知负载] %s ｜ %s ｜ %s" % (p["title"], p["subtitle"], p["message"]))
            sent += 1
        elif sender(p):
            sent += 1

    if not dry_run and cands:
        now = datetime.now().isoformat(timespec="seconds")
        for c in cands:
            conn.execute(
                "INSERT OR IGNORE INTO notified(item_type,item_id,tier,score,title,"
                "digest_date,merged,notified_at) VALUES(?,?,?,?,?,?,?,?)",
                (c["item_type"], c["item_id"], c["tier"], c["score"], c["name"],
                 ds, 1 if merged else 0, now))
        conn.commit()

    log.info("E-11 通知：候选 %d 条，发送 %d 条%s%s",
             len(cands), sent, "（合并汇总）" if merged else "",
             "（dry-run，未写去重表）" if dry_run else "")
    return {"enabled": True, "candidates": len(cands), "sent": sent,
            "merged": merged, "dry_run": dry_run, "digest_date": ds,
            "items": cands}
