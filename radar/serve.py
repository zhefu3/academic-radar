# -*- coding: utf-8 -*-
"""v0.7 回访升级：本地 web 服务，把散在 CLI 里的功能整合成一个 localhost 网站。

`radar.py serve` 起一个 **只绑 127.0.0.1** 的本地服务（默认端口 8787），统一四个
视图入口：
  /            今日 Dashboard——最近一次已跑的 digest 渲染成网页（方向精选置顶、
               匹配分档位徽章 A/B/C、六分区），顶部导航切换视图。
  /browse      名录浏览器（复用 v0.6 webgen 的 640 教授只读页，系筛/方向搜/⭐/画像卡）。
  /board       申请看板——因为现在有服务端，状态改为**点击按钮直接经服务端写
               tracking 表**（POST /api/track，本机自身），改完即时刷新（相对 v0.6
               的核心升级；v0.6 静态页只能复制 CLI 命令）。
  /brief       简报视图——输入教授名，服务端调用现有 brief 逻辑生成并展示；论文补抓
               走既有 7 天缓存优先，页面给"生成中"反馈。

安全底线（A6 会严格审）：
- **服务器只绑 127.0.0.1**（HOST 常量硬编码，绝不接受 0.0.0.0 / 对外覆盖）；仅本机
  可访问。额外两道防线：拒绝非回环 client 地址；校验 Host 头（防 DNS 重绑攻击）。
- serve 本身**不触发** run / 邮箱扫描 / 网页抓取 / NSF 整扫。Dashboard 读的是最近一次
  已跑的库数据（digests/*.md）。唯一例外是简报视图的 brief——它复用既有 7 天缓存，
  仅缓存过期时才按既有合规上限补抓 OpenAlex（属 v0.4 既批准行为）。
- 采集/邮箱/判定/调度逻辑一律不改；网站只是现有库数据的展示 + 交互层。**唯一写入是
  tracking 表**（看板状态，本地自用标记，非对外动作）——走 webgen.set_status，白名单
  状态值 + 参数化查询 + 条目存在性校验。
- 不外发消息、不代写套磁（E-2 否决线）；简报视图 0 邮件草稿（brief.generate 本身即
  只聚合不写邮件）。
"""
import glob
import html
import json
import logging
import os
import re
import webbrowser
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

from . import config, db
from . import brief as brief_mod
from . import webgen

log = logging.getLogger("serve")

# 只绑回环地址——硬编码常量，绝不对外监听。端口可配（config.SERVE['port'] 或 --port）。
HOST = "127.0.0.1"
_LOOPBACK = {"127.0.0.1", "::1"}
_ALLOWED_HOSTNAMES = {"127.0.0.1", "localhost", "::1", "[::1]", ""}
_MAX_BODY = 64 * 1024   # POST 体上限，防滥用

NAV = [("/", "🏠 今日 Dashboard"), ("/browse", "🔭 名录浏览器"),
       ("/board", "📋 申请看板"), ("/brief", "📄 教授简报")]


# ---------------------------------------------------------------- 导航条注入

_NAV_CSS = """
.nav{position:sticky;top:0;z-index:40;display:flex;flex-wrap:wrap;gap:6px;align-items:center;
  background:var(--panel);border:1px solid var(--line);border-radius:11px;padding:8px 10px;
  margin-bottom:16px;box-shadow:var(--shadow)}
.nav .brand{font-weight:680;font-size:13.5px;margin-right:6px}
.nav a{padding:6px 11px;border-radius:8px;color:var(--ink);font-size:13px;white-space:nowrap;
  border:1px solid transparent}
.nav a:hover{background:var(--chip);text-decoration:none}
.nav a.on{background:var(--accent);color:#fff}
.nav .safe{margin-left:auto;color:var(--muted);font-size:11px}
"""


def _nav_html(active):
    links = "".join(
        '<a href="%s"%s>%s</a>' % (p, ' class="on"' if p == active else "", html.escape(t))
        for p, t in NAV)
    return ('<nav class="nav"><span class="brand">🛰️ 学术机会雷达</span>%s'
            '<span class="safe">本地服务 · 仅 127.0.0.1</span></nav>' % links)


def _inject_nav(page_html, active):
    """把导航条与其 CSS 注入 webgen 生成的完整 HTML 文档（不动其内容与行为）。"""
    page_html = page_html.replace("</style>", _NAV_CSS + "</style>", 1)
    page_html = page_html.replace('<div class="wrap">',
                                  '<div class="wrap">\n' + _nav_html(active), 1)
    return page_html


# ---------------------------------------------------------------- Markdown → HTML
# 只针对 digest 已知的构造（标题 / 两级列表 / 粗体 / 裸链接 / 分数徽章 / details 折叠），
# 非通用 Markdown 解析器。所有文本走 html.escape，仅我方生成器发出的 <details>/<summary>
# 整行做透传。

_URL_RE = re.compile(r"(https?://[^\s|｜()（）]+)")
_BADGE_RE = re.compile(r"\[(A|B|C) (\d+)\]")


def _inline(s):
    s = html.escape(s)
    s = _URL_RE.sub(
        lambda m: '<a href="%s" target="_blank" rel="noopener noreferrer">%s</a>'
                  % (m.group(1), m.group(1)), s)
    s = _BADGE_RE.sub(
        lambda m: '<span class="badge t%s">%s %s</span>' % (m.group(1), m.group(1), m.group(2)), s)
    s = s.replace("[未评分]", '<span class="badge tN">未评分</span>')
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    return s


def md_to_html(md):
    out = []
    state = {"ul": False, "top_li": False, "sub": False}

    def close_sub():
        if state["sub"]:
            out.append("</ul>")
            state["sub"] = False

    def close_top_li():
        if state["top_li"]:
            out.append("</li>")
            state["top_li"] = False

    def close_list():
        close_sub()
        close_top_li()
        if state["ul"]:
            out.append("</ul>")
            state["ul"] = False

    for raw in md.split("\n"):
        line = raw.rstrip()
        st = line.strip()
        if not st:
            close_list()
            continue
        if st in ("<details>", "</details>") or st.startswith("<summary>"):
            close_list()
            out.append(st)
            continue
        if st == "---":
            close_list()
            out.append("<hr>")
            continue
        if line.startswith("### "):
            close_list()
            out.append("<h3>%s</h3>" % _inline(line[4:]))
            continue
        if line.startswith("## "):
            close_list()
            out.append("<h2>%s</h2>" % _inline(line[3:]))
            continue
        if line.startswith("# "):
            close_list()
            out.append("<h1>%s</h1>" % _inline(line[2:]))
            continue
        if line.startswith("> "):
            close_list()
            out.append("<blockquote>%s</blockquote>" % _inline(line[2:]))
            continue
        if raw.startswith("- "):
            close_sub()
            close_top_li()
            if not state["ul"]:
                out.append('<ul class="dlist">')
                state["ul"] = True
            out.append("<li>%s" % _inline(line[2:]))
            state["top_li"] = True
            continue
        m_sub = re.match(r"^\s+- (.*)$", raw)
        if m_sub and state["top_li"]:
            if not state["sub"]:
                out.append('<ul class="sub">')
                state["sub"] = True
            out.append("<li>%s</li>" % _inline(m_sub.group(1)))
            continue
        close_list()
        out.append("<p>%s</p>" % _inline(line))
    close_list()
    return "\n".join(out)


# ---------------------------------------------------------------- Dashboard 视图

_DASH_CSS = """
.digest h1{font-size:20px;margin:6px 0 10px}
.digest h2{font-size:16px;margin:26px 0 8px;padding-bottom:6px;border-bottom:1px solid var(--line)}
.digest h3{font-size:13.5px;margin:16px 0 6px;color:var(--accent)}
.digest .dlist{list-style:none;padding:0;margin:0}
.digest .dlist>li{background:var(--panel);border:1px solid var(--line);border-radius:11px;
  padding:11px 14px;margin:9px 0;box-shadow:var(--shadow);line-height:1.55}
.digest .sub{list-style:none;padding:6px 0 0 2px;margin:6px 0 0}
.digest .sub>li{color:var(--muted);font-size:12.8px;padding:2px 0 2px 14px;position:relative}
.digest .sub>li:before{content:"·";position:absolute;left:2px;color:var(--muted)}
.digest blockquote{border-left:3px solid var(--line);margin:8px 0;padding:4px 12px;
  color:var(--muted);font-size:13px}
.digest code{background:var(--chip);border:1px solid var(--line);border-radius:5px;padding:1px 5px;
  font-size:12px;font-family:ui-monospace,Menlo,monospace}
.digest details{background:var(--panel);border:1px dashed var(--line);border-radius:10px;
  padding:6px 12px;margin:10px 0}
.digest summary{cursor:pointer;color:var(--muted);font-size:13px;padding:4px 0}
.digest hr{border:none;border-top:1px solid var(--line);margin:18px 0}
.banner{background:var(--accent-soft);border:1px solid var(--line);border-radius:10px;
  padding:10px 14px;margin:0 0 14px;font-size:12.5px;color:var(--ink);line-height:1.6}
"""


def _latest_digest():
    files = sorted(glob.glob(os.path.join(config.DIGEST_DIR, "*.md")))
    return files[-1] if files else None


def _dashboard_page():
    path = _latest_digest()
    if not path:
        body = ('<div class="banner">暂无 digest。请先在终端跑一次 '
                '<code>.venv/bin/python radar.py run</code>（或 <code>digest</code>），'
                'serve 本身不触发采集。</div>')
    else:
        md = open(path, encoding="utf-8").read()
        gen = ""
        m = re.search(r"生成时间：([0-9T:\-]+)", md)
        if m:
            gen = m.group(1)
        ds = os.path.splitext(os.path.basename(path))[0]
        banner = ('<div class="banner">📅 展示 <strong>%s</strong> 的 digest'
                  '%s ｜ 这是<strong>最近一次已跑</strong>的库数据快照；'
                  '本地服务只做展示，<strong>不触发</strong>采集 / 邮箱扫描 / 网页抓取。'
                  '刷新数据请在终端跑 <code>radar.py run</code>。</div>'
                  % (html.escape(ds), "（生成于 %s）" % html.escape(gen) if gen else ""))
        body = banner + '<div class="digest">' + md_to_html(md) + "</div>"
    full = webgen._page("今日 Dashboard · 学术机会雷达", "🛰️", body,
                        _DASH_CSS, "dash-data", {}, "")
    return _inject_nav(full, "/")


# ---------------------------------------------------------------- 看板视图（服务端写）
# 复用 v0.6 的 _collect_board 数据与 _BOARD_CSS；只把"复制命令"的 JS 换成"POST 直写 +
# 即时刷新"（本轮相对 v0.6 的核心升级）。静态 `radar.py board` 命令仍产出原剪贴板版本，
# 两者互不影响。

_BOARD_SERVE_JS = r"""
var DATA=JSON.parse(document.getElementById('board-data').textContent);
var esc=function(s){var d=document.createElement('div');d.textContent=(s==null?'':String(s));return d.innerHTML;};
var TYPE_LBL={opportunity:'网页机会',mail:'邮箱',lead:'NSF 线索'};
function tierBadge(t,s){if(!t)return '<span class="badge tN">未评分</span>';return '<span class="badge t'+t+'">'+t+' '+(s==null?'':s)+'</span>';}
var toastTimer;
function showToast(html,err){var el=document.getElementById('toast');el.innerHTML=html;el.classList.toggle('err',!!err);el.classList.add('show');clearTimeout(toastTimer);toastTimer=setTimeout(function(){el.classList.remove('show');},3200);}
function setStatus(type,id,st,btn){
  var busy=document.querySelectorAll('.mvb');busy.forEach(function(b){b.disabled=true;});
  fetch('/api/track',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({item_type:type,item_id:id,status:st})})
  .then(function(r){return r.json();})
  .then(function(j){
    if(j.ok){
      for(var i=0;i<DATA.items.length;i++){var it=DATA.items[i];
        if(it.item_type===type&&it.item_id===id){it.status=st;it.updated_at=j.updated_at;break;}}
      render();showToast('已更新：'+esc(j.msg));
    }else{render();showToast('未更新：'+esc(j.msg||'请求被拒'),true);}
  })
  .catch(function(e){render();showToast('请求失败：'+esc(String(e)),true);});
}
function render(){
  var byStatus={};DATA.statuses.forEach(function(s){byStatus[s.key]=[];});
  DATA.items.forEach(function(it){(byStatus[it.status]||byStatus.unseen).push(it);});
  var board=document.getElementById('board');var h='';
  DATA.statuses.forEach(function(s){
    var col=byStatus[s.key];
    h+='<div class="col '+s.key+'"><h2 title="'+esc(s.hint)+'">'+esc(s.label)+'<span class="cnt">'+col.length+'</span></h2>';
    if(!col.length){h+='<div style="color:var(--muted);font-size:12px;padding:8px 4px">—</div>';}
    col.forEach(function(it){h+=cardHtml(it);});
    h+='</div>';
  });
  board.innerHTML=h;
}
function cardHtml(it){
  var h='<div class="tcard">';
  h+='<div class="rowm">'+tierBadge(it.tier,it.score)+'<span class="itype">'+TYPE_LBL[it.item_type]+' #'+it.item_id+'</span>';
  if(it.advisor) h+='<span class="badge star">现任导师组</span>';
  if(it.elig_conflict) h+='<span class="badge warn">⚠️ 资格冲突</span>';
  h+='</div>';
  h+='<div class="tt">'+esc(it.title)+'</div>';
  if(it.professor) h+='<div class="who">👤 '+esc(it.professor)+'</div>';
  if(it.deadline) h+='<div class="dl">⏰ 截止：'+esc(it.deadline)+'</div>';
  if(it.reason) h+='<div class="reason">'+esc(it.reason)+'</div>';
  h+='<div class="src">来源：'+esc(it.source)+(it.url?' · <a href="'+esc(it.url)+'" target="_blank" rel="noopener noreferrer">原文</a>':'')+'</div>';
  h+='<div class="mv"><div class="lbl">移动到（点击直接经本地服务端写 tracking 表 · 即时刷新）：</div><div class="mvbtns">';
  DATA.statuses.forEach(function(s){
    var cur=s.key===it.status;
    h+='<button class="mvb" '+(cur?'disabled':'')+' onclick="setStatus(\''+it.item_type+'\','+it.item_id+',\''+s.key+'\',this)">'+esc(s.label)+'</button>';
  });
  h+='</div></div></div>';
  return h;
}
render();
"""

_BOARD_SERVE_CSS = ".toast.err{background:var(--warn);color:#fff}\n"


def _board_page(conn):
    data = webgen._collect_board(conn)
    dist = {s["key"]: 0 for s in data["statuses"]}
    for it in data["items"]:
        dist[it["status"]] = dist.get(it["status"], 0) + 1
    lbl = {s["key"]: s["label"] for s in data["statuses"]}
    dist_str = " ｜ ".join("%s %d" % (lbl[s["key"]], dist[s["key"]]) for s in data["statuses"])
    body = """<header class="top">
  <h1>📋 申请追踪看板</h1>
  <span class="sub">%d 条机会/线索 · %s</span>
</header>
<div class="meta">数据快照生成于 %s ｜ 借鉴求职漏斗，把机会按处理状态分列。匹配分档位/教授/截止/来源一目了然。</div>
<div class="legend">✅ 本地服务模式：卡片「移动到」按钮<strong>点击即经服务端写库</strong>（POST 到本机自身 /api/track → tracking 表 → 即时刷新），无需再复制命令到终端。看板只读展示机会数据，状态标记是老板自用的私有进度记录，非对外动作，不发消息、不代写不代发。</div>
<div id="board" class="board"></div>
<div id="toast" class="toast"></div>
<footer>
  本地服务页面：仅与本机自身（127.0.0.1）通信写 tracking 表，无任何对公网请求；原文链接为溯源用途，点击才在新标签打开。<br>
  状态标记写入本地 tracking 表（老板自用进度）。CLI <kbd>radar.py board</kbd> 仍产出剪贴板版静态页，两者互不影响。
</footer>""" % (data["total"], html.escape(dist_str), html.escape(data["generated_at"]))
    full = webgen._page("申请追踪看板 · 学术机会雷达", "📋", body,
                        webgen._BOARD_CSS + _BOARD_SERVE_CSS, "board-data", data,
                        _BOARD_SERVE_JS)
    return _inject_nav(full, "/board")


# ---------------------------------------------------------------- 简报视图

_BRIEF_CSS = """
.bform{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0}
.bform input{flex:1;min-width:220px;padding:10px 13px;border:1px solid var(--line);
  border-radius:9px;background:var(--panel);color:var(--ink);font-size:14px}
.bform input:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.bform button{padding:10px 18px;border:none;border-radius:9px;background:var(--accent);color:#fff;
  font-size:14px;cursor:pointer}
.bform button:disabled{opacity:.5;cursor:default}
.note{color:var(--muted);font-size:12px;margin:0 0 8px;line-height:1.6}
#status{font-size:13px;margin:10px 0;color:var(--muted)}
#status.busy{color:var(--accent)}
#status.err{color:var(--warn)}
.result{margin-top:14px}
.result h1{font-size:19px;margin:6px 0 10px}
.result h2{font-size:15px;margin:20px 0 8px;padding-bottom:5px;border-bottom:1px solid var(--line)}
.result .dlist{list-style:none;padding:0;margin:0}
.result .dlist>li{background:var(--panel);border:1px solid var(--line);border-radius:10px;
  padding:10px 13px;margin:8px 0;line-height:1.55}
.result .sub{list-style:none;padding:4px 0 0 2px;margin:5px 0 0}
.result .sub>li{color:var(--muted);font-size:12.6px;padding:2px 0 2px 14px}
.result blockquote{border-left:3px solid var(--accent);margin:8px 0;padding:6px 12px;
  color:var(--muted);font-size:12.8px;background:var(--accent-soft);border-radius:0 8px 8px 0}
.result code{background:var(--chip);border:1px solid var(--line);border-radius:5px;padding:1px 5px;
  font-size:12px;font-family:ui-monospace,Menlo,monospace}
.result hr{border:none;border-top:1px solid var(--line);margin:16px 0}
.recent{margin-top:10px;font-size:12.5px;color:var(--muted)}
.recent a{margin-right:4px}
"""

_BRIEF_JS = r"""
var input=document.getElementById('bname');
var btn=document.getElementById('bgo');
var statusEl=document.getElementById('status');
var resultEl=document.getElementById('result');
function esc(s){var d=document.createElement('div');d.textContent=(s==null?'':String(s));return d.innerHTML;}
function go(name){
  name=(name||input.value||'').trim();
  if(!name){statusEl.className='err';statusEl.textContent='请输入教授名（如 First Last）。';return;}
  input.value=name;
  btn.disabled=true;
  statusEl.className='busy';
  statusEl.innerHTML='⏳ 生成中…（聚合库内信息；若论文缓存过期，会按 7 天缓存优先做一次 OpenAlex 补抓，稍候）';
  resultEl.innerHTML='';
  fetch('/api/brief',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({name:name})})
  .then(function(r){return r.json();})
  .then(function(j){
    btn.disabled=false;
    if(j.ok){statusEl.className='';statusEl.innerHTML='✅ 已生成 · 本地存档：<code>'+esc(j.path)+'</code>';
      resultEl.innerHTML='<div class="result">'+j.html+'</div>';}
    else{statusEl.className='err';statusEl.textContent='未生成：'+(j.msg||'教授名未在四系名录中匹配到');}
  })
  .catch(function(e){btn.disabled=false;statusEl.className='err';statusEl.textContent='请求失败：'+String(e);});
}
btn.addEventListener('click',function(){go();});
input.addEventListener('keydown',function(e){if(e.key==='Enter')go();});
document.querySelectorAll('.recent a').forEach(function(a){
  a.addEventListener('click',function(e){e.preventDefault();go(a.dataset.name);});
});
"""


def _brief_page(conn):
    # 最近生成过的简报（briefs/*.md）做快捷入口
    recent = sorted(glob.glob(os.path.join(config.BRIEF_DIR, "*.md")),
                    key=os.path.getmtime, reverse=True)[:8]
    chips = []
    for p in recent:
        base = os.path.splitext(os.path.basename(p))[0]
        name = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", base).replace("_", " ")
        chips.append('<a href="#" data-name="%s">%s</a>' % (html.escape(name), html.escape(name)))
    recent_html = ('<div class="recent">最近简报：%s</div>' % " · ".join(chips)) if chips else ""
    body = """<header class="top">
  <h1>📄 教授一页简报</h1>
  <span class="sub">输入教授名 → 服务端聚合库内信息生成</span>
</header>
<div class="note">只聚合已有信息（名录 + 论文缓存 + NSF 线索 + 机会库 + 邮箱机会 + 资格标注）。
<strong>不含任何邮件草稿或话术</strong>——联系与否、怎么写都是老板的事（E-2 否决线）。
论文缓存 7 天有效，命中缓存 0 网络；仅缓存过期时按既有合规上限补抓一次 OpenAlex。</div>
<div class="bform">
  <input id="bname" type="text" placeholder="教授名，如 Haohan Wang（需在四系名录中）" autocomplete="off">
  <button id="bgo">生成简报</button>
</div>
%s
<div id="status"></div>
<div id="result"></div>
<footer>
  本地服务：简报生成在服务端完成，结果写 briefs/ 本地存档；除既有 OpenAlex 论文补抓（缓存优先）外无对外请求。0 邮件草稿、不代写不代发。
</footer>""" % recent_html
    full = webgen._page("教授简报 · 学术机会雷达", "📄", body,
                        _BRIEF_CSS, "brief-data", {}, _BRIEF_JS)
    return _inject_nav(full, "/brief")


# ---------------------------------------------------------------- HTTP 处理

class _Handler(BaseHTTPRequestHandler):
    server_version = "AcademicRadar/0.7"
    protocol_version = "HTTP/1.1"

    # ---- 安全前置校验 ----
    def _local_ok(self):
        """双保险：只服务回环 client + 白名单 Host（防 DNS 重绑）。"""
        cip = self.client_address[0]
        if cip not in _LOOPBACK and not cip.startswith("127."):
            return False
        hostname = self.headers.get("Host", "").rsplit(":", 1)[0]
        return hostname in _ALLOWED_HOSTNAMES

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        # 本地自用工具：不缓存，改状态后刷新即最新
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def do_GET(self):
        if not self._local_ok():
            self._send(403, "forbidden: non-local request refused")
            return
        route = self.path.split("?", 1)[0].rstrip("/") or "/"
        try:
            if route in ("/", "/dashboard"):
                self._send(200, _dashboard_page())
            elif route == "/browse":
                conn = db.connect()
                try:
                    hpage = webgen.render_browse_html(webgen._collect_browse(conn))
                finally:
                    conn.close()
                self._send(200, _inject_nav(hpage, "/browse"))
            elif route == "/board":
                conn = db.connect()
                try:
                    self._send(200, _board_page(conn))
                finally:
                    conn.close()
            elif route == "/brief":
                conn = db.connect()
                try:
                    self._send(200, _brief_page(conn))
                finally:
                    conn.close()
            elif route == "/health":
                self._json(200, {"ok": True, "bind": "%s" % HOST,
                                 "note": "local-only academic-radar serve"})
            else:
                self._send(404, "not found: " + html.escape(route))
        except Exception as e:                       # noqa: BLE001
            log.exception("GET %s 失败", route)
            self._send(500, "server error: " + html.escape(str(e)))

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        if not self._local_ok():
            self._json(403, {"ok": False, "msg": "non-local request refused"})
            return
        route = self.path.split("?", 1)[0].rstrip("/") or "/"
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if length > _MAX_BODY:
            self._json(413, {"ok": False, "msg": "body too large"})
            return
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            self._json(400, {"ok": False, "msg": "invalid JSON body"})
            return
        if route == "/api/track":
            self._api_track(payload)
        elif route == "/api/brief":
            self._api_brief(payload)
        else:
            self._json(404, {"ok": False, "msg": "unknown endpoint"})

    # ---- 唯一写入口：tracking 表（白名单 + 参数化，走 webgen.set_status） ----
    def _api_track(self, payload):
        item_type = payload.get("item_type")
        status = payload.get("status")
        raw_id = payload.get("item_id")
        try:
            item_id = int(raw_id)
        except (TypeError, ValueError):
            self._json(400, {"ok": False, "msg": "item_id 必须为整数"})
            return
        note = payload.get("note")
        if note is not None and not isinstance(note, str):
            note = None
        conn = db.connect()
        try:
            ok, msg = webgen.set_status(conn, item_type, item_id, status, note)
        finally:
            conn.close()
        if ok:
            self._json(200, {"ok": True, "msg": msg,
                             "updated_at": datetime.now().isoformat(timespec="seconds")})
        else:
            self._json(400, {"ok": False, "msg": msg})

    # ---- 简报生成（复用 brief.generate；缓存优先，允许既有 OpenAlex 合规补抓） ----
    def _api_brief(self, payload):
        name = (payload.get("name") or "").strip()
        if not name:
            self._json(400, {"ok": False, "msg": "缺少教授名"})
            return
        conn = db.connect()
        try:
            path = brief_mod.generate(conn, name, allow_fetch=True)
        except Exception as e:                       # noqa: BLE001
            conn.close()
            log.exception("brief 生成失败: %s", name)
            self._json(500, {"ok": False, "msg": "生成异常：%s" % e})
            return
        finally:
            try:
                conn.close()
            except Exception:                        # noqa: BLE001
                pass
        if path is None:
            self._json(404, {"ok": False,
                             "msg": "「%s」未在四系名录中匹配到（请用名录里的教授名）" % name})
            return
        md = open(path, encoding="utf-8").read()
        rel = os.path.relpath(path, config.BASE_DIR)
        self._json(200, {"ok": True, "path": rel, "html": md_to_html(md)})

    def log_message(self, fmt, *args):
        log.info("%s - %s", self.address_string(), fmt % args)


def serve(port=None, open_browser=False):
    """起本地 web 服务（阻塞，Ctrl-C 停）。HOST 恒为 127.0.0.1，端口可配。"""
    port = int(port or config.SERVE.get("port", 8787))
    httpd = ThreadingHTTPServer((HOST, port), _Handler)
    url = "http://%s:%d" % (HOST, port)
    print("=" * 60)
    print("🛰️  学术机会雷达 · 本地网站已启动")
    print("    访问：%s" % url)
    print("    绑定：%s:%d（仅本机可访问，未对公网监听）" % (HOST, port))
    print("    视图：/ 今日Dashboard · /browse 名录 · /board 看板 · /brief 简报")
    print("    说明：serve 只展示已跑的库数据，不触发采集/邮箱/抓取；")
    print("         看板改状态直写本地 tracking 表；简报走 7 天缓存优先。")
    print("    停止：Ctrl-C")
    print("=" * 60)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception as e:                       # noqa: BLE001
            log.warning("自动开浏览器失败（可手动访问 %s）: %s", url, e)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n收到 Ctrl-C，正在停止本地服务…")
    finally:
        httpd.server_close()
        print("本地服务已停止。")
    return 0
