#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端验证：启动服务 -> 请求首页与设备状态 -> 关闭。"""
import json
import os
import subprocess
import sys
import time
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = "18123"
env = dict(os.environ)
env.update({
    "API_KEY": "testkey", "LISTEN_PORT": PORT, "ALLOW_QUERY_KEY": "false",
    "LOCAL_NETWORKS": "127.0.0.1/32", "PRINTER_HOST": "192.0.2.127",
    "PRINTER_URI": "ipp://192.0.2.127:631/ipp/print",
})
for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    env.pop(k, None)

proc = subprocess.Popen([sys.executable, "app.py"], cwd=BASE, env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    for _ in range(40):
        try:
            opener.open(f"http://127.0.0.1:{PORT}/health", timeout=1).read()
            break
        except Exception:
            time.sleep(0.3)

    html = opener.open(f"http://127.0.0.1:{PORT}/", timeout=5).read().decode("utf-8")
    print(f"首页大小: {len(html)} 字节")
    for kw in ("deviceMeta", "inkText", "renderDevice", "loadDevice", "设备状态"):
        print(f"  {kw}: {'有' if kw in html else '缺失'}")

    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/device/status",
                                 headers={"X-API-Key": "testkey"})
    data = json.loads(opener.open(req, timeout=15).read())
    print("\n设备状态接口：")
    print(f"  在线: {data['online']}  状态: {data['state_label']}")
    print(f"  墨量: {data['ink_levels']}")
    print(f"  型号: {data['device'].get('model')}  固件: {data['device'].get('firmware')}")
    print(f"  累计: {data['usage'].get('total_pages')} 页  卡纸: {data['usage'].get('jam_events')}")
    print(f"  数据源: {data['sources']}")
finally:
    proc.terminate()
    try:
        out = proc.communicate(timeout=5)[0]
    except subprocess.TimeoutExpired:
        proc.kill()
        out = ""
    print("\n--- 服务日志（末 6 行）---")
    for line in (out or "").strip().splitlines()[-6:]:
        print("  " + line)
