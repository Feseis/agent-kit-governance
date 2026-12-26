"""网络策略：访问资料默认放行；依赖安装/外网拉取默认需显式授权。"""
from __future__ import annotations

import re

import _common as C

HTTP_PATTERNS = [
    r"\b(curl|wget)\b",
    r"\binvoke-webrequest\b",
    r"\binvoke-restmethod\b",
    r"\biwr\b",
    r"\birm\b",
    r"\b(start-bitstransfer)\b",
]

INSTALL_PATTERNS = [
    r"\bpip3?\s+install\b",
    r"\bpython[0-9.]*\s+-m\s+pip\s+install\b",
    r"\b(uv|poetry|conda)\s+(pip\s+)?(install|add|sync)\b",
    r"\b(npm|pnpm|yarn)\s+(i|install|add)\b",
    r"\bgit\s+(clone|fetch|pull|submodule)\b",
    r"\bdocker\s+(pull|run|build)\b",
    r"\b(apt|apt-get|brew|choco|winget|scoop)\s+(install|upgrade|update)\b",
    r"\bgradlew?(\.bat)?\s+.*\bdependencies\b",
    r"\bmvn\s+dependency",
]

NET_PATTERNS = HTTP_PATTERNS + INSTALL_PATTERNS


def authorized(event: dict = None) -> bool:
    sess = str((event or {}).get("session_id") or "")
    if C.download_allowed(sess):
        return True
    return bool(C.load_config().get("allow_network"))


def check(event: dict) -> tuple:
    """返回 (code, rule, reason, hint)；None 表示通过。"""
    cmd = C.extract_command(event)
    if not cmd or not C.matches_any(cmd, NET_PATTERNS):
        return None
    try:
        import cmd_policy as P
        if P.analyze(cmd).get("all_read"):
            return None                    # 只读命令（如 grep "curl" 文档）不发起下载
    except Exception:
        pass
    if authorized(event):
        return None
    # 访问资料（HTTP 客户端请求）默认放行；写盘/上传由普通写操作与模式判定约束。
    # 只有依赖安装/拉取仍需显式授权。
    if C.matches_any(cmd, INSTALL_PATTERNS):
        return (C.DENY, "R-NET-NOAUTH",
                "未授权的依赖安装/拉取",
                "依赖安装默认需授权：mode.py set --msg '... do' --allow-download，或改 config.json 的 allow_network；资料访问（curl/WebFetch 等）默认已放行")
    return None
