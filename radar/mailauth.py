# -*- coding: utf-8 -*-
"""邮箱 OAuth2 设备码授权（MSAL Python，公共客户端）。

铁律：登录动作永远由老板本人在浏览器完成——本模块只打印验证网址+设备码并等待，
绝不接触、不询问、不存储密码；拿到的只是 OAuth token，缓存在本机（文件权限 600）。

技术依据（代码注释即档案）：
- illinois.edu = M365 Exchange Online，IMAP+OAuth2 官方支持（answers.uillinois.edu #47615）
- 复用被租户信任的公共客户端注册：Thunderbird client_id
  9e5f94bc-e8a4-4e73-b8be-63364c29d753（Mozilla 公开注册，无 client_secret）
- scope = https://outlook.office.com/IMAP.AccessAsUser.All（M365 IMAP XOAUTH2 规范，
  learn.microsoft.com "Authenticate an IMAP, POP or SMTP connection using OAuth"）；
  offline_access/openid/profile 由 MSAL 自动附加（显式传保留 scope 会报错）
- 设备码流（RFC 8628）：适合无回调端口的本地 CLI，老板在任意浏览器完成登录+MFA
"""
import json
import logging
import os

from . import config

log = logging.getLogger("mailauth")


def _load_msal():
    import msal  # 延迟导入：未装 msal 时其余命令不受影响
    return msal


def _ensure_dirs():
    os.makedirs(config.MAIL_DIR, exist_ok=True)
    os.chmod(config.MAIL_DIR, 0o700)


def _load_cache(msal):
    cache = msal.SerializableTokenCache()
    if os.path.exists(config.MAIL_TOKEN_CACHE):
        cache.deserialize(open(config.MAIL_TOKEN_CACHE, encoding="utf-8").read())
    return cache


def _save_cache(cache):
    if not cache.has_state_changed:
        return
    _ensure_dirs()
    # 先落盘再收紧权限；token 是敏感凭据，600 只许本人读写
    with open(config.MAIL_TOKEN_CACHE, "w", encoding="utf-8") as f:
        f.write(cache.serialize())
    os.chmod(config.MAIL_TOKEN_CACHE, 0o600)


def _app(msal, cache):
    return msal.PublicClientApplication(
        config.MAIL["client_id"], authority=config.MAIL["authority"], token_cache=cache)


def has_token_cache():
    """digest 用：邮箱通道是否已接入（只看缓存文件存在与否，不发网络请求）。"""
    return os.path.exists(config.MAIL_TOKEN_CACHE)


def get_token(quiet=False):
    """静默取 token（缓存/refresh token 换新）。成功返回 (username, access_token)；
    没有可用授权返回 None——调用方必须优雅拒绝并提示先跑 mail-auth，不许崩溃。"""
    if not has_token_cache():
        return None
    try:
        msal = _load_msal()
    except ImportError:
        if not quiet:
            log.error("未安装 msal（.venv/bin/pip install msal）")
        return None
    cache = _load_cache(msal)
    app = _app(msal, cache)
    accounts = app.get_accounts()
    if not accounts:
        return None
    result = app.acquire_token_silent(config.MAIL["scopes"], account=accounts[0])
    _save_cache(cache)  # refresh token 轮换后回写
    if not result or "access_token" not in result:
        if not quiet:
            log.warning("token 静默续期失败（可能 refresh token 过期），请重跑 mail-auth")
        return None
    return accounts[0]["username"], result["access_token"]


def device_flow_auth(force=False):
    """设备码授权入口（radar.py mail-auth）。打印验证网址+设备码并阻塞等待老板
    在浏览器完成登录；成功后 token 缓存落盘（600）。返回 0/非 0 作退出码。"""
    msal = _load_msal()
    cache = _load_cache(msal)
    app = _app(msal, cache)

    if not force:
        got = get_token(quiet=True)
        if got:
            print("token 已有效（账户 %s），无需重复授权；如需换号跑 mail-auth --force。" % got[0])
            return 0

    flow = app.initiate_device_flow(scopes=config.MAIL["scopes"])
    if "user_code" not in flow:
        print("设备码流初始化失败：%s" % json.dumps(flow, ensure_ascii=False)[:400])
        return 2
    print("=" * 62)
    print("邮箱只读授权（登录由你本人完成，本系统不接触密码）：")
    print("  1. 在浏览器打开：%s" % flow["verification_uri"])
    print("  2. 输入设备码：  %s" % flow["user_code"])
    print("  3. 用 %s 登录并完成 MFA。" % config.MAIL["username_hint"])
    print("授权范围仅 IMAP 邮箱访问（本系统实现层强制只读）。等待完成中"
          "（%d 分钟内有效，Ctrl+C 取消）…" % (flow.get("expires_in", 900) // 60))
    print("=" * 62)
    result = app.acquire_token_by_device_flow(flow)  # 阻塞轮询直到完成/超时
    _save_cache(cache)
    if "access_token" in result:
        user = (result.get("id_token_claims") or {}).get("preferred_username", "?")
        print("授权成功：%s；token 缓存已存 %s（权限 600，仅本机）。" % (user, config.MAIL_TOKEN_CACHE))
        print("现在可跑：.venv/bin/python radar.py mail-scan")
        return 0
    print("授权未完成：%s - %s" % (result.get("error"), result.get("error_description", "")[:300]))
    return 2
