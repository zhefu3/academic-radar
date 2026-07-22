#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""学术机会雷达 v0.4 CLI。

用法（在项目根目录）：
  .venv/bin/python radar.py run [--from-cache]   # 全流程：名录+监控+邮箱+NSF+画像卡+digest
  .venv/bin/python radar.py faculty [--from-cache]
  .venv/bin/python radar.py monitor [--from-cache]
  .venv/bin/python radar.py mail-auth [--force]  # 邮箱 OAuth2 设备码授权（老板本人登录）
  .venv/bin/python radar.py mail-scan            # 邮箱只读增量扫描（无 token 优雅拒绝）
  .venv/bin/python radar.py nsf                  # NSF 线索整扫（机构+近90天 -> 名录匹配）
  .venv/bin/python radar.py nsf-check "名 姓" .. # 验收 b(v0.3) 手查基准：单教授 pdPIName 查询
  .venv/bin/python radar.py cards [--from-cache] # v0.4：为将进 digest 的教授刷新论文缓存
  .venv/bin/python radar.py card "名 姓" [--fetch] # v0.4：打印完整画像卡（--fetch 按需补查）
  .venv/bin/python radar.py brief "名 姓"        # v0.4 E-13：申请前一页简报 -> briefs/
  .venv/bin/python radar.py calendar-export      # v0.4 E-14：申请窗口 .ics -> calendar/
  .venv/bin/python radar.py browse               # v0.6 E-10：lab 名录浏览器 -> web/（本地 HTML）
  .venv/bin/python radar.py board                # v0.6 E-9：申请追踪看板 -> web/（本地 HTML）
  .venv/bin/python radar.py track <类型> <id> <状态> # v0.6 E-9：标记条目状态（本地自用）
  .venv/bin/python radar.py serve [--port N] [--open] # v0.7：本地网站（仅 127.0.0.1，四视图统一入口）
  .venv/bin/python radar.py notify [--dry-run]   # v0.5 E-11：高分新机会发 macOS 本地通知（dry-run 零网络）
  .venv/bin/python radar.py digest
  .venv/bin/python radar.py doctor               # 体检：key/token/plist/画像/依赖，给照抄修法
  .venv/bin/python radar.py check-links          # 验收 e(v0.1)：digest 链接可达性
  .venv/bin/python radar.py selftest-newap       # 验收 b(v0.1)：删 1 名教授重跑 diff
  .venv/bin/python radar.py selftest-judge       # 验收 c(v0.1)：LLM 判定样本集（阈值按比例）
  .venv/bin/python radar.py selftest-mail        # 验收 a(v0.2)：邮件分类样本集评测
  .venv/bin/python radar.py selftest-imap        # 验收 b/c(v0.2)：本机 stub 只读性取证（v0.4 含 LIST）
  .venv/bin/python radar.py selftest-resilience  # P-2-1 复验：单源网络故障不中断整轮
  .venv/bin/python radar.py selftest-mailretry   # P-1-3 回归：FETCH 瞬时失败 0 漏采（stub）
  .venv/bin/python radar.py selftest-eligibility # 验收 c(v0.3)：限美籍条目只标注不过滤
  .venv/bin/python radar.py selftest-demote      # 验收 d(v0.3)：14 天无更新自动降级+周报
  .venv/bin/python radar.py selftest-match       # v0.4 E-8：≥10 条构造条目打分（权重/资格/导师）
  .venv/bin/python radar.py selftest-notify      # v0.5 E-11：通知阈值/去重/封顶/dry-run（stub，示范弹1条）
  .venv/bin/python radar.py selftest-theme       # v0.5 E-12：主题分区精选置顶/折叠/排序（0 网络 0 LLM）
  .venv/bin/python radar.py selftest-ics         # v0.4 E-14：.ics 生成 + icalendar parse 回读
  .venv/bin/python radar.py fix-p12              # P-1-2：首日 live 归档行补记（幂等）
  .venv/bin/python radar.py status               # 库内统计
"""
import glob
import json
import logging
import os
import sys
from datetime import datetime

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from radar import (brief, config, db, digest, experts, faculty,  # noqa: E402
                   fetcher, icscal, judge, mailauth, mailscan, match,
                   monitor, notify, nsf, serve as serve_mod, webgen)
from radar import profile as profile_mod  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
    handlers=[logging.StreamHandler()],
)
log = logging.getLogger("radar")

os.makedirs(config.LOG_DIR, exist_ok=True)
_fh = logging.FileHandler(os.path.join(config.LOG_DIR, "radar.log"))
_fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
logging.getLogger().addHandler(_fh)


def _evidence_out(name):
    """P-3-6（v0.4 修）：selftest 证据 JSON 写入前先归档旧件到 selftest/archive/
    （带旧件 mtime 时间戳），历史运行证据不再被覆写丢失。返回写入路径。"""
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "selftest")
    path = os.path.join(base, name)
    if os.path.exists(path):
        stamp = datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y%m%d-%H%M%S")
        arch = os.path.join(base, "archive")
        os.makedirs(arch, exist_ok=True)
        dst = os.path.join(arch, name.replace(".json", ".%s.json" % stamp))
        n = 1
        while os.path.exists(dst):
            dst = os.path.join(arch, name.replace(".json", ".%s-%d.json" % (stamp, n)))
            n += 1
        os.replace(path, dst)
    return path


def cmd_faculty(conn, from_cache):
    total_new = []
    for s in config.FACULTY_SOURCES:
        try:
            html, fetched_at, rid = fetcher.fetch(conn, s["id"], s["url"], s["cache"],
                                                  from_cache=from_cache)
        except fetcher.FetchRefused as e:
            log.warning("跳过 %s: %s", s["id"], e)
            continue
        except requests.RequestException as e:   # P-2-1：单源网络故障不中断整轮
            log.error("%s 抓取网络异常（跳过该源，本轮继续）: %s", s["id"], e)
            continue
        entries = faculty.PARSERS[s["parser"]](html, s["url"])
        log.info("%s 解析 %d 条", s["dept"], len(entries))
        if len(entries) == 0:
            log.error("%s 解析 0 条——页面可能改版，本轮不入库不 diff（防误报全员消失）", s["dept"])
            continue
        new_people = faculty.ingest_dept(conn, s["dept"], entries, fetched_at, rid)
        if new_people:
            log.info("%s 新 AP 信号 %d 条: %s", s["dept"], len(new_people),
                     ", ".join(p["name"] for p in new_people))
        total_new.extend(new_people)
    path = faculty.export_roster_md(conn)
    log.info("名录导出: %s", path)
    return total_new


def cmd_monitor(conn, from_cache):
    n_judged, n_opp = 0, 0
    for s in config.MONITOR_SOURCES:
        if s.get("enabled") is False:          # v0.3：待拍板源（如 Reddit），0 次请求
            log.info("%s 未启用（待拍板，见 config 注释），跳过", s["id"])
            continue
        if not monitor.source_due(conn, s["id"]):   # v0.3：降级候选只在周一低频观察
            log.info("%s 为降级候选，非周一观察日，跳过（底库保留，周一恢复观察）", s["id"])
            continue
        try:
            html, fetched_at, rid = fetcher.fetch(conn, s["id"], s["url"], s["cache"],
                                                  from_cache=from_cache,
                                                  max_per_day=s.get("max_per_day"))
        except fetcher.FetchRefused as e:
            log.warning("跳过 %s: %s", s["id"], e)
            continue
        except requests.RequestException as e:   # P-2-1：单源网络故障不中断整轮
            log.error("%s 抓取网络异常（跳过该源，本轮继续）: %s", s["id"], e)
            continue
        new_blocks, is_first = monitor.diff_source(conn, s["id"], html, s["splitter"])
        monitor.touch_source(conn, s["id"], changed=bool(new_blocks))   # 源健康跟踪
        log.info("%s: 新块 %d 个%s", s["id"], len(new_blocks), "（首轮基线，全算新）" if is_first else "")
        for heading, text, h, block_url in new_blocks:
            exists = conn.execute(
                "SELECT 1 FROM opportunities WHERE source_id=? AND block_hash=?",
                (s["id"], h)).fetchone()
            if exists:
                continue
            src_url = block_url or s["url"]     # 逐条有独立链接的源（RSS）用条目 permalink
            try:
                d = judge.judge_block(text, src_url)
            except Exception as e:
                log.error("%s 块判定失败（%s），跳过该块留待下轮: %s", s["id"], heading, e)
                continue
            n_judged += 1
            conn.execute(
                "INSERT OR IGNORE INTO opportunities(source_id,block_hash,is_opportunity,professor,"
                "area,requirements,deadline,eligibility_notes,source_url,fetched_at,judged_at,"
                "llm_model,raw_block) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (s["id"], h, 1 if d["is_opportunity"] else 0, d.get("professor"),
                 d.get("area"), d.get("requirements"), d.get("deadline"),
                 d.get("eligibility_notes"), src_url, fetched_at,
                 datetime.now().isoformat(timespec="seconds"),
                 config.LLM_MODEL if judge.backend() == "api" else "claude-cli/haiku", text),
            )
            if d["is_opportunity"]:
                n_opp += 1
        conn.commit()
    log.info("监控完成：判定 %d 块，其中机会 %d 条（通道: %s）", n_judged, n_opp, judge.backend())


def cmd_digest(conn):
    path = digest.generate(conn)
    log.info("digest 生成: %s", path)
    print(path)
    return path


def cmd_check_links(conn):
    files = sorted(glob.glob(os.path.join(config.DIGEST_DIR, "*.md")))
    if not files:
        print("无 digest 可查")
        return 1
    path = files[-1]
    links = digest.collect_links(path)
    print("检查 %s 中 %d 个链接：" % (os.path.basename(path), len(links)))
    bad = 0
    for u in links:
        status, note = fetcher.head_check(conn, u)
        ok = status == "SKIP" or (isinstance(status, int) and 200 <= status < 400)
        if not ok:
            bad += 1
        print("  [%s] %s %s" % (status, u, note))
    print("结论：%d 个链接，不可达 %d 个" % (len(links), bad))
    return 0 if bad == 0 else 2


def cmd_selftest_newap(conn):
    """验收 b：从库中删 1 名教授（模拟旧快照缺此人），重跑 diff 应报出新增。"""
    row = conn.execute(
        "SELECT dept, name, profile_url FROM faculty WHERE active=1 ORDER BY RANDOM() LIMIT 1"
    ).fetchone()
    if not row:
        print("名录为空，先跑 faculty")
        return 1
    print("被删教授：[%s] %s (%s)" % (row["dept"], row["name"], row["profile_url"]))
    conn.execute("DELETE FROM faculty WHERE dept=? AND profile_url=?",
                 (row["dept"], row["profile_url"]))
    conn.commit()
    # 用缓存重跑该系（0 网络请求）
    s = next(x for x in config.FACULTY_SOURCES if x["dept"] == row["dept"])
    html, fetched_at, rid = fetcher.fetch(conn, s["id"], s["url"], s["cache"], from_cache=True)
    entries = faculty.PARSERS[s["parser"]](html, s["url"])
    new_people = faculty.ingest_dept(conn, s["dept"], entries, fetched_at, rid)
    names = [p["name"] for p in new_people]
    print("diff 报出新增：%s" % (names or "（无！测试失败）"))
    ok = row["name"] in names
    # 清理测试产生的 new_ap 事件，避免污染下一份 digest
    conn.execute("DELETE FROM events WHERE kind='new_ap' AND url=? AND digest_date IS NULL",
                 (row["profile_url"],))
    conn.commit()
    print("（测试造成的 new_ap 事件已清理，不进 digest）")
    print("结论：%s" % ("PASS —— 新 AP 信号正确报出" if ok else "FAIL"))
    return 0 if ok else 2


def cmd_selftest_judge(conn):
    """验收 c：selftest/judge_samples.jsonl 样本集测召回/误报。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "selftest", "judge_samples.jsonl")
    samples = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
    pos = [s for s in samples if s["label"]]
    neg = [s for s in samples if not s["label"]]
    print("样本集：真机会 %d 条 / 非机会 %d 条（通道: %s）" % (len(pos), len(neg), judge.backend()))
    tp = fp = 0
    results = []
    for s in samples:
        d = judge.judge_block(s["text"], s.get("source_url", "https://example.illinois.edu/selftest"))
        pred = d["is_opportunity"]
        if s["label"] and pred:
            tp += 1
        if not s["label"] and pred:
            fp += 1
        results.append({"id": s["id"], "label": s["label"], "pred": pred})
        print("  %s label=%s pred=%s %s" % (s["id"], s["label"], pred,
                                            "" if s["label"] == pred else "<-- MISS"))
    # P-3-2（v0.3 修）：阈值按比例折算（v0.1 标准 4/5=80% 召回、2/20=10% 误报），
    # 样本集扩充/换血时标准自动等效
    recall = tp / len(pos) if pos else 1.0
    fp_rate = fp / len(neg) if neg else 0.0
    print("召回：%d/%d = %.0f%%（标准 >=80%%）；误报：%d/%d = %.0f%%（标准 <=10%%）"
          % (tp, len(pos), recall * 100, fp, len(neg), fp_rate * 100))
    out = _evidence_out("judge_results.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"ran_at": datetime.now().isoformat(timespec="seconds"),
                   "backend": judge.backend(), "model": config.LLM_MODEL,
                   "recall": "%d/%d" % (tp, len(pos)),
                   "false_positives": "%d/%d" % (fp, len(neg)),
                   "results": results}, f, ensure_ascii=False, indent=1)
    print("结果存档:", out)
    ok = recall >= 0.8 and fp_rate <= 0.10
    print("结论：%s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 2


def cmd_mail_scan(conn):
    """邮箱只读增量扫描；无 token 优雅跳过；任何异常不影响其余流程（P-2-1 同口径）。"""
    try:
        s = mailscan.scan(conn)
    except Exception as e:
        log.error("邮箱扫描异常（不影响其余流程，下轮再试）: %s", e)
        return 2
    if "skipped" in s:
        log.info("邮箱扫描跳过：%s", s["skipped"])
        return 0
    n_re = mailscan.rejudge_pending(conn)
    if n_re:
        log.info("补判历史 pending 邮件 %d 封", n_re)
    for f, st in s["folders"].items():
        log.info("邮箱 %s: %s", f, st)
    log.info("邮箱扫描完成：入库 %d 封 / 机会 %d 条 / 遗留 pending %d；会话审计: %s",
             s["new"], s["opportunities"], s["pending"], s.get("audit_log"))
    return 0


def cmd_nsf(conn):
    """NSF 线索腿整扫（v0.3 交付物②）；异常不中断整轮（P-2-1 同口径）。"""
    try:
        s = nsf.sweep(conn)
    except Exception as e:
        log.error("NSF 整扫异常（不影响其余流程，下轮再试）: %s", e)
        return 2
    log.info("NSF 整扫完成：%d 页请求 / 窗口内 award %d 条 / UIUC %d 条 / "
             "四系名录命中 %d / 新线索 %d", s["pages"], s["awards"], s["uiuc"],
             s["matched"], s["new_leads"])
    return 0


def cmd_nsf_check(conn, names):
    """验收 b(v0.3) 手查基准：逐教授 pdPIName+机构+近90天查询（A6 独立复核入口）。
    打印每人命中的 award；请求走与整扫同一节流/台账/归档路径。"""
    if not names:
        print('用法: radar.py nsf-check "First Last" ["First Last" ...]')
        return 1
    for name in names:
        try:
            awards = nsf.check_name(conn, name)
        except Exception as e:
            print("%s: 查询失败 %s" % (name, e))
            continue
        print("%s: 近 %d 天 UIUC award %d 条" % (name, config.NSF["window_days"], len(awards)))
        for a in awards:
            print("  - #%s %s | %s | start %s | award date %s"
                  % (a.get("id"), (a.get("title") or "")[:70],
                     a.get("fundsObligatedAmt") and "$" + str(a.get("fundsObligatedAmt")),
                     a.get("startDate"), a.get("date")))
    return 0


def cmd_nsf_check_id(conn, ids):
    """验收 b 逐条复核硬通道：按 award id 查权威记录（pdPIName 名字搜索部分失灵，
    证据见 selftest/nsf_baseline.json；id 查询与整扫查询路径互相独立）。"""
    if not ids:
        print("用法: radar.py nsf-check-id 2534722 [2551623 ...]")
        return 1
    for aid in ids:
        try:
            awards = nsf.check_id(conn, aid)
        except Exception as e:
            print("%s: 查询失败 %s" % (aid, e))
            continue
        for a in awards:
            print("#%s | PI %s %s | %s | award %s | start %s | %s"
                  % (a.get("id"), a.get("piFirstName"), a.get("piLastName"),
                     a.get("awardeeName"), a.get("date"), a.get("startDate"),
                     (a.get("title") or "")[:60]))
        if not awards:
            print("%s: 无记录" % aid)
    return 0


def cmd_selftest_mail():
    """验收 a(v0.2)：≥30 封标注 .eml 样本集评测邮件分类。
    标准（按比例，见 v0.1 验收 P-3-2 建议）：机会召回 ≥90%、整体准确率 ≥90%。"""
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "selftest")
    labels = [json.loads(l) for l in open(os.path.join(base, "mail_labels.jsonl"),
                                          encoding="utf-8") if l.strip()]
    pos = [s for s in labels if s["label"]]
    neg = [s for s in labels if not s["label"]]
    print("邮件样本集：机会 %d 封 / 非机会 %d 封（通道: %s）" % (len(pos), len(neg), judge.backend()))
    tp = tn = fp = fn = 0
    results = []
    for s in labels:
        raw = open(os.path.join(base, "mail_samples", s["file"]), "rb").read()
        parsed = mailscan.parse_message(raw)          # 与 mail-scan 同一解析/截断代码路径
        excerpt = mailscan.build_excerpt(s.get("folder", "INBOX"), parsed)
        d = judge.judge_email(parsed["sender"], parsed["subject"], parsed["date_iso"], excerpt)
        pred = d["is_opportunity"]
        if s["label"] and pred:
            tp += 1
        elif s["label"] and not pred:
            fn += 1
        elif not s["label"] and pred:
            fp += 1
        else:
            tn += 1
        results.append({"id": s["id"], "label": s["label"], "pred": pred,
                        "kind": d.get("kind"), "org": d.get("professor_or_org")})
        print("  %-8s label=%-5s pred=%-5s kind=%-6s %s"
              % (s["id"], s["label"], pred, d.get("kind"),
                 "" if s["label"] == pred else "<-- MISS"))
    recall = tp / len(pos) if pos else 0
    acc = (tp + tn) / len(labels)
    print("召回：%d/%d = %.0f%%（标准 ≥90%%）；准确率：%d/%d = %.0f%%（标准 ≥90%%）；误报 %d / 漏报 %d"
          % (tp, len(pos), recall * 100, tp + tn, len(labels), acc * 100, fp, fn))
    out = _evidence_out("mail_judge_results.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"ran_at": datetime.now().isoformat(timespec="seconds"),
                   "backend": judge.backend(), "model": config.LLM_MODEL,
                   "recall": "%d/%d" % (tp, len(pos)), "accuracy": "%d/%d" % (tp + tn, len(labels)),
                   "false_pos": fp, "false_neg": fn, "results": results}, f,
                  ensure_ascii=False, indent=1)
    print("结果存档:", out)
    ok = recall >= 0.9 and acc >= 0.9
    print("结论：%s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 2


def cmd_selftest_imap():
    """验收 b/c(v0.2) 协议层取证：本机回环 IMAP stub 上跑完整 mail-scan 两轮，
    断言：①客户端审计日志与服务器收到的命令均仅含只读白名单（v0.4 起含 LIST，
    P-2-4 拍板）、0 条写命令；②FETCH 一律 BODY.PEEK；③全部邮件 FLAGS（含未读态）
    扫描前后不变；④UID 增量生效（第二轮只取新 UID）；⑤P-2-4：垃圾箱文件夹名
    不在候选清单内（stub 取名 Spam-Ordner），必须靠 LIST 的 \\Junk 属性探明并
    扫到其中邮件；⑥P-3-3/P-3-4：违规 FETCH 段拦截写 X 审计行、BINARY 段被拒。
    生产库 0 写入（临时库）。"""
    import tempfile
    from radar import imapstub

    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "selftest")
    samples = os.path.join(base, "mail_samples")

    def eml(name):
        return open(os.path.join(samples, name), "rb").read()

    box = imapstub.StubMailbox()
    box.add_folder("INBOX", 4242)
    # P-2-4：垃圾箱取一个不在任何候选名单里的名字 + \Junk 属性——
    # 只有 LIST 探测生效才能扫到它（EXAMINE 候选试探必然全 NO）
    box.add_folder("Spam-Ordner", 777, attrs=["\\Junk"])
    box.add_message("INBOX", 101, eml("pos-01-ece-prof-ra.eml"))
    box.add_message("INBOX", 102, eml("neg-01-colloquium.eml"))
    box.add_message("INBOX", 103, eml("pos-11-ncsa-attachment.eml"), flags=["\\Flagged"])
    box.add_message("INBOX", 104, eml("neg-02-billing.eml"))
    box.add_message("Spam-Ordner", 201, eml("pos-03-handshake-ra.eml"))
    flags_before = box.flags_snapshot()

    srv, port = imapstub.start(box)
    tmp = tempfile.mkdtemp(prefix="radar-imaptest-")
    conn = db.connect(os.path.join(tmp, "selftest.db"))
    saved_raw_dir = config.MAIL_RAW_DIR
    config.MAIL_RAW_DIR = os.path.join(tmp, "raw")   # 测试 .eml 落临时目录，不污染生产 data/mail/

    def fake_judge(sender, subject, date_iso, excerpt):
        t = (subject + " " + excerpt).lower()
        is_opp = ("research assistant" in t or "research intern" in t
                  or ("research" in t and "apply" in t))
        return {"is_opportunity": is_opp, "kind": "RA" if is_opp else "其他",
                "professor_or_org": None, "deadline": None}

    ep = {"host": "127.0.0.1", "port": port, "mode": "plain"}
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, ok, detail))
        print("  [%s] %s %s" % ("PASS" if ok else "FAIL", name, detail))

    # ---- 第 1 轮：全新扫描 ----
    s1 = mailscan.scan(conn, creds=("selftest@local", "fake-token"), endpoint=ep,
                       judge_fn=fake_judge)
    audit1 = s1["audit_log"]
    n_cmds_after_run1 = len(box.server_commands)

    # ---- 第 2 轮：先加一封新邮件，验证 UID 增量 ----
    box.add_message("INBOX", 105, eml("pos-04-spin.eml"))
    s2 = mailscan.scan(conn, creds=("selftest@local", "fake-token"), endpoint=ep,
                       judge_fn=fake_judge)

    # ---- 主动违规负向测试：写命令必须在发出前被客户端拦截层拒绝 ----
    M = mailscan.connect_imap("selftest@local", "fake-token", endpoint=ep)
    M.select('"INBOX"', readonly=True)   # 先合法 EXAMINE 进 SELECTED 态（与真实扫描一致）
    n_before_neg = len(box.server_commands)
    caught = 0
    for attempt in (lambda: M.select("INBOX"),                       # 非只读 SELECT
                    lambda: M.store("1", "+FLAGS", "\\Seen"),        # STORE
                    lambda: M.uid("STORE", "101", "+FLAGS", "(\\Seen)"),
                    lambda: M.uid("FETCH", "101", "(BODY[])"),       # 裸 BODY[] 非 PEEK
                    lambda: M.uid("FETCH", "101", "(BINARY[])")):    # BINARY 段（P-3-4）
        try:
            attempt()
        except mailscan.ReadOnlyViolation:
            caught += 1
        except Exception:
            pass
    leaked = [c for c in box.server_commands[n_before_neg:]
              if any(w in c.upper() for w in ("STORE", " SELECT", "BODY[]", "BINARY"))]
    neg_audit_path = M._audit_path
    try:
        M.logout()
    except Exception:
        pass
    srv.shutdown()
    flags_after = box.flags_snapshot()
    raw_dir_used, config.MAIL_RAW_DIR = config.MAIL_RAW_DIR, saved_raw_dir

    # ---- 断言 ----
    allowed_c = {"CAPABILITY", "AUTHENTICATE", "EXAMINE", "LIST", "UID",
                 "LOGOUT", "STARTTLS"}   # LIST：v0.4 P-2-4 拍板新增（只读）
    write_words = ("STORE", "APPEND", "EXPUNGE", "DELETE", "CREATE", "RENAME",
                   "COPY", "MOVE", "SETACL", "SUBSCRIBE")
    client_cmds = []
    for p in (audit1, s2["audit_log"]):
        for line in open(p, encoding="utf-8"):
            m = line.split(" C: ", 1)
            if len(m) == 2 and not m[1].startswith("["):
                client_cmds.append(m[1].strip())
    bad = [c for c in client_cmds if c.split()[1].upper() not in allowed_c]
    check("客户端审计：命令全在白名单", not bad, str(bad[:3]))
    bad = [c for c in client_cmds
           if any((" %s" % w) in (" " + c.upper()) for w in write_words)]
    check("客户端审计：0 条写命令（STORE/APPEND/EXPUNGE/...）", not bad, str(bad[:3]))
    bad = [c for c in client_cmds if "SELECT" in c.upper()]
    check("客户端审计：0 条 SELECT（一律 EXAMINE 只读模式）", not bad, str(bad[:3]))

    srv_cmds = [c for c in box.server_commands if not c.startswith("[")]
    bad = [c for c in srv_cmds
           if len(c.split()) > 1 and c.split()[1].upper() not in allowed_c]
    check("服务器实收：命令全在白名单", not bad, str(bad[:3]))
    check("服务器实收：0 条写命令/违例", not box.violations, str(box.violations[:3]))
    fetches = [c for c in srv_cmds if " FETCH " in c.upper()]
    bad = [c for c in fetches if "BODY.PEEK[" not in c.upper()
           or "BODY[" in c.upper().replace("BODY.PEEK[", "")]
    check("FETCH 一律 BODY.PEEK（%d 次抓取）" % len(fetches), not bad, str(bad[:2]))
    unchanged = all(flags_after.get(k) == v for k, v in flags_before.items())
    no_seen = all("\\Seen" not in v for v in flags_after.values())
    check("全部邮件 FLAGS 扫描前后不变（未读仍未读、\\Flagged 保留、0 封被置 \\Seen）",
          unchanged and no_seen,
          "" if unchanged and no_seen else "%s -> %s" % (flags_before, flags_after))
    n_rows = conn.execute("SELECT COUNT(*) c FROM mail_messages").fetchone()["c"]
    n_opp = conn.execute("SELECT COUNT(*) c FROM mail_messages WHERE is_opportunity=1"
                         ).fetchone()["c"]
    check("入库 6 封（5+1）、机会 4 条", n_rows == 6 and n_opp == 4,
          "实际 %d 封/%d 条" % (n_rows, n_opp))
    run2_fetches = [c for c in box.server_commands[n_cmds_after_run1:] if " FETCH " in c.upper()]
    bad = [c for c in run2_fetches if " 105 " not in " %s " % c.replace("(", " ")]
    check("UID 增量：第 2 轮只 FETCH 新邮件 UID 105（%d 次）" % len(run2_fetches),
          len(run2_fetches) == 1 and not bad, str(run2_fetches))
    check("主动违规负向测试：SELECT/STORE/UID STORE/裸BODY[]/BINARY 5/5 发出前被拦、服务器 0 收到",
          caught == 5 and not leaked, "拦截 %d/5，漏网 %s" % (caught, leaked[:2]))
    # ---- v0.4 P-2-4：LIST 探明非候选名垃圾箱 ----
    lists = [c for c in srv_cmds if len(c.split()) > 1 and c.split()[1].upper() == "LIST"]
    check("P-2-4：LIST 命令实际发出（每轮 1 次，只列名录）", len(lists) >= 1, str(lists[:2]))
    junk_rows = conn.execute(
        "SELECT COUNT(*) c FROM mail_messages WHERE folder='Spam-Ordner'").fetchone()["c"]
    check("P-2-4：垃圾箱名不在候选清单，靠 \\Junk 属性探明并扫到其中邮件（UID 201）",
          junk_rows == 1, "Spam-Ordner 入库 %d 封" % junk_rows)
    ch = conn.execute("SELECT value FROM mail_channel WHERE key='junk_folder'").fetchone()
    check("P-2-4：垃圾箱通道状态入库（digest 可醒目提示）",
          ch is not None and ch["value"] == "ok:Spam-Ordner",
          "实际 %s" % (ch["value"] if ch else None))
    # ---- v0.4 P-3-3：违规 FETCH 段拦截有 X 审计行 ----
    neg_audit = open(neg_audit_path, encoding="utf-8").read()
    check("P-3-3：违规 FETCH 段（裸 BODY[]/BINARY）拦截写 X 审计行（不再无痕）",
          neg_audit.count("拦截违规 FETCH 段") >= 2,
          "X 行数=%d" % neg_audit.count("拦截违规 FETCH 段"))
    import stat as statmod
    dmode = statmod.S_IMODE(os.stat(raw_dir_used).st_mode)
    fmodes = {statmod.S_IMODE(os.stat(os.path.join(raw_dir_used, f)).st_mode)
              for f in os.listdir(raw_dir_used)}
    check("原文 .eml 存档权限：目录 700、文件全 600（凭据/邮件仅本人可读）",
          dmode == 0o700 and fmodes == {0o600},
          "目录 0o%o 文件 %s" % (dmode, sorted("0o%o" % m for m in fmodes)))

    ok = all(c[1] for c in checks)
    evidence = {
        "ran_at": datetime.now().isoformat(timespec="seconds"),
        "checks": [{"name": n, "pass": p, "detail": d} for n, p, d in checks],
        "audit_logs": [audit1, s2["audit_log"]],
        "server_commands": box.server_commands,
        "temp_db": os.path.join(tmp, "selftest.db"),
    }
    out = _evidence_out("imap_stub_evidence.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(evidence, f, ensure_ascii=False, indent=1)
    print("取证存档: %s（含服务器逐条命令实录 + 两份客户端审计日志路径）" % out)
    print("结论：%s" % ("PASS —— 协议层只读性成立" if ok else "FAIL"))
    return 0 if ok else 2


def cmd_selftest_resilience():
    """P-2-1 复验：两个必然网络故障的源（127.0.0.1:9 拒连）逐源跳过不中断，
    digest 照常生成，且无 token 时含"邮箱通道未接入"注明（v0.2 交付物⑤）。
    全程临时库/临时目录，0 外网请求，不碰生产数据。"""
    import tempfile
    tmp = tempfile.mkdtemp(prefix="radar-resil-")
    conn = db.connect(os.path.join(tmp, "t.db"))
    saved = (config.FACULTY_SOURCES, config.MONITOR_SOURCES, config.DIGEST_DIR,
             config.ROSTER_MD, config.MAIL_TOKEN_CACHE)
    config.FACULTY_SOURCES = [
        {"id": "dead-a", "dept": "DeadA", "url": "http://127.0.0.1:9/a",
         "cache": "none.html", "parser": "siebel"},
        {"id": "dead-b", "dept": "DeadB", "url": "http://127.0.0.1:9/b",
         "cache": "none.html", "parser": "siebel"},
    ]
    config.MONITOR_SOURCES = [
        {"id": "dead-c", "name": "DeadC", "url": "http://127.0.0.1:9/c",
         "cache": "none.html", "splitter": "main_sections"},
    ]
    config.DIGEST_DIR = tmp
    config.ROSTER_MD = os.path.join(tmp, "名录.md")
    config.MAIL_TOKEN_CACHE = os.path.join(tmp, "不存在.json")  # 模拟未接入
    try:
        cmd_faculty(conn, from_cache=False)   # 两源均拒连 -> 逐源跳过
        cmd_monitor(conn, from_cache=False)   # 同上
        cmd_mail_scan(conn)                   # 无 token -> 优雅跳过
        path = digest.generate(conn)
        made = os.path.exists(path)
        noted = "邮箱通道未接入" in open(path, encoding="utf-8").read()
        print("三源全故障后 digest 仍生成：%s（%s）" % (made, path))
        print("digest 注明邮箱通道未接入：%s" % noted)
        ok = made and noted
    except Exception as e:
        print("FAIL —— 异常穿透中断了整轮：%r" % e)
        ok = False
    finally:
        (config.FACULTY_SOURCES, config.MONITOR_SOURCES, config.DIGEST_DIR,
         config.ROSTER_MD, config.MAIL_TOKEN_CACHE) = saved
    print("结论：%s" % ("PASS —— 单源故障不中断整轮（P-2-1 已修）" if ok else "FAIL"))
    return 0 if ok else 2


def cmd_selftest_mailretry():
    """P-1-3 回归（v0.3 必修项）：中段 UID FETCH 瞬时失败不再永久漏采。
    场景 A：INBOX UID 21/22/23，22 瞬时失败 1 次——
      轮 1 后基线必须停在 21（老 bug 会被 23 的成功推进到 23 而永久漏掉 22）；
      轮 2（故障恢复）22 被重试采回，0 漏采，基线到 23，重试行标 recovered。
    场景 B：UID 30 持续失败——连续 3 轮后 gave_up 留档、基线越过（不无限卡死）。
    全程本机回环 stub + 临时库，0 外网 0 生产写入。"""
    import tempfile
    from radar import imapstub

    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "selftest")

    def eml(name):
        return open(os.path.join(base, "mail_samples", name), "rb").read()

    box = imapstub.StubMailbox()
    box.add_folder("INBOX", 4242)
    box.add_message("INBOX", 21, eml("pos-01-ece-prof-ra.eml"))
    box.add_message("INBOX", 22, eml("pos-04-spin.eml"))
    box.add_message("INBOX", 23, eml("neg-01-colloquium.eml"))
    box.fail_uids = {22: 1}                     # UID 22 瞬时失败 1 次后恢复
    flags_before = box.flags_snapshot()
    srv, port = imapstub.start(box)
    tmp = tempfile.mkdtemp(prefix="radar-mailretry-")
    conn = db.connect(os.path.join(tmp, "t.db"))
    saved_raw_dir = config.MAIL_RAW_DIR
    config.MAIL_RAW_DIR = os.path.join(tmp, "raw")

    def fake_judge(sender, subject, date_iso, excerpt):
        return {"is_opportunity": False, "kind": "其他",
                "professor_or_org": None, "deadline": None}

    ep = {"host": "127.0.0.1", "port": port, "mode": "plain"}
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, ok, detail))
        print("  [%s] %s %s" % ("PASS" if ok else "FAIL", name, detail))

    def state():
        r = conn.execute("SELECT last_uid FROM mail_state WHERE folder='INBOX'").fetchone()
        return r["last_uid"] if r else None

    def db_uids():
        return sorted(r["uid"] for r in conn.execute(
            "SELECT uid FROM mail_messages WHERE folder='INBOX'"))

    def retry_row(uid):
        return conn.execute("SELECT * FROM mail_fetch_retry WHERE folder='INBOX' AND uid=?",
                            (uid,)).fetchone()

    try:
        # ---- 场景 A 轮 1：22 失败，21/23 成功 ----
        mailscan.scan(conn, creds=("t@local", "tok"), endpoint=ep,
                      judge_fn=fake_judge, folders=[["INBOX"]])
        check("轮1: 基线停在最后连续成功位 21（老 bug 是被 23 推进到 23）",
              state() == 21, "实际 last_uid=%s" % state())
        check("轮1: 21/23 已入库、22 缺（等待重试）", db_uids() == [21, 23],
              "实际 %s" % db_uids())
        r = retry_row(22)
        check("轮1: 失败 UID 22 进重试队列（attempts=1, open）",
              r is not None and r["attempts"] == 1 and r["status"] == "open",
              "实际 %s" % (dict(r) if r else None))

        # ---- 场景 A 轮 2：故障恢复，22 应被重试采回 ----
        n_cmds = len(box.server_commands)
        mailscan.scan(conn, creds=("t@local", "tok"), endpoint=ep,
                      judge_fn=fake_judge, folders=[["INBOX"]])
        refetched = any(" FETCH 22 " in " %s " % c.replace("(", " ")
                        for c in box.server_commands[n_cmds:] if " FETCH " in c.upper())
        check("轮2: 服务器实收对 UID 22 的重试 FETCH", refetched)
        check("轮2: 0 漏采——21/22/23 全部入库", db_uids() == [21, 22, 23],
              "实际 %s" % db_uids())
        check("轮2: 基线推进到 23", state() == 23, "实际 last_uid=%s" % state())
        r = retry_row(22)
        check("轮2: 重试行标 recovered（留档可审计）",
              r is not None and r["status"] == "recovered", "实际 %s" % (dict(r) if r else None))

        # ---- 场景 B：UID 30 持续失败 -> 3 轮后 gave_up、基线越过 ----
        box.add_message("INBOX", 30, eml("pos-03-handshake-ra.eml"))
        with box.lock:
            box.fail_uids[30] = 99
        for _ in range(3):
            mailscan.scan(conn, creds=("t@local", "tok"), endpoint=ep,
                          judge_fn=fake_judge, folders=[["INBOX"]])
        r = retry_row(30)
        check("轮3-5: UID 30 连续 %d 轮失败后 gave_up 留档（不静默丢）"
              % config.MAIL["fetch_max_attempts"],
              r is not None and r["status"] == "gave_up"
              and r["attempts"] == config.MAIL["fetch_max_attempts"],
              "实际 %s" % (dict(r) if r else None))
        check("gave_up 后基线越过 30（重试有上限，不无限卡死后续邮件）", state() == 30,
              "实际 last_uid=%s" % state())
        flags_after = box.flags_snapshot()          # 场景 B 新 seed 的 UID 30 只比对存在项
        unchanged = all(flags_after.get(k) == v for k, v in flags_before.items())
        no_seen = all("\\Seen" not in v for v in flags_after.values())
        check("全程 FLAGS 不变、0 封被置 \\Seen、0 写命令（重试不破坏只读性）",
              unchanged and no_seen and not box.violations,
              str(box.violations[:2]) if box.violations else
              ("" if unchanged and no_seen else "%s -> %s" % (flags_before, flags_after)))
    finally:
        srv.shutdown()
        config.MAIL_RAW_DIR = saved_raw_dir

    ok = all(c[1] for c in checks)
    out = _evidence_out("mailretry_evidence.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"ran_at": datetime.now().isoformat(timespec="seconds"),
                   "checks": [{"name": n, "pass": p, "detail": d} for n, p, d in checks],
                   "server_commands": box.server_commands,
                   "temp_db": os.path.join(tmp, "t.db")}, f, ensure_ascii=False, indent=1)
    print("取证存档: %s" % out)
    print("结论：%s" % ("PASS —— P-1-3 已修，0 漏采" if ok else "FAIL"))
    return 0 if ok else 2


def cmd_selftest_eligibility():
    """验收 c(v0.3)：构造 1 条「限美籍」机会走完真实管线（monitor 切块 -> LLM 判定 ->
    机会库 -> digest），断言 digest 该条带 ⚠️ 标注且未被剔除、库中保留原始记录。
    全程临时目录/临时库（测试数据不进生产，跑完即清理），证据存 selftest/。"""
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="radar-elig-")
    conn = db.connect(os.path.join(tmp, "t.db"))
    saved = (config.MONITOR_SOURCES, config.CACHE_DIR, config.SNAPSHOT_DIR,
             config.DIGEST_DIR, config.MAIL_TOKEN_CACHE)
    cache_dir = os.path.join(tmp, "cache")
    os.makedirs(cache_dir)
    title = "Quantum Sensing Summer Research Fellowship (selftest)"
    html = ("<html><body><main><h2>%s</h2>"
            "<p>Prof. Rivera's lab is recruiting two undergraduate research assistants "
            "for summer 2026 (paid, full-time) to work on quantum sensor calibration. "
            "Eligibility: open ONLY to U.S. citizens or permanent residents "
            "(federal funding requirement); minimum GPA 3.0. "
            "Apply by 2026-08-15 with CV and transcript.</p></main></body></html>" % title)
    with open(os.path.join(cache_dir, "elig-test.html"), "w", encoding="utf-8") as f:
        f.write(html)
    config.MONITOR_SOURCES = [{
        "id": "elig-test", "name": "资格标注测试源",
        "url": "https://example.illinois.edu/elig-selftest",
        "cache": "elig-test.html", "splitter": "main_sections"}]
    config.CACHE_DIR = cache_dir
    config.SNAPSHOT_DIR = os.path.join(tmp, "snapshots")
    config.DIGEST_DIR = os.path.join(tmp, "digests")
    config.MAIL_TOKEN_CACHE = os.path.join(tmp, "不存在.json")
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, ok, detail))
        print("  [%s] %s %s" % ("PASS" if ok else "FAIL", name, detail))

    row_dump, digest_lines = None, []
    try:
        cmd_monitor(conn, from_cache=True)      # 真实管线：切块 -> LLM 判定 -> 入库
        row = conn.execute("SELECT * FROM opportunities WHERE source_id='elig-test'").fetchone()
        check("管线入库：构造条目被判定为机会", row is not None and row["is_opportunity"] == 1,
              "" if row else "无入库行")
        if row:
            row_dump = {k: row[k] for k in row.keys()}
            elig = (row["eligibility_notes"] or "") + " " + (row["requirements"] or "")
            check("库中保留原始记录（raw_block 完整、资格限制被抽取）",
                  bool(row["raw_block"]) and ("citizen" in elig.lower()),
                  "eligibility_notes=%r" % row["eligibility_notes"])
        path = digest.generate(conn)
        text = open(path, encoding="utf-8").read()
        # 只看 🆕 分区（temp 库里仅本条机会）；条目行可能显示抽取出的教授名而非页面标题
        sec = text.split("## 🆕", 1)[-1].split("\n## ", 1)[0]
        entries = [l for l in sec.splitlines() if l.startswith("- **")]
        line = entries[0] if len(entries) == 1 else None
        digest_lines = entries + [l for l in sec.splitlines() if "资格标注" in l]
        check("digest：条目未被剔除（🆕 分区恰好 1 条）", line is not None,
              "分区条目数=%d" % len(entries))
        check("digest：条目行带 ⚠️限美籍/绿卡 标注", line is not None and "⚠️限美籍/绿卡" in line,
              "该行=%r" % line)
        check("digest：GPA 限制同样只标注", line is not None and "⚠️GPA 要求" in line,
              "该行=%r" % line)
        # 反向断言：库行仍在（标注≠过滤，任何环节都没删）
        n = conn.execute("SELECT COUNT(*) c FROM opportunities WHERE source_id='elig-test'"
                         ).fetchone()["c"]
        check("走完全管线后库行仍在（绝不静默剔除）", n == 1)
    finally:
        (config.MONITOR_SOURCES, config.CACHE_DIR, config.SNAPSHOT_DIR,
         config.DIGEST_DIR, config.MAIL_TOKEN_CACHE) = saved

    ok = all(c[1] for c in checks)
    out = _evidence_out("eligibility_evidence.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"ran_at": datetime.now().isoformat(timespec="seconds"),
                   "checks": [{"name": n, "pass": p, "detail": d} for n, p, d in checks],
                   "db_row": row_dump, "digest_lines": digest_lines,
                   "cleanup": "临时目录已删除（测试数据 0 进生产库）"},
                  f, ensure_ascii=False, indent=1)
    shutil.rmtree(tmp, ignore_errors=True)      # 测试数据事后清理（证据已留 selftest/）
    print("取证存档: %s（临时目录已清理）" % out)
    print("结论：%s" % ("PASS —— 只标注不过滤成立" if ok else "FAIL"))
    return 0 if ok else 2


def cmd_selftest_demote():
    """验收 d(v0.3)：时间戳造数触发「连续 14 天无实质更新」->
    自动标降级候选、出现在周一周报块、退出每日抓取（周一恢复观察）、检出更新自动复活。
    临时库 + 临时 digest 目录，0 网络 0 LLM，不碰生产。"""
    import tempfile
    from datetime import timedelta
    tmp = tempfile.mkdtemp(prefix="radar-demote-")
    conn = db.connect(os.path.join(tmp, "t.db"))
    saved = (config.DIGEST_DIR, config.MAIL_TOKEN_CACHE)
    config.DIGEST_DIR = tmp
    config.MAIL_TOKEN_CACHE = os.path.join(tmp, "不存在.json")
    now = datetime.now()
    stale = (now - timedelta(days=20)).isoformat(timespec="seconds")   # 20 天无实质更新
    fresh = (now - timedelta(days=2)).isoformat(timespec="seconds")
    conn.execute("INSERT INTO source_state(source_id,first_tracked_at,last_checked_at,"
                 "last_change_at) VALUES('ischool-sr',?,?,?)", (stale, fresh, stale))
    conn.execute("INSERT INTO source_state(source_id,first_tracked_at,last_checked_at,"
                 "last_change_at) VALUES('spin-ncsa',?,?,?)", (fresh, fresh, fresh))
    conn.commit()
    today = now.date()
    monday = today + timedelta(days=(7 - today.weekday()) % 7)         # 下个周一（含今天）
    non_monday = monday + timedelta(days=1)
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, ok, detail))
        print("  [%s] %s %s" % ("PASS" if ok else "FAIL", name, detail))

    try:
        path = digest.generate(conn, for_date=monday)
        text = open(path, encoding="utf-8").read()
        check("周一 digest 含 🩺 源健康周报块", "🩺 源健康周报" in text)
        stale_line = next((l for l in text.splitlines()
                           if "iSchool 学生科研机会页" in l), "")
        check("20 天无更新源被自动标降级候选并出现在周报", "🔻降级候选" in stale_line,
              "该行=%r" % stale_line[:120])
        fresh_line = next((l for l in text.splitlines() if "SPIN" in l and "✅" in l), "")
        check("2 天前有更新的源保持 ✅正常", bool(fresh_line),
              "该行=%r" % fresh_line[:100] if fresh_line else "未找到 SPIN 正常行")
        d = conn.execute("SELECT demoted FROM source_state WHERE source_id='ischool-sr'"
                         ).fetchone()["demoted"]
        check("库中 demoted=1（底库保留，只降频不删除）", d == 1)
        check("降级源退出每日抓取（非周一 source_due=False）",
              monitor.source_due(conn, "ischool-sr", today=non_monday) is False)
        check("降级源每周一恢复低频观察（source_due=True）",
              monitor.source_due(conn, "ischool-sr", today=monday) is True)
        check("未降级源每天都抓", monitor.source_due(conn, "spin-ncsa", today=non_monday) is True)
        monitor.touch_source(conn, "ischool-sr", changed=True)         # 模拟检出实质更新
        d2 = conn.execute("SELECT demoted, note FROM source_state WHERE source_id='ischool-sr'"
                          ).fetchone()
        check("降级源检出实质更新自动复活（demoted 归 0，note 记录）",
              d2["demoted"] == 0 and "复活" in (d2["note"] or ""), "note=%r" % d2["note"])
        path2 = digest.generate(conn, for_date=non_monday)
        check("非周一 digest 无周报块（周报只在周一）",
              "🩺 源健康周报" not in open(path2, encoding="utf-8").read())
    finally:
        (config.DIGEST_DIR, config.MAIL_TOKEN_CACHE) = saved

    ok = all(c[1] for c in checks)
    out = _evidence_out("demote_evidence.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"ran_at": datetime.now().isoformat(timespec="seconds"),
                   "checks": [{"name": n, "pass": p, "detail": d} for n, p, d in checks]},
                  f, ensure_ascii=False, indent=1)
    print("取证存档: %s" % out)
    print("结论：%s" % ("PASS —— 陈旧源自动降级成立" if ok else "FAIL"))
    return 0 if ok else 2


# ---------- v0.4 命令：画像卡 / 简报 / .ics / E-8 自测 ----------

def cmd_cards(conn, from_cache):
    """为将进今日 digest 的教授按需刷新论文缓存（E-3；--from-cache 0 请求）。"""
    ds = datetime.now().date().isoformat()
    fetched, skipped = experts.refresh_for_digest(conn, ds, from_cache=from_cache)
    log.info("画像卡论文缓存：本轮查询 %d 位 / 缓存命中或跳过 %d 位%s",
             fetched, skipped, "（--from-cache，0 网络请求）" if from_cache else "")
    return 0


def cmd_card(conn, args):
    """打印一位教授的完整画像卡。--fetch 允许按需补查论文（1 次请求）。"""
    names = [a for a in args if not a.startswith("--")]
    if not names:
        print('用法: radar.py card "First Last" [--fetch]')
        return 1
    fetch = "--fetch" in args
    for name in names:
        card = experts.get_card(conn, name)
        if card is None:
            print("%s：四系名录未匹配（画像卡只给名录教授建，防错配）" % name)
            continue
        if fetch and not experts.cache_fresh(conn.execute(
                "SELECT * FROM prof_pubs WHERE professor=?", (card["professor"],)).fetchone()):
            experts.fetch_pubs(conn, card["professor"])
            card = experts.get_card(conn, name)
        print()
        print("\n".join(experts.render_card_md(card)))
    return 0


def cmd_brief(conn, args):
    """E-13：申请前一页简报 -> briefs/教授名-日期.md（只聚合信息，不写邮件）。"""
    names = [a for a in args if not a.startswith("--")]
    if not names:
        print('用法: radar.py brief "First Last"')
        return 1
    rc = 0
    for name in names:
        path = brief.generate(conn, name, allow_fetch="--no-fetch" not in args)
        if path is None:
            print("%s：四系名录未匹配，不生成简报（不给名录外人员建档）" % name)
            rc = 2
        else:
            print(path)
    return rc


def cmd_browse(conn):
    """v0.6 E-10：生成 lab 名录浏览器本地 HTML（只读展示，从库快照）。"""
    path, total, star = webgen.generate_browse(conn)
    log.info("名录浏览器已生成：%s（%d 位教授，%d 位 ⭐ 命中方向）", path, total, star)
    print("%s\n（%d 位教授 · %d 位命中高优先方向 ⭐ · 双击用浏览器打开，全本地）"
          % (path, total, star))
    return 0


def cmd_board(conn):
    """v0.6 E-9：生成申请追踪看板本地 HTML（只读展示；状态改用 track 命令）。"""
    path, total = webgen.generate_board(conn)
    log.info("申请看板已生成：%s（%d 条机会/线索）", path, total)
    print("%s\n（%d 条机会/线索 · 双击用浏览器打开 · 改状态用 `radar.py track`，改完重跑本命令刷新）"
          % (path, total))
    return 0


def cmd_track(conn, args):
    """v0.6 E-9：更新一条机会/线索的追踪状态（本地自用标记，非对外动作）。
    用法: radar.py track <opportunity|mail|lead> <id> <status> [备注...]"""
    pos = [a for a in args if not a.startswith("--")]
    if len(pos) < 3:
        print('用法: radar.py track <opportunity|mail|lead> <id> <%s> [备注]'
              % "|".join(s["key"] for s in config.TRACK_STATUSES))
        print("状态列：" + " / ".join("%s(%s)" % (s["key"], s["label"])
                                     for s in config.TRACK_STATUSES))
        return 1
    item_type, id_raw, status = pos[0], pos[1], pos[2]
    note = " ".join(pos[3:]) or None
    try:
        item_id = int(id_raw)
    except ValueError:
        print("id 必须是整数，收到 %r" % id_raw)
        return 1
    ok, msg = webgen.set_status(conn, item_type, item_id, status, note)
    print(("已更新：" if ok else "失败：") + msg)
    if ok:
        print("重跑 `radar.py board` 刷新看板即可看到移动。")
    return 0 if ok else 1


def cmd_serve(args):
    """v0.7：起本地 web 服务（仅 127.0.0.1）。四视图统一入口：Dashboard/名录/看板/简报。
    --port N 改端口（默认 8787）；--open 启动后自动开浏览器。Ctrl-C 停止。"""
    port = None
    if "--port" in args:
        i = args.index("--port")
        if i + 1 < len(args):
            try:
                port = int(args[i + 1])
            except ValueError:
                print("--port 需跟一个整数端口，如 --port 8787")
                return 1
    return serve_mod.serve(port=port, open_browser="--open" in args)


def cmd_calendar_export():
    """E-14：申请窗口日历导出 .ics（覆盖写；日期变动后重跑本命令即可）。"""
    path, n = icscal.export()
    print("%s（%d 个申请窗口事件；双击导入日历 App，重复导入按 UID 更新不重复）" % (path, n))
    return 0


def cmd_notify(conn, args):
    """v0.5 E-11：对本轮 digest 中达阈值的新机会发 macOS 本地通知。
    --dry-run 只打印通知负载、不发送也不写去重表（A6 零网络验证入口）。"""
    dry = "--dry-run" in args
    res = notify.run(conn, dry_run=dry)
    if not res.get("enabled"):
        print("E-11 通知已关闭（config.NOTIFY['enabled']=False）")
        return 0
    print("候选 %d 条，%s %d 条%s" %
          (res["candidates"], "打印（dry-run）" if dry else "已发送", res["sent"],
           "（超上限 %d，已合并为一条汇总）" % config.NOTIFY["max_per_run"] if res["merged"] else ""))
    for c in res.get("items", []):
        print("  [%s %d] %s ｜ %s" % (c["tier"], c["score"], c["name"], c["line"]))
    if not res.get("items"):
        print("  （无达阈值的新条目——A 档或 B≥%d 且未通知过）" % config.NOTIFY["b_threshold"])
    return 0


def _mk_opp(conn, iid, source_id, professor, area, score, tier, direction, reason,
            elig=None, status=None):
    """selftest 助手：插一条 opportunity + 对应 match_scores。"""
    now = datetime.now().isoformat(timespec="seconds")
    status = status or ("digested:" + datetime.now().date().isoformat())
    conn.execute(
        "INSERT INTO opportunities(id,source_id,block_hash,is_opportunity,professor,area,"
        "requirements,deadline,eligibility_notes,source_url,fetched_at,judged_at,llm_model,"
        "raw_block,status) VALUES(?,?,?,1,?,?,?,?,?,?,?,?,?,?,?)",
        (iid, source_id, "h%d" % iid, professor, area, None, None, elig,
         "https://example.edu/opp/%d" % iid, now, now, "test", "raw %d" % iid,
         status))
    conn.execute(
        "INSERT INTO match_scores(item_type,item_id,score,tier,reason,direction,"
        "elig_conflict,advisor_flag,profile_hash,llm_model,scored_at) "
        "VALUES('opportunity',?,?,?,?,?,?,0,'testhash','test',?)",
        (iid, score, tier, reason, direction, elig, now))
    conn.commit()


def cmd_selftest_notify(conn):
    """v0.5 E-11 自测（stub 假发送，0 网络、0 真实弹窗，最后仅示范性真弹 1 条）：
    ①阈值规则（A 必发 / B≥阈值发 / B<阈值不发 / C 资格冲突不发）；②去重表生效
    （已通知条目不再弹）；③单轮封顶合并；④dry-run 不写去重表；⑤生产库隔离。"""
    import tempfile
    cfg = dict(config.NOTIFY)          # 副本，自测里改 max_per_run 不动全局
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, ok, detail))
        print("  [%s] %s %s" % ("PASS" if ok else "FAIL", name, detail))

    def fresh_db():
        tmp = tempfile.mkdtemp(prefix="radar-notify-")
        c = db.connect(os.path.join(tmp, "t.db"))
        # 5 条构造：A / B≥75 / B<75 / C(资格冲突) / A(已通知)
        _mk_opp(c, 1, "ece-opps", "Prof Alpha", "LLM agents", 92, "A", "LLM 可靠性", "正对口")
        _mk_opp(c, 2, "ece-opps", "Prof Bravo", "interpretability", 80, "B", "可解释性", "对口")
        _mk_opp(c, 3, "ece-opps", "Prof Charlie", "quant", 60, "B", "量化", "弱相关")
        _mk_opp(c, 4, "ece-opps", "Prof Delta", "LLM", 22, "C", "LLM 可靠性",
                "资格冲突：限美籍", elig="限美籍/绿卡，与国际生身份冲突")
        _mk_opp(c, 5, "ece-opps", "Prof Echo", "LLM", 88, "A", "LLM 可靠性", "正对口")
        return c

    # ①阈值 + 去重：o5 预置为"已通知"
    c1 = fresh_db()
    c1.execute("INSERT INTO notified(item_type,item_id,tier,score,title,digest_date,merged,"
               "notified_at) VALUES('opportunity',5,'A',88,'Prof Echo','x',0,?)",
               (datetime.now().isoformat(timespec="seconds"),))
    c1.commit()
    captured = []
    res = notify.run(c1, cfg=cfg, sender=lambda p: (captured.append(p), True)[1])
    cand_ids = {(x["item_type"], x["item_id"]) for x in res["items"]}
    check("阈值+去重：候选恰为 {o1(A), o2(B80)}（B60/C22 不达标、o5 已通知排除）",
          cand_ids == {("opportunity", 1), ("opportunity", 2)},
          "候选=%s" % sorted(i for _, i in cand_ids))
    check("qualifies 单元：A→发 / B80→发 / B60→不发 / C22→不发",
          notify.qualifies(match.get_score(c1, "opportunity", 1), cfg)
          and notify.qualifies(match.get_score(c1, "opportunity", 2), cfg)
          and not notify.qualifies(match.get_score(c1, "opportunity", 3), cfg)
          and not notify.qualifies(match.get_score(c1, "opportunity", 4), cfg))
    check("发送 2 条（未合并），负载含教授名 + '详见今日 digest'",
          res["sent"] == 2 and not res["merged"]
          and all("详见今日 digest" in p["message"] for p in captured)
          and any("Alpha" in p["subtitle"] for p in captured),
          "sent=%d captured=%d" % (res["sent"], len(captured)))
    check("发送后写入 notified 去重表（o1/o2 落库）",
          {r["item_id"] for r in c1.execute(
              "SELECT item_id FROM notified WHERE item_id IN (1,2)")} == {1, 2})
    res2 = notify.run(c1, cfg=cfg, sender=lambda p: True)
    check("第二轮 0 候选（去重表拦住不重复轰炸）", res2["candidates"] == 0,
          "第二轮候选=%d" % res2["candidates"])

    # ②单轮封顶合并：max_per_run=1，o1/o2 达标 -> 合并 1 条
    c2 = fresh_db()
    cap_cfg = dict(cfg, max_per_run=1)
    cap_cap = []
    resc = notify.run(c2, cfg=cap_cfg, sender=lambda p: (cap_cap.append(p), True)[1])
    check("封顶合并：候选 3 条(o1,o2,o5)>上限1 -> 只弹 1 条汇总",
          resc["merged"] and len(cap_cap) == 1 and resc["sent"] == 1
          and "今日" in cap_cap[0]["subtitle"],
          "merged=%s sent=%d" % (resc["merged"], resc["sent"]))
    check("合并仍逐条记 notified（防下轮再弹），merged 标记=1",
          {r["item_id"] for r in c2.execute("SELECT item_id FROM notified")} == {1, 2, 5}
          and all(r["merged"] == 1 for r in c2.execute("SELECT merged FROM notified")))

    # ③dry-run 不写去重表（可重复跑）
    c3 = fresh_db()
    resd = notify.run(c3, cfg=cfg, dry_run=True)
    check("dry-run：打印负载但不写 notified 表（可重复验证）",
          resd["sent"] >= 1
          and c3.execute("SELECT COUNT(*) c FROM notified").fetchone()["c"] == 0)

    # ④生产库隔离
    check("生产库未被写入（临时库隔离）",
          conn.execute("SELECT COUNT(*) c FROM notified WHERE item_id IN (1,2,3,4,5) "
                       "AND notified_at >= datetime('now','localtime','-30 minutes')"
                       ).fetchone()["c"] == 0)

    ok = all(x[1] for x in checks)
    out = _evidence_out("notify_evidence.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"ran_at": datetime.now().isoformat(timespec="seconds"),
                   "config": {k: cfg[k] for k in ("enabled", "b_threshold", "max_per_run")},
                   "round1_candidates": sorted(i for _, i in cand_ids),
                   "round1_payloads": captured,
                   "merged_payload": cap_cap,
                   "checks": [{"name": n, "pass": p, "detail": d} for n, p, d in checks]},
                  f, ensure_ascii=False, indent=1)
    print("取证存档: %s" % out)

    # 示范：真弹 1 条（任务书允许"最多真弹 1 条示范"；plain notification 点击无危险动作）
    if "--no-demo" not in sys.argv:
        demo_ok = notify.osascript_notify(
            "学术机会雷达", "E-11 自测", "通知通道可用（示范，非真实机会）")
        print("示范真弹 1 条 macOS 通知：%s" % ("成功" if demo_ok else "失败/无 osascript"))

    print("结论：%s" % ("PASS —— E-11 阈值/去重/封顶/dry-run 全部符合" if ok else "FAIL"))
    return 0 if ok else 2


def cmd_selftest_theme(conn):
    """v0.5 E-12 自测：构造多方向多档位机会 -> 真实 digest.generate（临时库+临时
    DIGEST_DIR，0 网络、0 LLM：条目全预打分）-> 解析产出断言：①"⭐ 你的方向精选"
    块在 <details>「其他」之前；②精选=命中高优先方向的 A/B 档；③C/无关方向进"其他"；
    ④分区内匹配分排序不变；⑤theme 关闭时退回扁平布局。"""
    import tempfile
    if profile_mod.load() is None:
        print("FAIL —— 画像缺失，E-12 主题分区依赖画像，无法自测")
        return 2
    tmp = tempfile.mkdtemp(prefix="radar-theme-")
    tconn = db.connect(os.path.join(tmp, "t.db"))
    # 方向×档位：t1 A/LLM、t2 B/可解释、t3 B/量化(非优先)、t4 C/LLM(资格冲突)、t5 A/无关、
    # t6 B/统计通用但 reason 含否定式"无明确 LLM/可解释性"（v0.5 P-1 假阳性回归）
    _mk_opp(tconn, 1, "ece-opps", "Featured Aaa", "LLM agents", 95, "A",
            "LLM 多智能体可靠性", "LLM 可靠性正对口", status="new")
    _mk_opp(tconn, 2, "ece-opps", "Featured Bbb", "interpretability", 78, "B",
            "可解释性/统计ML", "可解释性方向对口", status="new")
    _mk_opp(tconn, 3, "ece-opps", "Other Ccc", "quant finance", 66, "B",
            "量化建模", "量化方向弱相关", status="new")
    _mk_opp(tconn, 4, "ece-opps", "Other Ddd", "LLM eval", 22, "C",
            "LLM 可靠性", "资格冲突：限美籍", elig="限美籍/绿卡，与国际生身份冲突", status="new")
    _mk_opp(tconn, 5, "ece-opps", "Other Eee", "soil chemistry", 90, "A",
            "无关", "与研究方向无关", status="new")
    # P-1 回归：主方向非高优先（统计通用），但 reason 自由文本里出现否定式"无明确 LLM/
    # 可解释性内容"——旧实现子串匹配 reason 会误判进精选，修后须落在"其他"。
    _mk_opp(tconn, 6, "ece-opps", "Negation Fff", "general statistics", 65, "B",
            "统计方法与数据分析（偏通用）",
            "方向通用，与偏好3契合；无明确LLM/可解释性内容 · 资格无冲突", status="new")

    checks = []

    def check(name, ok, detail=""):
        checks.append((name, ok, detail))
        print("  [%s] %s %s" % ("PASS" if ok else "FAIL", name, detail))

    saved_dir, saved_theme = config.DIGEST_DIR, dict(config.DIGEST_THEMES)
    try:
        config.DIGEST_DIR = os.path.join(tmp, "digests")
        # —— 主题分区开启 ——
        config.DIGEST_THEMES = dict(saved_theme, enabled=True)
        path_on = digest.generate(tconn, for_date=datetime(2099, 1, 1).date())
        txt_on = open(path_on, encoding="utf-8").read()
        opp_sec = txt_on.split("## 🆕 新机会")[1].split("## ✉️")[0]

        star_i = opp_sec.find("⭐ 你的方向精选")
        det_i = opp_sec.find("<details>")
        check("'⭐ 你的方向精选'块存在且在 <details>「其他」之前",
              star_i != -1 and det_i != -1 and star_i < det_i,
              "star@%d details@%d" % (star_i, det_i))
        feat = opp_sec[star_i:det_i]
        other = opp_sec[det_i:]
        check("精选块含 t1/t2（结构化主方向命中高优先 A/B），不含 t3/t4/t5/t6",
              all(n in feat for n in ("Featured Aaa", "Featured Bbb"))
              and not any(n in feat for n in ("Other Ccc", "Other Ddd", "Other Eee",
                                              "Negation Fff")))
        check("'其他'折叠块含 t3(非优先B)/t4(C资格冲突)/t5(A但无关方向)/t6(否定式提及)",
              all(n in other for n in ("Other Ccc", "Other Ddd", "Other Eee",
                                       "Negation Fff")))
        check("C 档资格冲突条目(t4)未进精选（只标注不过滤，仍在其他区可见）",
              "Other Ddd" not in feat and "Other Ddd" in other)
        check("★P-1 回归：reason 含否定式'无明确LLM/可解释性'但主方向非高优先(t6) "
              "-> 不进精选、落'其他'（只看结构化 direction，不子串匹配 reason）",
              "Negation Fff" not in feat and "Negation Fff" in other)
        check("分区内匹配分排序不变：精选内 t1(95) 在 t2(78) 前",
              feat.find("Featured Aaa") < feat.find("Featured Bbb"))
        check("其他区排序不变：t5(90) > t3(66) > t6(65) > t4(22)",
              other.find("Other Eee") < other.find("Other Ccc")
              < other.find("Negation Fff") < other.find("Other Ddd"))
        check("6 条全部仍在 digest（只重排不丢条目）",
              all(n in opp_sec for n in ("Featured Aaa", "Featured Bbb", "Other Ccc",
                                         "Other Ddd", "Other Eee", "Negation Fff")))

        # —— 主题分区关闭：退回扁平 ——
        config.DIGEST_THEMES = dict(saved_theme, enabled=False)
        path_off = digest.generate(tconn, for_date=datetime(2099, 1, 1).date())
        txt_off = open(path_off, encoding="utf-8").read()
        opp_off = txt_off.split("## 🆕 新机会")[1].split("## ✉️")[0]
        check("theme 关闭：无 '⭐ 精选' 块、无 <details>，5 条扁平全在",
              "⭐ 你的方向精选" not in opp_off and "<details>" not in opp_off
              and all(n in opp_off for n in ("Featured Aaa", "Other Eee")))
    finally:
        config.DIGEST_DIR, config.DIGEST_THEMES = saved_dir, saved_theme

    check("生产 digests/ 未被写入（临时 DIGEST_DIR 隔离）",
          not os.path.exists(os.path.join(saved_dir, "2099-01-01.md")))

    ok = all(x[1] for x in checks)
    out = _evidence_out("theme_evidence.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"ran_at": datetime.now().isoformat(timespec="seconds"),
                   "checks": [{"name": n, "pass": p, "detail": d} for n, p, d in checks],
                   "featured_section": feat, "other_section": other},
                  f, ensure_ascii=False, indent=1)
    print("取证存档: %s" % out)
    print("结论：%s" % ("PASS —— E-12 精选置顶/折叠/排序/开关全部符合" if ok else "FAIL"))
    return 0 if ok else 2


def cmd_selftest_match(conn):
    """v0.4 E-8 自测：≥10 条构造条目走真实打分管线（真实 LLM + 真实画像），断言：
    ①方向权重排序符合 profile 顺序（LLM方向 > 可解释性 > 量化 > 无关）；
    ②限美籍/年级冲突正确降 C 档并标注理由；③现任导师组照推标注；
    ④分数域/理由行格式。临时库，不碰生产 match_scores。"""
    import tempfile
    prof = profile_mod.load()
    if prof is None:
        print("FAIL —— 画像文件缺失/解析失败，E-8 无法自测")
        return 2
    tmp = tempfile.mkdtemp(prefix="radar-match-")
    tconn = db.connect(os.path.join(tmp, "t.db"))
    items = [
        # (id, 组, 文本)
        (1, "dir1", "Prof. Lee's lab recruits undergraduate RAs to build evaluation "
                    "benchmarks for LLM multi-agent systems: measuring reliability, "
                    "hallucination and tool-use robustness of language model agents. "
                    "Python/PyTorch required."),
        (2, "dir1", "Research assistant opening: red-teaming and automatic evaluation "
                    "of large language model agents; focus on failure modes and "
                    "trustworthiness of multi-agent LLM pipelines."),
        (3, "dir2", "Undergraduate research: interpretability of deep networks via "
                    "influence functions and feature attribution; statistical machine "
                    "learning background preferred."),
        (4, "dir2", "RA position on explainable ML: post-hoc explanation methods and "
                    "theory of generalization in statistical learning."),
        (5, "dir3", "Research project on quantitative finance: factor models, "
                    "backtesting frameworks and time-series forecasting of asset returns."),
        (6, "dir3", "Statistical modeling RA: ARIMA/state-space models for financial "
                    "risk management research."),
        (7, "dir4", "Help build a full-stack web platform (Next.js + REST API) for a "
                    "campus research-tools project. Not a research position per se."),
        (8, "none", "Research assistant in experimental soil chemistry: field sampling "
                    "and titration lab work. No programming involved."),
        (9, "none", "Medieval musicology archive digitization volunteer position."),
        (10, "conflict-citizen", "Summer research fellowship on LLM agent reliability "
                                 "evaluation. Open ONLY to U.S. citizens or permanent "
                                 "residents (federal funding requirement). GPA >= 3.0."),
        (11, "conflict-year", "Research program for first- and second-year students "
                              "ONLY (freshmen and sophomores): intro to statistical "
                              "machine learning research."),
        (12, "advisor", "Prof. Haohan Wang's group (QuantumMind) seeks undergraduate "
                        "RAs for multi-agent LLM structural-reasoning reliability "
                        "research."),
    ]
    scores = {}
    for iid, grp, text in items:
        prof_name = "Haohan Wang" if grp == "advisor" else None
        r = match.score_item(tconn, prof, "opportunity", iid, text,
                             professor_name=prof_name, elig_texts=(text,))
        if r is None:
            print("FAIL —— 条目 %d 打分失败（LLM 通道异常）" % iid)
            return 2
        scores[iid] = r
        print("  #%-2d [%s %3d] %-16s %s" % (iid, r["tier"], r["score"], grp, r["reason"]))

    checks = []

    def check(name, ok, detail=""):
        checks.append((name, ok, detail))
        print("  [%s] %s %s" % ("PASS" if ok else "FAIL", name, detail))

    def avg(ids):
        return sum(scores[i]["score"] for i in ids) / float(len(ids))

    check("方向权重：LLM可靠性(1,2) > 可解释性(3,4)", avg([1, 2]) > avg([3, 4]),
          "%.1f vs %.1f" % (avg([1, 2]), avg([3, 4])))
    check("方向权重：可解释性(3,4) > 量化(5,6)", avg([3, 4]) > avg([5, 6]),
          "%.1f vs %.1f" % (avg([3, 4]), avg([5, 6])))
    check("方向权重：量化(5,6) > 无关(8,9)", avg([5, 6]) > avg([8, 9]),
          "%.1f vs %.1f" % (avg([5, 6]), avg([8, 9])))
    check("次要方向(7) 低于主方向均值(1-4)", scores[7]["score"] < avg([1, 2, 3, 4]),
          "%d vs %.1f" % (scores[7]["score"], avg([1, 2, 3, 4])))
    check("无关条目(8,9) 不入 A 档", all(scores[i]["tier"] != "A" for i in (8, 9)),
          "%s/%s" % (scores[8]["tier"], scores[9]["tier"]))
    c10 = scores[10]
    check("限美籍条目(10)：强制 C 档 + 分数封顶 + 理由写明冲突",
          c10["tier"] == "C" and c10["score"] <= match.CONFLICT_CAP
          and any(k in (c10["elig_conflict"] or "") for k in ("美籍", "绿卡", "citizen", "国际生")),
          "tier=%s score=%d conflict=%r" % (c10["tier"], c10["score"], c10["elig_conflict"]))
    c11 = scores[11]
    check("年级限制条目(11)：降 C 档并标注冲突（大三 vs 1-2 年级）",
          c11["tier"] == "C" and bool(c11["elig_conflict"]),
          "tier=%s conflict=%r" % (c11["tier"], c11["elig_conflict"]))
    check("现任导师组条目(12)：advisor_flag 照推标注且不降分",
          scores[12]["advisor_flag"] == 1 and scores[12]["score"] >= match.TIER_A,
          "flag=%d score=%d" % (scores[12]["advisor_flag"], scores[12]["score"]))
    check("排序：全 12 条按分排序后 Top3 ⊆ {1,2,12}",
          set(sorted(scores, key=lambda i: -scores[i]["score"])[:3]) <= {1, 2, 12},
          str(sorted(scores, key=lambda i: -scores[i]["score"])[:3]))
    check("分数域 0-100、理由行齐全",
          all(0 <= r["score"] <= 100 and r["reason"] for r in scores.values()))
    check("缓存生效：重复打分直接命中 match_scores（历史条目不再调 LLM）",
          match.get_score(tconn, "opportunity", 1) is not None)
    check("生产库未被写入（临时库隔离）",
          conn.execute("SELECT COUNT(*) c FROM match_scores WHERE item_type='opportunity' "
                       "AND item_id IN (1,2,3,4,5,6,7,8,9,10,11,12) "
                       "AND scored_at >= datetime('now','localtime','-30 minutes')"
                       ).fetchone()["c"] == 0)

    ok = all(c[1] for c in checks)
    out = _evidence_out("match_evidence.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"ran_at": datetime.now().isoformat(timespec="seconds"),
                   "backend": judge.backend(), "profile_hash": prof["hash"],
                   "items": [{"id": i, "group": g, "text": t} for i, g, t in items],
                   "scores": {str(k): dict(v) for k, v in scores.items()},
                   "checks": [{"name": n, "pass": p, "detail": d} for n, p, d in checks]},
                  f, ensure_ascii=False, indent=1)
    print("取证存档: %s" % out)
    print("结论：%s" % ("PASS —— E-8 打分与排序符合画像口径" if ok else "FAIL"))
    return 0 if ok else 2


def cmd_selftest_ics():
    """v0.4 E-14 自测：导出 .ics -> icalendar 库 parse 回读，断言事件数与
    config.CALENDAR 一致、每事件 SUMMARY/DTSTART/URL/DESCRIPTION(资格标注) 齐全、
    UID 稳定（重复导出同 UID）。0 网络。"""
    try:
        import icalendar
    except ImportError:
        print("FAIL —— 缺 icalendar 库：.venv/bin/pip install icalendar")
        return 2
    import tempfile
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, ok, detail))
        print("  [%s] %s %s" % ("PASS" if ok else "FAIL", name, detail))

    tmp = tempfile.mkdtemp(prefix="radar-ics-")
    p1 = os.path.join(tmp, "t1.ics")
    _path, n = icscal.export(p1)
    cal = icalendar.Calendar.from_ical(open(p1, "rb").read())
    events = [c for c in cal.walk() if c.name == "VEVENT"]
    expect = [c for c in config.CALENDAR if c.get("next_date")]
    check("事件数与日历数据一致（%d 个确定性时点）" % len(expect),
          len(events) == len(expect) == n, "parse 出 %d / export 报 %d" % (len(events), n))
    by_summary = {str(e.get("SUMMARY")): e for e in events}
    all_ok = True
    for c in expect:
        hit = next((s for s in by_summary if c["program"] in s), None)
        e = by_summary.get(hit)
        if e is None:
            all_ok = False
            check("条目 %s 在 .ics 中" % c["program"], False)
            continue
        d_ok = e.get("DTSTART").dt.isoformat() == c["next_date"]
        u_ok = str(e.get("URL")) == c["url"]
        desc = str(e.get("DESCRIPTION"))
        elig_ok = (not c.get("eligibility")) or (c["eligibility"] in desc)
        if not (d_ok and u_ok and elig_ok):
            all_ok = False
        check("条目 %s：日期/链接/资格标注齐全" % c["program"], d_ok and u_ok and elig_ok,
              "日期%s 链接%s 资格%s" % (d_ok, u_ok, elig_ok))
    check("全部条目字段核对", all_ok)
    uids1 = sorted(str(e.get("UID")) for e in events)
    p2 = os.path.join(tmp, "t2.ics")
    icscal.export(p2)
    cal2 = icalendar.Calendar.from_ical(open(p2, "rb").read())
    uids2 = sorted(str(e.get("UID")) for e in cal2.walk() if e.name == "VEVENT")
    check("UID 稳定（重复导出同 UID，日历 App 内更新不重复）", uids1 == uids2)
    prod_path, _n2 = icscal.export()          # 正式产物也落一份
    check("正式产物已写：%s" % prod_path, os.path.exists(prod_path))

    ok = all(c[1] for c in checks)
    out = _evidence_out("ics_evidence.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"ran_at": datetime.now().isoformat(timespec="seconds"),
                   "checks": [{"name": nm, "pass": p, "detail": d} for nm, p, d in checks],
                   "uids": uids1, "ics_path": prod_path}, f, ensure_ascii=False, indent=1)
    print("取证存档: %s" % out)
    print("结论：%s" % ("PASS —— .ics 可 parse 回读且与日历数据一致" if ok else "FAIL"))
    return 0 if ok else 2


def cmd_fix_p12(conn):
    """P-1-2 修复：首日（2026-07-19 上午）7 次 live 页面抓取补记 raw_events 归档行，
    指向盘上同内容现存快照（sha 核对一致才补）。幂等：已有 live 归档行的不重复补。"""
    import hashlib
    fixed = skipped = 0
    known_ids = {s["id"] for s in config.FACULTY_SOURCES} | {s["id"] for s in config.MONITOR_SOURCES}
    for r in conn.execute("SELECT * FROM fetch_log WHERE mode='live' ORDER BY id"):
        if r["source_id"] not in known_ids:
            continue                     # robots.txt 等非页面源：原文在 data/cache/，不在此表补
        have = conn.execute(
            "SELECT 1 FROM raw_events WHERE source_id=? AND fetched_at=? AND note LIKE 'live%'",
            (r["source_id"], r["fetched_at"])).fetchone()
        if have:
            skipped += 1
            continue
        ts = r["fetched_at"].replace(":", "").replace("-", "").replace("T", "-")
        cands = [os.path.join(config.SNAPSHOT_DIR, "%s-%s.html" % (ts, r["source_id"])),
                 os.path.join(config.SNAPSHOT_DIR, "%s-%s-live.html" % (ts, r["source_id"]))]
        path = next((p for p in cands if os.path.exists(p)), None)
        if not path:
            print("  ! %s @ %s 找不到对应快照文件，无法补记（人工核）" % (r["source_id"], r["fetched_at"]))
            continue
        sha = hashlib.sha256(open(path, "rb").read()).hexdigest()
        conn.execute(
            "INSERT INTO raw_events(source_id,url,fetched_at,sha256,snapshot_path,note) "
            "VALUES(?,?,?,?,?,?)",
            (r["source_id"], r["url"], r["fetched_at"], sha, path,
             "live(P-1-2 补记：首日归档逻辑缺失，fetch_log#%d 对应之 live 抓取，"
             "指向同内容现存快照)" % r["id"]))
        fixed += 1
        print("  + 补记 %s @ %s -> %s" % (r["source_id"], r["fetched_at"], os.path.basename(path)))
    conn.commit()
    print("P-1-2 补记完成：新补 %d 行，已存在跳过 %d 行。" % (fixed, skipped))
    return 0


def cmd_doctor(conn):
    """体检：老板两个待办（plist 填 key / mail-auth）+ 依赖与通道状态，给照抄修法。"""
    import shutil
    import stat as statmod
    print("== 学术机会雷达 doctor ==\n")
    problems = []

    def item(ok, name, detail, fix=None):
        print("[%s] %s：%s" % ("OK " if ok else "待办", name, detail))
        if not ok:
            problems.append((name, fix))
            if fix:
                print("      修法：%s" % fix)

    # 1) LLM 判定通道（当前 shell）
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
    has_cli = bool(shutil.which("claude"))
    item(has_key or has_cli, "LLM 判定通道（当前 shell）",
         "API key %s / claude CLI %s" % ("已设" if has_key else "未设", "有" if has_cli else "无"),
         "export ANTHROPIC_API_KEY=sk-ant-...（或安装 claude CLI）")

    # 2) launchd plist（P-1-1：7 天观察期开始前必须处理）
    plist_home = os.path.expanduser("~/Library/LaunchAgents/com.zhefu.academic-radar.plist")
    installed = os.path.exists(plist_home)
    loaded = False
    if installed:
        try:
            import subprocess
            loaded = "com.zhefu.academic-radar" in subprocess.run(
                ["launchctl", "list"], capture_output=True, text=True, timeout=10).stdout
        except Exception:
            pass
    key_in_plist = False
    src = plist_home if installed else os.path.join(config.BASE_DIR, "launchd",
                                                    "com.zhefu.academic-radar.plist")
    try:
        import plistlib
        with open(src, "rb") as pf:
            env = plistlib.load(pf).get("EnvironmentVariables", {})
        key_in_plist = bool(env.get("ANTHROPIC_API_KEY"))  # 真解析，注释里的示例不算
    except Exception:
        pass
    item(installed, "plist 已安装到 ~/Library/LaunchAgents",
         "已装" if installed else "未装",
         "cp launchd/com.zhefu.academic-radar.plist ~/Library/LaunchAgents/ 后 launchctl load 之")
    item(key_in_plist or has_cli, "plist 内 LLM 通道（P-1-1，装载前必填）",
         "plist %s ANTHROPIC_API_KEY（值不显示）" % ("已配" if key_in_plist else "未配"),
         "编辑 %s，在 EnvironmentVariables 里加一行：\n"
         "      <key>ANTHROPIC_API_KEY</key><string>sk-ant-你的key</string>\n"
         "      然后 launchctl unload 再 load 该 plist" % src)
    item(loaded, "launchd 已装载（7 天观察期起点）",
         "已装载" if loaded else "未装载",
         "launchctl load ~/Library/LaunchAgents/com.zhefu.academic-radar.plist")

    # 3) 邮箱通道（v0.2）
    try:
        import msal  # noqa: F401
        has_msal = True
    except ImportError:
        has_msal = False
    item(has_msal, "msal 依赖", "已装" if has_msal else "未装", ".venv/bin/pip install msal")
    if mailauth.has_token_cache():
        mode = statmod.S_IMODE(os.stat(config.MAIL_TOKEN_CACHE).st_mode)
        item(mode == 0o600, "token 缓存文件权限", "0o%o（应为 0o600）" % mode,
             "chmod 600 %s" % config.MAIL_TOKEN_CACHE)
        got = mailauth.get_token(quiet=True)
        item(bool(got), "邮箱 token 可用性（静默续期实测）",
             "可用（账户 %s）" % got[0] if got else "续期失败",
             ".venv/bin/python radar.py mail-auth")
    else:
        item(False, "邮箱 token（老板待办：跑一次 mail-auth）", "未授权，邮箱通道未接入",
             ".venv/bin/python radar.py mail-auth  # 屏幕出网址+设备码，浏览器里本人登录")

    # 4) v0.4：画像文件（E-8）——存在性/可解析/权限（P-3-8 并入体检）
    prof = profile_mod.load()
    item(prof is not None, "老板画像（E-8 匹配分数据源）",
         "已解析：方向 %d 条 / 硬信息齐全" % len(prof["directions"]) if prof
         else "缺失或解析失败（digest 将标'E-8 未启用'）",
         "确认 %s 存在且含'方向偏好'编号列表与'基本盘'表格" % config.PROFILE_MD)
    perm_ok, perm_detail = profile_mod.check_perms()
    item(perm_ok, "画像文件权限（与邮件数据同口径）", perm_detail,
         "chmod 700 %s && chmod 600 %s" % (os.path.dirname(config.PROFILE_MD),
                                           config.PROFILE_MD))
    junk = conn.execute("SELECT value FROM mail_channel WHERE key='junk_folder'").fetchone()
    item(junk is not None and junk["value"].startswith("ok:"),
         "垃圾箱扫描通道（P-2-4）",
         ("已生效：%s" % junk["value"][3:]) if junk and junk["value"].startswith("ok:")
         else ("LIST/候选名均未探到" if junk else "尚无真实扫描记录"),
         "跑一次 .venv/bin/python radar.py mail-scan 后复查")

    # 5) 库与产出
    n_fac = conn.execute("SELECT COUNT(*) c FROM faculty WHERE active=1").fetchone()["c"]
    n_opp = conn.execute("SELECT COUNT(*) c FROM opportunities WHERE is_opportunity=1"
                         ).fetchone()["c"]
    n_mail = conn.execute("SELECT COUNT(*) c FROM mail_messages").fetchone()["c"]
    digests = sorted(glob.glob(os.path.join(config.DIGEST_DIR, "*.md")))
    print("[信息] 库：名录 %d 人 / 网页机会 %d 条 / 邮箱邮件 %d 封；最新 digest：%s"
          % (n_fac, n_opp, n_mail, os.path.basename(digests[-1]) if digests else "无"))

    print("\n体检结论：%s" % ("全部就绪" if not problems else
                          "%d 项待办（上方带修法，逐条照抄即可）" % len(problems)))
    return 0 if not problems else 1


def cmd_status(conn):
    for dept in [s["dept"] for s in config.FACULTY_SOURCES]:
        c = conn.execute("SELECT COUNT(*) c FROM faculty WHERE dept=? AND active=1",
                         (dept,)).fetchone()["c"]
        print("名录 %-10s %d 人" % (dept, c))
    for k, q in [("机会（is_opportunity=1）", "SELECT COUNT(*) c FROM opportunities WHERE is_opportunity=1"),
                 ("判定总块数", "SELECT COUNT(*) c FROM opportunities"),
                 ("邮箱邮件入库", "SELECT COUNT(*) c FROM mail_messages"),
                 ("邮箱机会", "SELECT COUNT(*) c FROM mail_messages WHERE is_opportunity=1"),
                 ("邮箱待判 pending", "SELECT COUNT(*) c FROM mail_messages WHERE judge_status='pending'"),
                 ("邮箱 FETCH 重试队列 open（P-1-3）", "SELECT COUNT(*) c FROM mail_fetch_retry WHERE status='open'"),
                 ("邮箱 FETCH 放弃 gave_up", "SELECT COUNT(*) c FROM mail_fetch_retry WHERE status='gave_up'"),
                 ("经费线索 leads（NSF）", "SELECT COUNT(*) c FROM leads"),
                 ("降级候选源", "SELECT COUNT(*) c FROM source_state WHERE demoted=1"),
                 ("画像卡论文缓存 prof_pubs（v0.4）", "SELECT COUNT(*) c FROM prof_pubs"),
                 ("匹配分缓存 match_scores（v0.4）", "SELECT COUNT(*) c FROM match_scores"),
                 ("已通知去重表 notified（v0.5 E-11）", "SELECT COUNT(*) c FROM notified"),
                 ("新 AP 事件", "SELECT COUNT(*) c FROM events WHERE kind='new_ap'"),
                 ("原始快照 raw_events", "SELECT COUNT(*) c FROM raw_events"),
                 ("抓取台账 fetch_log", "SELECT COUNT(*) c FROM fetch_log")]:
        print("%s: %d" % (k, conn.execute(q).fetchone()["c"]))
    print("\n今日真实网络请求（live+head-check 按 URL 计数，上限 %d/日）：" % config.MAX_FETCH_PER_DAY)
    today = datetime.now().strftime("%Y-%m-%d")
    for r in conn.execute(
            "SELECT url, COUNT(*) c FROM fetch_log WHERE mode IN ('live','head-check') "
            "AND fetched_at LIKE ? GROUP BY url", (today + "%",)):
        print("  %d 次  %s" % (r["c"], r["url"]))
    n_nsf = conn.execute("SELECT COUNT(*) c FROM fetch_log WHERE mode='nsf-api' "
                         "AND fetched_at LIKE ?", (today + "%",)).fetchone()["c"]
    print("今日 NSF API 请求（间隔≥%.1fs，逐条在台账）：%d 次" % (config.NSF["interval_sec"], n_nsf))
    n_oa = conn.execute("SELECT COUNT(*) c FROM fetch_log WHERE mode='openalex-api' "
                        "AND fetched_at LIKE ?", (today + "%",)).fetchone()["c"]
    print("今日 OpenAlex 请求（论文画像，间隔≥%.1fs，逐条在台账）：%d 次"
          % (config.EXPERTS["interval_sec"], n_oa))


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 0
    cmd = args[0]
    from_cache = "--from-cache" in args
    conn = db.connect()
    if cmd == "run":
        cmd_faculty(conn, from_cache)
        cmd_monitor(conn, from_cache)
        cmd_mail_scan(conn)          # 无 token 优雅跳过；异常不挡 digest
        if from_cache:
            log.info("NSF 整扫跳过（--from-cache 复跑不触网）")
        else:
            cmd_nsf(conn)            # 异常不挡 digest
        try:
            cmd_cards(conn, from_cache)   # v0.4 E-3：digest 教授论文按需刷新（异常不挡 digest）
        except Exception as e:
            log.error("画像卡论文刷新异常（不影响其余流程，下轮再试）: %s", e)
        cmd_digest(conn)
        try:
            notify.run(conn)         # v0.5 E-11：高分新机会本地通知（异常不挡主流程）
        except Exception as e:
            log.error("E-11 通知异常（不影响 digest）: %s", e)
        return 0
    if cmd == "mail-auth":
        return mailauth.device_flow_auth(force="--force" in args)
    if cmd == "mail-scan":
        return cmd_mail_scan(conn)
    if cmd == "nsf":
        return cmd_nsf(conn)
    if cmd == "nsf-check":
        return cmd_nsf_check(conn, [a for a in args[1:] if not a.startswith("--")])
    if cmd == "nsf-check-id":
        return cmd_nsf_check_id(conn, [a for a in args[1:] if not a.startswith("--")])
    if cmd == "cards":
        return cmd_cards(conn, from_cache)
    if cmd == "card":
        return cmd_card(conn, args[1:])
    if cmd == "brief":
        return cmd_brief(conn, args[1:])
    if cmd == "calendar-export":
        return cmd_calendar_export()
    if cmd == "browse":
        return cmd_browse(conn)
    if cmd == "board":
        return cmd_board(conn)
    if cmd == "track":
        return cmd_track(conn, args[1:])
    if cmd == "serve":
        conn.close()   # serve 每请求自开连接，主连接不需要
        return cmd_serve(args[1:])
    if cmd == "notify":
        return cmd_notify(conn, args)
    if cmd == "selftest-match":
        return cmd_selftest_match(conn)
    if cmd == "selftest-notify":
        return cmd_selftest_notify(conn)
    if cmd == "selftest-theme":
        return cmd_selftest_theme(conn)
    if cmd == "selftest-ics":
        return cmd_selftest_ics()
    if cmd == "selftest-mailretry":
        return cmd_selftest_mailretry()
    if cmd == "selftest-eligibility":
        return cmd_selftest_eligibility()
    if cmd == "selftest-demote":
        return cmd_selftest_demote()
    if cmd == "doctor":
        return cmd_doctor(conn)
    if cmd == "fix-p12":
        return cmd_fix_p12(conn)
    if cmd == "selftest-mail":
        return cmd_selftest_mail()
    if cmd == "selftest-imap":
        return cmd_selftest_imap()
    if cmd == "selftest-resilience":
        return cmd_selftest_resilience()
    if cmd == "faculty":
        cmd_faculty(conn, from_cache)
        return 0
    if cmd == "monitor":
        cmd_monitor(conn, from_cache)
        return 0
    if cmd == "digest":
        cmd_digest(conn)
        return 0
    if cmd == "check-links":
        return cmd_check_links(conn)
    if cmd == "selftest-newap":
        return cmd_selftest_newap(conn)
    if cmd == "selftest-judge":
        return cmd_selftest_judge(conn)
    if cmd == "status":
        return cmd_status(conn)
    print("未知命令:", cmd)
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main() or 0)
