#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IP 归属地查询（F-59）：免费接口降级链，无密钥、零第三方依赖。

源与限制（2026-11 口径，均为免费档）：
1. ip-api.com    45 次/分钟，仅 HTTP，非商业用途，支持中文；
2. freeipapi.com 免费额度慷慨，HTTPS；
3. ipwhois.app   10k 次/月，HTTPS。
任一成功即止。查询结果由调用方写入 store.ip_geo 缓存（7 天刷新）；
管理端「查询归属地」单次最多解析 15 个 IP，远低于各源免费额度。

内网/保留地址不出网查询，直接返回 source=local 的本地标注。
"""

from __future__ import annotations

import ipaddress
import json
import time
import urllib.request

_TIMEOUT = 4
GEO_TTL_SECONDS = 7 * 24 * 3600


def is_private(ip: str) -> bool:
    """内网/回环/保留地址判定（不出网查询的地址）。"""
    try:
        addr = ipaddress.ip_address(str(ip))
    except ValueError:
        return True  # 无法解析的按保守处理，不对外查询
    return not addr.is_global


def lookup(ip: str) -> dict | None:
    """查询归属地；返回统一结构，全部源失败返回 None。"""
    if not ip:
        return None
    if is_private(ip):
        return {"country": "内网/本地", "region": "", "city": "", "isp": "",
                "lat": None, "lon": None, "source": "local",
                "queried_at": int(time.time())}
    for name, fetch in (("ip-api", _fetch_ip_api),
                        ("freeipapi", _fetch_freeipapi),
                        ("ipwhois", _fetch_ipwhois)):
        try:
            info = fetch(ip)
        except Exception:
            continue
        if info:
            info["source"] = name
            info["queried_at"] = int(time.time())
            return info
    return None


def geo_fresh(info: dict | None) -> bool:
    """缓存是否仍在 TTL 内（7 天）。"""
    if not info:
        return False
    ts = info.get("queried_at") or 0
    try:
        return time.time() - float(ts) < GEO_TTL_SECONDS
    except (TypeError, ValueError):
        return False


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _fetch_ip_api(ip: str) -> dict | None:
    url = ("http://ip-api.com/json/" + ip +
           "?fields=status,message,country,regionName,city,isp,lat,lon&lang=zh-CN")
    data = _get_json(url)
    if data.get("status") != "success":
        return None
    return {"country": data.get("country") or "", "region": data.get("regionName") or "",
            "city": data.get("city") or "", "isp": data.get("isp") or "",
            "lat": data.get("lat"), "lon": data.get("lon")}


def _fetch_freeipapi(ip: str) -> dict | None:
    data = _get_json("https://freeipapi.com/api/json/" + ip)
    return {"country": data.get("countryName") or "",
            "region": data.get("regionName") or "",
            "city": data.get("cityName") or "",
            "isp": "", "lat": data.get("latitude"), "lon": data.get("longitude")}


def _fetch_ipwhois(ip: str) -> dict | None:
    data = _get_json("https://ipwhois.app/json/" + ip)
    if data.get("success") is False:
        return None
    return {"country": data.get("country") or "", "region": data.get("region") or "",
            "city": data.get("city") or "", "isp": data.get("isp") or "",
            "lat": data.get("latitude"), "lon": data.get("longitude")}
