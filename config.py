#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置与常量（V1.2）：所有设备地址、超时、路径均来自环境变量，不在代码中硬编码。"""
import os
import secrets
from pathlib import Path

VERSION = "1.6.12"


def env(name: str, default: str) -> str:
    return os.getenv(name, default)


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def env_bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


# ---------------- 鉴权 ----------------
API_KEY = env("API_KEY", "").strip()
if not API_KEY:
    API_KEY = secrets.token_urlsafe(32)
    print(f"[INIT] 未设置 API_KEY，已自动生成: {API_KEY}", flush=True)
    print("[INIT] 请把该值写入 docker-compose.yml 的 API_KEY！", flush=True)
# 密钥轮换：旧密钥短期仍可用
API_KEY_PREVIOUS = env("API_KEY_PREVIOUS", "").strip()
# V1.1 兼容：允许 ?key= 查询参数；V1.2 建议关闭
ALLOW_QUERY_KEY = env_bool("ALLOW_QUERY_KEY", True)
ALLOWED_IPS = [x.strip() for x in env("ALLOWED_IPS", "").split(",") if x.strip()]

# ---- 内外网分层鉴权（V1.3）----
# 设计原则：默认公网、显式放行内网。公网一律强制密钥，内网网段可免密钥。
# 1) 可信内网网段（CIDR）。来自这些网段的请求可免密钥；多个用逗号分隔。
#    例：192.0.2.0/24,10.0.0.0/8。留空表示不豁免任何来源（最严格）。
LOCAL_NETWORKS = [x.strip() for x in env("LOCAL_NETWORKS", "").split(",") if x.strip()]

# 2) 可信反向代理 IP/CIDR。只有直连来源命中这里，才采信 X-Forwarded-For / X-Real-IP。
#    这是防伪造的关键：攻击者直连时即使伪造 XFF，也不会被信任。
#    例：127.0.0.1,172.18.0.0/16（docker 网关网段）。留空表示完全不采信转发头。
TRUSTED_PROXIES = [x.strip() for x in env("TRUSTED_PROXIES", "").split(",") if x.strip()]

# 3) 公网强制标记头。反向代理在把公网请求转发进来时注入该头，服务端看到即判定为公网，
#    即使来源 IP 属于内网网段也不豁免（防止公网流量经代理后被误判为内网而绕过鉴权）。
#    格式：HeaderName=Value；留空表示不启用。
PUBLIC_MARKER = env("PUBLIC_MARKER", "").strip()

# 4) 公网请求是否禁止 ?key= 传密钥（即使 ALLOW_QUERY_KEY=true）。公网建议始终 true。
PUBLIC_DENY_QUERY_KEY = env_bool("PUBLIC_DENY_QUERY_KEY", True)

# 5) 防爆破：同一 IP 累计鉴权失败达 AUTH_FAIL_LIMIT 次 → 永久封禁（F-58，落库持久化，
#    设置页 /api/admin/bans 可管理解封）；鉴权成功清零计数。窗口阈值用于门禁验证码触发。
AUTH_FAIL_LIMIT = env_int("AUTH_FAIL_LIMIT", 10)
AUTH_FAIL_WINDOW_SECONDS = env_int("AUTH_FAIL_WINDOW_SECONDS", 300)

# 5b) Web 门禁：鉴权失败累计达该次数后，验证密钥必须先过验证码（0 = 不启用）。
CAPTCHA_FAIL_THRESHOLD = env_int("CAPTCHA_FAIL_THRESHOLD", 3)

# 5c) IP 归属地查询（F-59）：免费源降级 + 缓存 7 天；关闭后仍记录访问 IP 但不查询归属地
IP_GEO_ENABLED = env_bool("IP_GEO_ENABLED", True)

# 6) 公网专用限流（比通用档严格）；0 表示沿用通用 RATE_LIMIT_PER_MINUTE。
#    默认值按家庭自托管 + 官方 App 的轮询密度校准：设备页每 20s 并发 6 个请求
#    （≈18/min）+ 任务页 5s 轮询（≈12/min），20/min 会把远程使用整个锁死（429），
#    故 V1.6.12 起放宽到 90/min、突发 20，鉴权与防爆破语义不变。
PUBLIC_RATE_LIMIT_PER_MINUTE = env_int("PUBLIC_RATE_LIMIT_PER_MINUTE", 90)
PUBLIC_RATE_LIMIT_BURST = env_int("PUBLIC_RATE_LIMIT_BURST", 20)

# ---------------- 服务 ----------------
LISTEN_HOST = env("LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = env_int("LISTEN_PORT", 8080)
MAX_BODY_MB = env_float("MAX_BODY_MB", 30)

# ---------------- 设备 ----------------
PRINTER_NAME = env("PRINTER_NAME", "homeprinter")
PRINTER_URI = env("PRINTER_URI", "ipp://192.0.2.127:631/ipp/print")
PRINTER_HOST = env("PRINTER_HOST", "192.0.2.127")
RAW_PORT = env_int("RAW_PORT", 9100)
PRINT_BACKEND = env("PRINT_BACKEND", "cups").lower()
DRY_RUN = env_bool("DRY_RUN", False)

# ---------------- 队列与超时 ----------------
MAX_QUEUE_LENGTH = env_int("MAX_QUEUE_LENGTH", 100)
MAX_CONCURRENT_PRINTS = env_int("MAX_CONCURRENT_PRINTS", 1)
PRINT_TIMEOUT_SECONDS = env_int("PRINT_TIMEOUT_SECONDS", 300)
SCAN_TIMEOUT_SECONDS = env_int("SCAN_TIMEOUT_SECONDS", 300)
CAPABILITY_CACHE_SECONDS = env_int("CAPABILITY_CACHE_SECONDS", 300)
DEVICE_STATUS_CACHE_SECONDS = env_int("DEVICE_STATUS_CACHE_SECONDS", 60)
RATE_LIMIT_PER_MINUTE = env_int("RATE_LIMIT_PER_MINUTE", 120)
RATE_LIMIT_BURST = env_int("RATE_LIMIT_BURST", 30)

# ---------------- 内置 Android 客户端 ----------------
# APK 在构建镜像时随代码一起 COPY 进来，不依赖 NAS 本地文件
APK_DIR = Path(os.getenv("APK_DIR", str(Path(__file__).resolve().parent / "apk")))
APK_MANIFEST = APK_DIR / "manifest.json"


# ---------------- 文件与限制 ----------------
BASE_DIR = Path(os.getenv("DATA_DIR", str(Path(__file__).resolve().parent / "data")))
DB_DIR = BASE_DIR / "db"
SCANS_DIR = BASE_DIR / "scans"
UPLOADS_DIR = BASE_DIR / "uploads"
TEMP_DIR = BASE_DIR / "temp"
LOGS_DIR = BASE_DIR / "logs"
BACKUPS_DIR = BASE_DIR / "backups"
# 预览目录：一次解析，Web/App 看的是服务端渲染的同一份，打印也用它
PREVIEWS_DIR = BASE_DIR / "previews"
# APK 自动更新缓存目录：网页检查更新时发现远端 APK 更新会下载到这里（随数据卷持久化）
APK_UPDATES_DIR = BASE_DIR / "apk_updates"
for _d in (DB_DIR, SCANS_DIR, UPLOADS_DIR, TEMP_DIR, LOGS_DIR, BACKUPS_DIR, PREVIEWS_DIR,
           APK_UPDATES_DIR):
    _d.mkdir(parents=True, exist_ok=True)

DB_PATH = DB_DIR / "jobs.sqlite"
MAX_FILES_PER_BATCH = env_int("MAX_FILES_PER_BATCH", 20)
MAX_BATCH_TOTAL_MB = env_float("MAX_BATCH_TOTAL_MB", 100)
MAX_PDF_PAGES = env_int("MAX_PDF_PAGES", 500)
MAX_SCAN_PAGES = env_int("MAX_SCAN_PAGES", 35)

# ---------------- 预览（一次解析，预览与打印同源）----------------
# 预览保留小时数：过期后自动清理，被未终结任务引用的会跳过（F-48）
PREVIEW_TTL_HOURS = env_int("PREVIEW_TTL_HOURS", 24)
# 整页渲染 DPI：110 在手机上看清晰，再高会让 NAS 渲染变慢
PREVIEW_RENDER_DPI = env_int("PREVIEW_RENDER_DPI", 110)
# ---- V1.4 F-50 预览资源限制 ----
# 单个预览文件上限（MB）；默认沿用 MAX_BODY_MB
PREVIEW_MAX_FILE_MB = env_float("PREVIEW_MAX_FILE_MB", MAX_BODY_MB)
# 单页渲染像素上限（宽×高），超限自动调低 DPI，防止超大页面撑爆内存
PREVIEW_MAX_PAGE_PIXELS = env_int("PREVIEW_MAX_PAGE_PIXELS", 6_000_000)
# 单页渲染预算秒数；超过即记录 slow_render 告警（线程渲染无法强杀，只能预警与限并发）
PREVIEW_RENDER_TIMEOUT_SECONDS = env_int("PREVIEW_RENDER_TIMEOUT_SECONDS", 30)
# 同时渲染的页数上限（信号量）；此前全局串行锁会被一个慢渲染阻塞所有预览接口
PREVIEW_MAX_CONCURRENT = env_int("PREVIEW_MAX_CONCURRENT", 2)
# 预览目录总占用软上限（MB），超限拒绝新建预览
PREVIEW_MAX_TOTAL_MB = env_float("PREVIEW_MAX_TOTAL_MB", 1024)
# 单来源（IP）TTL 内可持有的预览数量上限
PREVIEW_MAX_PER_CLIENT = env_int("PREVIEW_MAX_PER_CLIENT", 10)

# ---------------- 幂等与去重（V1.4 F-46）----------------
# Idempotency-Key 有效窗口；过期后同键可重新创建任务
IDEMPOTENCY_TTL_HOURS = env_int("IDEMPOTENCY_TTL_HOURS", 24)
# 无幂等键时，同文件+份数+打印机的未失败任务在该窗口内视为重复提交；0 关闭
DUPLICATE_WINDOW_MINUTES = env_int("DUPLICATE_WINDOW_MINUTES", 5)

# ---------------- 数据备份（V1.4 F-55）----------------
BACKUP_ENABLED = env_bool("BACKUP_ENABLED", True)
# 自动备份间隔小时数（worker 清理循环里按此判断是否到期）
BACKUP_INTERVAL_HOURS = env_int("BACKUP_INTERVAL_HOURS", 24)
# 备份保留天数（按备份目录名日期判断）
BACKUP_KEEP_DAYS = env_int("BACKUP_KEEP_DAYS", 7)

# ---------------- 保留与清理 ----------------
JOB_RETENTION_DAYS = env_int("JOB_RETENTION_DAYS", 90)
SCAN_RETENTION_DAYS = env_int("SCAN_RETENTION_DAYS", 30)
SCAN_RETENTION_FOREVER = env_bool("SCAN_RETENTION_FOREVER", False)
UPLOAD_RETENTION_HOURS = env_int("UPLOAD_RETENTION_HOURS", 24)
TEMP_RETENTION_HOURS = env_int("TEMP_RETENTION_HOURS", 12)
CLEANUP_INTERVAL_SECONDS = env_int("CLEANUP_INTERVAL_SECONDS", 3600)

# ---------------- 回调安全 ----------------
CALLBACK_ALLOW_PRIVATE = env_bool("CALLBACK_ALLOW_PRIVATE", False)
CALLBACK_ALLOWED_HOSTS = [x.strip().lower() for x in env("CALLBACK_ALLOWED_HOSTS", "").split(",") if x.strip()]
CALLBACK_SECRET = env("CALLBACK_SECRET", "") or API_KEY
CALLBACK_TIMEOUT_SECONDS = env_int("CALLBACK_TIMEOUT_SECONDS", 10)
CALLBACK_MAX_RETRIES = env_int("CALLBACK_MAX_RETRIES", 3)

# ---------------- 设备状态 ----------------
LOW_INK_THRESHOLD = env_int("LOW_INK_THRESHOLD", 20)

# ---------------- 墨水长期监控 ----------------
# 后台线程按 INK_POLL_MINUTES 采样，写入 SQLite，用于趋势与剩余天数估算
INK_MONITOR_ENABLED = env_bool("INK_MONITOR_ENABLED", True)
INK_POLL_MINUTES = env_int("INK_POLL_MINUTES", 30)
# 首次启动立即采样一次，之后按周期执行
INK_POLL_ON_START = env_bool("INK_POLL_ON_START", True)
# 告警阈值（百分比）
INK_LOW_THRESHOLD = env_int("INK_LOW_THRESHOLD", LOW_INK_THRESHOLD)
INK_CRITICAL_THRESHOLD = env_int("INK_CRITICAL_THRESHOLD", 5)
# 按日耗速率推算，剩余天数低于该值时提前预警；0 表示关闭预测告警
INK_FORECAST_DAYS = env_int("INK_FORECAST_DAYS", 10)
# 同一支墨水同一级别告警的最小间隔，避免刷屏
INK_ALERT_COOLDOWN_HOURS = env_int("INK_ALERT_COOLDOWN_HOURS", 12)
# 单次采样内墨量骤降超过该百分点，判定为异常（漏墨/误报）
INK_SUDDEN_DROP = env_int("INK_SUDDEN_DROP", 10)
# 采样保留天数
INK_SAMPLE_RETENTION_DAYS = env_int("INK_SAMPLE_RETENTION_DAYS", 180)
# 连续离线多少次后告警
INK_OFFLINE_ALERT_AFTER = env_int("INK_OFFLINE_ALERT_AFTER", 3)

# ---- 通知渠道（Webhook 与邮件，两者可同时启用）----
# 支持类型：generic / wecom（企业微信机器人）/ dingtalk / feishu / serverchan / bark / ntfy / telegram
NOTIFY_WEBHOOK_URL = env("NOTIFY_WEBHOOK_URL", "").strip()
NOTIFY_WEBHOOK_TYPE = env("NOTIFY_WEBHOOK_TYPE", "generic").strip().lower()
# 钉钉机器人「加签」密钥：钉钉后台勾选加签后会给出 SEC 开头的 secret。
# 留空表示按普通 Webhook 发送（未开启加签的机器人）；填写后自动对每次请求签名。
NOTIFY_WEBHOOK_SECRET = env("NOTIFY_WEBHOOK_SECRET", "").strip()
# telegram 需要 chat_id；bark 直接把 token 放在 URL 里即可
NOTIFY_TELEGRAM_CHAT_ID = env("NOTIFY_TELEGRAM_CHAT_ID", "").strip()
NOTIFY_TIMEOUT_SECONDS = env_int("NOTIFY_TIMEOUT_SECONDS", 10)

NOTIFY_EMAIL_ENABLED = env_bool("NOTIFY_EMAIL_ENABLED", False)
NOTIFY_EMAIL_HOST = env("NOTIFY_EMAIL_HOST", "").strip()
NOTIFY_EMAIL_PORT = env_int("NOTIFY_EMAIL_PORT", 465)
NOTIFY_EMAIL_SSL = env_bool("NOTIFY_EMAIL_SSL", True)
NOTIFY_EMAIL_STARTTLS = env_bool("NOTIFY_EMAIL_STARTTLS", False)
NOTIFY_EMAIL_USER = env("NOTIFY_EMAIL_USER", "").strip()
NOTIFY_EMAIL_PASSWORD = env("NOTIFY_EMAIL_PASSWORD", "")
NOTIFY_EMAIL_TO = [x.strip() for x in env("NOTIFY_EMAIL_TO", "").split(",") if x.strip()]
NOTIFY_EMAIL_FROM = env("NOTIFY_EMAIL_FROM", NOTIFY_EMAIL_USER).strip()

# 允许的打印文件后缀（仅作初步筛选，最终以魔数检测为准）
ALLOWED_SUFFIXES = {
    ".pdf", ".txt", ".log", ".csv", ".html", ".htm", ".md", ".rtf",
    ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff",
    ".ps", ".pcl", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
}

# ---------------- 构建标识与镜像更新检查（V1.6.6）----------------
# 镜像构建时由 CI 注入：BUILD_SHA=提交号、BUILD_TIME=构建时间（ISO8601）。
# 容器跑起来后这两个值只读，用来判断「镜像是不是最新」。
BUILD_SHA = env("BUILD_SHA", "").strip()
BUILD_TIME = env("BUILD_TIME", "").strip()
IMAGE_REF = env("IMAGE_REF", "ghcr.io/zhangshengsheng/home-print-server:latest").strip()
# 检查更新时对比的仓库与分支（公开仓库无需 token；私有仓库传 GITHUB_TOKEN）
GITHUB_REPO = env("GITHUB_REPO", "zhangshengsheng/home-print-server").strip()
GITHUB_BRANCH = env("GITHUB_BRANCH", "main").strip()
GITHUB_TOKEN = env("GITHUB_TOKEN", "").strip()
# 更新检查结果缓存秒数，避免网页反复点导致 GitHub 限流
UPDATE_CHECK_TTL = env_int("UPDATE_CHECK_TTL", 300)
# 自定义检查地址（可选）：返回 {"sha": "...", "version": "1.6.7"} 或纯文本提交号/版本号。
# 用于 NAS 完全连不上 GitHub 时，走自己的中转 / 内网静态文件。
UPDATE_CHECK_URL = env("UPDATE_CHECK_URL", "").strip()
# 单次更新检查每个数据源的超时秒数
UPDATE_CHECK_TIMEOUT = env_int("UPDATE_CHECK_TIMEOUT", 5)
# 网页检查更新时是否顺带检查并自动下载远端新 APK（下载后 /api/app/download 即为最新版）
APK_AUTO_UPDATE = env_bool("APK_AUTO_UPDATE", True)
# APK 下载超时秒数（APK 数 MB，NAS 带宽慢时给足时间）
APK_DOWNLOAD_TIMEOUT = env_int("APK_DOWNLOAD_TIMEOUT", 60)
