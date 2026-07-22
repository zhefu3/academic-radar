# -*- coding: utf-8 -*-
"""学术机会雷达 v0.3 配置。

礼貌抓取纪律（03-开工方案 §五，A6 每轮核查）：
- 每源每日 <= MAX_FETCH_PER_DAY 次（代码强制，见 fetcher.py；单源可再收紧 max_per_day）
- UA 标明用途与联系方式
- 夜间错峰调度（launchd 03:47，见 launchd/ 目录）
- 命中缓存不重复拉全文

robots.txt 核对记录（v0.1 五站 2026-07-19、v0.3 四站 2026-07-20 逐站核对，
原文存 data/cache/robots-*.txt，核对请求逐条入 fetch_log 台账）：
- siebelschool.illinois.edu : 仅 Disallow /admissions/admitted            -> 目标路径放行
- ece.illinois.edu          : 仅 Disallow /news/awards-banquet-2024       -> 目标路径放行
- stat.illinois.edu         : Drupal 默认（/admin/ /search/ /user/ 等）    -> 目标两路径放行
- ischool.illinois.edu      : Drupal 默认（同上）                          -> /people/faculty 放行
- grainger.illinois.edu     : 仅 3 条无关路径                              -> 目标路径放行
- spin.ncsa.illinois.edu    : robots.txt 404（无 robots 文件）             -> 默认放行
- publish.illinois.edu      : robots.txt 404（无 robots 文件）             -> 默认放行
- undergradresearch.illinois.edu : robots.txt 200 空文件（无限制）         -> 放行
- www.reddit.com            : **User-agent:* Disallow:/ 全面禁抓**（2024 起新政；
  其 Public Content Policy 允许非商业用途、.rss 是官方 feed 形态，但与本项目
  "尊重 robots"纪律字面冲突）-> r/UIUC .rss 源配置保留但 enabled=False，
  0 次 feed 请求，**升级老板拍板**（见 v0.3 迭代包 §7）。
- experts.illinois.edu      : （v0.4 核对）Crawl-Delay 5；**Disallow /*?*format=rss**
  -> 方案里的"个人页 publication RSS 兜底"被 robots 禁抓；HTML 页实测又被
  Cloudflare bot challenge 拦截（403 "Just a moment"，探针证据在台账+快照）。
  绕过 bot 检测是红线不做 -> 论文数据改走 **OpenAlex 公开 API**（api.openalex.org，
  面向程序访问的开放学术库，免 key；礼貌要求 mailto 标识，已带）。
  决策记 v0.4 迭代包 §2，交老板/A3 确认。
- 上列网页站均无 Crawl-delay 指令（experts 除外，5s——该站现不抓）。

禁抓清单（拍板红线，代码层拦截，见 fetcher.py FORBIDDEN_HOSTS）：
- Handshake（joinhandshake.com / careercenter.illinois.edu 的 Handshake 区）: ToS 禁抓，0 次请求
- opportunities.cs.illinois.edu（NetID 登录区）: 0 次自动化访问（含链接检查），digest 放人工周查提醒
"""
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
SNAPSHOT_DIR = os.path.join(DATA_DIR, "snapshots")
DIGEST_DIR = os.path.join(BASE_DIR, "digests")
LOG_DIR = os.path.join(BASE_DIR, "logs")
DB_PATH = os.path.join(DATA_DIR, "radar.db")
ROSTER_MD = os.path.join(BASE_DIR, "教授名录.md")

USER_AGENT = "academic-radar/0.4 (personal research-opportunity monitor; zhefu2@illinois.edu)"
MAX_FETCH_PER_DAY = 2          # 每源(URL)每日抓取上限，硬限制
FETCH_INTERVAL_SEC = 4         # 同一轮内相邻请求间隔

# ---- 陈旧源自动降级（v0.3 交付物④；03-方案 假设 6） ----
DEMOTE_AFTER_DAYS = 14         # 连续 N 天无实质更新（无新块）-> 标"降级候选"
WEEKLY_OBS_WEEKDAY = 0         # 降级源低频观察日 + digest 源健康周报日：周一（date.weekday()==0）

# 系统绝不发起请求的主机/URL（拍板红线）
FORBIDDEN_HOSTS = {
    "opportunities.cs.illinois.edu",
    "joinhandshake.com",
    "app.joinhandshake.com",
    "illinois.joinhandshake.com",
}

LLM_MODEL = "claude-haiku-4-5-20251001"

# ---- 邮箱只读扫描（v0.2；03-开工方案"邮箱扫描·单列管道"） ----
# 接入依据（02-调研报告 §二，2026-07-19 核实）：
# - illinois.edu = Microsoft 365 Exchange Online（answers.uillinois.edu #47881）
# - Basic Auth 已禁（#51155）；IMAP + OAuth2 官方支持（#47615：
#   服务器 outlook.office365.com，port 143 STARTTLS，认证 OAuth2）
# - 复用被租户信任的公共客户端注册（Thunderbird），设备码授权，登录永远由老板本人完成
MAIL_DIR = os.path.join(DATA_DIR, "mail")                    # 目录权限 700
MAIL_TOKEN_CACHE = os.path.join(MAIL_DIR, "token_cache.json")  # 文件权限 600，仅本机
MAIL_RAW_DIR = os.path.join(MAIL_DIR, "raw")                 # 判定输入原文存档（可回溯）
IMAP_AUDIT_DIR = os.path.join(LOG_DIR, "imap")               # IMAP 会话审计日志（A6 取证）

MAIL = {
    "host": "outlook.office365.com",
    "port": 143,                     # STARTTLS（answers.uillinois.edu #47615 官方口径）
    "ssl_port": 993,                 # 993 SSL 作 fallback（143 STARTTLS 失败时）
    # Thunderbird 公共客户端注册（Mozilla 在 Entra ID 的公开 client_id，
    # 各租户普遍已信任；MSAL 设备码流，无 client_secret——公共客户端本就没有）
    "client_id": "9e5f94bc-e8a4-4e73-b8be-63364c29d753",
    "authority": "https://login.microsoftonline.com/common",
    # scope 按 M365 IMAP XOAUTH2 规范（learn.microsoft.com: IMAP.AccessAsUser.All）；
    # offline_access（拿 refresh token）由 MSAL 自动附加，显式传会报保留 scope 错
    "scopes": ["https://outlook.office.com/IMAP.AccessAsUser.All"],
    "username_hint": "zhefu2@illinois.edu",
    # 扫描文件夹：INBOX + 垃圾箱（调研经验：面试/机会邮件常被误判进垃圾箱）。
    # v0.4 P-2-4（老板已批白名单加 LIST）：垃圾箱真名用 LIST（RFC 3501 只读命令）
    # 探测——优先认 RFC 6154 SPECIAL-USE \Junk 属性，其次按候选名（含语言变体）
    # 匹配 LIST 返回的真实文件夹清单；候选 EXAMINE 试探仅作最后兜底。
    "folders": [
        {"names": ["INBOX"]},
        {"special_use": "\\Junk",
         "names": ["Junk Email", "Junk", "Junk E-mail", "Spam", "垃圾邮件", "垃圾郵件"]},
    ],
    "first_run_days": 7,             # 首轮无基线：只回看最近 N 天（防全库扫描）
    "max_per_run": 50,               # 单轮判定上限（控 LLM 成本；余量下轮续扫）
    # P-1-3（v0.2 验收新发现，v0.3 必修）：UID FETCH 瞬时失败不再被后续成功推进基线
    # 越过——基线只推进到最后一个连续成功位；失败 UID 记 mail_fetch_retry 表，
    # 连续 fetch_max_attempts 次失败才放弃（留档 gave_up，不静默丢）
    "fetch_max_attempts": 3,
    "body_max_chars": 3500,          # 发 LLM 的正文截断长度（判定必要片段，不含附件）
    "fetch_max_bytes": 262144,       # BODY.PEEK[]<0.N> 部分抓取上限（附件不整拉）
}

# ---- 名录源（四系 faculty 目录） ----
FACULTY_SOURCES = [
    {
        "id": "siebel-faculty",
        "dept": "Siebel CS",
        "url": "https://siebelschool.illinois.edu/about/people/all-faculty",
        "cache": "siebel-faculty.html",
        "parser": "siebel",
    },
    {
        "id": "ece-faculty",
        "dept": "ECE",
        "url": "https://ece.illinois.edu/about/directory/faculty",
        "cache": "ece-faculty.html",
        "parser": "ece",
    },
    {
        "id": "stat-faculty",
        "dept": "Statistics",
        "url": "https://stat.illinois.edu/directory/faculty",
        "cache": "stat-faculty.html",
        "parser": "stat",
    },
    {
        "id": "ischool-faculty",
        "dept": "iSchool",
        "url": "https://ischool.illinois.edu/people/faculty",
        "cache": "ischool-faculty.html",
        "parser": "ischool",
    },
]

# ---- 机会页监控源（v0.1 三源 + v0.3 扩容至全部公开信源；02-调研 §一 URL 逐一核实） ----
MONITOR_SOURCES = [
    {
        "id": "ece-opps",
        "name": "ECE 本科科研机会明细页",
        "url": "https://ece.illinois.edu/academics/ugrad/undergrad-research/opportunities",
        "cache": "ece-opps.html",
        "splitter": "ece_opps",      # 按教授条目切块
    },
    {
        "id": "siebel-ugrad",
        "name": "Siebel 本科科研总页",
        "url": "https://siebelschool.illinois.edu/research/undergraduate-research",
        "cache": "siebel-ugrad.html",
        "splitter": "main_sections",  # 按 main 内 h2/h3 小节切块
    },
    {
        "id": "grainger-programs",
        "name": "Grainger ISUR/URSA 项目页",
        "url": "https://grainger.illinois.edu/research/undergraduate/college-programs",
        "cache": "grainger-programs.html",
        "splitter": "main_sections",
    },
    # ---- v0.3 新增（robots 核对结论见文件头） ----
    {
        "id": "spin-ncsa",
        "name": "SPIN @ NCSA 项目页",
        "url": "https://spin.ncsa.illinois.edu/",
        "cache": "spin-ncsa.html",
        "splitter": "main_sections",
    },
    {
        "id": "stat-ures",
        "name": "Stat 学生科研页（URES/MURES）",
        # 2026-07-20 实测：调研给的 /academics/graduate-programs/undergraduate-research
        # 已重定向到 NetID/Azure 登录页（快照留证，登录区 0 自动化纪律）；站内导航核实
        # 页面已搬家至 /research/mures（"Student Research Experience in Statistics"）
        "url": "https://stat.illinois.edu/research/mures",
        "cache": "stat-ures.html",
        "splitter": "main_sections",
    },
    {
        "id": "cs-stars",
        "name": "CS STARS 项目页",
        "url": "https://siebelschool.illinois.edu/broadening-participation-computing/programs/csambassadors",
        "cache": "cs-stars.html",
        "splitter": "main_sections",
    },
    {
        "id": "ischool-sr",
        "name": "iSchool 学生科研机会页（低预期观察位，调研见条目停在 2021-12）",
        "url": "https://publish.illinois.edu/ischoolresearchservices/studentresearch/",
        "cache": "ischool-sr.html",
        "splitter": "main_sections",
    },
    {
        "id": "our-home",
        "name": "OUR 本科科研办公室官网",
        "url": "https://undergradresearch.illinois.edu/",
        "cache": "our-home.html",
        "splitter": "main_sections",
    },
    {
        "id": "reddit-uiuc",
        "name": "Reddit r/UIUC 新帖 feed（关键词过滤 research/RA/lab 类）",
        "url": "https://www.reddit.com/r/UIUC/new/.rss",
        "cache": "reddit-uiuc.rss",
        "splitter": "reddit_rss",
        "max_per_day": 1,            # 拍板放行后也仅每日 1 次（比全局 2 次更严）
        # robots.txt 2026-07-20 核对：User-agent:* Disallow:/ ——与"尊重 robots"纪律冲突，
        # 待老板拍板（.rss 属官方 feed 形态、Public Content Policy 允许个人非商业用途）。
        # enabled=False 期间 0 次 feed 请求（monitor 跳过，digest 固定提醒放人工查看位）。
        "enabled": False,
    },
]

# Reddit 帖标题/摘要关键词过滤（仅 enabled 后生效；大小写不敏感、词边界匹配）
REDDIT_KEYWORDS = (r"\b(research|ra|lab|labs|professor|prof|assistant|assistantship|"
                   r"phd|grad school|reu|urop|thesis)\b")

# ---- NSF Award Search API（v0.3 交付物②；02-调研 §1.6 核实：公开免费无需 key） ----
# 文档：https://resources.research.gov/common/webapi/awardapisearch-v1.htm
# 策略（技术决策，v0.3 迭代包 §2）：按机构+近 90 天窗口整扫（awardeeName+dateStart，
# 每页 25 条翻页，全程 ≥2s 间隔），再与四系名录本地匹配——请求量 ~5-10 次/日，
# 比逐教授 pdPIName 查 640 次礼貌两个数量级；pdPIName 保留给 nsf-check 手查基准命令。
NSF = {
    "base": "https://api.nsf.gov/services/v1/awards.json",
    "awardee_name": '"University of Illinois at Urbana-Champaign"',  # 带引号=短语匹配
    "window_days": 90,               # 近 90 天新 award
    "rpp": 25,                       # 每页条数（API 上限 25）
    "max_pages": 40,                 # 单次整扫翻页保险上限（25*40=1000 条）
    "interval_sec": 2.5,             # 请求间隔 >=2s（任务红线）
    "print_fields": "id,title,date,startDate,expDate,fundsObligatedAmt,estimatedTotalAmt,"
                    "piFirstName,piLastName,pdPIName,awardeeName",
    # P-3-9（v0.4 修）：旧格式 /awardsearch/showAward 已 301 到 show-award，
    # 改用新格式直达（重定向目标 2026-07-20 实测确认，见台账 head-check 行）
    "award_link": "https://www.nsf.gov/awardsearch/show-award?AWD_ID=%s",
    # 卡面固定免责标注（路线图原文要求；v0.4 验收 c 同款）
    "disclaimer": "NSF API 只覆盖 NSF 资助；DARPA/DOE/NIH/工业界经费不在内，无线索≠无经费",
}

# ---- 静态申请窗口日历（零抓取；日期依据 02-调研报告 2026-07-19 核实） ----
CALENDAR = [
    {
        "program": "URSA（原 PURE）",
        "window": "每学期第一周招募（面向 1-2 年级）",
        "next_hint": "2026 秋季学期第一周（约 2026-08-24 当周）",
        "next_date": "2026-08-24",
        "url": "https://grainger.illinois.edu/research/undergraduate/college-programs",
        # P-3-7（v0.4）：对照画像标注结论——老板 2026 秋大三，大概率超龄（只标注不过滤）
        "eligibility": "1-2 年级（老板 2026 秋大三，大概率超龄）",
    },
    {
        "program": "SPIN @ NCSA",
        "window": "每年两轮：学年轮 + 暑期轮；2026 暑期已截止",
        "next_hint": "学年 2026-27 轮待公告，开学前后留意官网",
        "next_date": "2026-08-15",
        "url": "https://spin.ncsa.illinois.edu/",
        "eligibility": "",
    },
    {
        "program": "CS STARS",
        "window": "每年 3 月开放下一秋季申请（2026-03-09 已开放 Fall 2026）",
        "next_hint": "下一轮预计 2027-03（Fall 2027）；Fall 2026 轮可能已截止，以官网为准",
        "next_date": "2027-03-08",
        "url": "https://siebelschool.illinois.edu/broadening-participation-computing/programs/csambassadors",
        "eligibility": "定位偏 broadening participation",
    },
    {
        "program": "ISUR",
        "window": "春季学期招募（rising 2-4 年级，GPA>=3.0）",
        "next_hint": "2027 春季学期",
        "next_date": "2027-01-19",
        "url": "https://grainger.illinois.edu/research/undergraduate/college-programs",
        # P-3-7（v0.4）：老板 2026-07-20 已确认国际生身份 -> 结论升级为"不可申"
        # （照登不过滤，原始资格文字保留在前半句）
        "eligibility": "限美籍/绿卡（老板为国际生，⚠️不可申——照登不过滤）",
    },
]

# 日历提醒提前量（天）：next_date 在此窗口内的条目进 digest 提醒区
CALENDAR_REMIND_DAYS = 60

# ---- v0.4 老板画像（E-8 匹配分数据源；全本地、只读） ----
# 数据边界（profile.md 头部声明 + 03-方案底线 2）：发 Claude API 只用画像的
# 必要字段（方向偏好/技能/资格硬信息），绝不发简历原件；邮箱等字段不出本机。
PROFILE_MD = os.path.join(DATA_DIR, "profile", "profile.md")

# ---- v0.4 E-3：教授近期论文（公开兜底源） ----
# 源选择依据（robots 核对记录见文件头 experts 行）：experts.illinois.edu 的
# RSS 被 robots 禁抓、HTML 被 Cloudflare bot challenge 拦截（绕过=红线），
# 改走 OpenAlex 公开 API。策略：单请求按「署名 + 该作者本人机构=UIUC」查近作，
# 客户端逐条复核署名机构，再按作者 id 多数投票消歧（同名他人混入宁缺毋错）。
# 抓取纪律：只对 digest 中出现且名录匹配的教授按需查询（绝不 640 人全量）、
# 结果缓存 7 天、请求间隔 >= interval_sec、逐条入台账（mode='openalex-api'）、
# 原始响应归档 snapshots/。
EXPERTS = {
    "works_api": "https://api.openalex.org/works",
    "uiuc_institution_id": "I157725225",     # 探针确认（2026-07-20，台账+快照）
    "mailto": "zhefu2@illinois.edu",         # OpenAlex 礼貌标识（polite pool）
    "per_page": 15,                          # 单请求取近作条数（供消歧投票）
    "max_pubs": 5,                           # 卡面保留近作条数
    "recent_days": 730,                      # "近期"窗口：只留近 24 个月的论文
    "cache_days": 7,                         # 论文缓存天数
    "interval_sec": 1.5,                     # 请求间隔（OpenAlex 上限 10/s，取保守值）
    "max_profs_per_run": 20,                 # 单轮按需抓取教授数上限（防 digest 爆量）
    "source_note": "OpenAlex 按「署名+UIUC 机构」检索（作者 id 多数投票消歧）",
}

# ---- v0.4 E-13：申请前一页简报 ----
BRIEF_DIR = os.path.join(BASE_DIR, "briefs")
BRIEF_EXTRA_FETCH = 2          # 简报生成允许的补抓请求上限（缺论文缓存时 1 次即够）

# ---- v0.4 E-14：申请窗口 .ics 导出（零抓取，全来自静态日历） ----
ICS_DIR = os.path.join(BASE_DIR, "calendar")
ICS_PATH = os.path.join(ICS_DIR, "学术机会窗口.ics")

# ---- v0.5 E-11：macOS 本地通知（高分新机会弹系统通知；本地，不外发） ----
# 边界：只读本地机会库生成 osascript `display notification`，0 网络、0 外发消息
# （不碰 E-2 否决线）。规则：只对「A 档」或「B 档且分数 >= b_threshold」、且「本轮
# 新增（用 notified 去重表，不重复轰炸旧条目）」的条目发；单轮封顶 max_per_run 条，
# 超出合并成一条汇总。资格冲突条目恒为 C 档（match.CONFLICT_CAP），永不触发通知。
NOTIFY = {
    "enabled": True,
    "b_threshold": 75,     # B 档需分数 >= 此值才通知（A 档必发）
    "max_per_run": 5,      # 单轮通知条数上限；超出合并为一条"今日 N 条高分机会，见 digest"
    # 通知不绑定点击动作（plain display notification，点击不做任何危险操作）；
    # 如需声音可改为非空（osascript sound name），默认静默避免夜间打扰
    "sound": "",
}

# ---- v0.5 E-12：digest 主题分区（按老板关注方向聚合，只重排不改分/不改排序） ----
# "⭐ 你的方向精选"：命中高优先方向（profile 前两优先方向：LLM/多智能体可靠性、
# 可解释性/统计ML）且为 A/B 档的条目在各机会分区内置顶聚合；其余方向/较低匹配
# 折叠进 <details>「其他」。方向标签取自 match_scores 已判定的 direction（不重复调 LLM）。
# priority_keywords 反映 profile.md 前两优先方向，老板改方向偏好时同步这里即可。
DIGEST_THEMES = {
    "enabled": True,
    "priority_keywords": [
        "LLM", "多智能体", "multi-agent", "multiagent", "agent", "智能体",
        "可靠性", "reliab", "评估", "eval", "trustworth", "hallucinat",
        "可解释", "interpret", "explainab", "统计机器学习", "统计ml",
        "statistical machine learning", "statistical ml",
    ],
    "min_tier": ("A", "B"),   # 精选只收 A/B 档（C 档/资格冲突不进精选）
}

# ---- v0.6 界面轮（A5，只动表现层）：本地自包含 HTML 输出 ----
# E-10 名录浏览器 + E-9 申请看板。全内联、无外部 CDN/字体/JS 库、无 fetch/XHR、
# 无外发；数据从现有本地库快照生成，打开即用。生成命令：browse / board。
WEB_DIR = os.path.join(BASE_DIR, "web")
BROWSE_HTML = os.path.join(WEB_DIR, "名录浏览器.html")
BOARD_HTML = os.path.join(WEB_DIR, "申请看板.html")

# ---- v0.7 回访升级：本地 web 服务（radar.py serve）----
# 把四个视图（Dashboard/名录/看板/简报）整合成一个 localhost 网站。host 恒为
# 127.0.0.1——**仅本机可访问，绝不对公网监听**（serve.py 里 HOST 硬编码该值，此处
# 只暴露可配的端口）。serve 只展示已跑的库数据 + 交互写 tracking 表，不触发采集。
SERVE = {"host": "127.0.0.1", "port": 8787}   # host 不可改（安全底线）；端口可 --port 覆盖

# E-9 申请追踪看板列（借鉴 idea-0001 求职漏斗；status key -> 中文列名 + 说明）
# 状态只由 CLI `radar.py track` 写入 tracking 表；未标记条目默认 unseen（未看）。
TRACK_STATUSES = [
    {"key": "unseen", "label": "未看", "hint": "尚未处理"},
    {"key": "interested", "label": "感兴趣", "hint": "值得跟进"},
    {"key": "contacted", "label": "已联系", "hint": "已主动出击（联系动作永远由老板本人完成）"},
    {"key": "replied", "label": "有回复", "hint": "对方已回应"},
    {"key": "closed", "label": "已结束", "hint": "已录用/婉拒/放弃，归档"},
]

# 固定提醒（digest 每期出现；此链接系统 0 次自动访问）
FIXED_REMINDERS = [
    {
        "text": "人工周查 CS Job Portal（NetID 登录区，系统不自动访问）：过去一年 70 条 listing，"
                "机会多集中在学期最后六周发布",
        "url": "https://opportunities.cs.illinois.edu/",
        "no_autofetch": True,
    },
    {
        "text": "人工偶尔看 r/UIUC（robots.txt 全面禁抓待拍板期间系统 0 次自动访问；"
                "搜 research / RA / lab 关键词）",
        "url": "https://www.reddit.com/r/UIUC/",
        "no_autofetch": True,
    },
]
