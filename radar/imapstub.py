# -*- coding: utf-8 -*-
"""本机回环 IMAP stub 服务器——仅供 selftest-imap 用（验收 b/c 的协议层证据）。

目的：不碰真实邮箱就能证明 mail-scan 全程只读——
- 服务器逐条记录收到的每个客户端命令（server_commands，A6 取证）；
- 维护每封邮件的 FLAGS；按 IMAP 语义：EXAMINE 会话 + BODY.PEEK 不改任何状态，
  若客户端发了裸 BODY[]（非 PEEK）则置 \\Seen、发 STORE 则改 FLAGS——
  这样"未读状态不变"的断言是真检验，不是摆设；
- 白名单外的写命令（STORE/APPEND/EXPUNGE/...）会被记录并回 NO（violations 列表）。

只实现 mail-scan 用到的最小 IMAP 子集；生产代码 0 依赖本模块。
"""
import re
import socket
import socketserver
import threading

WRITE_COMMANDS = {"STORE", "APPEND", "EXPUNGE", "DELETE", "CREATE", "RENAME",
                  "COPY", "MOVE", "SETACL", "SETQUOTA", "SUBSCRIBE", "UNSUBSCRIBE", "SELECT"}


class StubMailbox(object):
    """跨连接共享的邮箱状态。folders: {name: {"uidvalidity": int, "messages": {uid: {...}}}}"""

    def __init__(self):
        self.folders = {}
        self.server_commands = []      # 每条收到的命令行（原文）
        self.violations = []           # 收到的写命令 / 非 PEEK fetch
        # P-1-3 回归测试用：{uid: 剩余失败次数}——FETCH 该 UID 回 NO（模拟 M365
        # 瞬时限流/超时），次数耗尽后恢复正常。0 生产依赖。
        self.fail_uids = {}
        self.lock = threading.Lock()

    def add_folder(self, name, uidvalidity, attrs=None):
        """attrs：LIST 返回的属性（如 ["\\Junk"]，v0.4 P-2-4 探测测试用）。"""
        self.folders[name] = {"uidvalidity": uidvalidity, "messages": {},
                              "attrs": list(attrs or [])}

    def add_message(self, folder, uid, raw_bytes, flags=None):
        self.folders[folder]["messages"][uid] = {
            "raw": raw_bytes, "flags": set(flags or [])}

    def flags_snapshot(self):
        return {(f, uid): sorted(m["flags"])
                for f, d in self.folders.items() for uid, m in d["messages"].items()}


class _Handler(socketserver.StreamRequestHandler):

    def _send(self, line):
        self.wfile.write((line + "\r\n").encode())

    def handle(self):
        box = self.server.mailbox
        self._send("* OK [CAPABILITY IMAP4rev1 AUTH=XOAUTH2] stub ready")
        selected = None
        while True:
            try:
                raw = self.rfile.readline()
            except (ConnectionError, socket.error):
                return
            if not raw:
                return
            line = raw.rstrip(b"\r\n").decode("utf-8", "replace")
            with box.lock:
                box.server_commands.append(line)
            parts = line.split(" ", 2)
            if len(parts) < 2:      # AUTHENTICATE 的 base64 续行等无 tag 行
                continue
            tag, cmd = parts[0], parts[1].upper()
            rest = parts[2] if len(parts) > 2 else ""

            if cmd == "CAPABILITY":
                self._send("* CAPABILITY IMAP4rev1 AUTH=XOAUTH2")
                self._send("%s OK CAPABILITY completed" % tag)
            elif cmd == "AUTHENTICATE":
                self._send("+ ")
                blob = self.rfile.readline().rstrip(b"\r\n")   # 凭据续行：不存内容
                with box.lock:
                    box.server_commands.append("[AUTH 续行 %d 字节]" % len(blob))
                self._send("%s OK AUTHENTICATE completed" % tag)
            elif cmd == "EXAMINE":
                name = rest.strip().strip('"')
                if name not in box.folders:
                    self._send("%s NO no such mailbox" % tag)
                    continue
                f = box.folders[name]
                selected = name
                self._send("* %d EXISTS" % len(f["messages"]))
                self._send("* OK [UIDVALIDITY %d] UIDs valid" % f["uidvalidity"])
                self._send("* FLAGS (\\Seen \\Answered \\Flagged)")
                self._send("%s OK [READ-ONLY] EXAMINE completed" % tag)
            elif cmd == "LIST":       # v0.4 P-2-4：只读名录命令（含 SPECIAL-USE 属性）
                for name, f in box.folders.items():
                    attrs = " ".join(["\\HasNoChildren"] + f.get("attrs", []))
                    self._send('* LIST (%s) "/" "%s"' % (attrs, name))
                self._send("%s OK LIST completed" % tag)
            elif cmd == "UID":
                self._uid(tag, rest, box, selected)
            elif cmd == "LOGOUT":
                self._send("* BYE stub logging out")
                self._send("%s OK LOGOUT completed" % tag)
                return
            elif cmd in WRITE_COMMANDS:
                with box.lock:
                    box.violations.append(line)
                if cmd == "STORE" and selected:      # 真实语义：STORE 会改 FLAGS
                    m = re.match(r"(\d+)\s+\+?FLAGS\S*\s+\(([^)]*)\)", rest, re.I)
                    if m:
                        uid = int(m.group(1))
                        msgs = box.folders[selected]["messages"]
                        if uid in msgs:
                            msgs[uid]["flags"].update(m.group(2).split())
                self._send("%s NO write command refused by stub (violation recorded)" % tag)
            else:
                self._send("%s BAD unknown command" % tag)

    def _uid(self, tag, rest, box, selected):
        if selected is None:
            self._send("%s NO no mailbox selected" % tag)
            return
        msgs = box.folders[selected]["messages"]
        m = re.match(r"(SEARCH|FETCH)\s+(.*)", rest, re.I | re.S)
        if not m:
            with box.lock:
                box.violations.append("UID " + rest)
            self._send("%s NO unsupported uid subcommand" % tag)
            return
        sub, arg = m.group(1).upper(), m.group(2)
        if sub == "SEARCH":
            uids = sorted(msgs)
            um = re.search(r"UID\s+(\d+):(\d+|\*)", arg, re.I)
            if um:
                lo = int(um.group(1))
                hi = max(uids) if um.group(2) == "*" else int(um.group(2))
                if lo > hi:      # IMAP 语义：n:* 且 n>max 时仍含最高 UID
                    lo, hi = hi, lo
                uids = [u for u in uids if lo <= u <= hi]
            elif re.search(r"\bUNSEEN\b", arg, re.I):
                uids = [u for u in uids if "\\Seen" not in msgs[u]["flags"]]
            # SINCE：stub 邮件都算窗口内，全量返回
            self._send("* SEARCH %s" % " ".join(str(u) for u in uids))
            self._send("%s OK UID SEARCH completed" % tag)
        else:  # FETCH
            fm = re.match(r"(\d+)\s+\((.*)\)\s*$", arg, re.S)
            if not fm:
                self._send("%s BAD fetch syntax" % tag)
                return
            uid, parts = int(fm.group(1)), fm.group(2)
            with box.lock:
                remain = box.fail_uids.get(uid, 0)
                if remain > 0:
                    box.fail_uids[uid] = remain - 1
                    fail = True
                else:
                    fail = False
            if fail:      # P-1-3 注入：瞬时失败，回 NO（客户端 typ != OK）
                self._send("%s NO [UNAVAILABLE] UID FETCH transient failure (stub injected)" % tag)
                return
            peek = "BODY.PEEK[" in parts.upper()
            if "BODY[" in parts.upper().replace("BODY.PEEK[", ""):
                with box.lock:
                    box.violations.append("非 PEEK FETCH: " + parts)
                if uid in msgs:      # 真实语义：非 PEEK 抓取会置已读
                    msgs[uid]["flags"].add("\\Seen")
            if uid not in msgs:
                self._send("%s OK UID FETCH completed (no match)" % tag)
                return
            msg = msgs[uid]
            body = msg["raw"]
            pm = re.search(r"<0\.(\d+)>", parts)
            if pm:
                body = body[:int(pm.group(1))]
            seq = sorted(msgs).index(uid) + 1
            meta = ('* %d FETCH (UID %d FLAGS (%s) INTERNALDATE "19-Jul-2026 08:00:00 +0000" '
                    'RFC822.SIZE %d BODY[]<0> {%d}'
                    % (seq, uid, " ".join(sorted(msg["flags"])), len(msg["raw"]), len(body)))
            self.wfile.write(meta.encode() + b"\r\n" + body + b")\r\n")
            self._send("%s OK UID FETCH completed" % tag)


class StubServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, mailbox):
        socketserver.ThreadingTCPServer.__init__(self, ("127.0.0.1", 0), _Handler)
        self.mailbox = mailbox

    @property
    def port(self):
        return self.server_address[1]


def start(mailbox):
    """启动 stub，返回 (server, port)。用后 server.shutdown()。"""
    srv = StubServer(mailbox)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, srv.port
