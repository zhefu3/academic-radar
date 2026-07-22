# -*- coding: utf-8 -*-
"""v0.6 界面轮（A5 前端，只动表现层）：两个本地自包含 HTML 页面生成器。

E-10 lab 名录浏览器（browse）：把四系 faculty 名录做成可交互页面——按系筛、
按方向/姓名搜、命中老板高优先方向的教授加 ⭐，点开看画像卡（近期论文 / NSF
grant / 新 AP 标记 / 相关机会），数据从库读、生成时静态快照嵌入。

E-9 申请追踪看板（board）：机会/邮箱机会/线索按状态列（未看/感兴趣/已联系/
有回复/已结束）展示，借鉴 idea-0001 求职漏斗；显示匹配分档位、教授、截止、
来源链接。状态写回走 CLI `radar.py track`（见下方 set_status），看板本身只读
展示——纯 file:// 静态页无服务端不能安全写库，故选"CLI 写 + 看板读"这条简单
可靠的路（迭代包 §决策已记）；每张卡的按钮只把对应 track 命令复制到剪贴板
（本地 clipboard，0 网络），方便老板粘到终端执行。

纪律（A6 会审）：
- 只读现有库 + 只写 tracking 表（唯一的本地自用状态标记，非对外动作）；不碰
  采集/判定/邮箱/调度/digest 任何行为。
- 页面全内联：无外部 CDN/字体/JS 库、无 <link>/<script src>/<img src>、无
  fetch/XHR/WebSocket、无表单 action。原文链接以 <a href> 呈现（系统溯源铁律
  要求每条带原文 URL），由老板手动点击打开，页面自身 0 次自动外发请求。
"""
import html
import json
import os
from datetime import datetime

from . import config
from . import experts as ex
from .digest import keyword_hit as _kw_hit   # v0.6 P-2：共用方向关键词匹配（短 ASCII 词词边界，防 medieval/retrieval 误命中）

STATUS_DEFAULT = "unseen"


def _norm_key(name):
    """教授名归一到 (first, last) token，用于跨表匹配（与 experts 同口径）。"""
    toks = ex._norm(name or "").split()
    if len(toks) < 2:
        return None
    return (toks[0], toks[-1])


# ---------------------------------------------------------------- 数据快照组装

def _collect_browse(conn):
    """组装名录浏览器数据快照（全部从现有库读）。"""
    kws = config.DIGEST_THEMES["priority_keywords"]

    fac_rows = conn.execute(
        "SELECT dept, name, title, area, profile_url, email FROM faculty "
        "WHERE active=1 ORDER BY dept, name").fetchall()

    # 论文缓存：显示名 -> row
    pubs_by_name = {r["professor"]: r for r in conn.execute("SELECT * FROM prof_pubs")}
    # NSF 线索：按归一名索引
    leads_by_key = {}
    for ld in conn.execute("SELECT * FROM leads ORDER BY award_date DESC"):
        k = _norm_key(ld["professor"])
        if k:
            leads_by_key.setdefault(k, []).append(ld)
    # 新 AP 事件名
    ap_keys = set()
    for e in conn.execute("SELECT title FROM events WHERE kind='new_ap'"):
        k = _norm_key(e["title"])
        if k:
            ap_keys.add(k)
    # 机会：按归一名索引，带匹配分
    opps_by_key = {}
    for o in conn.execute("SELECT * FROM opportunities WHERE is_opportunity=1"):
        if not o["professor"]:
            continue
        k = _norm_key(o["professor"])
        if not k:
            continue
        sc = conn.execute("SELECT tier,score,direction,reason FROM match_scores "
                          "WHERE item_type='opportunity' AND item_id=?", (o["id"],)).fetchone()
        opps_by_key.setdefault(k, []).append((o, sc))

    faculty, cards, seen_card = [], {}, set()
    dept_counts, star_total = {}, 0
    for r in fac_rows:
        dept_counts[r["dept"]] = dept_counts.get(r["dept"], 0) + 1
        key = _norm_key(r["name"])
        pubs_row = pubs_by_name.get(r["name"])
        pubs = json.loads(pubs_row["pubs_json"]) if pubs_row and pubs_row["pubs_json"] else []
        grants = leads_by_key.get(key, []) if key else []
        opps = opps_by_key.get(key, []) if key else []
        new_ap = bool(key and key in ap_keys)

        # ⭐ 命中老板高优先方向：名录方向文本 / 近作标题 / grant 标题 / 相关机会匹配方向
        star = _kw_hit(r["area"], kws)
        star = star or any(_kw_hit(p.get("title"), kws) for p in pubs)
        star = star or any(_kw_hit(g["title"], kws) for g in grants)
        for o, sc in opps:
            if sc and sc["tier"] in ("A", "B") and _kw_hit(sc["direction"], kws):
                star = True
            star = star or _kw_hit(o["area"], kws)
        if star:
            star_total += 1

        area = r["area"] if (r["area"] and "待补" not in r["area"]) else ""
        has_data = bool(pubs or grants or new_ap or opps or area)
        faculty.append({
            "dept": r["dept"], "name": r["name"], "title": r["title"] or "",
            "area": area, "url": r["profile_url"], "email": r["email"] or "",
            "star": star, "new_ap": new_ap, "n_pubs": len(pubs),
            "n_grants": len(grants), "n_opps": len(opps), "has_data": has_data,
        })

        # 画像卡（按显示名去重；只给有任一数据的建，减小页面体积）
        if r["name"] in seen_card or not has_data:
            continue
        seen_card.add(r["name"])
        cards[r["name"]] = {
            "pubs_status": pubs_row["status"] if pubs_row else "no_fetch",
            "pubs_detail": (pubs_row["detail"] if pubs_row else None),
            "pubs_fetched_at": (pubs_row["fetched_at"] if pubs_row else None),
            "pubs": [{"title": p.get("title"), "date": (p.get("date") or "")[:10],
                      "venue": p.get("venue"), "url": p.get("url")} for p in pubs],
            "grants": [{"title": g["title"], "amount": g["amount"],
                        "award_date": g["award_date"], "start_date": g["start_date"],
                        "url": g["url"], "dept": g["dept"]} for g in grants],
            "new_ap": new_ap,
            "opps": [{"tier": (sc["tier"] if sc else None),
                      "score": (sc["score"] if sc else None),
                      "direction": (sc["direction"] if sc else None),
                      "area": o["area"], "deadline": o["deadline"],
                      "url": o["source_url"], "source_id": o["source_id"]}
                     for o, sc in opps],
        }

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "total": len(faculty), "star_total": star_total,
        "dept_counts": dept_counts,
        "priority": config.DIGEST_THEMES["priority_keywords"],
        "nsf_disclaimer": config.NSF["disclaimer"],
        "faculty": faculty, "cards": cards,
    }


def _collect_board(conn):
    """组装申请看板数据快照（机会/邮箱机会/线索 + 匹配分 + 追踪状态）。"""
    track = {(t["item_type"], t["item_id"]): t
             for t in conn.execute("SELECT * FROM tracking")}

    def sc_of(item_type, item_id):
        return conn.execute("SELECT tier,score,direction,reason,elig_conflict,advisor_flag "
                            "FROM match_scores WHERE item_type=? AND item_id=?",
                            (item_type, item_id)).fetchone()

    def entry(item_type, item_id, title, professor, deadline, source, url):
        sc = sc_of(item_type, item_id)
        t = track.get((item_type, item_id))
        return {
            "item_type": item_type, "item_id": item_id, "title": title,
            "professor": professor or "", "deadline": deadline or "",
            "source": source, "url": url or "",
            "tier": (sc["tier"] if sc else None), "score": (sc["score"] if sc else None),
            "direction": (sc["direction"] if sc else None),
            "reason": (sc["reason"] if sc else None),
            "elig_conflict": (sc["elig_conflict"] if sc else None),
            "advisor": bool(sc["advisor_flag"]) if sc else False,
            "status": (t["status"] if t else STATUS_DEFAULT),
            "note": (t["note"] if t else None),
            "updated_at": (t["updated_at"] if t else None),
        }

    items = []
    src_name = {s["id"]: s["name"] for s in config.MONITOR_SOURCES}
    for o in conn.execute("SELECT * FROM opportunities WHERE is_opportunity=1 "
                          "ORDER BY id"):
        items.append(entry("opportunity", o["id"], o["professor"] or "（未署名条目）",
                           o["professor"], o["deadline"],
                           src_name.get(o["source_id"], o["source_id"]), o["source_url"]))
    for m in conn.execute("SELECT * FROM mail_messages WHERE is_opportunity=1 "
                          "ORDER BY id"):
        items.append(entry("mail", m["id"],
                           "[%s] %s" % (m["kind"] or "机会", m["subject"] or "（无主题）"),
                           m["professor_or_org"], m["deadline"],
                           "邮箱 %s" % m["folder"], None))
    for ld in conn.execute("SELECT * FROM leads ORDER BY id"):
        items.append(entry("lead", ld["id"],
                           "[NSF] %s" % (ld["title"] or "（题目未标）"),
                           ld["professor"], None,
                           "NSF award %s" % ld["dept"], ld["url"]))

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "statuses": config.TRACK_STATUSES,
        "total": len(items), "items": items,
    }


# ---------------------------------------------------------------- CLI 状态写入

VALID_STATUS = {s["key"] for s in config.TRACK_STATUSES}
VALID_TYPE = {"opportunity", "mail", "lead"}


def set_status(conn, item_type, item_id, status, note=None):
    """E-9 唯一写入口：更新 tracking 表（本地自用状态标记，非对外动作）。
    返回 (ok, msg)。校验条目存在于对应库表，避免写入孤儿标记。"""
    if item_type not in VALID_TYPE:
        return (False, "item_type 须为 %s，收到 %r" % ("/".join(sorted(VALID_TYPE)), item_type))
    if status not in VALID_STATUS:
        return (False, "status 须为 %s，收到 %r"
                % ("/".join(s["key"] for s in config.TRACK_STATUSES), status))
    tbl = {"opportunity": "opportunities", "mail": "mail_messages", "lead": "leads"}[item_type]
    exists = conn.execute("SELECT 1 FROM %s WHERE id=?" % tbl, (item_id,)).fetchone()
    if not exists:
        return (False, "%s#%s 在 %s 表中不存在" % (item_type, item_id, tbl))
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO tracking(item_type,item_id,status,note,updated_at) VALUES(?,?,?,?,?) "
        "ON CONFLICT(item_type,item_id) DO UPDATE SET status=excluded.status, "
        "note=COALESCE(excluded.note, tracking.note), updated_at=excluded.updated_at",
        (item_type, item_id, status, note, now))
    conn.commit()
    label = {s["key"]: s["label"] for s in config.TRACK_STATUSES}[status]
    return (True, "%s#%s -> %s（%s）@ %s" % (item_type, item_id, status, label, now))


# ---------------------------------------------------------------- HTML 渲染

_BASE_CSS = """
:root{
  --bg:#f6f7f9; --panel:#ffffff; --ink:#1c2530; --muted:#66707c; --line:#e4e8ee;
  --accent:#2f6bd6; --accent-soft:#e8f0fd; --star:#e8a400; --star-bg:#fff6e0;
  --a:#1f9d55; --a-bg:#e6f6ec; --b:#2f6bd6; --b-bg:#e8f0fd; --c:#8a94a0; --c-bg:#eef1f4;
  --warn:#c0392b; --warn-bg:#fdecea; --chip:#f1f4f8; --shadow:0 1px 3px rgba(16,24,40,.08);
}
@media (prefers-color-scheme:dark){:root{
  --bg:#12161c; --panel:#1a2029; --ink:#e6ebf1; --muted:#93a0af; --line:#2a323d;
  --accent:#5b93f0; --accent-soft:#1e2a3d; --star:#f0b429; --star-bg:#2c2410;
  --a:#4ecb7f; --a-bg:#132a1c; --b:#5b93f0; --b-bg:#16243a; --c:#7b8695; --c-bg:#20272f;
  --warn:#f07167; --warn-bg:#2c1614; --chip:#232b35; --shadow:0 1px 3px rgba(0,0,0,.3);
}}
:root[data-theme=light]{
  --bg:#f6f7f9; --panel:#ffffff; --ink:#1c2530; --muted:#66707c; --line:#e4e8ee;
  --accent:#2f6bd6; --accent-soft:#e8f0fd; --star:#e8a400; --star-bg:#fff6e0;
  --a:#1f9d55; --a-bg:#e6f6ec; --b:#2f6bd6; --b-bg:#e8f0fd; --c:#8a94a0; --c-bg:#eef1f4;
  --warn:#c0392b; --warn-bg:#fdecea; --chip:#f1f4f8; --shadow:0 1px 3px rgba(16,24,40,.08);
}
:root[data-theme=dark]{
  --bg:#12161c; --panel:#1a2029; --ink:#e6ebf1; --muted:#93a0af; --line:#2a323d;
  --accent:#5b93f0; --accent-soft:#1e2a3d; --star:#f0b429; --star-bg:#2c2410;
  --a:#4ecb7f; --a-bg:#132a1c; --b:#5b93f0; --b-bg:#16243a; --c:#7b8695; --c-bg:#20272f;
  --warn:#f07167; --warn-bg:#2c1614; --chip:#232b35; --shadow:0 1px 3px rgba(0,0,0,.3);
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:14px;line-height:1.5;-webkit-font-smoothing:antialiased}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
.wrap{max-width:1180px;margin:0 auto;padding:20px 18px 60px}
header.top{display:flex;flex-wrap:wrap;align-items:baseline;gap:8px 14px;margin-bottom:4px}
header.top h1{font-size:20px;margin:0;font-weight:650}
.sub{color:var(--muted);font-size:12.5px}
.meta{color:var(--muted);font-size:12px;margin:6px 0 16px}
.toolbar{position:sticky;top:0;z-index:20;background:var(--bg);
  padding:12px 0;border-bottom:1px solid var(--line);margin-bottom:16px}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
input.search{flex:1;min-width:200px;padding:9px 12px;border:1px solid var(--line);
  border-radius:9px;background:var(--panel);color:var(--ink);font-size:14px}
input.search:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.btn{padding:7px 12px;border:1px solid var(--line);border-radius:8px;background:var(--panel);
  color:var(--ink);cursor:pointer;font-size:13px;white-space:nowrap;user-select:none}
.btn:hover{border-color:var(--accent)}
.btn.on{background:var(--accent);color:#fff;border-color:var(--accent)}
.btn .n{opacity:.7;font-size:11px;margin-left:4px}
.badge{display:inline-flex;align-items:center;gap:3px;padding:1px 7px;border-radius:20px;
  font-size:11px;font-weight:600;line-height:1.7}
.tA{background:var(--a-bg);color:var(--a)} .tB{background:var(--b-bg);color:var(--b)}
.tC{background:var(--c-bg);color:var(--c)} .tN{background:var(--chip);color:var(--muted)}
.star{background:var(--star-bg);color:var(--star)}
.warn{background:var(--warn-bg);color:var(--warn)}
.count{color:var(--muted);font-size:12.5px;margin:0 0 12px}
.empty{color:var(--muted);padding:26px;text-align:center;border:1px dashed var(--line);
  border-radius:10px;background:var(--panel)}
footer{color:var(--muted);font-size:11.5px;margin-top:30px;border-top:1px solid var(--line);
  padding-top:12px;line-height:1.7}
kbd{background:var(--chip);border:1px solid var(--line);border-radius:5px;padding:1px 5px;
  font-size:11.5px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
"""


def _page(title, favicon_emoji, body, css_extra, data_var, data_obj, script):
    """通用页面壳：<head> 由 Artifact/浏览器提供不需要，这里是完整独立文档。"""
    data_json = json.dumps(data_obj, ensure_ascii=False).replace("</", "<\\/")
    return """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%s</title>
<style>%s%s</style>
</head>
<body>
<div class="wrap">
%s
</div>
<script id="%s" type="application/json">%s</script>
<script>%s</script>
</body>
</html>""" % (html.escape(title), _BASE_CSS, css_extra, body, data_var, data_json, script)


# ---- E-10 名录浏览器 ----

_BROWSE_CSS = """
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px}
.pcard{background:var(--panel);border:1px solid var(--line);border-radius:11px;padding:12px 13px;
  box-shadow:var(--shadow);cursor:pointer;transition:border-color .12s,transform .06s}
.pcard:hover{border-color:var(--accent)}
.pcard:active{transform:translateY(1px)}
.pcard.hasstar{border-left:3px solid var(--star)}
.pname{font-weight:640;font-size:14.5px;margin:0 0 2px;display:flex;align-items:center;gap:5px}
.ptitle{color:var(--muted);font-size:12px;line-height:1.4;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.parea{font-size:12px;margin-top:6px;color:var(--ink);opacity:.85;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.ptags{display:flex;flex-wrap:wrap;gap:4px;margin-top:8px}
.dchip{font-size:11px;color:var(--muted);background:var(--chip);border-radius:6px;padding:1px 6px}
/* modal */
.overlay{position:fixed;inset:0;background:rgba(16,22,30,.5);display:none;z-index:50;
  align-items:flex-start;justify-content:center;padding:32px 16px;overflow-y:auto}
.overlay.show{display:flex}
.modal{background:var(--panel);border-radius:14px;max-width:640px;width:100%;
  box-shadow:0 12px 40px rgba(0,0,0,.28);border:1px solid var(--line)}
.modal .mhead{padding:18px 20px 12px;border-bottom:1px solid var(--line);position:relative}
.modal h2{margin:0 0 4px;font-size:18px}
.mclose{position:absolute;top:14px;right:14px;border:none;background:var(--chip);
  width:30px;height:30px;border-radius:8px;cursor:pointer;color:var(--ink);font-size:17px;line-height:1}
.mbody{padding:14px 20px 20px}
.sec{margin:14px 0 0}
.sec h3{font-size:12.5px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);
  margin:0 0 6px;font-weight:600}
.pub{padding:7px 0;border-bottom:1px dashed var(--line);font-size:13px}
.pub:last-child{border-bottom:none}
.pub .d{color:var(--muted);font-size:11.5px}
.nodata{color:var(--muted);font-size:12.5px;font-style:italic}
.disc{color:var(--muted);font-size:11px;margin-top:14px;border-top:1px solid var(--line);padding-top:10px}
.opp{font-size:13px;padding:6px 0;border-bottom:1px dashed var(--line)}
.opp:last-child{border-bottom:none}
"""

_BROWSE_JS = r"""
var DATA = JSON.parse(document.getElementById('radar-data').textContent);
var state = {dept:'ALL', q:'', starOnly:false, dataOnly:false};
var esc = function(s){var d=document.createElement('div');d.textContent=(s==null?'':String(s));return d.innerHTML;};

function tierBadge(t,s){
  if(!t) return '';
  return '<span class="badge t'+t+'">'+t+' '+(s==null?'':s)+'</span>';
}
function matchOne(f){
  if(state.dept!=='ALL' && f.dept!==state.dept) return false;
  if(state.starOnly && !f.star) return false;
  if(state.dataOnly && !f.has_data) return false;
  if(state.q){
    var hay=(f.name+' '+f.title+' '+f.area+' '+f.dept).toLowerCase();
    var terms=state.q.toLowerCase().split(/\s+/).filter(Boolean);
    for(var i=0;i<terms.length;i++) if(hay.indexOf(terms[i])<0) return false;
  }
  return true;
}
function render(){
  var list=DATA.faculty.filter(matchOne);
  document.getElementById('count').textContent=
    '显示 '+list.length+' / '+DATA.total+' 位' + (state.starOnly?'（仅 ⭐ 命中方向）':'');
  var g=document.getElementById('grid');
  if(!list.length){g.innerHTML='<div class="empty">没有符合条件的教授，换个筛选或关键词试试。</div>';return;}
  var h='';
  for(var i=0;i<list.length;i++){
    var f=list[i];
    h+='<div class="pcard'+(f.star?' hasstar':'')+'" data-i="'+DATA.faculty.indexOf(f)+'">';
    h+='<div class="pname">'+(f.star?'<span title="命中你的高优先方向">⭐</span>':'')+esc(f.name)+'</div>';
    if(f.title) h+='<div class="ptitle">'+esc(f.title)+'</div>';
    if(f.area) h+='<div class="parea">'+esc(f.area)+'</div>';
    h+='<div class="ptags"><span class="dchip">'+esc(f.dept)+'</span>';
    if(f.new_ap) h+='<span class="badge star">🆕 新 AP</span>';
    if(f.n_grants) h+='<span class="badge tB">NSF×'+f.n_grants+'</span>';
    if(f.n_pubs) h+='<span class="badge tN">论文×'+f.n_pubs+'</span>';
    if(f.n_opps) h+='<span class="badge tN">机会×'+f.n_opps+'</span>';
    h+='</div></div>';
  }
  g.innerHTML=h;
}
function openCard(idx){
  var f=DATA.faculty[idx]; var c=DATA.cards[f.name];
  var h='<div class="mhead"><button class="mclose" aria-label="关闭">&times;</button>';
  h+='<h2>'+(f.star?'⭐ ':'')+esc(f.name)+'</h2>';
  h+='<div class="sub">'+esc(f.dept)+(f.title?' · '+esc(f.title):'')+'</div>';
  h+='<div class="ptags" style="margin-top:8px">';
  if(f.new_ap) h+='<span class="badge star">🆕 新 AP（目录 diff 信号）</span>';
  h+='</div></div><div class="mbody">';
  if(f.area){h+='<div class="sec"><h3>研究方向（名录）</h3><div>'+esc(f.area)+'</div></div>';}
  h+='<div class="sec"><h3>名录主页</h3><div><a href="'+esc(f.url)+'" target="_blank" rel="noopener noreferrer">'+esc(f.url)+'</a>';
  if(f.email) h+=' · <span class="dchip">'+esc(f.email)+'</span>';
  h+='</div></div>';
  if(!c){
    h+='<div class="sec"><div class="nodata">该教授暂无画像数据（论文按需抓取，仅对进 digest 的教授查询）。</div></div>';
  }else{
    // 论文
    h+='<div class="sec"><h3>近期论文</h3>';
    if(c.pubs_status==='ok' && c.pubs.length){
      for(var i=0;i<c.pubs.length;i++){var p=c.pubs[i];
        h+='<div class="pub"><div>'+esc(p.title)+(p.venue?' <span class="d">· '+esc(p.venue)+'</span>':'')+'</div>';
        h+='<div class="d">'+esc(p.date||'?')+(p.url?' · <a href="'+esc(p.url)+'" target="_blank" rel="noopener noreferrer">链接</a>':'')+'</div></div>';
      }
    }else{
      var why=c.pubs_status==='no_fetch'?'本轮未查询（按需抓取，未出现在 digest 中）':(c.pubs_detail||c.pubs_status||'公开库无命中');
      h+='<div class="nodata">无数据（'+esc(why)+'）</div>';
    }
    h+='</div>';
    // grant
    h+='<div class="sec"><h3>NSF grant 线索</h3>';
    if(c.grants.length){
      for(var j=0;j<c.grants.length;j++){var g=c.grants[j];
        h+='<div class="pub"><div>'+esc(g.title||'（题目未标）')+'</div>';
        h+='<div class="d">'+esc(g.amount||'?')+' · award '+esc(g.award_date||'?')+' · <a href="'+esc(g.url)+'" target="_blank" rel="noopener noreferrer">award 链接</a></div></div>';
      }
    }else{h+='<div class="nodata">无线索（近 90 天整扫未见新 award）</div>';}
    h+='</div>';
    // 相关机会
    if(c.opps.length){
      h+='<div class="sec"><h3>相关机会</h3>';
      for(var k=0;k<c.opps.length;k++){var o=c.opps[k];
        h+='<div class="opp">'+tierBadge(o.tier,o.score)+' '+(o.direction?esc(o.direction):'')+
           (o.area?' <span class="d">· '+esc(o.area)+'</span>':'')+
           (o.url?' · <a href="'+esc(o.url)+'" target="_blank" rel="noopener noreferrer">原文</a>':'')+'</div>';
      }
      h+='</div>';
    }
  }
  h+='<div class="disc">⚠️ '+esc(DATA.nsf_disclaimer)+'</div>';
  h+='</div>';
  document.getElementById('modal').innerHTML=h;
  document.getElementById('overlay').classList.add('show');
}
function closeCard(){document.getElementById('overlay').classList.remove('show');}

document.getElementById('grid').addEventListener('click',function(e){
  var card=e.target.closest('.pcard'); if(card) openCard(+card.dataset.i);
});
document.getElementById('overlay').addEventListener('click',function(e){
  if(e.target.id==='overlay'||e.target.classList.contains('mclose')) closeCard();
});
document.addEventListener('keydown',function(e){if(e.key==='Escape')closeCard();});
document.getElementById('q').addEventListener('input',function(e){state.q=e.target.value;render();});
document.querySelectorAll('[data-dept]').forEach(function(b){
  b.addEventListener('click',function(){
    state.dept=b.dataset.dept;
    document.querySelectorAll('[data-dept]').forEach(function(x){x.classList.toggle('on',x===b);});
    render();
  });
});
document.getElementById('starToggle').addEventListener('click',function(){
  state.starOnly=!state.starOnly;this.classList.toggle('on',state.starOnly);render();
});
document.getElementById('dataToggle').addEventListener('click',function(){
  state.dataOnly=!state.dataOnly;this.classList.toggle('on',state.dataOnly);render();
});
render();
"""


def render_browse_html(data):
    depts = ["Siebel CS", "ECE", "Statistics", "iSchool"]
    dbtns = ['<button class="btn on" data-dept="ALL">全部<span class="n">%d</span></button>'
             % data["total"]]
    for d in depts:
        n = data["dept_counts"].get(d, 0)
        dbtns.append('<button class="btn" data-dept="%s">%s<span class="n">%d</span></button>'
                     % (html.escape(d), html.escape(d), n))
    body = """<header class="top">
  <h1>🔭 UIUC 四系 lab 名录浏览器</h1>
  <span class="sub">%d 位教授 · ⭐ %d 位命中你的高优先方向</span>
</header>
<div class="meta">数据快照生成于 %s ｜ 本地静态页，点开教授看画像卡（近期论文 / NSF grant / 新 AP / 相关机会）。⭐ = 名录方向·近作·grant·相关机会任一命中「LLM/多智能体可靠性 · 可解释性/统计ML」。</div>
<div class="toolbar">
  <div class="row" style="margin-bottom:8px">%s</div>
  <div class="row">
    <input id="q" class="search" type="text" placeholder="搜索姓名 / 研究方向 / 职称…（空格分隔多关键词）">
    <button id="starToggle" class="btn">⭐ 仅命中方向</button>
    <button id="dataToggle" class="btn">仅有画像数据</button>
  </div>
</div>
<div id="count" class="count"></div>
<div id="grid" class="grid"></div>
<div id="overlay" class="overlay"><div id="modal" class="modal"></div></div>
<footer>
  全本地自包含页面：无外部 CDN/字体/脚本，无 fetch/XHR，0 次自动外发请求；教授主页与论文/award 链接为溯源用途，点击才在新标签打开。<br>
  只读展示，不改库、不发消息、不代写不代发（E-2 否决线）。数据来自 data/radar.db 快照；重新生成：<kbd>radar.py browse</kbd>。
</footer>""" % (data["total"], data["star_total"], html.escape(data["generated_at"]),
               "".join(dbtns))
    return _page("UIUC lab 名录浏览器 · 学术机会雷达", "🔭", body,
                 _BROWSE_CSS, "radar-data", data, _BROWSE_JS)


# ---- E-9 申请追踪看板 ----

_BOARD_CSS = """
.board{display:grid;grid-template-columns:repeat(5,minmax(210px,1fr));gap:12px;overflow-x:auto;
  padding-bottom:8px}
@media(max-width:900px){.board{grid-template-columns:repeat(5,minmax(200px,1fr));min-width:1080px}}
.col{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:10px;
  display:flex;flex-direction:column;min-height:120px}
.col h2{font-size:13.5px;margin:2px 4px 10px;display:flex;justify-content:space-between;align-items:center}
.col h2 .cnt{background:var(--chip);color:var(--muted);border-radius:20px;padding:1px 9px;font-size:11.5px}
.col.unseen h2{color:var(--muted)} .col.interested h2{color:var(--b)}
.col.contacted h2{color:var(--accent)} .col.replied h2{color:var(--a)} .col.closed h2{color:var(--c)}
.tcard{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:10px;margin-bottom:9px}
.tcard .tt{font-size:13px;font-weight:560;line-height:1.35;margin-bottom:5px}
.tcard .rowm{display:flex;flex-wrap:wrap;gap:5px;align-items:center;margin-bottom:5px}
.tcard .who{color:var(--muted);font-size:12px;margin-bottom:4px}
.tcard .dl{font-size:11.5px;color:var(--warn);font-weight:600}
.tcard .src{font-size:11px;color:var(--muted);margin-top:5px}
.tcard .reason{font-size:11.5px;color:var(--muted);margin-top:4px;line-height:1.4}
.itype{font-size:10.5px;color:var(--muted);background:var(--chip);border-radius:5px;padding:0 5px}
.mv{margin-top:8px;border-top:1px dashed var(--line);padding-top:7px}
.mv .lbl{font-size:10.5px;color:var(--muted);margin-bottom:4px}
.mvbtns{display:flex;flex-wrap:wrap;gap:4px}
.mvb{font-size:11px;padding:2px 7px;border:1px solid var(--line);border-radius:6px;
  background:var(--panel);color:var(--ink);cursor:pointer}
.mvb:hover{border-color:var(--accent);color:var(--accent)}
.mvb:disabled{opacity:.35;cursor:default}
.toast{position:fixed;bottom:22px;left:50%;transform:translateX(-50%);background:var(--ink);
  color:var(--bg);padding:10px 16px;border-radius:9px;font-size:12.5px;box-shadow:0 6px 20px rgba(0,0,0,.3);
  opacity:0;transition:opacity .18s;z-index:80;max-width:90vw;text-align:center}
.toast.show{opacity:1}
.toast code{font-family:ui-monospace,Menlo,monospace;color:#ffd27a}
.legend{font-size:12px;color:var(--muted);margin:0 0 14px;line-height:1.7}
"""

_BOARD_JS = r"""
var DATA=JSON.parse(document.getElementById('board-data').textContent);
var esc=function(s){var d=document.createElement('div');d.textContent=(s==null?'':String(s));return d.innerHTML;};
var TYPE_LBL={opportunity:'网页机会',mail:'邮箱',lead:'NSF 线索'};
function tierBadge(t,s){if(!t)return '<span class="badge tN">未评分</span>';return '<span class="badge t'+t+'">'+t+' '+(s==null?'':s)+'</span>';}
function copyCmd(type,id,st,btn){
  var cmd='.venv/bin/python radar.py track '+type+' '+id+' '+st;
  var done=function(){showToast('已复制命令，粘到终端执行：<code>'+esc(cmd)+'</code>');};
  if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(cmd).then(done,function(){fallback(cmd);done();});}
  else{fallback(cmd);done();}
}
function fallback(t){var a=document.createElement('textarea');a.value=t;a.style.position='fixed';a.style.opacity='0';document.body.appendChild(a);a.select();try{document.execCommand('copy');}catch(e){}document.body.removeChild(a);}
var toastTimer;
function showToast(html){var el=document.getElementById('toast');el.innerHTML=html;el.classList.add('show');clearTimeout(toastTimer);toastTimer=setTimeout(function(){el.classList.remove('show');},3600);}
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
  h+='<div class="mv"><div class="lbl">移动到（复制命令到剪贴板 → 终端执行 → 重跑 radar.py board 刷新）：</div><div class="mvbtns">';
  DATA.statuses.forEach(function(s){
    var cur=s.key===it.status;
    h+='<button class="mvb" '+(cur?'disabled':'')+' onclick="copyCmd(\''+it.item_type+'\','+it.item_id+',\''+s.key+'\',this)">'+esc(s.label)+'</button>';
  });
  h+='</div></div></div>';
  return h;
}
render();
"""


def render_board_html(data):
    # 状态分布统计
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
<div class="legend">状态写回走 CLI（纯本地静态页无服务端不写库）：卡片「移动到」按钮把 <kbd>radar.py track &lt;类型&gt; &lt;id&gt; &lt;状态&gt;</kbd> 复制到剪贴板，粘到终端执行后重跑 <kbd>radar.py board</kbd> 刷新。看板只读展示，不发消息、不代写不代发。</div>
<div id="board" class="board"></div>
<div id="toast" class="toast"></div>
<footer>
  全本地自包含页面：无外部 CDN/字体/脚本，无 fetch/XHR，0 次自动外发请求；「移动到」只做本地剪贴板复制，不写库、不联网。<br>
  状态标记是老板自用的私有进度记录（写入本地 tracking 表），非对外动作。原文链接为溯源用途，点击才在新标签打开。重新生成：<kbd>radar.py board</kbd>。
</footer>""" % (data["total"], html.escape(dist_str), html.escape(data["generated_at"]))
    return _page("申请追踪看板 · 学术机会雷达", "📋", body,
                 _BOARD_CSS, "board-data", data, _BOARD_JS)


# ---------------------------------------------------------------- 对外入口

def generate_browse(conn):
    data = _collect_browse(conn)
    os.makedirs(config.WEB_DIR, exist_ok=True)
    with open(config.BROWSE_HTML, "w", encoding="utf-8") as f:
        f.write(render_browse_html(data))
    return config.BROWSE_HTML, data["total"], data["star_total"]


def generate_board(conn):
    data = _collect_board(conn)
    os.makedirs(config.WEB_DIR, exist_ok=True)
    with open(config.BOARD_HTML, "w", encoding="utf-8") as f:
        f.write(render_board_html(data))
    return config.BOARD_HTML, data["total"]
