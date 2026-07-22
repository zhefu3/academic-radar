# -*- coding: utf-8 -*-
"""E-8 匹配分（v0.4）：按老板画像给每条机会/线索打 0-100 分 + A/B/C 档 + 一行理由。

结构（可审计的混合打分）：
- LLM 判方向与技能（方向权重 = profile.md 方向偏好顺序，prompt 按序给分带）；
- 资格硬规则走确定性层：digest 的 ⚠️限美籍/绿卡 标签 + 画像"国际生" =>
  强制降 C 并写明理由（LLM 判到的其他冲突同样降档）——资格冲突绝不靠 LLM 一家之言放过；
- 「现任导师组」标注在本地比对名录教授名，照推不降分（profile 备注拍板口径）。

成本控制：只对新条目算分（match_scores 表按 (item_type,item_id) 缓存，
历史条目沿用）；打分失败不阻断 digest（条目标"未评分"排最后，下轮再试）。

数据边界：发 API 仅 profile.api_payload（方向/技能/资格硬信息）+ 条目文本
截断片段，绝不发简历原件（见 profile.py 头注）。
"""
import json
import logging
import re
from datetime import datetime

from . import config, judge
from . import profile as profile_mod

log = logging.getLogger("match")

PROMPT = """You are scoring how well ONE research-opportunity item matches a student's
research profile. Score by DIRECTION FIT primarily; note eligibility conflicts.

Student profile (necessary fields only):
- Direction preferences in STRICT priority order (1 = strongest weight):
%s
- Skills: %s
- Hard eligibility facts: %s

Scoring rules for direction_score (0-100), judged on the item's research content:
- fits preference 1: 85-100
- fits preference 2: 68-88
- fits preference 3: 52-75
- fits preference 4 (minor/bonus): 38-60
- unrelated to all: 0-35
If the item is generic (a program open to many fields, no specific direction),
score by how plausibly the student's top directions fit inside it (50-75).

eligibility_conflict: compare the item's stated restrictions against the hard
facts above (citizenship/residency, class year, major, GPA). If a stated
restriction excludes this student, describe it in ONE short Chinese phrase;
otherwise null. Do NOT invent restrictions not in the text.

Return ONLY a JSON object, no markdown fence:
{"direction_score": <int 0-100>,
 "direction": "<matched preference in a few words, or 无关>",
 "eligibility_conflict": <"..." or null>,
 "reason": "<ONE short Chinese phrase, <=20 chars, why this score>"}

Item (%s):
---
%s
---"""

# 确定性资格冲突（不靠 LLM 一家之言）：条目文本命中"限美籍/绿卡"类 + 画像为国际生
_CITIZEN_PAT = re.compile(
    r"(u\.?s\.?\s*citizen|citizenship\s+required|permanent\s+resident|green\s*card"
    r"|only\s+.{0,30}citizens|美籍|绿卡)", re.I)

TIER_A, TIER_B = 80, 55          # A>=80 / B>=55 / C<55；资格冲突强制 C
CONFLICT_CAP = 25                # 冲突条目分数封顶（排序沉底但不隐藏——只标注不过滤）


def _tier(score):
    return "A" if score >= TIER_A else ("B" if score >= TIER_B else "C")


def llm_score(prof, item_kind, text):
    """单条 LLM 打分调用。返回解析后的 dict；解析失败重试一次后抛异常。"""
    p = prof["api_payload"]
    dirs = "\n".join("  %d. %s" % (i + 1, d) for i, d in enumerate(p["directions"]))
    facts = "; ".join("%s: %s" % (k, v) for k, v in p["facts"].items())
    prompt = PROMPT % (dirs, p["skills"][:600], facts, item_kind, text[:2500])
    call = judge._via_api if judge.backend() == "api" else judge._via_cli
    last_err = None
    for _ in range(2):
        try:
            d = judge._extract_json(call(prompt))
            score = max(0, min(100, int(d.get("direction_score", 0))))
            return {"score": score,
                    "direction": (d.get("direction") or "无关")[:60],
                    "elig_conflict": d.get("eligibility_conflict"),
                    "reason": (d.get("reason") or "").strip()[:40] or "（无理由文本）"}
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
            last_err = e
    raise RuntimeError("匹配打分两次均无法解析: %s" % last_err)


def score_item(conn, prof, item_type, item_id, text, professor_name=None,
               elig_texts=()):
    """打一条并缓存。返回 match_scores 行 dict；失败返回 None（下轮再试）。"""
    from . import experts
    try:
        d = llm_score(prof, item_type, text)
    except Exception as e:
        log.error("匹配打分失败（%s#%s，下轮再试）: %s", item_type, item_id, e)
        return None
    # 确定性资格层：限美籍/绿卡 且画像国际生 -> 冲突成立（覆盖 LLM 漏判）
    blob = " ".join([text] + [t for t in elig_texts if t])
    intl = "国际生" in (prof["facts"].get("公民身份") or "")
    conflict = d["elig_conflict"]
    if intl and _CITIZEN_PAT.search(blob):
        conflict = conflict or "限美籍/绿卡，与国际生身份冲突"
        if "美籍" not in conflict and "绿卡" not in conflict and "citizen" not in conflict.lower():
            conflict = "限美籍/绿卡，与国际生身份冲突（另：%s）" % conflict
    score, tier = d["score"], _tier(d["score"])
    if conflict:
        score = min(score, CONFLICT_CAP)
        tier = "C"
    # 现任导师组：本地名录比对，照推标注（不影响分数）
    advisor_flag = 0
    if professor_name and prof.get("advisor"):
        adv = experts._norm(prof["advisor"]).split()
        got = experts._norm(professor_name).split()
        if adv and got and adv[0] == got[0] and adv[-1] == got[-1]:
            advisor_flag = 1
    reason = "%s · %s" % (d["reason"], ("资格冲突：%s" % conflict) if conflict else "资格无冲突")
    row = {"item_type": item_type, "item_id": item_id, "score": score, "tier": tier,
           "reason": reason, "direction": d["direction"], "elig_conflict": conflict,
           "advisor_flag": advisor_flag, "profile_hash": prof["hash"],
           "llm_model": config.LLM_MODEL if judge.backend() == "api" else "claude-cli/haiku",
           "scored_at": datetime.now().isoformat(timespec="seconds")}
    conn.execute(
        "INSERT OR REPLACE INTO match_scores(item_type,item_id,score,tier,reason,"
        "direction,elig_conflict,advisor_flag,profile_hash,llm_model,scored_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (item_type, item_id, row["score"], row["tier"], row["reason"], row["direction"],
         row["elig_conflict"], row["advisor_flag"], row["profile_hash"],
         row["llm_model"], row["scored_at"]))
    conn.commit()
    return row


def get_score(conn, item_type, item_id):
    return conn.execute(
        "SELECT * FROM match_scores WHERE item_type=? AND item_id=?",
        (item_type, item_id)).fetchone()


def ensure_scores(conn, prof, opps, mails, leads):
    """digest 生成前：给三类条目中未打分的补分（只算新条目，历史沿用缓存）。
    prof=None（画像缺失）时不打分。返回补打条数。"""
    if prof is None:
        return 0
    n = 0
    for o in opps:
        if get_score(conn, "opportunity", o["id"]):
            continue
        text = "%s\n方向: %s\n要求: %s\n%s" % (o["professor"] or "", o["area"] or "",
                                               o["requirements"] or "", o["raw_block"] or "")
        if score_item(conn, prof, "opportunity", o["id"], text,
                      professor_name=o["professor"],
                      elig_texts=(o["eligibility_notes"], o["requirements"])):
            n += 1
    for m in mails:
        if get_score(conn, "mail", m["id"]):
            continue
        if score_item(conn, prof, "mail", m["id"], m["excerpt"] or (m["subject"] or ""),
                      professor_name=m["professor_or_org"]):
            n += 1
    for ld in leads:
        if get_score(conn, "lead", ld["id"]):
            continue
        text = ("NSF grant lead: professor %s (%s dept). Grant title: %s. Amount %s."
                % (ld["professor"], ld["dept"], ld["title"] or "untitled",
                   ld["amount"] or "?"))
        if score_item(conn, prof, "lead", ld["id"], text, professor_name=ld["professor"]):
            n += 1
    return n


def score_prefix(sc):
    """digest 条目头部的分数前缀，如 "[A 92] "；未评分给占位。"""
    if sc is None:
        return "[未评分] "
    return "[%s %d] " % (sc["tier"], sc["score"])


def score_line(sc):
    """digest 条目下的一行理由，如 "A 92 · LLM 可靠性正对口 · 资格无冲突（现任导师组）"。"""
    if sc is None:
        return "匹配：未评分（画像缺失或打分失败，下轮自动补）"
    adv = "（现任导师组，照推）" if sc["advisor_flag"] else ""
    return "匹配：%s %d · %s%s" % (sc["tier"], sc["score"], sc["reason"], adv)


def sort_key(conn, item_type):
    """给 digest 分区排序用：返回 row -> (有分优先, 分数降序) 的 key 函数。"""
    def key(row):
        sc = get_score(conn, item_type, row["id"])
        return (0 if sc else 1, -(sc["score"] if sc else 0))
    return key
