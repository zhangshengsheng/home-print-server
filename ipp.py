#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""最小 IPP 客户端：直接向打印机查询 Get-Printer-Attributes。

相比解析 lpstat 文本，IPP 返回的是设备自身状态，更权威：
printer-state(3=空闲/4=处理中/5=停止)、printer-state-reasons、accepting-jobs、
queued-job-count、make-and-model 等。仅用标准库，不依赖 CUPS 客户端。
"""
import socket
import struct
import threading
from urllib.parse import urlparse

import config
from errors import ApiError

_STATE_MAP = {3: ("idle", "空闲"), 4: ("printing", "打印中"), 5: ("stopped", "已停止")}

# printer-state-reasons 常见值 -> 中文
_REASON_MAP = {
    "none": "正常",
    "media-empty": "缺纸",
    "media-needed": "需要装纸",
    "media-jam": "卡纸",
    "media-low": "纸张不足",
    "cover-open": "舱门打开",
    "door-open": "舱门打开",
    "interlock-open": "联锁打开",
    "ink-low": "墨量低",
    "ink-empty": "墨水耗尽",
    "marker-supply-low": "耗材不足",
    "marker-supply-empty": "耗材耗尽",
    "paused": "已暂停",
    "offline-report": "离线",
    "shutdown": "已关机",
    "moving-to-paused": "正在暂停",
    "timed-out": "超时",
    "service-requested": "需要维护",
    "jam": "卡纸",
}

_TIMEOUT = 5
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()
_CACHE_SECONDS = 10


def _attr(tag: int, name: str, value: str) -> bytes:
    n = name.encode()
    v = value.encode()
    return struct.pack(">BH", tag, len(n)) + n + struct.pack(">H", len(v)) + v


def _endpoint() -> tuple[str, int, str]:
    uri = urlparse(config.PRINTER_URI)
    host = uri.hostname or config.PRINTER_HOST
    port = uri.port or 631
    path = uri.path or "/ipp/print"
    return host, port, path


def _ipp_tags() -> dict:
    return {
        0x01: "operation", 0x02: "job", 0x04: "printer", 0x05: "unsupported",
        0x21: "integer", 0x22: "boolean", 0x23: "enum", 0x41: "text",
        0x42: "name", 0x44: "keyword", 0x45: "uri", 0x47: "charset",
        0x48: "language", 0x49: "mime",
    }


def _post(name: str, operation: int, extra: bytes) -> bytes:
    host, port, path = _endpoint()
    body = (
        struct.pack(">BBHI", 2, 0, operation, 1)
        + b"\x01"
        + _attr(0x47, "attributes-charset", "utf-8")
        + _attr(0x48, "attributes-natural-language", "en")
        + _attr(0x45, "printer-uri", f"ipp://{host}:{port}{path}")
        + extra
        + b"\x03"
    )
    with socket.create_connection((host, port), timeout=_TIMEOUT) as s:
        s.sendall(
            f"POST {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
            f"Content-Type: application/ipp\r\nContent-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n".encode() + body
        )
        raw = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            raw += chunk
    _, _, payload = raw.partition(b"\r\n\r\n")
    return payload


def _parse(payload: bytes) -> dict:
    """解析 IPP 响应为 {属性名: [值...]}。"""
    tags = _ipp_tags()
    out: dict[str, list] = {}
    if len(payload) < 8:
        return out
    pos = 8
    last_name = ""
    while pos < len(payload):
        tag = payload[pos]
        pos += 1
        if tag == 0x03:
            break
        if tag in (0x01, 0x02, 0x04, 0x05):
            continue
        if pos + 2 > len(payload):
            break
        nlen = struct.unpack(">H", payload[pos:pos + 2])[0]
        pos += 2
        name = payload[pos:pos + nlen].decode("utf-8", "replace")
        pos += nlen
        if not name:
            name = last_name  # 同名的多值属性
        last_name = name
        if pos + 2 > len(payload):
            break
        vlen = struct.unpack(">H", payload[pos:pos + 2])[0]
        pos += 2
        raw = payload[pos:pos + vlen]
        pos += vlen
        kind = tags.get(tag, "")
        if kind == "integer" or kind == "enum":
            value = struct.unpack(">i", raw)[0] if len(raw) == 4 else raw
        elif kind == "boolean":
            value = bool(raw[0]) if raw else None
        else:
            value = raw.decode("utf-8", "replace")
        out.setdefault(name, []).append(value)
    return out


def get_attributes(*, refresh: bool = False) -> dict:
    """查询设备属性。失败返回 {"available": False}，不抛异常。"""
    import time
    key = "attrs"
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and not refresh and now - hit[0] < _CACHE_SECONDS:
            return hit[1]

    wanted = ["printer-state", "printer-state-reasons", "printer-is-accepting-jobs",
              "queued-job-count", "printer-make-and-model", "printer-up-time",
              "document-format-supported", "media-default"]
    extra = b"".join(_attr(0x44, "requested-attributes", w) for w in wanted)
    try:
        attrs = _parse(_post("attrs", 0x000B, extra))
    except (OSError, socket.timeout, ApiError):
        result = {"available": False}
        with _lock:
            _cache[key] = (now, result)
        return result

    def one(name, default=None):
        v = attrs.get(name)
        return v[0] if v else default

    state_code = one("printer-state")
    state, state_label = _STATE_MAP.get(state_code, ("unknown", "未知"))
    reasons_raw = attrs.get("printer-state-reasons") or []
    reasons = [{"code": r, "label": _REASON_MAP.get(r, r)} for r in reasons_raw if r != "none"]

    result = {
        "available": True,
        "state": state,
        "state_label": state_label,
        "state_code": state_code,
        "reasons": reasons,
        "accepting_jobs": one("printer-is-accepting-jobs"),
        "queued_jobs": one("queued-job-count"),
        "make_and_model": one("printer-make-and-model"),
        "up_time_seconds": one("printer-up-time"),
        "media_default": one("media-default"),
        "formats": attrs.get("document-format-supported") or [],
    }
    with _lock:
        _cache[key] = (now, result)
    return result
