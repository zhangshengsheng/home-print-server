#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打印执行器与能力探测（V1.2 F-13~F-16/F-28/F-38）。

设计原则：不传参数时不添加 -o，保持设备/队列默认；显式参数若探测为不支持则报错，
不静默忽略；lp 接收成功只记为 submitted，不伪造 completed。
"""
import re
import socket
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import config
import ipp
import ledm
from errors import ApiError, backend_timeout, internal_error, printer_unavailable, unsupported_option


def ink_grade(percent: int | None) -> str | None:
    """把百分比折算成档位。墨仓机型的液位本来就是分档传感，直接看百分比容易误判精度。"""
    if percent is None:
        return None
    if percent <= 0:
        return "empty"
    if percent <= 10:
        return "critical"
    if percent <= 25:
        return "low"
    if percent <= 50:
        return "medium"
    if percent < 90:
        return "high"
    return "full"

# 我们的参数 -> CUPS 选项名与取值映射
OPTION_MAP = {
    "duplex": {
        "cups": "sides",
        "values": {"none": "one-sided", "printer_default": None,
                   "long_edge": "two-sided-long-edge", "short_edge": "two-sided-short-edge"},
    },
    "media_size": {
        "cups": "media",
        "values": {"A4": "A4", "A5": "A5", "A6": "A6", "B5": "B5",
                   "Letter": "Letter", "DL": "DL", "C5": "C5", "custom": "custom"},
    },
    "media_type": {
        "cups": "MediaType",
        "values": {"plain": "Plain", "photo": "Photo", "card": "Card", "recycled": "Recycled"},
    },
    "color_mode": {
        "cups": "print-color-mode",
        "values": {"color": "color", "monochrome": "monochrome"},
    },
    "print_quality": {
        "cups": "print-quality",
        "values": {"draft": "draft", "normal": "normal", "high": "high"},
    },
    "orientation": {
        "cups": "orientation-requested",
        "values": {"portrait": "3", "landscape": "4"},
    },
    "fit_to_page": {"cups": "fit-to-page", "values": {True: "true", False: "false"}},
    "scale": {"cups": "scaling", "values": {}},
    "page_ranges": {"cups": "page-ranges", "values": {}},
    "borderless": {"cups": "Borders", "values": {True: "None", False: "Normal"}},
}

_cap_cache: dict[str, tuple[float, dict]] = {}
_cap_lock = threading.Lock()
_status_cache: dict[str, tuple[float, dict]] = {}


def _run(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise backend_timeout(f"命令超时: {' '.join(cmd[:3])}") from e
    except FileNotFoundError as e:
        raise printer_unavailable(f"缺少依赖命令: {cmd[0]}") from e


def list_printers() -> list[dict]:
    if config.DRY_RUN:
        return [{"name": config.PRINTER_NAME, "info": "dry-run", "default": True, "state": "idle"}]
    p = _run(["lpstat", "-p", "-d"])
    default = ""
    printers = []
    for line in p.stdout.splitlines():
        if line.startswith("system default destination:"):
            default = line.split(":", 1)[1].strip()
        elif line.startswith("printer "):
            parts = line.split()
            name = parts[1] if len(parts) > 1 else ""
            state = "idle"
            m = re.search(r"(idle|printing|disabled|paused)", line, re.I)
            if m:
                state = m.group(1).lower()
            printers.append({"name": name, "info": "", "default": name == default, "state": state})
    if not printers:
        printers.append({"name": config.PRINTER_NAME, "info": "configured", "default": True, "state": "unknown"})
    return printers


def _parse_lpoptions(text: str) -> dict:
    """解析 lpoptions -p <printer> -l 输出为 {option: {values, default, description}}。"""
    result = {}
    for line in text.splitlines():
        if ":" not in line or "/" not in line.split(":", 1)[0]:
            continue
        head, raw_values = line.split(":", 1)
        key = head.split("/", 1)[0].strip()
        desc = head.split("/", 1)[1].strip() if "/" in head else ""
        vals = []
        default = None
        for token in raw_values.split():
            t = token.strip()
            if not t:
                continue
            if t.startswith("*"):
                default = t[1:]
                vals.append(t[1:])
            else:
                vals.append(t)
        if vals:
            result[key] = {"values": vals, "default": default, "description": desc}
    return result


def get_capabilities(printer: str = "", *, refresh: bool = False) -> dict:
    """F-28：返回实测能力（设备报告）与服务可用能力，未探测到标记 unknown。"""
    printer = printer or config.PRINTER_NAME
    now = time.monotonic()
    with _cap_lock:
        cached = _cap_cache.get(printer)
        if cached and not refresh and now - cached[0] < config.CAPABILITY_CACHE_SECONDS:
            return cached[1]

    raw = {}
    if not config.DRY_RUN:
        p = _run(["lpoptions", "-p", printer, "-l"])
        raw = _parse_lpoptions(p.stdout)
    reported = {k: v for k, v in raw.items()}

    def probe(param: str, aliases: list[str]) -> dict:
        m = OPTION_MAP.get(param, {})
        cups_key = m.get("cups", param)
        candidates = [cups_key] + aliases
        entry = None
        used = ""
        for c in candidates:
            if c.lower() in {k.lower() for k in raw}:
                used = next(k for k in raw if k.lower() == c.lower())
                entry = raw[used]
                break
        if not entry:
            return {"supported": None, "values": [], "default": None, "source": "unknown"}
        allowed = set(entry["values"])
        # 只对外暴露我们映射表中实际存在的值
        mapped = m.get("values", {})
        values = []
        for our_value, cups_value in mapped.items():
            if cups_value and str(cups_value) in allowed:
                values.append(str(our_value))
        return {
            "supported": bool(values),
            "values": values,
            "default": entry["default"],
            "cups_option": used,
            "source": "ipp_lpoptions",
        }

    options = {
        "duplex": probe("duplex", ["sides", "Two-Sided Printing"]),
        "media_size": probe("media_size", ["media", "Page Size"]),
        "media_type": probe("media_type", ["MediaType", "Media Type"]),
        "color_mode": probe("color_mode", ["print-color-mode", "ColorMode", "Color Mode"]),
        "print_quality": probe("print_quality", ["print-quality", "cupsPrintQuality"]),
        "orientation": probe("orientation", ["orientation-requested", "Orientation"]),
        "borderless": probe("borderless", ["Borders", "Borderless", "Full Bleed"]),
        "fit_to_page": probe("fit_to_page", ["fit-to-page", "fitToPage"]),
    }
    # 未探测到的能力一律 unknown，不宣称支持
    for k in ("scale", "page_ranges", "custom_size", "sheet_collate"):
        options.setdefault(k, {"supported": None, "values": [], "default": None, "source": "unknown"})

    result = {
        "printer": printer,
        "collected_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": "lpoptions" if raw else "unavailable",
        "device_reported_options": reported,
        "service_capabilities": options,
        "note": "supported=null 表示未实测，不对外承诺；CUPS 接受参数不等于设备实际执行。",
    }
    with _cap_lock:
        _cap_cache[printer] = (now, result)
    return result


def build_lp_options(params: dict, *, allow_fallback: bool = False) -> tuple[list[str], list[str]]:
    """把显式参数转换为 lp -o 列表；返回 (options, applied_notes)。不传的参数一律不加。"""
    caps = get_capabilities(params.get("printer", ""))["service_capabilities"]
    opts: list[str] = []
    notes: list[str] = []
    for param, mapping in OPTION_MAP.items():
        if param not in params or params[param] is None:
            continue
        value = params[param]
        cups_key = mapping["cups"]
        if param in ("scale", "page_ranges"):
            # 这两个没有可靠能力探测，按参数规则校验后直接下发
            if param == "scale":
                try:
                    n = int(value)
                except (TypeError, ValueError):
                    raise ApiError(400, "invalid_parameter", "scale 必须是 25–400 的整数")
                if not 25 <= n <= 400:
                    raise ApiError(400, "invalid_parameter", "scale 必须在 25–400 之间")
                opts += ["-o", f"scaling={n}"]
            else:
                s = str(value)
                if not re.fullmatch(r"[0-9,\-]+", s):
                    raise ApiError(400, "invalid_parameter", "page_ranges 格式无效")
                opts += ["-o", f"page-ranges={s}"]
            notes.append(f"{param}={value} (未实测能力，已下发)")
            continue
        cap = caps.get(param, {})
        target = mapping["values"].get(value)
        if target is None:
            if value == "printer_default":
                notes.append(f"{param}=printer_default（不覆盖设备默认）")
                continue
            raise ApiError(400, "invalid_parameter", f"{param} 取值无效", {"value": str(value)})
        # 单面（one-sided）是所有打印机的固有默认行为，队列没声明 sides 能力也照样能下发；
        # 不能因为"未实测"就把用户明确选的单面判成不支持。
        universal_default = param == "duplex" and value == "none"
        supported = cap.get("supported")
        if supported is False and not universal_default:
            # 设备明确上报不支持：默认拒绝，调用方允许降级时尽力尝试
            if not allow_fallback:
                raise unsupported_option(
                    f"当前打印队列不支持 {param}={value}",
                    {"option": param, "requested": value, "capability": cap},
                )
            notes.append(f"{param}={value} 设备未声明支持，已按 allow_fallback 尝试")
        elif supported is None:
            # supported=null 表示未实测，不等于"不支持"：尽力下发并在任务里如实记录
            notes.append(f"{param}={value} 能力未实测，已尽力下发")
        elif universal_default and supported is not True:
            notes.append("duplex=none（单面为设备固有默认，直接下发）")
        opts += ["-o", f"{cups_key}={target}"]
        notes.append(f"{param}={value}")
    return opts, notes


def get_backend_job_id(stdout: str) -> str:
    m = re.search(r"request id is\s+(\S+)", stdout, re.I)
    return m.group(1) if m else ""


def print_file(path: str, printer: str, copies: int, params: dict, *, allow_fallback: bool = False) -> dict:
    if config.DRY_RUN:
        return {"backend_job_id": f"dryrun-{int(time.time())}", "output": "dry-run", "options": []}
    opts, notes = build_lp_options({**params, "printer": printer}, allow_fallback=allow_fallback)
    cmd = ["lp", "-d", printer, "-n", str(copies), "-t", str(params.get("job_name") or "远程打印任务")]
    cmd += opts + [path]
    p = _run(cmd, timeout=config.PRINT_TIMEOUT_SECONDS)
    if p.returncode != 0:
        # CUPS 拒绝任务时 stderr 才是有用信息（如 "lp: Error - The printer or class does not exist."），
        # 必须原样带进错误信息，否则用户只看到"后端拒绝"无从下手
        detail = (p.stderr or p.stdout or "").strip()
        raise internal_error(
            f"打印队列拒绝任务：{detail[:400]}" if detail else "打印队列拒绝任务（无返回信息）",
            {"detail": detail[:2000], "returncode": p.returncode,
             "options": opts, "printer": printer},
        )
    return {
        "backend_job_id": get_backend_job_id(p.stdout),
        "output": p.stdout.strip()[:500],
        "options": notes,
    }


def check_backend_state(printer: str, backend_job_id: str) -> str:
    """查询 CUPS 任务状态；无法确认时返回 unknown，绝不伪造 completed。"""
    if config.DRY_RUN or not backend_job_id:
        return "completed" if config.DRY_RUN else "unknown"
    p = _run(["lpstat", "-W", "not-completed", "-o", printer], timeout=30)
    active = p.stdout
    if backend_job_id in active:
        for line in active.splitlines():
            if backend_job_id in line and re.search(r"printing|processing", line, re.I):
                return "printing"
        return "submitted"
    p2 = _run(["lpstat", "-W", "completed", "-o", printer], timeout=30)
    if backend_job_id in p2.stdout:
        return "completed"
    return "unknown"


def cancel_backend_job(printer: str, backend_job_id: str) -> bool:
    if not backend_job_id or config.DRY_RUN:
        return False
    p = _run(["cancel", backend_job_id], timeout=30)
    return p.returncode == 0


def send_raw(data: bytes, copies: int) -> str:
    """仅用于 type=raw：直发 9100，不提供通用格式转换与可靠状态。"""
    last = None
    for _ in range(max(1, copies)):
        try:
            with socket.create_connection((config.PRINTER_HOST, config.RAW_PORT), timeout=10) as s:
                s.sendall(data)
        except OSError as e:
            last = e
    if last:
        raise printer_unavailable(f"9100 端口发送失败: {last}")
    return f"raw stream sent to {config.PRINTER_HOST}:{config.RAW_PORT}"


def get_device_status(printer: str = "", *, refresh: bool = False) -> dict:
    """F-18 设备状态：合并 IPP（设备自身状态）+ CUPS（队列）+ HP LEDM（墨量/用量/固件）。

    三路数据源各自独立降级：某一路失败只把对应字段置 null，不影响其余。
    任何未经设备上报的数值一律返回 null，不伪造百分比。
    """
    printer = printer or config.PRINTER_NAME
    now = time.monotonic()
    with _cap_lock:
        cached = _status_cache.get(printer)
        if cached and not refresh and now - cached[0] < config.DEVICE_STATUS_CACHE_SECONDS:
            return cached[1]

    warning = None
    if config.DRY_RUN:
        online = True
        ipp_attrs = {"available": False}
        ledm_data = {"status": {"available": False}, "consumables": {"available": False, "items": []},
                     "device": {"available": False}, "usage": {"available": False}}
    else:
        online = False
        try:
            with socket.create_connection((config.PRINTER_HOST, 631), timeout=3):
                online = True
        except OSError:
            try:
                with socket.create_connection((config.PRINTER_HOST, config.RAW_PORT), timeout=3):
                    online = True
            except OSError:
                pass
        # 采集三路数据（LEDM 与 IPP 内部已有超时与缓存，失败不抛）
        try:
            ipp_attrs = ipp.get_attributes(refresh=refresh)
        except Exception:
            ipp_attrs = {"available": False}
        try:
            ledm_data = ledm.collect()
        except Exception:
            ledm_data = {"status": {"available": False}, "consumables": {"available": False, "items": []},
                         "device": {"available": False}, "usage": {"available": False}}

    # ---- 队列状态（CUPS）----
    queue_state = "unknown"
    cups_ok = False
    if not config.DRY_RUN:
        try:
            p = _run(["lpstat", "-p", printer], timeout=15)
            text = p.stdout.lower()
            cups_ok = True
            for candidate in ("printing", "idle", "paused", "disabled", "stopping"):
                if candidate in text:
                    queue_state = candidate
                    break
        except Exception:
            # CUPS 客户端不可用不影响设备状态判定（IPP 已给出权威状态）
            cups_ok = False

    # ---- 状态优先级：IPP 设备状态 > CUPS 队列状态 ----
    if ipp_attrs.get("available"):
        state = ipp_attrs.get("state") or queue_state
        state_label = ipp_attrs.get("state_label") or state
        state_category = ipp_attrs.get("state_code")
        reasons = [r["code"] for r in ipp_attrs.get("reasons", [])]
        reason_labels = [r["label"] for r in ipp_attrs.get("reasons", [])]
    else:
        state = "unreachable" if not online else queue_state
        state_label = {"idle": "空闲", "printing": "打印中", "paused": "已暂停",
                       "disabled": "已停用", "stopping": "停止中",
                       "unreachable": "不可达"}.get(state, "未知")
        state_category = None
        reasons, reason_labels = [], []

    if not online:
        state, state_label = "unreachable", "不可达"

    # ---- 墨量：LEDM 墨水箱优先，兼容旧字段 ----
    consumables = ledm_data.get("consumables") or {}
    ink_items = consumables.get("items") or []
    ink_levels = {i["label"]: i["percent"] for i in ink_items if i.get("label")}

    # ---- 纸张：MediaHandlingDyn 的 MediaState（present/empty）----
    media = ledm_data.get("media") or {}
    paper_status = {
        "tray1": media.get("has_paper"),
        "has_paper": media.get("has_paper"),
        "trays": media.get("trays") or [],
        "detail": None,
    }
    if media.get("available"):
        tray = (media.get("trays") or [{}])[0]
        if tray.get("media_state") == "empty":
            paper_status["detail"] = "进纸盒缺纸"
        elif tray.get("media_state") == "present":
            paper_status["detail"] = f"{tray.get('id') or 'Tray1'} 有纸（{tray.get('size') or '未知尺寸'}）"

    # ---- 兼容旧结构 ----
    result = {
        "online": online,
        "printer": printer,
        "printer_state": state,
        "state": state,
        "state_label": state_label,
        "state_category": state_category,
        "state_reasons": reasons,
        "state_reason_labels": reason_labels,
        "queue_state": queue_state,
        "accepting_jobs": ipp_attrs.get("accepting_jobs"),
        "queued_jobs": ipp_attrs.get("queued_jobs"),
        "ink_levels": ink_levels or None,
        "ink": {
            "available": bool(consumables.get("available")),
            "items": ink_items,
            "tanks": consumables.get("tanks") or [],
            "printheads": consumables.get("printheads") or [],
            "source": consumables.get("source"),
            "min_percent": consumables.get("min_percent"),
            "grade": ink_grade(consumables.get("min_percent")),
            # 墨仓机型（inkTank）用分档液位传感：读数通常是 100/75/50/25/低 这类档位，
            # 满箱时长时间停在 100% 属正常，不代表没有在消耗。
            "coarse": bool(consumables.get("tanks")),
            "note": ("墨仓机型液位为档位读数（满/较高/中/低/空），不是毫升数；"
                     "满箱时会在 100% 停留较长时间") if consumables.get("tanks") else None,
        },
        "paper_status": paper_status,
        "device": ledm_data.get("device") or {"available": False},
        "usage": ledm_data.get("usage") or {"available": False},
        "alerts": (ledm_data.get("status") or {}).get("alerts") or [],
        "power_state": (ledm_data.get("status") or {}).get("category"),
        "media_default": ipp_attrs.get("media_default"),
        "sources": {
            "ipp": "ok" if ipp_attrs.get("available") else "unavailable",
            "ledm": "ok" if (ledm_data.get("device") or {}).get("available") else "unavailable",
            "cups": "ok" if cups_ok else "unavailable",
        },
        "collected_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "confidence": "device_reported" if (ipp_attrs.get("available") or ink_items) else
                      ("network_probe" if online else "unknown"),
        "last_success_at": datetime.now().astimezone().isoformat(timespec="seconds") if online else None,
        "last_error": None if online else "设备不可达",
        "note": ("墨量来自 HP LEDM ConsumableConfigDyn 的 inkTank（四个墨水箱独立读数），"
                 "累计页数来自 ProductUsageDyn，纸张有无来自 MediaHandlingDyn 的 MediaState。"),
    }
    with _cap_lock:
        _status_cache[printer] = (now, result)
    return result
