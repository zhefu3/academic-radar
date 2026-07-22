# -*- coding: utf-8 -*-
"""邮箱只读增量扫描（IMAP + XOAUTH2）。

只读三重保险（03-开工方案 §五 底线 1，A6 取证点）：
1. 服务端只读：一律 EXAMINE（imaplib select(readonly=True)），绝不 SELECT——
   EXAMINE 模式下服务器本身禁止改动，连 \\Seen 都不会被置位；
2. 客户端白名单：AuditIMAP4 在 _command 层拦截，仅放行
   CAPABILITY / STARTTLS / AUTHENTICATE(XOAUTH2) / EXAMINE / LIST /
   SEARCH / FETCH / UID / LOGOUT，UID 子命令仅 SEARCH/FETCH；FETCH 段强制
   BODY.PEEK（裸 BODY[ / RFC822 / BINARY 直接抛 ReadOnlyViolation，命令根本
   发不出去）。**LIST 为 v0.4 P-2-4 经老板拍板新增**：RFC 3501 只读命令，
   仅用于探测真实垃圾箱文件夹名（M365 文件夹名随语言设置变化，硬编码候选
   探不到）——LIST 只列名录，不读邮件、不改任何状态；
3. 会话审计：每条发出的 IMAP 命令逐行落盘 logs/imap/（XOAUTH2 凭据行脱敏），
   供 A6 取证"0 条写命令"。白名单外命令（含 FETCH 段违规）拦截时同步写
   "X" 审计行（P-3-3，v0.4 起第 4 类拦截也有痕）。

连接依据（02-调研报告 §二）：outlook.office365.com port 143 STARTTLS
（answers.uillinois.edu #47615 官方口径），993 SSL 作 fallback。
数据边界：发 LLM 仅发件人/主题/日期/正文截断片段，附件只记文件名不取内容；
原始邮件（截断抓取的 .eml）存 data/mail/raw/ 供回溯，全本地。
"""
import email
import email.header
import email.utils
import imaplib
import logging
import os
import re
import ssl
from datetime import datetime, timedelta

from bs4 import BeautifulSoup

from . import config, judge, mailauth

log = logging.getLogger("mailscan")

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]  # IMAP 日期不吃 locale，手拼


class ReadOnlyViolation(Exception):
    """代码试图发出白名单之外的 IMAP 命令——发出前即拦截。"""


# LIST：v0.4 P-2-4 老板拍板新增（RFC 3501 只读命令，仅探测垃圾箱真名）
ALLOWED_COMMANDS = {"CAPABILITY", "STARTTLS", "AUTHENTICATE", "EXAMINE", "LIST",
                    "SEARCH", "FETCH", "UID", "LOGOUT"}
ALLOWED_UID_SUB = {"SEARCH", "FETCH"}


def _check_fetch_parts(parts):
    """FETCH 段白名单：只许 BODY.PEEK[...]；裸 BODY[ 与 RFC822（会置 \\Seen）拒绝；
    BINARY 段（RFC 3516，非 PEEK 同样置 \\Seen）一并拒绝——本系统无任何 BINARY
    使用场景，纵深防御（P-3-4，v0.4 修）。"""
    u = str(parts).upper()
    if "BODY[" in u.replace("BODY.PEEK[", ""):
        raise ReadOnlyViolation("FETCH 含非 PEEK 的 BODY 段，拒发: %s" % parts)
    if re.search(r"\bRFC822\b(?!\.SIZE)", u):
        raise ReadOnlyViolation("FETCH 含 RFC822 全文段（会置已读），拒发: %s" % parts)
    if "BINARY" in u:
        raise ReadOnlyViolation("FETCH 含 BINARY 段（会置已读，且本系统不使用），拒发: %s" % parts)


class _AuditMixin(object):
    """白名单拦截 + 会话审计。挂在 imaplib.IMAP4 / IMAP4_SSL 之上。"""

    def _audit_init(self, audit_path):
        os.makedirs(os.path.dirname(audit_path), exist_ok=True)
        self._audit_f = open(audit_path, "a", encoding="utf-8")
        self._audit_path = audit_path

    def _audit(self, direction, text):
        ts = datetime.now().isoformat(timespec="seconds")
        self._audit_f.write("%s %s: %s\n" % (ts, direction, text))
        self._audit_f.flush()

    def _audit_close(self):
        try:
            self._audit_f.close()
        except Exception:
            pass

    # --- 拦截层：白名单之外的命令在发出前抛异常 ---
    def _command(self, name, *args):
        n = str(name).upper()
        if n not in ALLOWED_COMMANDS:
            self._audit("X", "拦截非白名单命令（未发出）: %s" % n)
            raise ReadOnlyViolation("IMAP 命令不在只读白名单: %s" % n)
        if n == "UID":
            sub = str(args[0]).upper() if args else ""
            if sub not in ALLOWED_UID_SUB:
                self._audit("X", "拦截非白名单 UID 子命令（未发出）: %s" % sub)
                raise ReadOnlyViolation("UID 子命令不在只读白名单: %s" % sub)
            if sub == "FETCH" and len(args) >= 3:
                self._checked_fetch_parts(args[2])
        if n == "FETCH" and len(args) >= 2:
            self._checked_fetch_parts(args[1])
        return super(_AuditMixin, self)._command(name, *args)

    def _checked_fetch_parts(self, parts):
        """P-3-3（v0.4 修）：FETCH 段违规拦截也写 X 审计行（第 4 类拦截不再无痕）。"""
        try:
            _check_fetch_parts(parts)
        except ReadOnlyViolation as e:
            self._audit("X", "拦截违规 FETCH 段（未发出）: %s" % e)
            raise

    # --- 审计层：所有出站字节经 send()；带 tag 的是命令行，不带的是续行数据 ---
    def send(self, data):
        try:
            line = data.rstrip(b"\r\n")
            if line.startswith(self.tagpre):
                self._audit("C", line.decode("utf-8", "replace")[:300])
            else:
                # AUTHENTICATE 的 base64 凭据续行：只记长度，内容脱敏不落盘
                self._audit("C", "[续行数据 %d 字节，内容脱敏（XOAUTH2 凭据不落盘）]" % len(line))
        except Exception:
            pass
        return super(_AuditMixin, self).send(data)

    def _get_line(self):
        line = super(_AuditMixin, self)._get_line()
        try:
            self._audit("S", line.decode("utf-8", "replace")[:300])
        except Exception:
            pass
        return line


class AuditIMAP4(_AuditMixin, imaplib.IMAP4):
    def __init__(self, host, port, audit_path, timeout=60, note="明文起步，随后 STARTTLS"):
        self._audit_init(audit_path)
        self._audit("#", "连接 %s:%d（%s）" % (host, port, note))
        imaplib.IMAP4.__init__(self, host, port, timeout=timeout)


class AuditIMAP4_SSL(_AuditMixin, imaplib.IMAP4_SSL):
    def __init__(self, host, port, audit_path, timeout=60):
        self._audit_init(audit_path)
        self._audit("#", "连接 %s:%d（SSL fallback）" % (host, port))
        imaplib.IMAP4_SSL.__init__(self, host, port,
                                   ssl_context=ssl.create_default_context(), timeout=timeout)


def _xoauth2(user, token):
    # SASL XOAUTH2 串格式：learn.microsoft.com "Authenticate an IMAP ... using OAuth"
    return ("user=%s\x01auth=Bearer %s\x01\x01" % (user, token)).encode()


def connect_imap(user, token, endpoint=None):
    """按 143 STARTTLS -> 993 SSL 的顺序建连并 XOAUTH2 认证。
    endpoint 仅测试注入用：{"host","port","mode":"plain"}（限 127.0.0.1 stub）。
    返回已认证的 AuditIMAP4 实例。"""
    ep = endpoint or {}
    host = ep.get("host", config.MAIL["host"])
    os.makedirs(config.IMAP_AUDIT_DIR, exist_ok=True)
    tag = "-selftest" if ep else ""
    # P-3-5（v0.4 修）：文件名带毫秒，同秒多次建连不再合流到同一文件
    now = datetime.now()
    audit_path = os.path.join(config.IMAP_AUDIT_DIR, "imap_session-%s-%03d%s.log"
                              % (now.strftime("%Y%m%d-%H%M%S"), now.microsecond // 1000, tag))

    if ep.get("mode") == "plain":  # 仅本机 stub 测试：不加密（无凭据泄露面）
        if host not in ("127.0.0.1", "localhost"):
            raise ReadOnlyViolation("明文模式仅限本机回环 stub 测试")
        M = AuditIMAP4(host, ep["port"], audit_path, note="本机回环 stub 测试，明文")
    else:
        try:
            M = AuditIMAP4(host, ep.get("port", config.MAIL["port"]), audit_path)
            M.starttls(ssl.create_default_context())
            M._audit("#", "STARTTLS 完成，链路已加密")
        except (imaplib.IMAP4.error, OSError) as e:
            log.warning("143 STARTTLS 失败（%s），退回 993 SSL", e)
            M = AuditIMAP4_SSL(host, config.MAIL["ssl_port"], audit_path)
    M.authenticate("XOAUTH2", lambda x: _xoauth2(user, token))
    M._audit("#", "XOAUTH2 认证成功（账户 %s）" % user)
    return M


# ---------- 邮件解析（判定输入构造；附件只记名不取内容） ----------

def _dec_header(raw):
    if not raw:
        return ""
    try:
        s = " ".join(
            (b.decode(enc or "utf-8", "replace") if isinstance(b, bytes) else b)
            for b, enc in email.header.decode_header(raw))
    except Exception:
        s = str(raw)
    return " ".join(s.split())     # 折行头部（RFC2822 folding）规范化为单行


def _html_to_text(s):
    return " ".join(BeautifulSoup(s, "html.parser").get_text(" ", strip=True).split())


def parse_message(raw_bytes):
    """截断抓取的原始邮件 -> {message_id,subject,sender,date_iso,body,attachments}。
    正文取 text/plain（缺则 text/html 去标签）；attachment 部分跳过只记文件名。"""
    msg = email.message_from_bytes(raw_bytes)
    plain, html_txt, atts = [], [], []
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        disp = str(part.get("Content-Disposition") or "").lower()
        if "attachment" in disp:
            atts.append(_dec_header(part.get_filename()) or "(未命名附件)")
            continue
        try:
            payload = part.get_payload(decode=True)
        except Exception:
            payload = None
        if payload is None:
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            text = payload.decode(charset, "replace")
        except LookupError:
            text = payload.decode("utf-8", "replace")
        if part.get_content_type() == "text/plain":
            plain.append(text)
        elif part.get_content_type() == "text/html":
            html_txt.append(_html_to_text(text))
    body = "\n".join(plain).strip() or "\n".join(html_txt).strip()
    date_hdr = msg.get("Date", "")
    try:
        date_iso = email.utils.parsedate_to_datetime(date_hdr).isoformat(timespec="seconds")
    except Exception:
        date_iso = date_hdr
    return {
        "message_id": (msg.get("Message-ID") or "").strip(),
        "subject": _dec_header(msg.get("Subject")),
        "sender": _dec_header(msg.get("From")),
        "date_iso": date_iso,
        "body": body,
        "attachments": atts,
    }


def build_excerpt(folder, parsed):
    """发 LLM 的判定输入（存档可回溯）。仅必要片段：发件人/主题/日期/正文截断；
    附件只报文件名，绝不含附件内容。"""
    lines = [
        "Folder: %s" % folder,
        "From: %s" % parsed["sender"],
        "Subject: %s" % parsed["subject"],
        "Date: %s" % parsed["date_iso"],
    ]
    if parsed["attachments"]:
        lines.append("[附件 %d 个已忽略，仅记文件名: %s]"
                     % (len(parsed["attachments"]), ", ".join(parsed["attachments"])[:200]))
    lines.append("")
    lines.append(parsed["body"][:config.MAIL["body_max_chars"]])
    return "\n".join(lines)


# ---------- P-2-4（v0.4）：垃圾箱真名探测（LIST 只读命令，老板拍板放行） ----------

def _imap_utf7_decode(name):
    """IMAP modified UTF-7（RFC 3501 §5.1.3）-> 可读字符串（仅日志/摘要展示用；
    协议侧一律用服务器返回的原始名）。解不动就原样返回，不瞎猜。"""
    try:
        out, i = [], 0
        while i < len(name):
            if name[i] == "&":
                j = name.index("-", i)
                seg = name[i + 1:j]
                if not seg:
                    out.append("&")
                else:
                    b64 = seg.replace(",", "/")
                    b64 += "=" * (-len(b64) % 4)
                    import base64
                    out.append(base64.b64decode(b64).decode("utf-16-be"))
                i = j + 1
            else:
                out.append(name[i])
                i += 1
        return "".join(out)
    except Exception:
        return name


def list_folders(M):
    """LIST "" "*" -> [(flags_upper, raw_name)]。只列名录，不读邮件不改状态。"""
    typ, data = M.list('""', '"*"')
    out = []
    if typ != "OK":
        return out
    for item in data or []:
        if isinstance(item, tuple):          # literal 形式的名字
            item = item[0] + b" " + item[1]
        if not item:
            continue
        line = item.decode("utf-8", "replace") if isinstance(item, bytes) else str(item)
        m = re.match(r'^\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.*)$', line)
        if not m:
            continue
        raw = m.group("name").strip()
        if raw.startswith('"') and raw.endswith('"'):
            raw = raw[1:-1]
        out.append((m.group("flags").upper(), raw))
    return out


def resolve_junk_candidates(M, group):
    """对 special_use 组：LIST 探测真实文件夹名，返回按优先级排好的候选名列表。
    优先级：① LIST 返回里带 \\Junk 属性的（RFC 6154 SPECIAL-USE，最权威）；
    ② LIST 名录中与候选名（含 UTF-7 解码后）大小写不敏感相符的真实名；
    ③ 原候选名 EXAMINE 试探兜底（v0.2 老路径）。"""
    su = (group.get("special_use") or "").upper()
    names = list(group.get("names") or [])
    try:
        listing = list_folders(M)
    except Exception as e:
        log.warning("LIST 探测失败（退回候选名试探）：%s", e)
        return names
    M._audit("#", "LIST 探测：服务器共 %d 个文件夹（P-2-4 垃圾箱真名探测）" % len(listing))
    resolved = []
    for flags, raw in listing:
        if su and su in flags:
            log.info("LIST 探明垃圾箱（\\Junk 属性）：%s（显示名 %s）",
                     raw, _imap_utf7_decode(raw))
            resolved.append(raw)
    if not resolved:
        lower_names = {n.lower() for n in names}
        for _flags, raw in listing:
            if raw.lower() in lower_names or _imap_utf7_decode(raw).lower() in lower_names:
                resolved.append(raw)
    return resolved + [n for n in names if n not in resolved]


# ---------- 扫描主流程 ----------

def _imap_since(days):
    d = datetime.now() - timedelta(days=days)
    return "%d-%s-%d" % (d.day, MONTHS[d.month - 1], d.year)


def _fetch_one(M, uid):
    """UID FETCH 单封（PEEK 部分抓取）。返回 (raw_bytes, flags_str, internaldate) 或 None。"""
    typ, dat = M.uid("FETCH", str(uid),
                     "(UID FLAGS INTERNALDATE RFC822.SIZE BODY.PEEK[]<0.%d>)"
                     % config.MAIL["fetch_max_bytes"])
    if typ != "OK":
        return None
    raw, meta = None, b""
    for item in dat:
        if isinstance(item, tuple) and len(item) >= 2:
            meta, raw = item[0], item[1]
    if raw is None:
        return None
    m = re.search(rb"FLAGS \(([^)]*)\)", meta)
    flags = m.group(1).decode("ascii", "replace") if m else ""
    m = re.search(rb'INTERNALDATE "([^"]+)"', meta)
    idate = m.group(1).decode("ascii", "replace") if m else ""
    return raw, flags, idate


def _save_raw(folder, uidvalidity, uid, raw):
    os.makedirs(config.MAIL_RAW_DIR, exist_ok=True)
    os.chmod(config.MAIL_RAW_DIR, 0o700)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", folder)
    path = os.path.join(config.MAIL_RAW_DIR, "%s-v%s-u%d.eml" % (slug, uidvalidity, uid))
    with open(path, "wb") as f:
        f.write(raw)
    os.chmod(path, 0o600)
    return path


# ---------- P-1-3：FETCH 失败重试队列（基线只推进到最后一个连续成功位） ----------
# v0.2 验收发现：中段 UID FETCH 瞬时失败会被后续成功 UID 推进 last_uid 越过，
# 该邮件永久漏采且无从察觉。修法：失败 UID 记 mail_fetch_retry；本轮基线停在
# 最后一个连续成功位（失败 UID 之前），下轮 SEARCH 自然从失败 UID 重试；
# 连续 fetch_max_attempts 次失败才放弃（gave_up 留档可审计，绝不静默丢）。

def _retry_note_failure(conn, folder, uidvalidity, uid):
    """记一次 FETCH 失败，返回累计失败次数。"""
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO mail_fetch_retry(folder,uidvalidity,uid,attempts,first_failed_at,"
        "last_attempt_at,status) VALUES(?,?,?,0,?,?,'open') "
        "ON CONFLICT(folder,uidvalidity,uid) DO NOTHING",
        (folder, uidvalidity, uid, now, now))
    conn.execute(
        "UPDATE mail_fetch_retry SET attempts=attempts+1, last_attempt_at=?, status='open' "
        "WHERE folder=? AND uidvalidity=? AND uid=?", (now, folder, uidvalidity, uid))
    conn.commit()
    return conn.execute(
        "SELECT attempts FROM mail_fetch_retry WHERE folder=? AND uidvalidity=? AND uid=?",
        (folder, uidvalidity, uid)).fetchone()["attempts"]


def _retry_mark(conn, folder, uidvalidity, uid, status):
    conn.execute(
        "UPDATE mail_fetch_retry SET status=?, last_attempt_at=? "
        "WHERE folder=? AND uidvalidity=? AND uid=? AND status IN ('open','gave_up')",
        (status, datetime.now().isoformat(timespec="seconds"), folder, uidvalidity, uid))
    conn.commit()


def _write_state(conn, folder, uidvalidity, last_uid):
    conn.execute(
        "INSERT OR REPLACE INTO mail_state(folder,uidvalidity,last_uid,updated_at) "
        "VALUES(?,?,?,?)",
        (folder, uidvalidity, last_uid, datetime.now().isoformat(timespec="seconds")))
    conn.commit()


def _judge_and_update(conn, row_id, excerpt, parsed, judge_fn):
    """判定一封已入库邮件；失败保持 pending 下轮再判（不瞎填、不中断）。"""
    try:
        d = judge_fn(parsed["sender"], parsed["subject"], parsed["date_iso"], excerpt)
    except Exception as e:
        log.error("邮件判定失败（保持 pending 下轮重判）: %s", e)
        return False
    conn.execute(
        "UPDATE mail_messages SET judge_status='done', is_opportunity=?, kind=?, "
        "professor_or_org=?, deadline=?, llm_model=?, judged_at=? WHERE id=?",
        (1 if d.get("is_opportunity") else 0, d.get("kind"), d.get("professor_or_org"),
         d.get("deadline"), config.LLM_MODEL if judge.backend() == "api" else "claude-cli/haiku",
         datetime.now().isoformat(timespec="seconds"), row_id))
    conn.commit()
    return True


def rejudge_pending(conn, judge_fn=None, limit=20):
    """重判历史 pending（判定输入已存档，无需再连 IMAP）。返回补判成功数。"""
    judge_fn = judge_fn or judge.judge_email
    n = 0
    for r in conn.execute("SELECT id, folder, excerpt, sender, subject, message_date "
                          "FROM mail_messages WHERE judge_status='pending' LIMIT ?", (limit,)):
        parsed = {"sender": r["sender"], "subject": r["subject"], "date_iso": r["message_date"]}
        if _judge_and_update(conn, r["id"], r["excerpt"], parsed, judge_fn):
            n += 1
    return n


def scan(conn, creds=None, endpoint=None, judge_fn=None, folders=None,
         max_per_run=None, first_run_days=None):
    """只读增量扫描主入口。creds=(username, token)；不传则走 mailauth 静默取。
    返回 summary dict；无 token 时返回 {"skipped": 原因}（优雅拒绝，不崩溃）。"""
    judge_fn = judge_fn or judge.judge_email
    if creds is None:
        creds = mailauth.get_token()
        if creds is None:
            return {"skipped": "邮箱通道未接入：先跑 .venv/bin/python radar.py mail-auth"}
    user, token = creds
    folders = folders if folders is not None else config.MAIL["folders"]
    max_per_run = max_per_run or config.MAIL["max_per_run"]
    first_run_days = first_run_days or config.MAIL["first_run_days"]

    summary = {"folders": {}, "scanned": 0, "new": 0, "opportunities": 0, "pending": 0}
    M = connect_imap(user, token, endpoint=endpoint)
    summary["audit_log"] = M._audit_path
    budget = max_per_run
    try:
        for group in folders:
            # 组格式兼容：str / list（v0.2 老口径）/ dict（v0.4：special_use 走 LIST 探测）
            if isinstance(group, str):
                group = {"names": [group]}
            elif isinstance(group, (list, tuple)):
                group = {"names": list(group)}
            if group.get("special_use"):
                cand = resolve_junk_candidates(M, group)     # P-2-4：LIST 探明真名
            else:
                cand = list(group.get("names") or [])
            folder = None
            for name in cand:
                try:
                    typ, _ = M.select('"%s"' % name, readonly=True)  # EXAMINE，服务端只读
                except imaplib.IMAP4.error:
                    typ = "NO"
                if typ == "OK":
                    folder = name
                    break
            if group.get("special_use"):        # P-2-4：通道状态入库，digest 醒目提示
                conn.execute(
                    "INSERT OR REPLACE INTO mail_channel(key,value,updated_at) VALUES(?,?,?)",
                    ("junk_folder", ("ok:%s" % folder) if folder else "missing",
                     datetime.now().isoformat(timespec="seconds")))
                conn.commit()
            if folder is None:
                log.warning("文件夹不存在，跳过: %s", "/".join(cand))
                summary["folders"]["/".join(cand)] = "不存在，跳过"
                continue

            uv_dat = M.response("UIDVALIDITY")[1]
            uidvalidity = int(uv_dat[0]) if uv_dat and uv_dat[0] else 0
            typ, unseen_dat = M.uid("SEARCH", None, "UNSEEN")
            unseen_before = len(unseen_dat[0].split()) if typ == "OK" and unseen_dat[0] else 0
            M._audit("#", "EXAMINE %s: UIDVALIDITY=%d UNSEEN=%d（只读证据锚点）"
                     % (folder, uidvalidity, unseen_before))

            st = conn.execute("SELECT * FROM mail_state WHERE folder=?", (folder,)).fetchone()
            last_uid = 0
            if st:
                if st["uidvalidity"] != uidvalidity:
                    log.warning("%s UIDVALIDITY 变化（%s->%s），重置增量基线",
                                folder, st["uidvalidity"], uidvalidity)
                else:
                    last_uid = st["last_uid"]

            if last_uid == 0:
                typ, dat = M.uid("SEARCH", None, "SINCE", _imap_since(first_run_days))
            else:
                typ, dat = M.uid("SEARCH", None, "UID", "%d:*" % (last_uid + 1))
            uids = sorted(int(x) for x in (dat[0].split() if typ == "OK" and dat[0] else []))
            uids = [u for u in uids if u > last_uid]
            n_total = len(uids)
            uids = uids[:budget]
            log.info("%s: 新邮件 %d 封（本轮处理 %d，判定预算余 %d）",
                     folder, n_total, len(uids), budget)

            n_new = n_opp = n_fail = 0
            advance = last_uid          # P-1-3：基线只推进到最后一个连续成功位
            blocked = False             # 出现未放弃的失败 UID 后，基线停止推进
            for uid in uids:
                got = _fetch_one(M, uid)
                if got is None:
                    n_fail += 1
                    attempts = _retry_note_failure(conn, folder, uidvalidity, uid)
                    if attempts >= config.MAIL["fetch_max_attempts"]:
                        _retry_mark(conn, folder, uidvalidity, uid, "gave_up")
                        log.error("%s UID %d FETCH 连续 %d 轮失败，放弃并越过"
                                  "（mail_fetch_retry 留档 gave_up，可人工回查该封）",
                                  folder, uid, attempts)
                        if not blocked:          # 放弃的 UID 不再阻塞基线
                            advance = uid
                            _write_state(conn, folder, uidvalidity, advance)
                    else:
                        blocked = True
                        log.warning("%s UID %d FETCH 失败（第 %d/%d 轮），基线停在 %d，"
                                    "下轮从该 UID 重试", folder, uid, attempts,
                                    config.MAIL["fetch_max_attempts"], advance)
                    continue
                raw, flags, _idate = got
                _retry_mark(conn, folder, uidvalidity, uid, "recovered")  # 曾失败则标回收
                if "\\Seen" not in flags:
                    M._audit("#", "UID %d 抓取前未读（FLAGS 无 \\Seen）——PEEK 不改动" % uid)
                parsed = parse_message(raw)
                raw_path = _save_raw(folder, uidvalidity, uid, raw)
                excerpt = build_excerpt(folder, parsed)
                dup = parsed["message_id"] and conn.execute(
                    "SELECT 1 FROM mail_messages WHERE message_id=? AND judge_status='done'",
                    (parsed["message_id"],)).fetchone()
                cur = conn.execute(
                    "INSERT OR IGNORE INTO mail_messages(folder,uid,uidvalidity,message_id,"
                    "subject,sender,message_date,fetched_at,raw_path,excerpt,judge_status,source) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,'email')",
                    (folder, uid, uidvalidity, parsed["message_id"], parsed["subject"],
                     parsed["sender"], parsed["date_iso"],
                     datetime.now().isoformat(timespec="seconds"), raw_path, excerpt,
                     "dup" if dup else "pending"))
                if not blocked:
                    advance = uid
                    _write_state(conn, folder, uidvalidity, advance)
                conn.commit()
                if cur.rowcount == 0:      # (folder,uidvalidity,uid) 已入库过（重试重扫路径）
                    continue
                n_new += 1
                budget -= 1
                if dup:
                    log.info("%s UID %d 与已判邮件同 Message-ID，跳过重复判定", folder, uid)
                    continue
                row_id = conn.execute("SELECT id FROM mail_messages WHERE folder=? AND "
                                      "uidvalidity=? AND uid=?",
                                      (folder, uidvalidity, uid)).fetchone()["id"]
                if _judge_and_update(conn, row_id, excerpt, parsed, judge_fn):
                    r = conn.execute("SELECT is_opportunity FROM mail_messages WHERE id=?",
                                     (row_id,)).fetchone()
                    if r["is_opportunity"]:
                        n_opp += 1
                        log.info("✉️ 机会邮件: %s（%s）", parsed["subject"][:60], parsed["sender"][:40])
            # 基线已越过、且本轮 SEARCH 不再返回的 open 重试 UID（如已被用户删除/搬走）
            # -> 标 vanished 留档，避免僵尸 open 行
            conn.execute(
                "UPDATE mail_fetch_retry SET status='vanished' WHERE folder=? AND "
                "uidvalidity=? AND status='open' AND uid<=?", (folder, uidvalidity, advance))
            conn.commit()
            summary["folders"][folder] = {"total_new": n_total, "processed": len(uids),
                                          "ingested": n_new, "opportunities": n_opp,
                                          "fetch_failed": n_fail,
                                          "unseen_at_scan": unseen_before}
            summary["scanned"] += len(uids)
            summary["new"] += n_new
            summary["opportunities"] += n_opp
            if budget <= 0:
                log.info("本轮判定预算用尽（%d），其余下轮续扫", max_per_run)
                break
    finally:
        try:
            M.logout()
        except Exception:
            pass
        M._audit_close()
    summary["pending"] = conn.execute(
        "SELECT COUNT(*) c FROM mail_messages WHERE judge_status='pending'").fetchone()["c"]
    summary["retry_open"] = conn.execute(
        "SELECT COUNT(*) c FROM mail_fetch_retry WHERE status='open'").fetchone()["c"]
    return summary
