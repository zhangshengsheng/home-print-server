#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探测 HP Smart Tank 750 暴露的状态接口：IPP 属性 / EWS XML / HTTP 端点。

用法：python tools/probe_printer.py 192.0.2.127
"""
import socket
import struct
import sys
import urllib.request
from urllib.error import URLError

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.0.2.127"

# ---------------- 最小 IPP 客户端 ----------------
IPP_TAGS = {
    0x01: "operation-attributes", 0x02: "job-attributes", 0x03: "end-of-attributes",
    0x04: "printer-attributes", 0x05: "unsupported-attributes",
    0x21: "integer", 0x22: "boolean", 0x23: "enum", 0x41: "textWithoutLanguage",
    0x42: "nameWithoutLanguage", 0x44: "keyword", 0x45: "uri", 0x47: "charset",
    0x48: "naturalLanguage", 0x49: "mimeMediaType", 0x31: "dateTime",
    0x33: "resolution", 0x34: "rangeOfInteger", 0x36: "textWithLanguage",
    0x37: "nameWithLanguage",
}


def _attr(tag, name, value):
    n = name.encode()
    v = value.encode() if isinstance(value, str) else value
    return struct.pack(">BH", tag, len(n)) + n + struct.pack(">H", len(v)) + v


def ipp_request(path, operation, extra=b""):
    body = (
        struct.pack(">BBHI", 2, 0, operation, 1)
        + b"\x01"
        + _attr(0x47, "attributes-charset", "utf-8")
        + _attr(0x48, "attributes-natural-language", "en")
        + _attr(0x45, "printer-uri", f"ipp://{HOST}:631{path}")
        + extra
        + b"\x03"
    )
    s = socket.create_connection((HOST, 631), timeout=6)
    s.sendall(
        f"POST {path} HTTP/1.1\r\n"
        f"Host: {HOST}:631\r\n"
        "Content-Type: application/ipp\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n".encode() + body
    )
    raw = b""
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        raw += chunk
    s.close()
    head, _, payload = raw.partition(b"\r\n\r\n")
    status = head.split(b"\r\n")[0].decode("latin1", "replace")
    return status, payload


def parse_ipp(payload):
    """返回 [(group, tag_name, name, value)]。"""
    out = []
    if len(payload) < 8:
        return out
    pos = 8  # version(2) + status(2) + request-id(4)
    group = ""
    while pos < len(payload):
        tag = payload[pos]
        pos += 1
        if tag == 0x03:
            break
        if tag in (0x01, 0x02, 0x04, 0x05):
            group = IPP_TAGS.get(tag, hex(tag))
            continue
        if pos + 2 > len(payload):
            break
        nlen = struct.unpack(">H", payload[pos:pos + 2])[0]
        pos += 2
        name = payload[pos:pos + nlen].decode("utf-8", "replace")
        pos += nlen
        if pos + 2 > len(payload):
            break
        vlen = struct.unpack(">H", payload[pos:pos + 2])[0]
        pos += 2
        raw = payload[pos:pos + vlen]
        pos += vlen

        tname = IPP_TAGS.get(tag, hex(tag))
        if tag in (0x21,):
            val = struct.unpack(">i", raw)[0] if len(raw) == 4 else raw
        elif tag == 0x23:
            val = struct.unpack(">i", raw)[0] if len(raw) == 4 else raw
        elif tag == 0x22:
            val = bool(raw[0]) if raw else None
        elif tag == 0x34:
            val = struct.unpack(">ii", raw) if len(raw) == 8 else raw
        elif tag == 0x33:
            val = struct.unpack(">iib", raw) if len(raw) == 9 else raw
        else:
            val = raw.decode("utf-8", "replace")
        out.append((group, tname, name, val))
    return out


def probe_ipp():
    print("=" * 70)
    print("【1】IPP Get-Printer-Attributes（631 端口，最权威）")
    print("=" * 70)
    wanted = [
        "printer-state", "printer-state-reasons", "printer-state-message",
        "printer-is-accepting-jobs", "printer-make-and-model", "printer-info",
        "printer-location", "printer-up-time", "queued-job-count",
        "marker-names", "marker-levels", "marker-colors", "marker-types",
        "marker-high-levels", "marker-low-levels",
        "media-ready", "media-default", "media-empty", "media-needed",
        "printer-supply", "printer-supply-info-uri",
        "document-format-supported", "sides-supported",
        "media-size-supported", "print-color-mode-supported",
        "printer-firmware-name", "printer-firmware-string-version",
        "printer-device-id", "printer-icc-profiles",
        "job-creation-attributes-supported",
    ]
    extra = b"".join(_attr(0x44, "requested-attributes", w) for w in wanted)
    for path in ("/ipp/print", "/ipp/printer", "/"):
        try:
            status, payload = ipp_request(path, 0x000B, extra)
            print(f"\n--- path={path}  HTTP: {status}")
            attrs = parse_ipp(payload)
            if not attrs:
                print("    （无 IPP 属性返回，可能不是 IPP 端点）")
                continue
            current = None
            for group, tname, name, val in attrs:
                if group != current:
                    current = group
                    print(f"  [{group}]")
                print(f"    {name} = {val!r}")
        except Exception as e:
            print(f"\n--- path={path}  失败: {type(e).__name__}: {e}")


def probe_http():
    print("\n" + "=" * 70)
    print("【2】嵌入式 Web 服务器（EWS）与 HP 私有接口")
    print("=" * 70)
    urls = [
        "http://{h}/",
        "http://{h}/hp/device/DeviceStatus/Index",
        "http://{h}/hp/device/InternalPages/Index?id=UsagePage",
        "http://{h}/DevMgmt/ProductStatusDyn.xml",
        "http://{h}/DevMgmt/ProductConfigDyn.xml",
        "http://{h}/DevMgmt/ConsumableConfigDyn.xml",
        "http://{h}/DevMgmt/ProductUsageDyn.xml",
        "http://{h}/DevMgmt/DiscoveryTree.xml",
        "http://{h}:8080/",
        "http://{h}:8080/DevMgmt/ProductStatusDyn.xml",
        "http://{h}:8080/DevMgmt/ConsumableConfigDyn.xml",
    ]
    for u in urls:
        url = u.format(h=HOST)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "probe"})
            with urllib.request.urlopen(req, timeout=5) as r:
                body = r.read(1500)
                code = r.status
            text = body.decode("utf-8", "replace")
            snippet = " ".join(text.split())[:400]
            print(f"\n--- {url}  [{code}]")
            print(f"    {snippet}")
        except URLError as e:
            print(f"\n--- {url}  失败: {e.reason if hasattr(e,'reason') else e}")
        except Exception as e:
            print(f"\n--- {url}  失败: {type(e).__name__}: {e}")


if __name__ == "__main__":
    print(f"目标打印机: {HOST}\n")
    probe_ipp()
    probe_http()
