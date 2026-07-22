# -*- coding: utf-8 -*-
"""SQLite 存储层。单库单文件 data/radar.db，全本地。"""
import os
import sqlite3

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS fetch_log (          -- 抓取台账（A6 核查频率合规的依据）
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    source_id TEXT,
    fetched_at TEXT NOT NULL,                   -- ISO 本地时间
    mode TEXT NOT NULL,                         -- live / cache-import / head-check
    http_status INTEGER,
    note TEXT
);
CREATE TABLE IF NOT EXISTS raw_events (         -- 原始快照存档（不丢原始记录）
    id INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL,
    url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    snapshot_path TEXT NOT NULL,                -- data/snapshots/ 下的落盘文件
    note TEXT
);
CREATE TABLE IF NOT EXISTS faculty (            -- 四系教授名录底库
    id INTEGER PRIMARY KEY,
    dept TEXT NOT NULL,
    name TEXT NOT NULL,
    title TEXT,
    area TEXT,                                  -- 研究方向；目录页未提供时为 '待补（目录页未提供）'
    profile_url TEXT NOT NULL,
    email TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(dept, profile_url)
);
CREATE TABLE IF NOT EXISTS faculty_runs (       -- 名录全量抓取轮次（diff 基线）
    id INTEGER PRIMARY KEY,
    dept TEXT NOT NULL,
    run_at TEXT NOT NULL,
    entry_count INTEGER NOT NULL,
    raw_event_id INTEGER
);
CREATE TABLE IF NOT EXISTS monitor_blocks (     -- 机会页正文块状态（diff 引擎）
    id INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL,
    block_hash TEXT NOT NULL,
    heading TEXT,
    text TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    UNIQUE(source_id, block_hash)
);
CREATE TABLE IF NOT EXISTS opportunities (      -- 机会库
    id INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL,
    block_hash TEXT NOT NULL,
    is_opportunity INTEGER NOT NULL,
    professor TEXT,
    area TEXT,
    requirements TEXT,
    deadline TEXT,
    eligibility_notes TEXT,
    source_url TEXT NOT NULL,                   -- 原文 URL（无来源不进 digest）
    fetched_at TEXT NOT NULL,                   -- 抓取时间戳
    judged_at TEXT NOT NULL,
    llm_model TEXT,
    raw_block TEXT NOT NULL,                    -- 判定所用原始文本（可回溯）
    status TEXT NOT NULL DEFAULT 'new',         -- new / digested
    UNIQUE(source_id, block_hash)
);
CREATE TABLE IF NOT EXISTS mail_state (         -- 邮箱增量扫描状态（每文件夹一行）
    folder TEXT PRIMARY KEY,
    uidvalidity INTEGER NOT NULL,               -- 变则重置 last_uid（IMAP 语义）
    last_uid INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mail_messages (      -- 邮箱机会库（source='email'）
    id INTEGER PRIMARY KEY,
    folder TEXT NOT NULL,
    uid INTEGER NOT NULL,
    uidvalidity INTEGER NOT NULL,
    message_id TEXT,                            -- 邮件 Message-ID 头（可溯源）
    subject TEXT,
    sender TEXT,
    message_date TEXT,                          -- 邮件自身 Date 头
    fetched_at TEXT NOT NULL,                   -- 扫描（PEEK 抓取）时间
    raw_path TEXT NOT NULL,                     -- data/mail/raw/ 原文 .eml 存档
    excerpt TEXT NOT NULL,                      -- 发 LLM 的判定输入片段（可回溯）
    judge_status TEXT NOT NULL DEFAULT 'pending', -- pending / done / dup
    is_opportunity INTEGER,                     -- NULL=尚未判定
    kind TEXT,                                  -- RA / 项目 / 讲座相关机会 / 其他
    professor_or_org TEXT,
    deadline TEXT,
    source TEXT NOT NULL DEFAULT 'email',
    llm_model TEXT,
    judged_at TEXT,
    status TEXT NOT NULL DEFAULT 'new',         -- new / digested:YYYY-MM-DD（同网页机会口径）
    UNIQUE(folder, uidvalidity, uid)
);
CREATE TABLE IF NOT EXISTS mail_fetch_retry (   -- P-1-3：UID FETCH 失败重试队列（留档不删）
    folder TEXT NOT NULL,
    uidvalidity INTEGER NOT NULL,
    uid INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    first_failed_at TEXT NOT NULL,
    last_attempt_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',        -- open / recovered / gave_up / vanished
    PRIMARY KEY (folder, uidvalidity, uid)
);
CREATE TABLE IF NOT EXISTS leads (              -- 线索腿（v0.3：NSF 新 grant 线索卡）
    id INTEGER PRIMARY KEY,
    lead_type TEXT NOT NULL DEFAULT 'nsf_award',
    award_id TEXT NOT NULL UNIQUE,              -- NSF award 号（去重键）
    professor TEXT,                             -- 名录匹配到的教授名
    dept TEXT,                                  -- 名录系别
    pi_name TEXT,                               -- NSF 返回的 PI 名（原样，可回溯匹配依据）
    match_tier TEXT,                            -- exact / last+initial（近似）
    title TEXT,
    amount TEXT,
    start_date TEXT,
    award_date TEXT,
    url TEXT NOT NULL,                          -- award 详情页链接（可溯源）
    fetched_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'nsf-api',
    status TEXT NOT NULL DEFAULT 'new',         -- new / digested:YYYY-MM-DD（同机会口径）
    note TEXT
);
CREATE TABLE IF NOT EXISTS source_state (       -- 监控源健康状态（v0.3 陈旧源降级）
    source_id TEXT PRIMARY KEY,
    first_tracked_at TEXT NOT NULL,
    last_checked_at TEXT,                       -- 最近一次检查（抓取+diff）
    last_change_at TEXT,                        -- 最近一次实质更新（有新块）
    demoted INTEGER NOT NULL DEFAULT 0,         -- 1=降级候选（退出每日抓取，每周一观察）
    demoted_at TEXT,
    note TEXT
);
CREATE TABLE IF NOT EXISTS mail_channel (       -- v0.4 P-2-4：邮箱通道状态（digest 醒目提示用）
    key TEXT PRIMARY KEY,                       -- 如 junk_folder
    value TEXT NOT NULL,                        -- ok:<真名> / missing
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prof_pubs (          -- v0.4 E-3：教授近期论文缓存（7 天）
    professor TEXT PRIMARY KEY,                 -- 名录显示名（roster 口径）
    author_id TEXT,                             -- OpenAlex 作者 id（多数投票消歧结果）
    pubs_json TEXT NOT NULL,                    -- [{title,date,venue,url}]，最多 EXPERTS['max_pubs'] 条
    status TEXT NOT NULL,                       -- ok / no_data / error（无数据显式标注，不留空白）
    detail TEXT,                                -- status 说明（如"检索 0 命中"）
    source_url TEXT,                            -- 检索请求 URL（可溯源）
    fetched_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'openalex-api'
);
CREATE TABLE IF NOT EXISTS match_scores (       -- v0.4 E-8：匹配分（只对新条目算，历史沿用缓存）
    item_type TEXT NOT NULL,                    -- opportunity / mail / lead
    item_id INTEGER NOT NULL,
    score INTEGER,                              -- 0-100
    tier TEXT,                                  -- A / B / C
    reason TEXT NOT NULL,                       -- 一行理由（digest 条目头部展示）
    direction TEXT,                             -- 命中的方向偏好
    elig_conflict TEXT,                         -- 资格冲突说明；NULL=无冲突
    advisor_flag INTEGER NOT NULL DEFAULT 0,    -- 现任导师组（照推标注）
    profile_hash TEXT,                          -- 打分时画像指纹（画像改动可追溯）
    llm_model TEXT,
    scored_at TEXT NOT NULL,
    PRIMARY KEY (item_type, item_id)
);
CREATE TABLE IF NOT EXISTS notified (           -- v0.5 E-11：本地通知去重表（不重复轰炸旧条目）
    item_type TEXT NOT NULL,                    -- opportunity / mail / lead
    item_id INTEGER NOT NULL,
    tier TEXT,                                  -- 通知时的档位
    score INTEGER,                              -- 通知时的分数
    title TEXT,                                 -- 通知标题（教授/机会名，可回溯）
    digest_date TEXT,                           -- 触发所属 digest 日期
    merged INTEGER NOT NULL DEFAULT 0,          -- 1=当轮被合并进汇总通知（未单独弹）
    notified_at TEXT NOT NULL,
    PRIMARY KEY (item_type, item_id)
);
CREATE TABLE IF NOT EXISTS tracking (           -- v0.6 E-9：申请追踪看板的本地状态标记
    -- 说明：这是本地只读系统里唯一的"用户主动写入"，仅记录老板自己的私有进度标记，
    -- 与"邮箱只读""不外发"不冲突（不发任何对外消息、不代写不代发）。只由 CLI
    -- `radar.py track <item_type> <item_id> <status>` 写入；看板 HTML 只读展示。
    item_type TEXT NOT NULL,                    -- opportunity / mail / lead（与 match_scores 同口径）
    item_id INTEGER NOT NULL,
    status TEXT NOT NULL,                        -- unseen/interested/contacted/replied/closed
    note TEXT,                                   -- 老板自留备注（可空）
    updated_at TEXT NOT NULL,
    PRIMARY KEY (item_type, item_id)
);
CREATE TABLE IF NOT EXISTS events (             -- 进 digest 的事件流（新机会/新AP）
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,                         -- new_opportunity / new_ap
    dept TEXT,
    title TEXT NOT NULL,
    detail TEXT,
    url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    digest_date TEXT                            -- 进过哪天的 digest；NULL=未出过
);
"""


def connect(path=None):
    """path=None 用生产库；selftest 传临时路径实现隔离（不碰生产数据）。"""
    if path is None:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        path = config.DB_PATH
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn
