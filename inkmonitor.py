#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""墨水长期监控与告警（V1.5）。

背景：HP Smart Tank 750 通过 LEDM 的 ConsumableConfigDyn 暴露四个墨水箱的独立余量
（inkTank: C/M/Y/K），因此可以在 NAS 上做常驻监控，不必每次打开 HP Smart 查看。

职责：
  1. 定时采样四色墨量与设备累计页数，落 SQLite（ink_samples / ink_usage）
  2. 计算日耗速率（百分点/天）与剩余可用天数，并对补充墨水导致的上升段自动重置
  3. 分级告警：低墨 / 临界 / 按速率预测即将耗尽 / 墨量骤降 / 已补充 / 设备离线
  4. 多通道通知：通用 Webhook（企业微信、钉钉、飞书、Server酱、Bark、ntfy、Telegram）与邮件
  5. 冷却去重：同一支墨水同一级别在冷却期内只通知一次

设计原则：监控失败绝不影响打印主流程；无设备读数时只记录不可用，不编造百分比。
"""
import base64
import hashlib
import hmac
import json
import smtplib
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from email.header import Header
from email.mime.text import MIMEText

import config
import ledm
import settings


def _s(section: str, key: str, fallback):
    """设置页的值优先，环境变量兜底；设置文件损坏也不影响监控。"""
    try:
        return settings.get(section, key, fallback)
    except Exception:
        return fallback


def _enabled() -> bool:
    return bool(_s("monitor", "enabled", config.INK_MONITOR_ENABLED))


def _interval() -> int:
    try:
        return max(5, int(_s("monitor", "interval_minutes", config.INK_POLL_MINUTES)))
    except (TypeError, ValueError):
        return max(5, int(config.INK_POLL_MINUTES))


def _low() -> int:
    return int(_s("monitor", "low_threshold", config.INK_LOW_THRESHOLD))


def _critical() -> int:
    return int(_s("monitor", "critical_threshold", config.INK_CRITICAL_THRESHOLD))


def _forecast() -> int:
    return int(_s("monitor", "forecast_days", config.INK_FORECAST_DAYS))


def _sudden() -> int:
    return int(_s("monitor", "sudden_drop", config.INK_SUDDEN_DROP))

LABELS = ("C", "M", "Y", "K")
LABEL_CN = {"C": "青色", "M": "品红", "Y": "黄色", "K": "黑色"}
LEVEL_CN = {"ok": "正常", "low": "低墨", "critical": "严重不足", "empty": "已耗尽",
            "forecast": "即将耗尽", "sudden_drop": "墨量骤降", "refilled": "已补充",
            "offline": "设备离线", "recovered": "已恢复"}
SEVERITY = {"ok": 0, "refilled": 1, "recovered": 1, "low": 2, "forecast": 2,
            "sudden_drop": 3, "critical": 3, "empty": 4, "offline": 3}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _parse(value: str):
    try:
        return datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None


# --------------------------------------------------------------------------
# 持久化
# --------------------------------------------------------------------------
class InkStore:
    """墨水采样与告警记录。与任务库共用同一个 SQLite 文件，独立连接。"""

    def __init__(self, path=None):
        self.path = str(path or config.DB_PATH)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self):
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS ink_samples (
                    id             INTEGER PRIMARY KEY AUTOINCREMENT,
                    at             TEXT NOT NULL,
                    label          TEXT NOT NULL,
                    percent        INTEGER,
                    measured_state TEXT,
                    device_state   TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_ink_samples ON ink_samples(label, at);

                CREATE TABLE IF NOT EXISTS ink_usage (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    at          TEXT NOT NULL,
                    total_pages INTEGER,
                    mono_pages  INTEGER,
                    color_pages INTEGER,
                    jams        INTEGER
                );
                CREATE INDEX IF NOT EXISTS idx_ink_usage ON ink_usage(at);

                CREATE TABLE IF NOT EXISTS ink_alerts (
                    id       INTEGER PRIMARY KEY AUTOINCREMENT,
                    at       TEXT NOT NULL,
                    label    TEXT,
                    level    TEXT NOT NULL,
                    percent  INTEGER,
                    message  TEXT,
                    notified INTEGER DEFAULT 0,
                    channel  TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_ink_alerts ON ink_alerts(label, level, at);

                CREATE TABLE IF NOT EXISTS ink_meta (
                    key   TEXT PRIMARY KEY,
                    value TEXT
                );
                """
            )

    # ---- 采样写入 ----
    def add_sample(self, at: str, label: str, percent, measured_state: str, device_state: str):
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO ink_samples (at, label, percent, measured_state, device_state) "
                "VALUES (?,?,?,?,?)",
                (at, label, percent, measured_state, device_state),
            )

    def add_usage(self, at: str, usage: dict):
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO ink_usage (at, total_pages, mono_pages, color_pages, jams) "
                "VALUES (?,?,?,?,?)",
                (at, usage.get("total_pages"), usage.get("monochrome_pages"),
                 usage.get("color_pages"), usage.get("jam_events")),
            )

    # ---- 查询 ----
    def samples(self, label: str, days: int = 30) -> list:
        since = (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec="seconds")
        with self._lock:
            rows = self._conn.execute(
                "SELECT at, percent FROM ink_samples WHERE label=? AND at>=? AND percent IS NOT NULL "
                "ORDER BY at ASC",
                (label, since),
            ).fetchall()
        return [(r["at"], r["percent"]) for r in rows]

    def latest_samples(self) -> dict:
        out = {}
        with self._lock:
            for label in LABELS:
                row = self._conn.execute(
                    "SELECT at, percent, measured_state, device_state FROM ink_samples "
                    "WHERE label=? ORDER BY at DESC, id DESC LIMIT 1",
                    (label,),
                ).fetchone()
                if row:
                    out[label] = dict(row)
        return out

    def usage_series(self, days: int = 30) -> list:
        since = (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec="seconds")
        with self._lock:
            rows = self._conn.execute(
                "SELECT at, total_pages FROM ink_usage WHERE at>=? AND total_pages IS NOT NULL "
                "ORDER BY at ASC",
                (since,),
            ).fetchall()
        return [(r["at"], r["total_pages"]) for r in rows]

    def latest_usage(self) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM ink_usage ORDER BY at DESC, id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def count_samples(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) n FROM ink_samples").fetchone()["n"]

    # ---- 告警 ----
    def add_alert(self, label: str | None, level: str, percent, message: str,
                  notified: bool, channel: str = "") -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO ink_alerts (at, label, level, percent, message, notified, channel) "
                "VALUES (?,?,?,?,?,?,?)",
                (_now(), label, level, percent, message, 1 if notified else 0, channel),
            )
            return cur.lastrowid

    def last_alert_at(self, label: str | None, level: str):
        with self._lock:
            row = self._conn.execute(
                "SELECT at FROM ink_alerts WHERE label IS ? AND level=? ORDER BY id DESC LIMIT 1",
                (label, level),
            ).fetchone()
        return row["at"] if row else None

    def recent_alerts(self, limit: int = 20) -> list:
        with self._lock:
            rows = self._conn.execute(
                "SELECT at, label, level, percent, message, notified, channel "
                "FROM ink_alerts ORDER BY id DESC LIMIT ?",
                (max(1, min(200, limit)),),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- 元数据 ----
    def set_meta(self, key: str, value):
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO ink_meta (key, value) VALUES (?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    def get_meta(self, key: str, default=None):
        with self._lock:
            row = self._conn.execute("SELECT value FROM ink_meta WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except (ValueError, TypeError):
            return default

    def cleanup(self, days: int) -> dict:
        cutoff = (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec="seconds")
        with self._lock, self._conn:
            a = self._conn.execute("DELETE FROM ink_samples WHERE at<?", (cutoff,)).rowcount
            b = self._conn.execute("DELETE FROM ink_usage WHERE at<?", (cutoff,)).rowcount
        return {"deleted_samples": a, "deleted_usage": b}

    def close(self):
        with self._lock:
            self._conn.close()


# --------------------------------------------------------------------------
# 通知
# --------------------------------------------------------------------------
def _http_post(url: str, payload: dict | None = None, data: bytes | None = None,
               headers: dict | None = None) -> tuple[bool, str]:
    body = data if data is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
    # 通知地址可能在公网，允许走系统代理；但内网 webhook 需绕过，故两条都试
    for opener in (urllib.request.build_opener(urllib.request.ProxyHandler({})),
                   urllib.request.build_opener()):
        try:
            with opener.open(req, timeout=config.NOTIFY_TIMEOUT_SECONDS) as r:
                return True, f"HTTP {r.status}"
        except Exception as exc:
            last = f"{type(exc).__name__}: {exc}"
    return False, last


def webhook_config() -> tuple[str, str, str]:
    """当前生效的 Webhook 地址、渠道类型与加签密钥（设置页优先）。"""
    url = str(_s("notify", "webhook_url", "") or config.NOTIFY_WEBHOOK_URL or "").strip()
    kind = str(_s("notify", "webhook_type", "") or config.NOTIFY_WEBHOOK_TYPE or "generic").strip().lower()
    secret = str(_s("notify", "webhook_secret", "") or config.NOTIFY_WEBHOOK_SECRET or "").strip()
    return url, kind, secret


def signed_dingtalk_url(url: str, secret: str) -> str:
    """钉钉机器人加签：sign = urlencode(base64(hmac_sha256(secret, timestamp + '\\n' + secret)))。

    钉钉要求 timestamp 与服务器时间相差不超过 1 小时，因此每次发送都重新生成。
    未配置 secret 时原样返回，兼容未开启加签的机器人。
    """
    if not secret:
        return url
    timestamp = str(int(time.time() * 1000))
    text = f"{timestamp}\n{secret}"
    digest = hmac.new(secret.encode("utf-8"), text.encode("utf-8"), hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest).decode("ascii"))
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}timestamp={timestamp}&sign={sign}"


def send_webhook(title: str, text: str, level: str = "info") -> tuple[bool, str]:
    """按配置的渠道类型发送。未配置时返回 (False, '未配置')。"""
    url, kind, secret = webhook_config()
    if not url:
        return False, "未配置 Webhook 地址（可在设置页填写）"
    try:
        if kind in ("wecom", "weixin"):
            return _http_post(url, {"msgtype": "text", "text": {"content": f"{title}\n{text}"}})
        if kind == "dingtalk":
            return _http_post(signed_dingtalk_url(url, secret),
                              {"msgtype": "text", "text": {"content": f"{title}\n{text}"}})
        if kind == "feishu":
            return _http_post(url, {"msg_type": "text", "content": {"text": f"{title}\n{text}"}})
        if kind == "serverchan":
            return _http_post(url, {"title": title, "desp": text})
        if kind == "bark":
            base = url.rstrip("/")
            path = f"{urllib.parse.quote(title)}/{urllib.parse.quote(text)}"
            return _http_post(f"{base}/{path}", {"title": title, "body": text})
        if kind == "ntfy":
            return _http_post(url, None, data=text.encode("utf-8"),
                              headers={"Title": title.encode("utf-8").decode("latin-1", "ignore"),
                                       "Content-Type": "text/plain; charset=utf-8"})
        if kind == "telegram":
            chat_id = config.NOTIFY_TELEGRAM_CHAT_ID
            if not chat_id:
                return False, "telegram 需要配置 NOTIFY_TELEGRAM_CHAT_ID"
            return _http_post(url, {"chat_id": chat_id, "text": f"{title}\n{text}"})
        # generic：自定义系统常见格式
        return _http_post(url, {"title": title, "text": text, "level": level,
                                "source": "home-print-server", "at": _now()})
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def send_email(title: str, text: str) -> tuple[bool, str]:
    if not config.NOTIFY_EMAIL_ENABLED:
        return False, "邮件通知未启用"
    if not (config.NOTIFY_EMAIL_HOST and config.NOTIFY_EMAIL_TO):
        return False, "邮件配置不完整（缺少 HOST 或 TO）"
    try:
        msg = MIMEText(text, "plain", "utf-8")
        msg["Subject"] = Header(title, "utf-8")
        msg["From"] = config.NOTIFY_EMAIL_FROM
        msg["To"] = ", ".join(config.NOTIFY_EMAIL_TO)
        if config.NOTIFY_EMAIL_SSL:
            server = smtplib.SMTP_SSL(config.NOTIFY_EMAIL_HOST, config.NOTIFY_EMAIL_PORT, timeout=15)
        else:
            server = smtplib.SMTP(config.NOTIFY_EMAIL_HOST, config.NOTIFY_EMAIL_PORT, timeout=15)
        with server:
            if config.NOTIFY_EMAIL_STARTTLS and not config.NOTIFY_EMAIL_SSL:
                server.starttls()
            if config.NOTIFY_EMAIL_USER:
                server.login(config.NOTIFY_EMAIL_USER, config.NOTIFY_EMAIL_PASSWORD)
            server.sendmail(config.NOTIFY_EMAIL_FROM, config.NOTIFY_EMAIL_TO, msg.as_string())
        return True, "已发送"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def notify(title: str, text: str, level: str = "info") -> dict:
    """多通道广播，返回各通道结果。"""
    results = {}
    ok_w, msg_w = send_webhook(title, text, level)
    if webhook_config()[0]:
        results["webhook"] = {"ok": ok_w, "detail": msg_w}
    ok_e, msg_e = send_email(title, text)
    if config.NOTIFY_EMAIL_ENABLED:
        results["email"] = {"ok": ok_e, "detail": msg_e}
    results["delivered"] = any(v.get("ok") for k, v in results.items() if isinstance(v, dict))
    return results


# --------------------------------------------------------------------------
# 趋势分析
# --------------------------------------------------------------------------
def _trend(points: list, *, window_days: int = 30) -> dict:
    """根据 (at, percent) 序列推算日耗与剩余天数。

    补充墨水会让曲线上升，取"最后一次上升之后"的下降段计算，避免把加墨误算成负消耗。
    """
    if len(points) < 2:
        return {"rate_per_day": None, "days_left": None, "delta_24h": None,
                "window_days": 0, "refilled_at": None}
    parsed = [(_parse(a), p) for a, p in points if _parse(a) is not None]
    parsed = [(a, p) for a, p in parsed if p is not None]
    if len(parsed) < 2:
        return {"rate_per_day": None, "days_left": None, "delta_24h": None,
                "window_days": 0, "refilled_at": None}

    # 找最后一次上升点，从那里开始计算消耗
    start = 0
    refilled_at = None
    for i in range(1, len(parsed)):
        if parsed[i][1] > parsed[i - 1][1] + 1:
            start = i
            refilled_at = parsed[i][0].isoformat(timespec="seconds")
    seg = parsed[start:]
    latest_at, latest_pct = seg[-1]

    delta_24h = None
    cutoff = latest_at - timedelta(hours=24)
    older = [p for p in seg if p[0] <= cutoff]
    if older:
        delta_24h = latest_pct - older[-1][1]

    span_days = (latest_at - seg[0][0]).total_seconds() / 86400
    rate = None
    days_left = None
    if span_days >= 0.05 and len(seg) >= 2:
        drop = seg[0][1] - latest_pct
        if drop > 0:
            rate = round(drop / span_days, 3)
            if rate > 0.01:
                days_left = int(latest_pct / rate)
    return {
        "rate_per_day": rate,
        "days_left": days_left,
        "delta_24h": delta_24h,
        "window_days": round(span_days, 2),
        "refilled_at": refilled_at,
        "latest_at": latest_at.isoformat(timespec="seconds"),
        "latest_percent": latest_pct,
    }


# --------------------------------------------------------------------------
# 监控主体
# --------------------------------------------------------------------------
class InkMonitor:
    def __init__(self, store: InkStore | None = None):
        self.store = store or InkStore()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.last_poll_at: str | None = None
        self.last_poll_ok: bool | None = None
        self.last_error: str | None = None
        self.last_notify: dict | None = None
        self._offline_streak = 0
        self._lock = threading.Lock()

    # ---- 采样 ----
    def poll_once(self, notify_enabled: bool = True) -> dict:
        at = _now()
        # 关键：在写入本次采样之前先取上一次读数，否则骤降/补充判定会与自身比较
        previous = {k: v.get("percent") for k, v in self.store.latest_samples().items()
                    if v.get("percent") is not None}
        try:
            data = ledm.collect()
        except Exception as exc:
            data = None
            err = f"{type(exc).__name__}: {exc}"
        else:
            err = None if (data.get("consumables") or {}).get("available") else "墨量不可用"

        consumables = (data or {}).get("consumables") or {}
        tanks = consumables.get("tanks") or []
        state = ((data or {}).get("status") or {}).get("category")
        usage = (data or {}).get("usage") or {}

        recorded = []
        for tank in tanks:
            if tank.get("percent") is None:
                continue
            self.store.add_sample(at, tank["label"], tank["percent"],
                                  tank.get("measured_state") or "", state or "")
            recorded.append({"label": tank["label"], "percent": tank["percent"]})
        if usage.get("available"):
            self.store.add_usage(at, usage)

        with self._lock:
            self.last_poll_at = at
            self.last_poll_ok = bool(recorded)
            self.last_error = err
            if recorded:
                self._offline_streak = 0
            else:
                self._offline_streak += 1

        result = {"at": at, "sampled": recorded, "available": bool(recorded), "error": err}

        if not recorded:
            if (notify_enabled and _enabled()
                    and self._offline_streak == max(1, config.INK_OFFLINE_ALERT_AFTER)):
                self._raise(None, "offline", None,
                            f"已连续 {self._offline_streak} 次无法读取打印机墨量：{err}")
            return result

        if notify_enabled and _enabled():
            self.evaluate(recorded, previous=previous)
        return result

    # ---- 趋势 ----
    def trends(self, days: int = 30) -> dict:
        out = {}
        usage_series = self.store.usage_series(days)
        pages_per_day = None
        if len(usage_series) >= 2:
            first_at, first_pages = _parse(usage_series[0][0]), usage_series[0][1]
            last_at, last_pages = _parse(usage_series[-1][0]), usage_series[-1][1]
            if first_at and last_at:
                span = (last_at - first_at).total_seconds() / 86400
                if span >= 0.2 and last_pages is not None and first_pages is not None:
                    pages_per_day = round(max(0, last_pages - first_pages) / span, 1)
        for label in LABELS:
            t = _trend(self.store.samples(label, days))
            if pages_per_day and t.get("days_left"):
                t["pages_left"] = int(pages_per_day * t["days_left"])
            out[label] = t
        return out

    def snapshot(self) -> dict:
        latest = self.store.latest_samples()
        trends = self.trends(30)
        tanks = []
        for label in LABELS:
            s = latest.get(label) or {}
            t = trends.get(label) or {}
            tanks.append({
                "label": label,
                "name": LABEL_CN.get(label, label),
                "percent": s.get("percent"),
                "measured_at": s.get("at"),
                "measured_state": s.get("measured_state"),
                "rate_per_day": t.get("rate_per_day"),
                "days_left": t.get("days_left"),
                "pages_left": t.get("pages_left"),
                "delta_24h": t.get("delta_24h"),
            })
        percents = [t["percent"] for t in tanks if t["percent"] is not None]
        return {
            "available": bool(percents),
            "tanks": tanks,
            "min_percent": min(percents) if percents else None,
            "monitor": self.status(),
        }

    def status(self) -> dict:
        _url, _kind, _secret = webhook_config()
        return {
            "enabled": _enabled(),
            "interval_minutes": _interval(),
            "thresholds": {
                "low": _low(),
                "critical": _critical(),
                "forecast_days": _forecast(),
                "sudden_drop": _sudden(),
            },
            "channels": {
                "webhook": _kind if _url else None,
                "dingtalk_signed": bool(_url and _kind == "dingtalk" and _secret),
                "email": bool(config.NOTIFY_EMAIL_ENABLED and config.NOTIFY_EMAIL_HOST),
            },
            "last_poll_at": self.last_poll_at,
            "last_poll_ok": self.last_poll_ok,
            "last_error": self.last_error,
            "offline_streak": self._offline_streak,
            "samples": self.store.count_samples(),
            "last_notify": self.last_notify,
        }

    # ---- 告警判定 ----
    def evaluate(self, recorded: list, previous: dict | None = None) -> list:
        """recorded: 本次读数 [{"label","percent"}]；previous: 本次采样前的读数 {label: percent}。

        previous 必须由调用方在写入新采样之前捕获，否则"骤降/补充"会拿新值和自己比。
        """
        fired = []
        previous = previous or {}
        for item in recorded:
            label, percent = item["label"], item["percent"]
            name = LABEL_CN.get(label, label)
            prev_pct = previous.get(label)
            level = None
            message = ""
            if percent <= 0:
                level, message = "empty", f"{name} 墨水已耗尽，请立即加墨"
            elif percent <= _critical():
                level, message = "critical", f"{name} 余量 {percent}%，低于临界值 {_critical()}%"
            elif percent <= _low():
                level, message = "low", f"{name} 余量 {percent}%，低于低墨阈值 {_low()}%"
            else:
                t = _trend(self.store.samples(label, 30))
                if (_forecast() > 0 and t.get("days_left") is not None
                        and t["days_left"] <= _forecast()):
                    level = "forecast"
                    message = (f"{name} 余量 {percent}%，按近期日耗 {t['rate_per_day']}%/天 推算"
                               f"约 {t['days_left']} 天后耗尽")
            # 骤降：与上一次读数比较；若当前已是更严重的级别，则不降级覆盖，只在文案里补充说明
            if prev_pct is not None and prev_pct - percent >= _sudden():
                drop_note = (f"{name} 墨量在最近一次采样内骤降 {prev_pct - percent} 个百分点"
                             f"（{prev_pct}% → {percent}%）")
                if level is None or SEVERITY["sudden_drop"] > SEVERITY.get(level, 0):
                    level = "sudden_drop"
                    message = f"{drop_note}，请检查是否漏墨"
                else:
                    message = f"{message}；{drop_note}"
            if level and self._raise(label, level, percent, message):
                fired.append({"label": label, "level": level, "percent": percent,
                              "message": message})
            # 补充墨水：回升超过 5 点则记录事件，并清除该色各告警冷却
            if prev_pct is not None and percent > prev_pct + 5:
                for lv in ("low", "critical", "empty", "forecast", "sudden_drop"):
                    self.store.set_meta(f"reset:{label}:{lv}", _now())
                self.store.add_alert(label, "refilled", percent,
                                     f"{name} 已补充墨水，余量回升至 {percent}%", False)
        return fired

    def _raise(self, label, level, percent, message) -> bool:
        """冷却期内同色同级不重复通知。返回是否真正发出。"""
        last = self.store.last_alert_at(label, level)
        if label and last:
            # 补充过墨水则解除冷却，允许该色重新告警
            reset = self.store.get_meta(f"reset:{label}:{level}")
            reset_dt, last_dt = _parse(reset or ""), _parse(last)
            if reset_dt and last_dt and last_dt <= reset_dt:
                last = None
        if last:
            last_dt = _parse(last)
            if last_dt and (datetime.now().astimezone() - last_dt).total_seconds() < \
                    config.INK_ALERT_COOLDOWN_HOURS * 3600:
                return False

        title = f"打印机墨水告警 · {LEVEL_CN.get(level, level)}"
        text = f"{message}\n设备：{config.PRINTER_HOST}\n时间：{_now()}"
        result = notify(title, text, level)
        channel = ",".join(k for k, v in result.items() if isinstance(v, dict) and v.get("ok")) or "none"
        self.store.add_alert(label, level, percent, message, result.get("delivered", False), channel)
        with self._lock:
            self.last_notify = {"at": _now(), "level": level, "message": message,
                                "channels": channel, "delivered": result.get("delivered", False)}
        print(f"[INK] 告警 [{level}] {message} -> {channel}", flush=True)
        return True

    # ---- 后台线程 ----
    def start(self):
        if not _enabled() or self._thread:
            return
        if config.DRY_RUN:
            print("[INK] DRY_RUN 模式，跳过墨水监控", flush=True)
            return
        self._thread = threading.Thread(target=self._loop, name="ink-monitor", daemon=True)
        self._thread.start()
        print(f"[INK] 墨水监控已启动：每 {_interval()} 分钟采样，"
              f"低墨 {_low()}% / 临界 {_critical()}%", flush=True)

    def _loop(self):
        if config.INK_POLL_ON_START:
            time.sleep(3)  # 让 HTTP 服务先起来
        else:
            time.sleep(_interval() * 60)
        while not self._stop.is_set():
            try:
                self.poll_once(notify_enabled=True)
            except Exception as exc:
                print(f"[INK] 采样异常: {type(exc).__name__}: {exc}", flush=True)
            self._wake.wait(_interval() * 60)
            self._wake.clear()

    def stop(self):
        self._stop.set()
        self._wake.set()


_monitor: InkMonitor | None = None


def get_monitor(store: InkStore | None = None) -> InkMonitor:
    global _monitor
    if _monitor is None:
        _monitor = InkMonitor(store)
    return _monitor
