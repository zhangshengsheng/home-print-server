#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HP LEDM（Low-End Data Model）状态采集。

HP 消费级/商用喷墨机（含 Smart Tank 750）在 80 端口提供一组 XML 状态接口，
比 IPP 更详细，尤其墨量与累计用量：

    /DevMgmt/ProductStatusDyn.xml     设备状态（省电/就绪/错误）+ 告警表
    /DevMgmt/ConsumableConfigDyn.xml  墨盒余量百分比、型号、状态
    /DevMgmt/ProductConfigDyn.xml     型号、序列号、固件、双面单元
    /DevMgmt/ProductUsageDyn.xml      累计打印页数、卡纸次数

设计原则：任何一项失败都只降级该项为 None，不抛异常、不伪造数据。
"""
import re
import threading
import urllib.request
import xml.etree.ElementTree as ET

import config

_TIMEOUT = 5  # 打印机休眠时首次响应可能较慢
_cache: dict[str, tuple[float, bytes]] = {}
_lock = threading.Lock()
_CACHE_SECONDS = 15


def _local(tag: str) -> str:
    """去掉 XML 命名空间前缀。"""
    return tag.rsplit("}", 1)[-1]


def _fetch(name: str) -> bytes | None:
    import time
    now = time.monotonic()
    with _lock:
        hit = _cache.get(name)
        if hit and now - hit[0] < _CACHE_SECONDS:
            return hit[1]
    # 显式禁用系统代理：打印机在局域网，走代理会失败
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = f"http://{config.PRINTER_HOST}/DevMgmt/{name}.xml"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "home-print-server"})
        with opener.open(req, timeout=_TIMEOUT) as r:
            data = r.read()
        with _lock:
            _cache[name] = (now, data)
        return data
    except Exception:
        return None


def _root(name: str):
    data = _fetch(name)
    if not data:
        return None
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        return None


def _find_text(root, local_name: str) -> str | None:
    if root is None:
        return None
    for node in root.iter():
        if _local(node.tag) == local_name and node.text and node.text.strip():
            return node.text.strip()
    return None


def _find_all(root, local_name: str) -> list:
    if root is None:
        return []
    return [n for n in root.iter() if _local(n.tag) == local_name]


# ---------------- 各接口解析 ----------------

# HP StatusCategory -> 中文/标准状态
_STATUS_MAP = {
    "ready": ("idle", "就绪"),
    "processing": ("printing", "打印中"),
    "inPowerSave": ("idle", "省电待机"),
    "inPowerSaveMode": ("idle", "省电待机"),
    "inSleep": ("idle", "休眠"),
    "error": ("error", "故障"),
    "warning": ("warning", "告警"),
    "jam": ("error", "卡纸"),
    "outOfPaper": ("warning", "缺纸"),
    "doorOpen": ("warning", "舱门未关"),
    "incompatibleInk": ("warning", "墨盒不兼容"),
    "inkLow": ("warning", "墨量低"),
    "inkOut": ("error", "墨水耗尽"),
    "offline": ("offline", "离线"),
}


def get_status() -> dict:
    """设备运行状态 + 告警。"""
    root = _root("ProductStatusDyn")
    if root is None:
        return {"available": False}
    category = _find_text(root, "StatusCategory") or "unknown"
    state, label = _STATUS_MAP.get(category, ("unknown", category))

    alerts = []
    for table in _find_all(root, "AlertTable"):
        for alert in table.iter():
            if _local(alert.tag) != "Alert":
                continue
            entry = {}
            for child in alert.iter():
                key = _local(child.tag)
                if child.text and child.text.strip():
                    entry.setdefault(key, child.text.strip())
            if entry:
                alerts.append({
                    "category": entry.get("AlertCategory") or entry.get("Category"),
                    "state": entry.get("AlertState"),
                    "severity": entry.get("Severity"),
                    "code": entry.get("AlertCode") or entry.get("Code"),
                    "message": entry.get("Message") or entry.get("AlertMessage"),
                })
    return {"available": True, "category": category, "state": state,
            "state_label": label, "alerts": alerts}


# 墨盒标签 -> 展示名与颜色
_INK_META = {
    "K": ("黑色", "#1f2329"),
    "BLACK": ("黑色", "#1f2329"),
    "CMY": ("彩色（青/品/黄）", "#2563eb"),
    "C": ("青色", "#06b6d4"),
    "M": ("品红", "#db2777"),
    "Y": ("黄色", "#eab308"),
}


def get_consumables() -> dict:
    """墨盒余量。返回 {"available":bool, "items":[...], "min_percent":int|None}"""
    root = _root("ConsumableConfigDyn")
    if root is None:
        return {"available": False, "items": []}

    items = []
    for info in _find_all(root, "ConsumableInfo"):
        fields = {}
        for child in info.iter():
            key = _local(child.tag)
            if child.text and child.text.strip():
                fields.setdefault(key, child.text.strip())
        if fields.get("ConsumableTypeEnum") not in (None, "inkCartridge"):
            continue
        if fields.get("ConsumableReplaceabilityType") not in (None, "userReplaceable"):
            continue
        label = (fields.get("ConsumableLabelCode") or "").upper()
        pct = fields.get("ConsumablePercentageLevelRemaining")
        try:
            percent = int(float(pct)) if pct is not None else None
        except ValueError:
            percent = None
        name, color = _INK_META.get(label, (label or "耗材", "#64748b"))
        items.append({
            "label": label or None,
            "name": name,
            "color": color,
            "percent": percent,
            "cartridge": fields.get("ConsumableSelectibilityNumber"),
            "state": fields.get("ConsumableState"),
            "measured_state": fields.get("MeasuredQuantityState"),
            "refilled": str(fields.get("IsRefilled", "")).lower() == "true",
            "brand": fields.get("Brand"),
        })

    percents = [i["percent"] for i in items if i["percent"] is not None]
    return {
        "available": bool(items),
        "items": items,
        "min_percent": min(percents) if percents else None,
    }


def get_device_info() -> dict:
    """型号、序列号、固件、双面单元等固定信息。"""
    root = _root("ProductConfigDyn")
    if root is None:
        return {"available": False}
    firmware = None
    version_node = None
    for node in root.iter():
        if _local(node.tag) == "ProductInformation":
            for child in node.iter():
                if _local(child.tag) == "Version":
                    version_node = child
                    break
            break
    if version_node is not None:
        firmware = _find_text(version_node, "Revision")

    settings = {}
    for node in root.iter():
        if _local(node.tag) == "ProductSettings":
            for child in node.iter():
                key = _local(child.tag)
                if child.text and child.text.strip():
                    settings.setdefault(key, child.text.strip())
            break

    return {
        "available": True,
        "model": _find_text(root, "MakeAndModel"),
        "serial": _find_text(root, "SerialNumber"),
        "product_number": _find_text(root, "ProductNumber"),
        "firmware": firmware,
        "uuid": _find_text(root, "UUID"),
        "duplex_unit": _find_text(root, "DuplexUnit"),
        "language": _find_text(root, "DeviceLanguage"),
        "power_save_timeout": settings.get("PowerSaveTimeout"),
        "auto_off": settings.get("AutoOffTime"),
    }


def get_usage() -> dict:
    """累计用量（设备出厂至今，非时间段统计）。"""
    root = _root("ProductUsageDyn")
    if root is None:
        return {"available": False}

    def num(name):
        v = _find_text(root, name)
        try:
            return int(float(v)) if v is not None else None
        except ValueError:
            return None

    mono = num("MonochromeImpressions")
    color = num("ColorImpressions")
    total = None
    if mono is not None or color is not None:
        total = (mono or 0) + (color or 0)
    return {
        "available": True,
        "monochrome_pages": mono,
        "color_pages": color,
        "total_pages": total,
        "jam_events": num("JamEvents"),
        "scan_pages": num("ScanImpressions") or num("ScanImages"),
    }


def collect() -> dict:
    """一次性采集全部 LEDM 数据。"""
    return {
        "status": get_status(),
        "consumables": get_consumables(),
        "device": get_device_info(),
        "usage": get_usage(),
    }
