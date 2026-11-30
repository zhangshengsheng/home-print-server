#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Web 门禁验证码：零依赖的 SVG 算术验证码。

为什么自制：服务端坚持「仅标准库 + 预览库」的依赖面，也不引入 reCAPTCHA 之类的
外部服务（家庭网络访问 Google 不稳定）。算术题不追求抗专业 OCR——真正的防线
是 API Key 本身，验证码只是把「脚本批量试 key」的门槛从 0 提升到「每次都要解析
题目并计算」，配合「错 3 次强制验证码」显著拉高爆破成本。

内存态：{captcha_id: (answer, expires)}；一次性使用（无论对错都作废，防重放），
5 分钟过期，容量上限 1000，超限整体清空（门禁场景流量极低，够用）。
"""

from __future__ import annotations

import secrets
import threading
import time

TTL_SECONDS = 300
_MAX_STORE = 1000

_store: dict[str, tuple[int, float]] = {}
_lock = threading.Lock()


def new() -> dict:
    """生成一道算术题，返回 {captcha_id, svg, ttl}。"""
    a = secrets.randbelow(90) + 10      # 10~99
    b = secrets.randbelow(89) + 1       # 1~89
    if secrets.randbelow(2):
        question, answer = f"{a} + {b}", a + b
    else:
        if b > a:
            a, b = b, a
        question, answer = f"{a} − {b}", a - b
    cid = "cap_" + secrets.token_hex(12)
    now = time.monotonic()
    with _lock:
        for k in [k for k, (_, exp) in _store.items() if exp <= now]:
            _store.pop(k, None)
        if len(_store) >= _MAX_STORE:
            _store.clear()
        _store[cid] = (answer, now + TTL_SECONDS)
    return {"captcha_id": cid, "svg": _render(question), "ttl": TTL_SECONDS}


def verify(cid: str, text: str) -> bool:
    """校验答案；一次性消费，不存在的/已过期/已用过的 id 一律失败。"""
    if not cid or not text:
        return False
    with _lock:
        item = _store.pop(str(cid), None)
    if not item:
        return False
    answer, expires = item
    if expires <= time.monotonic():
        return False
    try:
        return int(str(text).strip()) == answer
    except ValueError:
        return False


def _render(question: str) -> str:
    """把题目画成 SVG：逐字符错位旋转 + 干扰线。自带浅色底，深浅色页面都可嵌入。"""
    chars = list(question)
    spans = []
    x = 18.0
    for ch in chars:
        if ch == " ":
            x += 12.0
            continue
        rot = secrets.randbelow(29) - 14          # -14°~14°
        dy = secrets.randbelow(7) - 3             # ±3px
        spans.append(
            f'<text x="{x:.0f}" y="{40 + dy}" transform="rotate({rot} {x:.0f} {40 + dy})" '
            f'font-family="Georgia, serif" font-size="30" font-weight="bold" '
            f'fill="#1f2937">{ch}</text>'
        )
        x += 30.0 if (ch.isdigit() or ch in "+−") else 16.0
    width = int(x + 16)
    lines = []
    for _ in range(3):
        x1, y1 = secrets.randbelow(width), secrets.randbelow(70)
        x2, y2 = secrets.randbelow(width), secrets.randbelow(70)
        cx, cy = secrets.randbelow(width), secrets.randbelow(70)
        shade = secrets.choice(["#cbd5e1", "#94a3b8", "#cbd5e1"])
        lines.append(
            f'<path d="M {x1} {y1} Q {cx} {cy} {x2} {y2}" stroke="{shade}" '
            f'stroke-width="1.5" fill="none" opacity="0.8"/>'
        )
    dots = "".join(
        f'<circle cx="{secrets.randbelow(width)}" cy="{secrets.randbelow(70)}" '
        f'r="1.4" fill="#94a3b8" opacity="0.7"/>'
        for _ in range(12)
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="70" '
        f'viewBox="0 0 {width} 70" role="img" aria-label="验证码">'
        f'<rect width="{width}" height="70" rx="8" fill="#f1f5f9"/>'
        + "".join(lines) + dots + "".join(spans) + "</svg>"
    )
