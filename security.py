#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安全模块（V1.2 §8）：文件名净化、魔数识别、回调 SSRF 防护、HMAC 签名与限流。"""
import hashlib
import hmac
import ipaddress
import re
import socket
import threading
import time
import zipfile
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlparse

import config
from errors import ApiError, forbidden, invalid_parameter, rate_limited, unsupported_format

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff ]")


def sanitize_filename(name: str, default: str = "job.bin") -> str:
    """净化文件名：去路径、去控制字符、限制字符集合与长度。"""
    if not name:
        return default
    name = str(name).replace("\\", "/").split("/")[-1]
    name = _CONTROL_CHARS.sub("", name).strip()
    name = _SAFE_NAME.sub("_", name)
    name = name.strip(". ") or default
    return name[:200]


def request_hash(payload: dict) -> str:
    """幂等键对应的请求内容摘要。"""
    raw = repr(sorted((k, str(v)) for k, v in payload.items())).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def detect_file_kind(path: str | Path) -> tuple[str, str, str]:
    """基于文件头识别类型，返回 (kind, mime, confidence)。不信任扩展名。"""
    p = Path(path)
    with p.open("rb") as f:
        head = f.read(8192)
    if head.startswith(b"%PDF-"):
        return "pdf", "application/pdf", "device_reported"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "image/png", "device_reported"
    if head.startswith(b"\xff\xd8\xff"):
        return "image", "image/jpeg", "device_reported"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "image", "image/tiff", "device_reported"
    if head.startswith(b"BM"):
        return "image", "image/bmp", "estimated"
    if head.startswith(b"%!PS"):
        return "postscript", "application/postscript", "device_reported"
    if head.startswith(b"\x1b%-12345X") or head.startswith(b"\x1bE"):
        return "pcl", "application/vnd.hp-pcl", "estimated"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(p) as z:
                names = set(z.namelist())
                if "word/document.xml" in names:
                    return "office", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "device_reported"
                if "xl/workbook.xml" in names:
                    return "office", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "device_reported"
                if "ppt/presentation.xml" in names:
                    return "office", "application/vnd.openxmlformats-officedocument.presentationml.presentation", "device_reported"
                # 压缩炸弹检查：累计解压大小
                total = sum(i.file_size for i in z.infolist())
                if total > config.MAX_BODY_MB * 1024 * 1024 * 10:
                    raise unsupported_format("压缩包解压后体积异常，已拒绝")
        except (zipfile.BadZipFile, OSError):
            pass
        return "unknown", "application/octet-stream", "unknown"
    try:
        head.decode("utf-8")
        return "text", "text/plain", "estimated"
    except UnicodeDecodeError:
        return "unknown", "application/octet-stream", "unknown"


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return True
    if ip.is_private:
        return True
    return False


def validate_callback_url(url: str) -> str:
    """F-36 SSRF 防护：HTTPS、拒绝内网/回环/元数据地址、DNS 解析后校验、白名单 host。"""
    if not url or not isinstance(url, str):
        raise invalid_parameter("callback_url 必须是字符串")
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        raise invalid_parameter("callback_url 只允许 HTTPS")
    host = (parsed.hostname or "").lower()
    if not host:
        raise invalid_parameter("callback_url 缺少主机名")
    if parsed.username or parsed.password:
        raise invalid_parameter("callback_url 不允许包含用户名/密码")
    allowed = config.CALLBACK_ALLOWED_HOSTS
    if allowed and host not in allowed and not any(host.endswith("." + h.lstrip(".")) for h in allowed):
        raise forbidden("callback_url 主机不在白名单中")
    if not config.CALLBACK_ALLOW_PRIVATE and not allowed:
        # 先检查字面量 IP
        try:
            literal = ipaddress.ip_address(host)
            if _is_forbidden_ip(literal):
                raise forbidden("callback_url 不允许指向内网/回环/链路本地地址")
        except ValueError:
            pass
        # DNS 解析后校验，防止域名指向内网
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
        except socket.gaierror:
            raise invalid_parameter("callback_url 域名解析失败")
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if _is_forbidden_ip(ip):
                raise forbidden("callback_url 解析到不允许的 IP 地址")
    return url


def sign_callback(payload: bytes, secret: str | None = None) -> str:
    return hmac.new((secret or config.CALLBACK_SECRET).encode("utf-8"), payload, hashlib.sha256).hexdigest()


class RateLimiter:
    """内存滑动窗口限流（按 API Key/IP）。"""
    def __init__(self, per_minute: int, burst: int):
        self.per_minute = per_minute
        self.burst = burst
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str):
        now = time.monotonic()
        with self._lock:
            dq = self._hits[key]
            while dq and dq[0] <= now - 60:
                dq.popleft()
            if len(dq) >= self.per_minute or (len(dq) >= self.burst and now - (dq[-1] if dq else 0) < 1):
                raise rate_limited()
            dq.append(now)


def check_storage(min_free_mb: float = 50) -> None:
    """上传/扫描前检查可用空间，避免产生损坏文件。"""
    import shutil
    free_mb = shutil.disk_usage(config.BASE_DIR).free / (1024 * 1024)
    if free_mb < min_free_mb:
        raise ApiError(503, "storage_unavailable", "存储空间不足", {"free_mb": round(free_mb, 1)})
