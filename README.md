# 学术机会雷达 / Academic Opportunity Radar

**English** — A fully-local radar for academic opportunities (RA openings, professor recruiting signals, funding leads) at UIUC across four departments (CS / ECE / Stat / iSchool). Pipeline: a 640-professor faculty directory with **new-AP diffing**, 12 polite public-source monitors (per-source daily request caps, robots.txt audited, misbehaving sources auto-degrade), **read-only mailbox scanning** (IMAP EXAMINE + BODY.PEEK, OAuth device-code flow, triple read-only safeguards), an NSF Award API lead generator, and LLM triage — all flowing into a daily Markdown digest with match scoring against a personal research profile (eligibility conflicts are **flagged, never filtered**). Ships a local web dashboard (`radar.py serve`, hard-bound to 127.0.0.1: daily digest, faculty browser, application tracking board, professor briefs), macOS notifications, .ics calendar export, and launchd templates that deliberately hold **no API keys** (LLM runs through the local `claude` CLI at $0 marginal cost). Nothing is ever sent outward: it reads, judges, and reports — the human does the reaching out.

> **Privacy: this repo contains code only.** `data/` (SQLite, mail, page snapshots), `digests/`, `briefs/`, generated web pages, logs, and the personal profile are git-ignored and never committed.

---

# 学术机会雷达 v0.7

UIUC 四系（Siebel CS / ECE / Stat / iSchool）学术机会监控：四系教授名录底库 + 新 AP diff 信号 + **12 个在抓公开信源** + 邮箱只读扫描 + **NSF 新经费线索卡** + LLM 判定 + 静态申请窗口日历 → 每日本地 Markdown digest（周一含源健康周报）。v0.4：完整机会画像卡（教授近期论文[OpenAlex]+NSF grant+新 AP 三要素）+ E-8 匹配分排序（按老板画像 A/B/C 档打分，资格冲突只标注不过滤沉底）+ E-13 一页简报 `brief` + E-14 申请窗口 .ics 导出。**v0.5 新增**：**E-11 macOS 本地通知**（每日 run 后对本轮新增的高分机会[A 档 / B≥阈值]弹系统通知，去重不轰炸旧条目、单轮封顶合并；本地生成，不外发）+ **E-12 digest 主题分区**（各机会分区内把命中老板高优先方向的 A/B 档条目置顶到「⭐ 你的方向精选」，其余折叠进「其他」，只重排不改分/不改排序）。

**v0.6 界面轮新增**（A5 前端，只动表现层，不改任何后端行为）：**E-10 lab 名录浏览器** `radar.py browse`（640 位教授本地 HTML，按系筛、按方向/姓名搜、命中老板高优先方向的教授加 ⭐，点开看画像卡[近期论文/NSF grant/新 AP/相关机会]，数据从库读、生成时静态快照嵌入）+ **E-9 申请追踪看板** `radar.py board`（机会/邮箱机会/线索按状态列[未看/感兴趣/已联系/有回复/已结束]展示，借鉴 idea-0001 求职漏斗，显示匹配分档位/教授/截止/来源）。状态写回走 CLI `radar.py track <类型> <id> <状态>`（写本地新增 `tracking` 表——本系统里唯一的"用户自用状态标记"，非对外动作、不违反只读/不外发；纯 file:// 静态页无服务端不能安全写库，故选"CLI 写 + 看板只读读"这条简单可靠路径，看板卡片的「移动到」按钮只把 track 命令复制到本地剪贴板）。两个页面全内联、无外部 CDN/字体/JS 库、无 fetch/XHR、0 次自动外发，打开即用。

**v0.7 回访升级（本地网站）**：新命令 **`radar.py serve`** 起一个**只绑 127.0.0.1** 的本地 web 服务（默认端口 8787，`--port` 可改，`--open` 自动开浏览器），把四大功能整合进一个 localhost 网站、顶部导航一键切换：**🏠 今日 Dashboard**（最近一次已跑的 digest 渲染成网页：方向精选置顶、A/B/C 分数徽章、六分区、`<details>` 折叠）+ **🔭 名录浏览器**（复用 v0.6 browse 只读页）+ **📋 申请看板**（**核心升级**：有了服务端，「移动到」按钮**点击直接 POST 到本机自身写 tracking 表、即时刷新**，取代 v0.6 的"复制命令"）+ **📄 教授简报**（网页输入教授名 → 服务端调 `brief` 生成展示，7 天缓存优先）。技术选型：**Python 标准库 http.server，零新依赖**。安全底线：HOST 硬编码 127.0.0.1（host 不可配，端口可配）、双保险回环+Host 头白名单（防 DNS 重绑）、写接口仅 tracking 表（白名单+参数化）、serve 本身**不触发** run/邮箱/抓取（Dashboard 读已生成的 digest 快照，页面标注生成时间）、简报补抓走既有 OpenAlex 缓存优先。**网站是叠加入口，原有全部 CLI 命令保留不删。** 确认只绑本机：`lsof -nP -iTCP:8787 -sTCP:LISTEN` 只应见 `127.0.0.1:8787`；停止：启动终端 `Ctrl-C`。

全本地运行（SQLite），只送信息不发消息不代写不代发；邮箱永远只读（EXAMINE + BODY.PEEK + LIST 只读探测，实现层三重保险）；资格限制（美籍/绿卡、年级、GPA、专业）**只标注不过滤**（⚠️ 标签，库中保留原始）；老板画像（data/profile/profile.md）默认本地、只读，发 API 只用必要字段绝不发简历原件。项目现位于 `/Users/kelsey/academic-radar`（原在 `~/Desktop/学术机会雷达`，因 macOS 桌面保护后台服务无法访问而迁出）。两个 launchd 服务内均写死绝对路径，改目录名/位置需同步更新：digest 调度 `com.zhefu.academic-radar`（每晚 3:47 `run`）+ web 常驻 `com.zhefu.academic-radar-web`（KeepAlive 常驻 `serve`，绑 127.0.0.1:8787）。**两个服务 LLM 都走会员 claude CLI（$0），plist 均不放 ANTHROPIC_API_KEY**，PATH 均含 `/opt/homebrew/bin`。

## 老板待办状态（跑 `radar.py doctor` 随时体检）

1. ~~launchd plist 填 key 并装载（P-1-1）~~ **已完成并调整**：2026-07-20 首装；2026-07-21 项目迁到 `~/academic-radar` 后 **digest 调度与 web 服务双双重装、都改走会员 claude CLI（$0）——两个 plist 均不放 ANTHROPIC_API_KEY**（避免与 idea-0009 共用付费 key、余额耗尽会静默失败），PATH 含 `/opt/homebrew/bin`；已在真实 launchd 环境验证 `claude -p` 无头可跑通、web 进程环境确认无 key。至此本项目自动运行边际成本 $0。
2. ~~邮箱授权 mail-auth~~ **已完成**（2026-07-20）。**v0.4 P-2-4 已修**：LIST 探明真实垃圾箱名"垃圾邮件"（中文界面，UTF-7 `&V4NXPpCuTvY-`），垃圾箱通道打通（真实扫描扫到 15 封此前不可见邮件）。
3. **待拍板：r/UIUC .rss 接入**——Reddit robots.txt 对所有 UA 全面 `Disallow:/`，与"尊重 robots"纪律字面冲突。**放行前 0 次 feed 请求**；放行则把 config.py 中 reddit-uiuc 的 `enabled` 改为 True（限每日 1 次）。
4. **v0.4 顺口确认：论文源用 OpenAlex**——方案指定的 experts.illinois.edu 被 robots（`Disallow /*?*format=rss`）+ Cloudflare bot challenge 双重封死，改走 OpenAlex 公开 API（免 key、带 mailto、绝不 640 人全量）。等老板/A3 确认。

## 目录

```
~/academic-radar/       # 项目根（已从 ~/Desktop/学术机会雷达 迁出）
├── radar.py            # CLI 入口（所有命令）
├── radar/              # 代码包
│   ├── config.py       #   信源(13 配置/12 在抓)/UA/禁抓清单/静态日历/邮箱/NSF 参数（依据在注释）
│   ├── db.py           #   SQLite 建表（faculty/opportunities/mail_*/leads/source_state/...）
│   ├── fetcher.py      #   礼貌抓取器（每源每日≤2 次、单源可更严、失败/405回退均记台账）
│   ├── faculty.py      #   四系名录解析 + 新 AP diff + Markdown 名录导出
│   ├── monitor.py      #   机会页轻量 diff 引擎 + RSS 切块器 + 源健康跟踪/陈旧源自动降级
│   ├── nsf.py          #   NSF Award API 线索腿（机构+90天双窗口整扫→名录匹配→线索卡）
│   ├── judge.py        #   LLM 判定（网页块 judge_block + 邮件 judge_email）
│   ├── mailauth.py     #   邮箱 OAuth2 设备码授权（MSAL；登录永远老板本人完成）
│   ├── mailscan.py     #   IMAP 只读增量扫描（含 P-1-3 修复：FETCH 失败重试队列，
│   │                   #     基线只推进到最后连续成功位，绝不静默漏采）
│   ├── imapstub.py     #   本机回环 IMAP stub（仅 selftest 用，可注入瞬时故障）
│   ├── notify.py       #   v0.5 E-11：macOS 本地通知（osascript；阈值/去重表/单轮封顶合并；0 网络 0 外发）
│   ├── digest.py       #   digest 生成（六分区+周一周报块；⚠️资格标签只标注不过滤；v0.5 E-12 主题分区）
│   └── webgen.py       #   v0.6 A5：名录浏览器/申请看板 HTML 生成 + track 状态写入（只读库+只写 tracking 表；全内联 0 外发）
├── web/                # v0.6 界面轮产物：名录浏览器.html / 申请看板.html（本地自包含，双击浏览器打开）
├── data/
│   ├── radar.db        # SQLite 单库（名录/机会/邮箱/线索/源健康/原始事件/抓取台账）
│   ├── cache/          # 各源最新页面缓存 + robots.txt 原文（九站核对记录见 config 头注释）
│   ├── snapshots/      # 每次抓取原始快照 + NSF API 原始响应 JSON
│   └── mail/           # 邮箱数据（700）：token_cache.json(600) + raw/*.eml(600)
├── digests/            # 每日 digest（YYYY-MM-DD.md）
├── logs/               # 运行日志 + logs/imap/ 会话审计日志（真实会话无 -selftest 后缀）
├── launchd/            # digest 调度 plist 模板（03:47；装到 ~/Library/LaunchAgents 后生效；web 常驻 plist 也在那）
├── selftest/           # 判定样本集 + 各轮验收取证 JSON（含 nsf_baseline.json）
└── 教授名录.md          # 人类可读四系名录（按系分组）
```

## 安装

```bash
cd /Users/kelsey/academic-radar   # 项目已从 ~/Desktop/学术机会雷达 迁到此（桌面被 macOS 保护，后台服务进不去）
python3 -m venv .venv
.venv/bin/pip install requests beautifulsoup4 msal icalendar  # icalendar 仅 selftest-ics 用
```

LLM 判定通道二选一（judge.py `backend()` 自动选择）：环境变量 `ANTHROPIC_API_KEY` 存在 → 付费 Anthropic API（模型 claude-haiku-4-5-20251001）；不存在 → 本机 claude CLI 无头模式（走会员额度，$0）。**本项目定为走会员 CLI**，故 launchd plist 一律不放 key（见上「老板待办状态」第 1 条）。

## 日常启动（看网站，v0.7）

**网站现在常驻后台**：web 服务由 launchd（`com.zhefu.academic-radar-web`，KeepAlive）开机自启、崩溃自拉，始终在 **http://127.0.0.1:8787** 待命。日常直接用浏览器打开这个地址即可；顶部导航切换四视图（🏠 今日 Dashboard / 🔭 名录浏览器 / 📋 申请看板 / 📄 教授简报）。也可双击项目根目录里的 `启动雷达网站.command` 一键开页（检测到已在跑就直接打开浏览器，不重复启动）。

- **常驻但只绑回环、不对外**，KeepAlive 保证一直在，无需手动开关。
- **数据仍每晚 3:47 自动更新**（launchd 后台 `run`，走会员 CLI），网站只是展示层，开不开浏览器都不影响后台调度。想立刻刷新数据，终端跑一次 `.venv/bin/python radar.py run`。
- 管理 web 服务：停 `launchctl bootout gui/$(id -u)/com.zhefu.academic-radar-web`；重装 `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.zhefu.academic-radar-web.plist`。
- 确认只绑本机：`lsof -nP -iTCP:8787 -sTCP:LISTEN` 只应见 `127.0.0.1:8787`。

## 运行

```bash
# 全流程：名录+新AP → 12 源监控+判定 → 邮箱增量扫描 → NSF 线索整扫 → 当日 digest → E-11 本地通知
.venv/bin/python radar.py run                # 联网（每源每日≤2 次硬限；NSF 间隔≥2.5s）
.venv/bin/python radar.py run --from-cache   # 网页缓存复跑 + 跳过 NSF，0 网页请求

# 单步
.venv/bin/python radar.py faculty [--from-cache]
.venv/bin/python radar.py monitor [--from-cache]
.venv/bin/python radar.py mail-scan           # 邮箱只读增量扫描
.venv/bin/python radar.py nsf                 # NSF 线索整扫（约 4 个 API 请求，award_id 去重）
.venv/bin/python radar.py nsf-check "First Last"  # 单教授手查（pdPIName 词查+客户端精滤）
.venv/bin/python radar.py nsf-check-id 2534722    # 单 award 权威复核（验收 b 硬通道）
.venv/bin/python radar.py digest
.venv/bin/python radar.py doctor / status

# 自测（v0.1）
.venv/bin/python radar.py selftest-newap / selftest-judge / check-links
# 自测（v0.2）
.venv/bin/python radar.py selftest-mail / selftest-imap / selftest-resilience
# 自测（v0.3）
.venv/bin/python radar.py selftest-mailretry     # P-1-3 回归：FETCH 瞬时失败 0 漏采（stub）
.venv/bin/python radar.py selftest-eligibility   # 限美籍条目走完管线：只标注不过滤（需 API key）
.venv/bin/python radar.py selftest-demote        # 14 天无更新自动降级 + 周一周报（0 网络）
# v0.4：画像卡 / 匹配分 / 简报 / 日历
.venv/bin/python radar.py card "First Last" [--fetch]  # 完整画像卡（论文+grant+新AP）
.venv/bin/python radar.py brief "First Last"     # E-13 一页简报 -> briefs/（只聚合不写邮件）
.venv/bin/python radar.py calendar-export        # E-14 申请窗口 .ics -> calendar/
.venv/bin/python radar.py cards [--from-cache]   # 为将进 digest 的教授刷新论文缓存
.venv/bin/python radar.py selftest-match         # E-8 匹配分：方向权重/资格降档/导师标注（需 API key）
.venv/bin/python radar.py selftest-ics           # E-14：.ics 生成 + icalendar parse 回读（0 网络）
# v0.5：本地通知 / 主题分区
.venv/bin/python radar.py notify [--dry-run]     # E-11：对本轮 digest 高分新机会弹通知；--dry-run 只打印负载 0 网络
.venv/bin/python radar.py selftest-notify        # E-11：阈值/去重/单轮封顶合并/dry-run（stub，示范真弹 1 条；--no-demo 关闭）
.venv/bin/python radar.py selftest-theme         # E-12：主题分区精选置顶/折叠/排序不变/开关（0 网络 0 LLM）
# v0.6：名录浏览器 / 申请看板 / 状态标记（A5 界面轮，全本地 0 网络 0 外发）
.venv/bin/python radar.py browse                 # E-10：生成 web/名录浏览器.html（640 教授快照，只读库）
.venv/bin/python radar.py board                  # E-9：生成 web/申请看板.html（机会/线索按状态列，只读展示）
.venv/bin/python radar.py track opportunity 12 interested [备注]  # E-9：标记状态（写本地 tracking 表；类型 opportunity/mail/lead）
```

## v0.6 配置项（config.py）

- `WEB_DIR` / `BROWSE_HTML` / `BOARD_HTML`：界面轮 HTML 输出路径（默认 `web/`）。
- `TRACK_STATUSES`（E-9 看板列）：`unseen`(未看)/`interested`(感兴趣)/`contacted`(已联系)/`replied`(有回复)/`closed`(已结束)。老板要改列名/增列只改这里 + 重跑 `board`；未被 `track` 标记的条目默认 `unseen`。改状态：`radar.py track <opportunity|mail|lead> <id> <status>`，看板卡片「移动到」按钮会把对应命令复制到剪贴板。

## v0.5 配置项（config.py）

- `NOTIFY`（E-11 本地通知）：`enabled`（总开关）、`b_threshold`（B 档达此分才通知，默认 75；A 档必发）、`max_per_run`（单轮通知条数上限，默认 5，超出合并成一条汇总）、`sound`（通知声音名，默认空=静默，避免夜间打扰）。资格冲突条目恒为 C 档，永不触发通知。去重靠 `notified` 表——已通知过的条目不再重复弹。
- `DIGEST_THEMES`（E-12 主题分区）：`enabled`（总开关）、`priority_keywords`（高优先方向关键词，反映 profile.md 前两优先方向 LLM/多智能体可靠性·可解释性/统计ML，老板改方向偏好时同步这里）、`min_tier`（精选只收哪些档，默认 A/B）。方向标签取自 E-8 已判定的 `match_scores.direction`，不重复调 LLM。

## 纪律（代码层强制）

- **邮箱只读三重保险**：EXAMINE + 命令白名单（FETCH 强制 BODY.PEEK，违规发出前拦截）+ 逐条会话审计日志（凭据脱敏）。P-1-3 修复后：UID FETCH 瞬时失败进重试队列（mail_fetch_retry 表），基线只推进到最后连续成功位，连续 3 轮失败才放弃且留档 gave_up——绝不静默漏采
- 凭据/邮件/token 全本地（700/600 权限链）；不发任何对外消息；API 仅判定必要片段（正文截 3500 字符、附件只记名）
- 每源(URL)每日 ≤2 次 live 抓取硬限（fetch_log 台账；**失败请求与 405 回退的 GET 也逐条记账**——P-2-2/P-2-3 已修）；单源网络故障逐源跳过不中断整轮
- NSF API：请求间隔 ≥2.5s、每页 ≤25 条按文档翻页、每请求一行台账、原始响应逐次归档
- 陈旧源自动降级：连续 14 天无实质更新 → 标"降级候选"，退出每日抓取、每周一低频观察，检出更新自动复活；底库与历史永不删除
- UA：`academic-radar/0.3 (personal research-opportunity monitor; zhefu2@illinois.edu)`
- 禁抓/0 请求清单：Handshake、opportunities.cs.illinois.edu（NetID 区）、**r/UIUC .rss（robots 待拍板期间）**、stat.illinois.edu 登录区（原 URES 调研 URL 已重定向至 NetID 登录页，源已改指公开的 /research/mures）
- 每次抓取原文落盘 + raw_events 归档（不丢原始记录）；digest 每条必带来源与时间戳（网页=URL；邮箱=文件夹+UID+Message-ID+本地存档；线索=award 链接+发现时间，卡面带 NSF 覆盖面免责标注）
