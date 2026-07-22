# -*- coding: utf-8 -*-
"""E-13（v0.4）：申请前一页简报——`radar.py brief "教授名"`。

只聚合已有信息（名录底库 + 论文缓存 + leads + 机会库 + 邮箱机会 + 画像资格
标注），缺论文缓存时允许 ≤ config.BRIEF_EXTRA_FETCH 次补抓（论文单请求即够）。
**绝不生成邮件草稿、称呼、话术或任何"怎么写"的建议**——E-2 否决线：
系统只送信息，写邮件永远是老板自己的事。
"""
import logging
import os
import re
from datetime import datetime

from . import config, experts, match
from . import profile as profile_mod

log = logging.getLogger("brief")


def _related_items(conn, card):
    """库中与该教授相关的机会/邮箱机会（名录匹配口径与画像卡一致）。"""
    name = card["professor"]
    opps = [o for o in conn.execute(
        "SELECT * FROM opportunities WHERE is_opportunity=1 ORDER BY fetched_at DESC")
        if o["professor"] and any(f["name"] == name
                                  for f in experts.roster_lookup(conn, o["professor"]))]
    mails = [m for m in conn.execute(
        "SELECT * FROM mail_messages WHERE is_opportunity=1 ORDER BY message_date DESC")
        if m["professor_or_org"] and any(f["name"] == name
                                         for f in experts.roster_lookup(conn, m["professor_or_org"]))]
    return opps, mails


def generate(conn, name, allow_fetch=True):
    """生成 briefs/<教授名>-<日期>.md。返回路径；名录未匹配返回 None。"""
    card = experts.get_card(conn, name)
    if card is None:
        return None
    # 论文缓存缺失/过期 -> 补抓（≤ BRIEF_EXTRA_FETCH 次；论文只需 1 请求）
    fetches = 0
    if allow_fetch and not experts.cache_fresh(
            conn.execute("SELECT * FROM prof_pubs WHERE professor=?",
                         (card["professor"],)).fetchone()):
        if fetches < config.BRIEF_EXTRA_FETCH:
            experts.fetch_pubs(conn, card["professor"])
            fetches += 1
            card = experts.get_card(conn, name)

    prof = profile_mod.load()
    opps, mails = _related_items(conn, card)
    ds = datetime.now().date().isoformat()
    L = []
    L.append("# 申请前一页简报 · %s ｜ %s" % (card["professor"], ds))
    L.append("")
    L.append("> 只聚合已有信息（库+缓存+本次补抓 %d 次）。**本简报不含任何邮件草稿"
             "或话术——联系与否、怎么写，都是老板的事（E-2 否决线）。**" % fetches)
    L.append("")
    L.append("## 名录信息 + 画像卡")
    L.append("")
    L.extend(experts.render_card_md(card))
    L.append("")

    # 资格标注汇总（画像 vs 已知硬门槛；答不出的标待确认，不瞎猜）
    L.append("## 资格标注汇总（只标注不过滤）")
    L.append("")
    if prof:
        for k, v in prof["facts"].items():
            if v:
                L.append("- %s：%s" % (k, v))
        adv = prof.get("advisor")
        if adv:
            a, g = experts._norm(adv).split(), experts._norm(card["professor"]).split()
            if a and g and a[0] == g[0] and a[-1] == g[-1]:
                L.append("- 🏷️ **现任导师组**（照推标注，拍板口径）")
    else:
        L.append("- ⚠️ 画像文件缺失，资格信息待确认（不瞎猜）")
    elig_seen = set()
    for o in opps:
        if o["eligibility_notes"] and o["eligibility_notes"] not in elig_seen:
            elig_seen.add(o["eligibility_notes"])
            L.append("- 相关机会资格原文：%s" % o["eligibility_notes"])
    L.append("")

    # 相关机会原文（可点回原文；带匹配分）
    L.append("## 相关机会（库内 %d 条网页 + %d 条邮箱）" % (len(opps), len(mails)))
    L.append("")
    if not opps and not mails:
        L.append("（机会库中暂无该教授署名的条目——线索腿信号见上方 NSF 部分）")
    for o in opps:
        sc = match.get_score(conn, "opportunity", o["id"])
        L.append("- **%s%s**（%s）｜ 原文：%s ｜ 抓取：%s"
                 % (match.score_prefix(sc) if prof else "",
                    o["professor"] or "（未署名）", o["area"] or "方向未标",
                    o["source_url"], o["fetched_at"]))
        raw = " ".join((o["raw_block"] or "").split())
        L.append("  - 原文摘录：%s" % (raw[:600] + ("…" if len(raw) > 600 else "")))
    for m in mails:
        sc = match.get_score(conn, "mail", m["id"])
        L.append("- **%s[邮箱]** %s ｜ %s ｜ 邮件日期：%s ｜ UID %d"
                 % (match.score_prefix(sc) if prof else "", m["subject"] or "（无主题）",
                    m["sender"] or "?", m["message_date"] or "?", m["uid"]))
    L.append("")
    L.append("---")
    L.append("生成：学术机会雷达 v0.4 ｜ %s ｜ 数据边界：全本地，只送信息不代写不代发"
             % datetime.now().isoformat(timespec="seconds"))

    os.makedirs(config.BRIEF_DIR, exist_ok=True)
    safe = re.sub(r"[^\w.\- ]", "_", card["professor"]).replace(" ", "_")
    path = os.path.join(config.BRIEF_DIR, "%s-%s.md" % (safe, ds))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    return path
