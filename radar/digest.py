# -*- coding: utf-8 -*-
"""digest 生成：digests/YYYY-MM-DD.md。

分区（v0.3 起六区 + 周一周报块）：🆕 新机会 / ✉️ 邮箱机会 / 💰 新经费线索 /
🧑‍🔬 新 AP / 📅 申请窗口提醒 / [周一] 🩺 源健康周报 / 📌 固定提醒。
铁律：每条必带来源与抓取时间戳；网页条目=原文 URL，邮箱条目=文件夹+UID+
Message-ID+发件人+邮件日期（邮件的"原文"是邮箱内该封邮件本身，本地 .eml 有存档）。
无来源不进 digest。邮箱通道未接入时照常生成并注明。

资格标注（v0.3 交付物③，拍板口径"只标注不过滤"）：资格限制（美籍/绿卡、年级、
专业、GPA）只在条目上打 ⚠️ 标签，绝不静默剔除；库中永远保留原始记录。

v0.4：① E-8 匹配分——三类条目（机会/邮箱机会/线索）按画像打分，分区内按分
排序、头部 [A 92] 前缀 + 一行理由；只对未打分条目调 LLM（历史沿用缓存）；
画像缺失/打分失败不阻断 digest（条目标"未评分"沉底）。② E-3 画像卡摘要行
内嵌（论文/grant/新AP 三要素，缺失显式"无数据"，NSF 盲区固定免责）。
"""
import os
import re
from datetime import datetime, date

from . import config, experts, mailauth, match, monitor
from . import profile as profile_mod

# ---- 资格标签推导（只标注不过滤；宁可多标不可漏标） ----
_ELIG_PATTERNS = [
    (r"(u\.?s\.?\s*citizen|citizenship|permanent\s+resident|green\s*card|美籍|绿卡|公民)",
     "⚠️限美籍/绿卡"),
    (r"(\bfreshman|\bsophomore|\bjunior\b|\bsenior\b|\brising\b|first-year|second-year|"
     r"\d\s*-\s*\d\s*年级|年级)", "⚠️年级限制"),
    (r"\bgpa\b", "⚠️GPA 要求"),
    (r"(majors?\s+only|majoring\s+in|open\s+(only\s+)?to\s+[a-z& ]*majors|限[^，。;]*专业)",
     "⚠️专业限制"),
]


def eligibility_tags(*texts):
    """从 eligibility_notes/requirements 等文本推导 ⚠️ 资格标签（去重保序）。"""
    blob = " ".join(t for t in texts if t)
    tags = []
    for pat, tag in _ELIG_PATTERNS:
        if re.search(pat, blob, re.I) and tag not in tags:
            tags.append(tag)
    return tags


# ---- 方向关键词命中（E-12 精选 + v0.6 名录浏览器 ⭐ 共用此一处，修一处两边同惠） ----
SHORT_KW_LEN = 5              # v0.6 P-2：<=此长度的纯 ASCII 词用词首边界匹配


def keyword_hit(text, keywords):
    """text 是否命中任一方向关键词。
    v0.6 P-2 修复：短的纯 ASCII 字母词（<=SHORT_KW_LEN，如 'eval'/'agent'/'LLM'）
    用**词首边界**匹配（re \\b + 前缀），避免裸子串把 medi**eval**（中世纪史）、
    retri**eval**（视觉检索）误判成命中——同时仍匹配 eval/evaluation/evals、
    agent/agents/agentic 这类真命中。长词与含中文/非字母的词维持子串匹配
    （\\b 对 CJK 不可靠：如"多智能体可靠性"里"可靠性"前是词字符，加 \\b 反而漏判）。"""
    if not text:
        return False
    low = text.lower()
    for kw in keywords:
        k = kw.lower()
        if len(k) <= SHORT_KW_LEN and k.isascii() and k.isalpha():
            if re.search(r"\b" + re.escape(k), low):
                return True
        elif k in low:
            return True
    return False


# ---- E-12 主题分区（v0.5）：只重排不改分/不改分区内排序 ----
def _priority_hit(sc, cfg):
    """条目是否命中"高优先方向精选"：A/B 档 且 E-8 已判定的**结构化主方向**命中
    priority_keywords。**只看 direction 字段，绝不碰自由文本 reason**——reason 里的
    否定式提及（如"无明确 LLM/可解释性内容"）会造成假阳性（v0.5 P-1 修复）；reason
    仅供 digest 展示，不参与命中判断。C 档/资格冲突条目天然不入精选。
    关键词匹配走共用的 keyword_hit（v0.6 P-2：短 ASCII 词词边界，防 medieval 误命中）。"""
    if sc is None or sc["tier"] not in cfg["min_tier"]:
        return False
    return keyword_hit(sc["direction"], cfg["priority_keywords"])


def _emit_grouped(L, items, get_sc, render_fn, cfg, theme_on, empty_msg):
    """分区内主题聚合：命中高优先方向的 A/B 档条目置顶到"⭐ 你的方向精选"，
    其余折叠进 <details>「其他」。**分区内既有匹配分排序不变**（featured/others
    各自保序）。theme_on=False 或无 featured 时退回原扁平布局。"""
    if not items:
        L.append(empty_msg)
        return
    if not theme_on:
        for it in items:
            L.extend(render_fn(it))
        return
    featured, others = [], []
    for it in items:
        (featured if _priority_hit(get_sc(it), cfg) else others).append(it)
    if not featured:                      # 无精选：保持原布局，不加空聚合层
        for it in others:
            L.extend(render_fn(it))
        return
    L.append("### ⭐ 你的方向精选（%d 条 · 命中高优先方向：LLM/多智能体可靠性 · 可解释性/统计ML）"
             % len(featured))
    L.append("")
    for it in featured:
        L.extend(render_fn(it))
    L.append("")
    if others:
        L.append("<details>")
        L.append("<summary>▸ 其他方向 / 较低匹配（%d 条，点击展开）</summary>" % len(others))
        L.append("")
        for it in others:
            L.extend(render_fn(it))
        L.append("")
        L.append("</details>")


def _cal_upcoming(today):
    out = []
    for c in config.CALENDAR:
        nd = datetime.strptime(c["next_date"], "%Y-%m-%d").date()
        days = (nd - today).days
        out.append((days, c))
    out.sort(key=lambda x: x[0])
    return out


def generate(conn, for_date=None):
    today = for_date or date.today()
    ds = today.isoformat()
    now = datetime.now().isoformat(timespec="seconds")

    # 同日重复生成幂等：取未出过的 + 今天已出过的（内容一致）
    opps = conn.execute(
        "SELECT * FROM opportunities WHERE is_opportunity=1 AND status IN ('new', ?) "
        "ORDER BY source_id, professor", ("digested:" + ds,)
    ).fetchall()
    mails = conn.execute(
        "SELECT * FROM mail_messages WHERE is_opportunity=1 AND status IN ('new', ?) "
        "ORDER BY message_date DESC", ("digested:" + ds,)).fetchall()
    leads = conn.execute(
        "SELECT * FROM leads WHERE status IN ('new', ?) ORDER BY dept, professor",
        ("digested:" + ds,)).fetchall()

    # ---- E-8：补打新条目的匹配分（历史条目沿用缓存；画像缺失则整体停用） ----
    prof = profile_mod.load()
    match.ensure_scores(conn, prof, opps, mails, leads)
    opps = sorted(opps, key=match.sort_key(conn, "opportunity"))
    mails = sorted(mails, key=match.sort_key(conn, "mail"))
    leads = sorted(leads, key=match.sort_key(conn, "lead"))

    def card_lines(name):
        """画像卡摘要行（名录未匹配返回空；三要素缺失显式"无数据"）。"""
        if not name:
            return []
        card = experts.get_card(conn, name)
        if card is None:
            return []
        return ["  - %s" % experts.card_summary_line(card),
                "  - 完整卡：`radar.py card \"%s\"` ｜ 一页简报：`radar.py brief \"%s\"`"
                % (card["professor"], card["professor"])]

    aps = conn.execute(
        "SELECT * FROM events WHERE kind='new_ap' AND (digest_date IS NULL OR digest_date=?) "
        "ORDER BY dept, title", (ds,)
    ).fetchall()
    ap_baseline = conn.execute("SELECT COUNT(*) c FROM faculty_runs").fetchone()["c"]

    L = []
    L.append("# 学术机会雷达 · 每日 digest · %s" % ds)
    L.append("")
    L.append("- 生成时间：%s ｜ 范围：UIUC 四系（Siebel CS / ECE / Stat / iSchool）" % now)
    L.append("- 规则：每条带原文链接与抓取时间戳；无来源不收录。")
    if prof is None:
        L.append("- ⚠️ E-8 匹配分未启用：画像文件缺失或解析失败（data/profile/profile.md），"
                 "条目不打分不排序。")
    else:
        L.append("- 排序：分区内按 E-8 匹配分降序（[A 92] = 档位+分数，理由见条目行；"
                 "资格冲突强制 C 档沉底——只标注不过滤，条目不消失）。")
    theme_cfg = config.DIGEST_THEMES
    theme_on = bool(theme_cfg.get("enabled")) and prof is not None
    if theme_on:
        L.append("- 主题分区（E-12）：各机会分区内命中你高优先方向（LLM/多智能体可靠性 · "
                 "可解释性/统计ML）的 A/B 档条目置顶到「⭐ 你的方向精选」，其余方向/较低"
                 "匹配折叠进「其他」——只重排，分区内匹配分排序不变、条目不消失。")
    L.append("")

    src_name = {s["id"]: s["name"] for s in config.MONITOR_SOURCES}

    def render_opp(o):
        R = []
        head = o["professor"]
        if not head:  # 非教授署名的条目（项目类）用页面小节标题兜底
            b = conn.execute(
                "SELECT heading FROM monitor_blocks WHERE source_id=? AND block_hash=?",
                (o["source_id"], o["block_hash"])).fetchone()
            head = (b["heading"] if b and b["heading"] else None) or "（未署名条目）"
        tags = eligibility_tags(o["eligibility_notes"], o["requirements"])
        sc = match.get_score(conn, "opportunity", o["id"])
        R.append("- **%s%s**%s%s" % (match.score_prefix(sc) if prof else "", head,
                                     "（方向：%s）" % o["area"] if o["area"] else "",
                                     (" " + " ".join(tags)) if tags else ""))
        if prof:
            R.append("  - %s" % match.score_line(sc))
        R.extend(card_lines(o["professor"]))
        if o["requirements"]:
            R.append("  - 要求：%s" % o["requirements"])
        if o["deadline"]:
            R.append("  - 截止：%s" % o["deadline"])
        if o["eligibility_notes"]:
            R.append("  - 资格标注（只标注不过滤，原始记录在库）：%s" % o["eligibility_notes"])
        R.append("  - 原文：%s（%s）｜ 抓取时间：%s"
                 % (o["source_url"], src_name.get(o["source_id"], o["source_id"]),
                    o["fetched_at"]))
        return R

    # ---- 新机会 ----
    L.append("## 🆕 新机会（%d 条）" % len(opps))
    L.append("")
    _emit_grouped(L, opps, lambda o: match.get_score(conn, "opportunity", o["id"]),
                  render_opp, theme_cfg, theme_on, "（本轮无新增）")
    L.append("")

    # ---- 邮箱机会（v0.2） ----
    def render_mail(m):
        R = []
        sc = match.get_score(conn, "mail", m["id"])
        R.append("- **%s[%s]** %s" % (match.score_prefix(sc) if prof else "",
                                      m["kind"] or "机会", m["subject"] or "（无主题）"))
        if prof:
            R.append("  - %s" % match.score_line(sc))
        if m["professor_or_org"]:
            R.append("  - 教授/组织：%s" % m["professor_or_org"])
        R.extend(card_lines(m["professor_or_org"]))
        if m["deadline"]:
            R.append("  - 截止：%s" % m["deadline"])
        R.append("  - 来源：邮箱 %s ｜ 发件人：%s ｜ 邮件日期：%s" %
                 (m["folder"], m["sender"] or "?", m["message_date"] or "?"))
        raw_p = m["raw_path"] or "（无）"
        if raw_p.startswith(config.BASE_DIR):
            raw_p = os.path.relpath(raw_p, config.BASE_DIR)
        R.append("  - 溯源：UID %d ｜ Message-ID: %s ｜ 扫描时间：%s ｜ 本地存档：%s" %
                 (m["uid"], m["message_id"] or "（无）", m["fetched_at"], raw_p))
        return R

    L.append("## ✉️ 邮箱机会（%d 条）" % len(mails))
    L.append("")
    if not mailauth.has_token_cache():
        L.append("（邮箱通道未接入：跑 `.venv/bin/python radar.py mail-auth` 完成一次授权后，"
                 "每日扫描自动并入本区。）")
    junk = conn.execute("SELECT value, updated_at FROM mail_channel WHERE key='junk_folder'"
                        ).fetchone()
    if junk and junk["value"] == "missing":
        L.append("- ⚠️ **垃圾箱通道未生效**：LIST/候选名均未探到垃圾箱文件夹——"
                 "垃圾箱里的机会/面试邮件当前扫不到（P-2-4，状态更新于 %s）。"
                 % junk["updated_at"][:16])
    if mailauth.has_token_cache():
        _emit_grouped(L, mails, lambda m: match.get_score(conn, "mail", m["id"]),
                      render_mail, theme_cfg, theme_on, "（本轮邮箱扫描无新机会）")
    L.append("")

    # ---- 新经费线索（v0.3 线索腿：NSF 新 grant ≈ 可能要招人，供老板主动出击） ----
    L.append("## 💰 新经费线索（%d 条）" % len(leads))
    L.append("")
    L.append("（近 %d 天四系教授新到 NSF award；线索≠职位——是「可能要招人」的信号，"
             "联系与否由老板决定，系统不代写不代发）" % config.NSF["window_days"])
    L.append("")

    def render_lead(ld):
        R = []
        approx = "" if ld["match_tier"] == "exact" else "（名录近似匹配：NSF 记名 %s）" % ld["pi_name"]
        sc = match.get_score(conn, "lead", ld["id"])
        R.append("- **%s[%s] %s**%s — %s" % (match.score_prefix(sc) if prof else "",
                                             ld["dept"], ld["professor"], approx,
                                             ld["title"] or "（题目未标）"))
        if prof:
            R.append("  - %s" % match.score_line(sc))
        R.extend(card_lines(ld["professor"]))
        R.append("  - 金额：%s ｜ award 日期：%s ｜ 项目起始：%s" %
                 (ld["amount"] or "?", ld["award_date"] or "?", ld["start_date"] or "?"))
        R.append("  - award 链接：%s ｜ 发现时间：%s" % (ld["url"], ld["fetched_at"]))
        R.append("  - 标注：%s" % config.NSF["disclaimer"])
        return R

    _emit_grouped(L, leads, lambda ld: match.get_score(conn, "lead", ld["id"]),
                  render_lead, theme_cfg, theme_on, "（本轮无新线索）")
    L.append("")

    # ---- 新 AP ----
    L.append("## 🧑‍🔬 新 AP（%d 条）" % len(aps))
    L.append("")
    if not aps:
        if ap_baseline <= len(config.FACULTY_SOURCES):
            L.append("（首轮建库，四系名录已入库为对比基线；此后每轮 diff 报新增。）")
        else:
            L.append("（本轮四系目录无新增条目）")
    for a in aps:
        L.append("- **[%s]** %s" % (a["dept"], a["title"]))
        L.append("  - %s" % (a["detail"] or ""))
        L.append("  - 原文：%s ｜ 抓取时间：%s" % (a["url"], a["fetched_at"]))
    L.append("")

    # ---- 申请窗口提醒 ----
    L.append("## 📅 申请窗口提醒")
    L.append("")
    L.append("（静态日历，日期依据 2026-07-19 调研核实，以官网为准；%d 天内的窗口置顶加粗）"
             % config.CALENDAR_REMIND_DAYS)
    L.append("")
    for days, c in _cal_upcoming(today):
        soon = 0 <= days <= config.CALENDAR_REMIND_DAYS
        mark = "**⏰ %d 天后**" % days if soon else ("%d 天后" % days if days >= 0 else "窗口日期待更新")
        tags = eligibility_tags(c["eligibility"])
        L.append("- %s ｜ **%s**：%s%s" % (mark, c["program"], c["window"],
                                          (" " + " ".join(tags)) if tags else ""))
        L.append("  - 下一窗口：%s" % c["next_hint"])
        if c["eligibility"]:
            L.append("  - 资格标注（只标注不过滤）：%s" % c["eligibility"])
        L.append("  - 链接：%s" % c["url"])
    L.append("")

    # ---- 源健康周报（每周一；v0.3 交付物④） ----
    newly_demoted = monitor.evaluate_demotions(conn, today)   # 降级判定每日跑，周报周一出
    if today.weekday() == config.WEEKLY_OBS_WEEKDAY:
        L.append("## 🩺 源健康周报（每周一）")
        L.append("")
        L.append("（连续 %d 天无实质更新的监控源自动标「降级候选」：退出每日抓取、"
                 "改每周一低频观察；底库与历史记录保留，检出更新自动复活。名录管线"
                 "为底库基线，不参与降级。）" % config.DEMOTE_AFTER_DAYS)
        L.append("")
        rows = monitor.health_rows(conn, today)
        name_of = {s["id"]: s["name"] for s in config.MONITOR_SOURCES}
        if not rows:
            L.append("（暂无监控源健康数据）")
        for sid, st, last_change, days_stale, note in rows:
            mark = "🔻降级候选" if st == "降级候选" else "✅正常"
            extra = "（本周新降级）" if sid in newly_demoted else ""
            L.append("- %s **%s**%s ｜ 最后实质更新：%s（%s 天前）%s" %
                     (mark, name_of.get(sid, sid), extra, last_change,
                      days_stale if days_stale >= 0 else "?",
                      (" ｜ " + note) if note else ""))
        disabled = [s for s in config.MONITOR_SOURCES if s.get("enabled") is False]
        for s in disabled:
            L.append("- ⏸️未启用 **%s** ｜ 待拍板（见配置注释），0 次请求" % s["name"])
        L.append("")

    # ---- 固定提醒 ----
    L.append("## 📌 固定提醒")
    L.append("")
    for r in config.FIXED_REMINDERS:
        L.append("- %s" % r["text"])
        L.append("  - 链接（请手动打开，系统 0 次自动访问）：%s" % r["url"])
    L.append("")

    os.makedirs(config.DIGEST_DIR, exist_ok=True)
    path = os.path.join(config.DIGEST_DIR, "%s.md" % ds)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))

    # 标记已出 digest（带日期，同日重生成幂等）
    conn.execute("UPDATE opportunities SET status=? WHERE is_opportunity=1 AND status='new'",
                 ("digested:" + ds,))
    conn.execute("UPDATE mail_messages SET status=? WHERE is_opportunity=1 AND status='new'",
                 ("digested:" + ds,))
    conn.execute("UPDATE leads SET status=? WHERE status='new'", ("digested:" + ds,))
    conn.execute("UPDATE events SET digest_date=? WHERE kind='new_ap' AND digest_date IS NULL", (ds,))
    conn.commit()
    return path


def collect_links(digest_path):
    """digest 内全部 http(s) 链接（验收 e 用）。"""
    import re
    text = open(digest_path, encoding="utf-8").read()
    return sorted(set(re.findall(r"https?://[^\s|)]+", text)))
