"""运行时设置中心。

设计要点：
1. 持久化到 DATA_DIR/settings.json，容器重启后保留；
2. 环境变量只作为「出厂默认值」，用户在设置页改过之后以文件为准；
3. 所有写入都过校验，非法值直接拒绝，不做静默纠正；
4. Webhook 地址属于敏感信息，读接口只返回掩码，不回传明文。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Any

import config

_PATH = config.BASE_DIR / "settings.json"
_LOCK = threading.RLock()
_cache: dict | None = None

# 通知渠道白名单，与 inkmonitor.send_webhook 支持的实现保持一致
WEBHOOK_TYPES = ("generic", "wecom", "dingtalk", "feishu", "serverchan", "bark", "ntfy", "telegram")

COLOR_MODES = ("color", "monochrome", "")
MEDIA_SIZES = ("A4", "A5", "B5", "Letter", "")
DUPLEX_MODES = ("none", "long_edge", "short_edge", "")


def defaults() -> dict:
    """出厂默认值，来源于环境变量。"""
    return {
        "print": {
            "copies": 1,
            "color_mode": "color",
            "media_size": "A4",
            "duplex": "none",
        },
        "files": {
            "archive_enabled": True,
            "keep_days": 365,
        },
        "monitor": {
            "enabled": bool(config.INK_MONITOR_ENABLED),
            "interval_minutes": int(config.INK_POLL_MINUTES),
            "low_threshold": int(config.INK_LOW_THRESHOLD),
            "critical_threshold": int(config.INK_CRITICAL_THRESHOLD),
            "forecast_days": int(config.INK_FORECAST_DAYS),
        },
        "notify": {
            "webhook_type": config.NOTIFY_WEBHOOK_TYPE or "generic",
            "webhook_url": config.NOTIFY_WEBHOOK_URL or "",
            "webhook_secret": config.NOTIFY_WEBHOOK_SECRET or "",
        },
    }


def _deep_merge(base: dict, patch: dict) -> dict:
    out = json.loads(json.dumps(base))
    for group, values in (patch or {}).items():
        if group not in out or not isinstance(values, dict):
            continue
        for key, value in values.items():
            if isinstance(out[group], dict) and key in out[group]:
                out[group][key] = value
    return out


def _as_int(value, field: str, lo: int, hi: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} 必须是整数")
    if not lo <= number <= hi:
        raise ValueError(f"{field} 必须在 {lo}–{hi} 之间")
    return number


def _as_bool(value, field: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, str)):
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    raise ValueError(f"{field} 必须是布尔值")


def _as_choice(value, field: str, allowed: tuple) -> str:
    text = "" if value is None else str(value).strip()
    if text not in allowed:
        raise ValueError(f"{field} 只能是 {' / '.join(x or '(空)' for x in allowed)}")
    return text


def _clean(patch: dict, current: dict) -> dict:
    """校验并归一化补丁，返回可合并的干净数据。任何非法值直接抛 ValueError。"""
    if not isinstance(patch, dict):
        raise ValueError("请求体必须是对象")
    clean: dict[str, dict] = {}

    if "print" in patch:
        src = patch["print"] or {}
        if not isinstance(src, dict):
            raise ValueError("print 必须是对象")
        group = {}
        if "copies" in src:
            group["copies"] = _as_int(src["copies"], "份数", 1, 50)
        if "color_mode" in src:
            group["color_mode"] = _as_choice(src["color_mode"], "颜色模式", COLOR_MODES)
        if "media_size" in src:
            group["media_size"] = _as_choice(src["media_size"], "纸张", MEDIA_SIZES)
        if "duplex" in src:
            group["duplex"] = _as_choice(src["duplex"], "单双面", DUPLEX_MODES)
        if group:
            clean["print"] = group

    if "files" in patch:
        src = patch["files"] or {}
        if not isinstance(src, dict):
            raise ValueError("files 必须是对象")
        group = {}
        if "archive_enabled" in src:
            group["archive_enabled"] = _as_bool(src["archive_enabled"], "启用备份")
        if "keep_days" in src:
            group["keep_days"] = _as_int(src["keep_days"], "备份保留天数", 1, 3650)
        if group:
            clean["files"] = group

    if "monitor" in patch:
        src = patch["monitor"] or {}
        if not isinstance(src, dict):
            raise ValueError("monitor 必须是对象")
        group = {}
        if "enabled" in src:
            group["enabled"] = _as_bool(src["enabled"], "启用墨水监控")
        if "interval_minutes" in src:
            group["interval_minutes"] = _as_int(src["interval_minutes"], "采样间隔", 5, 1440)
        if "low_threshold" in src:
            group["low_threshold"] = _as_int(src["low_threshold"], "低墨阈值", 1, 99)
        if "critical_threshold" in src:
            group["critical_threshold"] = _as_int(src["critical_threshold"], "临界阈值", 1, 99)
        if "forecast_days" in src:
            group["forecast_days"] = _as_int(src["forecast_days"], "预测天数", 0, 365)
        if group:
            merged = _deep_merge(current, {"monitor": group})["monitor"]
            if merged["critical_threshold"] > merged["low_threshold"]:
                raise ValueError("临界阈值不能大于低墨阈值")
            clean["monitor"] = group

    if "notify" in patch:
        src = patch["notify"] or {}
        if not isinstance(src, dict):
            raise ValueError("notify 必须是对象")
        group = {}
        if "webhook_type" in src:
            text = str(src["webhook_type"] or "").strip().lower()
            if text not in WEBHOOK_TYPES:
                raise ValueError("通知渠道不在支持列表内")
            group["webhook_type"] = text
        if "webhook_url" in src:
            url = str(src["webhook_url"] or "").strip()
            if len(url) > 800:
                raise ValueError("Webhook 地址过长")
            if url and not url.startswith(("http://", "https://")):
                raise ValueError("Webhook 地址必须以 http:// 或 https:// 开头")
            group["webhook_url"] = url
        if "webhook_secret" in src:
            secret = str(src["webhook_secret"] or "").strip()
            if len(secret) > 256:
                raise ValueError("加签密钥过长")
            group["webhook_secret"] = secret
        if group:
            clean["notify"] = group

    unknown = [k for k in patch if k not in ("print", "files", "monitor", "notify")]
    if unknown:
        raise ValueError(f"未知设置分组: {', '.join(unknown)}")
    return clean


def load() -> dict:
    """读取当前设置，文件损坏时回落到默认值并保留坏文件备份。"""
    global _cache
    with _LOCK:
        if _cache is not None:
            return json.loads(json.dumps(_cache))
        data = defaults()
        if _PATH.exists():
            try:
                saved = json.loads(_PATH.read_text(encoding="utf-8"))
                data = _deep_merge(data, saved)
            except Exception:
                try:
                    _PATH.rename(_PATH.with_suffix(".bad.json"))
                except OSError:
                    pass
        _cache = data
        return json.loads(json.dumps(data))


def _persist(data: dict) -> None:
    tmp = _PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_PATH)


def patch(payload: dict) -> dict:
    """合并并持久化设置，返回合并后的完整设置。"""
    global _cache
    with _LOCK:
        current = load()
        clean = _clean(payload, current)
        merged = _deep_merge(current, clean)
        _persist(merged)
        _cache = merged
        return json.loads(json.dumps(merged))


def reset() -> dict:
    global _cache
    with _LOCK:
        data = defaults()
        _persist(data)
        _cache = data
        return json.loads(json.dumps(data))


def get(section: str, key: str, fallback: Any = None) -> Any:
    """便捷读取：settings.get("print", "copies", 1)。"""
    try:
        return load().get(section, {}).get(key, fallback)
    except Exception:
        return fallback


def mask_url(url: str) -> str:
    """只保留协议与末尾 4 位，用于回显。"""
    if not url:
        return ""
    tail = url[-4:] if len(url) > 12 else ""
    head = url.split("//")[0] + "//"
    return f"{head}…{tail}" if tail else head + "…"


def mask_secret(value: str) -> str:
    """加签密钥只回显末尾 4 位，避免明文落在前端。"""
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return "*" * 8 + value[-4:]


def _modified_at() -> str | None:
    if not _PATH.exists():
        return None
    return datetime.fromtimestamp(_PATH.stat().st_mtime).astimezone().isoformat(timespec="seconds")


def public() -> dict:
    """给前端/App 用的视图：Webhook 只回显掩码。"""
    data = load()
    notify = dict(data["notify"])
    url = notify.pop("webhook_url", "")
    secret = notify.pop("webhook_secret", "")
    notify["webhook_url_set"] = bool(url)
    notify["webhook_url_masked"] = mask_url(url)
    notify["webhook_secret_set"] = bool(secret)
    notify["webhook_secret_masked"] = mask_secret(secret)
    view = dict(data)
    view["notify"] = notify
    return {
        "settings": view,
        "meta": {
            "path": str(_PATH),
            "version": config.VERSION,
            "modified_at": _modified_at(),
            "defaults": {
                "print": defaults()["print"],
                "files": defaults()["files"],
            },
            "max_upload_mb": config.MAX_BODY_MB,
            "supported": {
                "color_mode": [x for x in COLOR_MODES if x],
                "media_size": [x for x in MEDIA_SIZES if x],
                "duplex": [x for x in DUPLEX_MODES if x],
                "webhook_types": list(WEBHOOK_TYPES),
            },
        },
    }
