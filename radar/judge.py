# -*- coding: utf-8 -*-
"""LLM 判定层：块文本 -> 是否机会 + 结构化抽取。

通道封装成单函数 judge_block()，实现按环境自动选择：
1) 环境变量 ANTHROPIC_API_KEY 存在 -> 直连 Anthropic Messages API（首选）
2) 否则 -> 本机 claude CLI 无头模式（claude -p --model haiku）

数据边界（开工会拍板⑦）：只发判定所需的页面文本片段，不含任何老板个人数据。
"""
import json
import os
import re
import subprocess

import requests

from . import config

PROMPT = """You are a classifier for a personal academic-opportunity radar at UIUC.
Given a text block scraped from a university web page, decide if it announces a CONCRETE
research opportunity that a student could act on (a professor/lab/program recruiting
undergraduate or MS research assistants, or an application-based research program).

NOT opportunities: news articles, awards, course descriptions, navigation text,
general "research is great" prose, faculty bios without recruiting intent,
event announcements, date/format-only page changes.

Return ONLY a JSON object, no markdown fence, with exactly these keys:
{"is_opportunity": true/false,
 "professor": "name or null",
 "area": "research area or null",
 "requirements": "stated requirements or null",
 "deadline": "stated deadline or null",
 "eligibility_notes": "citizenship/year/GPA restrictions or null",
 "source_url": "%s"}

Text block:
---
%s
---"""


def _extract_json(s):
    s = s.strip()
    m = re.search(r"\{.*\}", s, re.DOTALL)
    if not m:
        raise ValueError("响应中无 JSON: %s" % s[:200])
    return json.loads(m.group(0))


def _via_api(prompt):
    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": os.environ["ANTHROPIC_API_KEY"],
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": config.LLM_MODEL,
            "max_tokens": 500,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()["content"][0]["text"]


def _via_cli(prompt):
    out = subprocess.run(
        ["claude", "-p", "--model", "haiku", prompt],
        capture_output=True, text=True, timeout=120,
    )
    if out.returncode != 0:
        raise RuntimeError("claude CLI 失败: %s" % out.stderr[:200])
    return out.stdout


def backend():
    return "api" if os.environ.get("ANTHROPIC_API_KEY") else "cli"


def judge_block(text, source_url):
    """返回结构化判定 dict；JSON 解析失败重试一次，仍失败则抛异常（不瞎填）。"""
    prompt = PROMPT % (source_url, text[:6000])
    call = _via_api if backend() == "api" else _via_cli
    last_err = None
    for _ in range(2):
        try:
            raw = call(prompt)
            d = _extract_json(raw)
            d["is_opportunity"] = bool(d.get("is_opportunity"))
            d.setdefault("source_url", source_url)
            return d
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            last_err = e
    raise RuntimeError("LLM 判定两次均无法解析: %s" % last_err)


# ---- 邮箱通道（v0.2）：同一判定管线口径，prompt 按邮件语境定制 ----
# 数据边界：输入仅发件人/主题/日期/正文截断片段（mailscan.build_excerpt 构造），
# 不含附件内容；kind 枚举与开工方案 v0.2 交付物③一致。

MAIL_PROMPT = """You are a classifier for a personal academic-opportunity radar. The user is a
UIUC student looking for RESEARCH opportunities (RA positions, funded research
programs) and grad-school leads. Below is one email from their own mailbox.

Decide if this email announces a concrete ACADEMIC RESEARCH opportunity the
student could act on:
- a professor/lab recruiting undergraduate or MS research assistants (paid,
  credit, or volunteer),
- an application-based research program (REU, SPIN, URES, summer research, ...),
- a job-board notification (e.g. Handshake) about a RESEARCH assistant position,
- an info session / event explicitly tied to applying for a research program
  (kind = "讲座相关机会").

NOT opportunities: plain lecture/seminar/colloquium announcements, course
announcements, TA/CA (course staff) hiring, industry internships or non-research
jobs, scholarships/financial aid, billing or account notices, newsletters with
no recruiting item, club/social events, career fairs, calls for papers,
recruiting human SUBJECTS for studies (paid participants), faculty job postings,
spam/phishing "job offers".

Return ONLY a JSON object, no markdown fence, with exactly these keys:
{"is_opportunity": true/false,
 "kind": "RA" | "项目" | "讲座相关机会" | "其他",
 "professor_or_org": "recruiting professor or organization, or null",
 "deadline": "stated deadline or null"}

kind rules: "RA" = a specific professor/lab recruiting research assistants;
"项目" = application-based research program; "讲座相关机会" = info session tied
to a research opportunity; "其他" = not an opportunity (is_opportunity=false).

Email:
---
%s
---"""


def judge_email(sender, subject, date_iso, excerpt):
    """邮件机会分类。excerpt 已含发件人/主题/日期/正文截断（mailscan 构造）；
    解析失败重试一次，仍失败抛异常由调用方留 pending（不瞎填）。"""
    prompt = MAIL_PROMPT % excerpt[:6000]
    call = _via_api if backend() == "api" else _via_cli
    last_err = None
    for _ in range(2):
        try:
            raw = call(prompt)
            d = _extract_json(raw)
            d["is_opportunity"] = bool(d.get("is_opportunity"))
            if d.get("kind") not in ("RA", "项目", "讲座相关机会", "其他"):
                d["kind"] = "其他"
            return d
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            last_err = e
    raise RuntimeError("邮件判定两次均无法解析: %s" % last_err)
