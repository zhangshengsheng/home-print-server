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
from datetime import datetime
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
        if self.per_minute <= 0:
            return
        now = time.monotonic()
        with self._lock:
            dq = self._hits[key]
            # 60 秒滑动窗口
            while dq and dq[0] <= now - 60:
                dq.popleft()
            # 1 秒瞬时突发保护：统计最近 1 秒内的命中数，超过 burst 才拒绝。
            # 注意不要写成"窗口内累计超过 burst 就要求 1 秒间隔"——那会让
            # 页面刷新几次后（累计命中 > burst）正常请求被大面积 429。
            recent = 0
            for hit in reversed(dq):
                if now - hit >= 1.0:
                    break
                recent += 1
            if len(dq) >= self.per_minute or recent >= self.burst:
                raise rate_limited()
            dq.append(now)


# ---------------- 内外网分层鉴权（V1.3）----------------

def _parse_networks(values: list[str]) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    nets = []
    for v in values:
        try:
            nets.append(ipaddress.ip_network(v, strict=False))
        except ValueError:
            print(f"[SEC] 忽略无效网段配置: {v}", flush=True)
    return nets


def _as_ip(value: str):
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def _ip_in_networks(ip, networks) -> bool:
    return any(ip in net for net in networks)


def client_ip(remote_addr: str, headers) -> str:
    """解析真实客户端 IP。

    关键点：只有直连来源（remote_addr）命中 TRUSTED_PROXIES 时，才采信转发头。
    攻击者直连时即便伪造 X-Forwarded-For/X-Real-IP 也无效，因为 remote_addr 不可信。
    XFF 从右向左跳过可信代理，取最右侧的非可信地址作为真实客户端。
    """
    trusted = _parse_networks(config.TRUSTED_PROXIES)
    direct = _as_ip(remote_addr)
    if direct is None or not _ip_in_networks(direct, trusted):
        return remote_addr

    # 直连来源可信：解析 X-Forwarded-For（最多 50 跳，防超长头消耗）
    xff = str(headers.get("X-Forwarded-For", "") or "")
    candidates = [c.strip() for c in xff.split(",") if c.strip()][:50]
    real_ip = None
    for cand in reversed(candidates):
        ip = _as_ip(cand)
        if ip is None:
            continue
        if _ip_in_networks(ip, trusted):
            continue
        real_ip = str(ip)
        break
    if real_ip:
        return real_ip
    xreal = str(headers.get("X-Real-IP", "") or "").strip()
    if _as_ip(xreal):
        return xreal
    return remote_addr


def _marker_matches(headers) -> bool:
    """公网标记头是否命中。格式 HeaderName=Value；Value 为空则只要头存在即命中。"""
    marker = config.PUBLIC_MARKER
    if not marker or "=" not in marker:
        return False
    name, _, value = marker.partition("=")
    name, value = name.strip(), value.strip()
    if not name:
        return False
    actual = headers.get(name)
    if actual is None:
        return False
    if not value:
        return True
    return str(actual).strip().lower() == value.lower()


def is_public_client(ip: str, headers) -> bool:
    """判定请求是否来自公网。默认公网，只有显式命中内网网段才豁免。

    优先级：
    1. 反向代理注入的公网标记头 → 一定是公网（防止代理后的内网 IP 被误判豁免）
    2. 命中 LOCAL_NETWORKS → 内网
    3. 其余一律公网
    """
    if _marker_matches(headers):
        return True
    parsed = _as_ip(ip)
    if parsed is None:
        return True
    return not _ip_in_networks(parsed, _parse_networks(config.LOCAL_NETWORKS))


class LoginGuard:
    """鉴权失败防爆破（V1.6.12 F-58 改为永久封禁）。

    - 窗口计数（_fails）：验证码触发依据（达到 CAPTCHA_FAIL_THRESHOLD 强制验证码）；
    - 累计计数（_totals）：同一 IP 累计失败达 limit 次即永久封禁（落库，重启不失效）；
      鉴权成功时清零计数，防止家人偶发输错积累到阈值；
    - ban_hook(ip, note)：封禁落库回调（store.add_banned_ip），unban 由管理接口驱动；
    - AUTH_BAN_SECONDS 临时封禁语义已废弃，被「累计封禁 + 管理解封」取代。
    """

    def __init__(self, limit: int, window: int, ban_hook=None):
        self.limit = limit
        self.window = window
        self._ban_hook = ban_hook
        self._fails: dict[str, deque[float]] = defaultdict(deque)   # 窗口内失败（验证码触发）
        self._totals: dict[str, int] = defaultdict(int)             # 累计失败（封禁触发）
        self._banned: dict[str, str] = {}                           # ip -> 封禁时间（内存缓存）
        self._lock = threading.Lock()
        self._max_ips = 5000

    def load_banned(self, rows: list[dict]):
        """启动时从数据库预载永久封禁列表。"""
        with self._lock:
            for r in rows or []:
                if r.get("ip"):
                    self._banned[r["ip"]] = r.get("banned_at", "")

    def check(self, ip: str):
        if ip in self._banned:
            raise ApiError(403, "ip_banned",
                           "该 IP 已被永久封禁（鉴权失败次数过多）",
                           {"banned_at": self._banned.get(ip, "")})

    def record_failure(self, ip: str):
        if self.limit <= 0:
            return
        now = time.monotonic()
        with self._lock:
            dq = self._fails[ip]
            while dq and dq[0] <= now - self.window:
                dq.popleft()
            dq.append(now)
            self._totals[ip] = self._totals.get(ip, 0) + 1
            if self._totals[ip] >= self.limit and ip not in self._banned:
                self._banned[ip] = datetime.now().astimezone().isoformat(timespec="seconds")
                if self._ban_hook:
                    try:
                        self._ban_hook(ip, "累计鉴权失败 %d 次" % self._totals[ip])
                    except Exception:
                        pass  # 落库失败不阻断请求处理，重启后内存封禁仍在
            # 防止内存无界增长
            if len(self._totals) > self._max_ips:
                for old in list(self._totals.keys())[:self._max_ips // 2]:
                    if old != ip and old not in self._banned:
                        self._totals.pop(old, None)
                        self._fails.pop(old, None)

    def clear(self, ip: str):
        """鉴权成功后清零失败计数（不影响已生效的永久封禁）。"""
        with self._lock:
            self._fails.pop(ip, None)
            self._totals.pop(ip, None)

    def fail_count(self, ip: str) -> int:
        """窗口内当前累计的鉴权失败次数（供门禁验证码触发判断）。"""
        if self.limit <= 0:
            return 0
        now = time.monotonic()
        with self._lock:
            dq = self._fails.get(ip)
            if not dq:
                return 0
            while dq and dq[0] <= now - self.window:
                dq.popleft()
            return len(dq)

    def ban(self, ip: str, note: str = "") -> bool:
        """手动封禁（管理接口调用）；返回是否新增。"""
        if not ip:
            return False
        with self._lock:
            existed = ip in self._banned
            self._banned.setdefault(ip, datetime.now().astimezone().isoformat(timespec="seconds"))
        if self._ban_hook and not existed:
            try:
                self._ban_hook(ip, note or "手动封禁")
            except Exception:
                pass
        return not existed

    def unban(self, ip: str) -> bool:
        """解封（管理接口调用）：移除内存标记与计数，返回是否确实存在。"""
        with self._lock:
            existed = self._banned.pop(ip, None) is not None
            self._totals.pop(ip, None)
            self._fails.pop(ip, None)
        return existed

    def is_banned(self, ip: str) -> bool:
        with self._lock:
            return ip in self._banned


def check_storage(min_free_mb: float = 50) -> None:
    """上传/扫描前检查可用空间，避免产生损坏文件。"""
    import shutil
    free_mb = shutil.disk_usage(config.BASE_DIR).free / (1024 * 1024)
    if free_mb < min_free_mb:
        raise ApiError(503, "storage_unavailable", "存储空间不足", {"free_mb": round(free_mb, 1)})
