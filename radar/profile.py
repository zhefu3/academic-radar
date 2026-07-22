# -*- coding: utf-8 -*-
"""老板画像加载（v0.4 E-8 数据源）。

直接解析 data/profile/profile.md（老板可随时改，改完即生效），不在代码里
硬编码画像内容。解析失败/文件缺失时显式返回 None——匹配分整体停用并在
digest 注明，绝不瞎猜默认值。

数据边界（03-方案底线 2 + profile.md 头部声明）：
- load() 产出的 api_payload 只含匹配判定必要字段：方向偏好（去掉括号里的
  简历证据）、技能清单、资格硬信息（身份/年级/专业/GPA）；
- 邮箱、经历摘要、简历原件路径等一律不进 api_payload；
- 现任导师名只用于本地标注（「现任导师组」照推），不发 API。
"""
import hashlib
import logging
import os
import re

from . import config

log = logging.getLogger("profile")


def _section(text, title):
    """取 '## title' 小节正文（到下一个 ## 为止）。"""
    m = re.search(r"^##\s*%s.*?$\n(.*?)(?=^##\s|\Z)" % re.escape(title),
                  text, re.M | re.S)
    return m.group(1) if m else ""


def _table_value(section, field):
    """从 markdown 表取 '| 字段 | 值 | 备注 |' 的值列。"""
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[0] == field:
            return cells[1]
    return None


def load(path=None):
    """解析画像 -> dict 或 None（缺失/解析失败）。
    返回键：directions / skills / facts / advisor / hash / api_payload。"""
    path = path or config.PROFILE_MD
    if not os.path.exists(path):
        log.warning("画像文件缺失：%s（E-8 匹配分停用）", path)
        return None
    text = open(path, encoding="utf-8").read()

    # 方向偏好：编号列表，权重=顺序；去掉括号内的简历证据（API 载荷最小化）
    directions = []
    for line in _section(text, "方向偏好").splitlines():
        m = re.match(r"^\s*\d+\.\s*(.+)$", line)
        if not m:
            continue
        d = re.sub(r"[（(].*?[）)]", "", m.group(1))          # 去证据括号
        d = d.replace("**", "").strip("：: ").strip()
        if d:
            directions.append(d)

    # 技能清单：小节里第一段非空文本
    skills = " ".join(l.strip() for l in _section(text, "技能清单").splitlines()
                      if l.strip())

    # 资格硬信息：基本盘表格四行的值列（备注列不进载荷）
    basics = _section(text, "基本盘")
    facts = {
        "专业": _table_value(basics, "学校/专业"),
        "年级": _table_value(basics, "年级"),
        "GPA": _table_value(basics, "GPA"),
        "公民身份": _table_value(basics, "公民身份"),
    }

    # 现任导师（本地标注用，不进 API 载荷）：从匹配规则备注行取
    advisor = None
    m = re.search(r"现任导师\s*([A-Za-z][A-Za-z .\-]+?)\s*组", text)
    if m:
        advisor = m.group(1).strip()

    if not directions or not any(facts.values()):
        log.error("画像解析不完整（方向 %d 条 / 硬信息 %s）——E-8 停用，不瞎猜",
                  len(directions), facts)
        return None

    api_payload = {"directions": directions, "skills": skills,
                   "facts": {k: v for k, v in facts.items() if v}}
    h = hashlib.sha256(repr(api_payload).encode("utf-8")).hexdigest()[:16]
    return {"directions": directions, "skills": skills, "facts": facts,
            "advisor": advisor, "hash": h, "api_payload": api_payload}


def check_perms(path=None):
    """P-3-8：画像文件权限应与邮件数据同口径（目录 700 / 文件 600）。
    返回 (ok, detail)。"""
    import stat as statmod
    path = path or config.PROFILE_MD
    if not os.path.exists(path):
        return (False, "画像文件缺失")
    fmode = statmod.S_IMODE(os.stat(path).st_mode)
    dmode = statmod.S_IMODE(os.stat(os.path.dirname(path)).st_mode)
    ok = fmode == 0o600 and dmode == 0o700
    return (ok, "文件 0o%o（应 600）/ 目录 0o%o（应 700）" % (fmode, dmode))
