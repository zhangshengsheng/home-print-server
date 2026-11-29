#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""墨水监控接口端到端验证（单进程内起服务，避免后台进程被回收）。

运行：python tests/e2e_ink.py
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = "8197"
KEY = "testkey"

PASS = 0
FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {extra}")


def call(path, method="GET", body=None):
    url = f"http://127.0.0.1:{PORT}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"X-API-Key": KEY,
                                          "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=60) as r:
        return r.status, json.loads(r.read().decode())


def main():
    env = dict(os.environ)
    env.update({
        "API_KEY": KEY,
        "LISTEN_PORT": PORT,
        "ALLOW_QUERY_KEY": "false",
        "PRINTER_HOST": "192.0.2.127",
        "PRINTER_URI": "ipp://192.0.2.127:631/ipp/print",
        "LOCAL_NETWORKS": "",  # 不豁免任何来源，便于验证鉴权确实生效
        "PUBLIC_RATE_LIMIT_PER_MINUTE": "600",
        "PUBLIC_RATE_LIMIT_BURST": "200",
        "DATA_DIR": os.path.join(ROOT, "data-e2e"),
        "INK_MONITOR_ENABLED": "false",
        "PYTHONUNBUFFERED": "1",
    })
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        env.pop(var, None)

    proc = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        # 等待端口就绪
        for _ in range(40):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=1,
                                       context=None).read()
                break
            except Exception:
                time.sleep(0.3)

        print("=== 强制采样 ===")
        st, poll = call("/api/monitor/poll", "POST")
        labels = [s["label"] for s in poll.get("sampled", [])]
        check("采样接口返回 200", st == 200, st)
        check("采到四色墨水箱 C/M/Y/K", set(labels) == {"C", "M", "Y", "K"}, labels)

        print("=== 墨量快照 ===")
        st, snap = call("/api/ink")
        tanks = snap.get("tanks", [])
        check("快照包含 4 支墨水", len(tanks) == 4, tanks)
        check("每支都有百分比", all(t.get("percent") is not None for t in tanks), tanks)
        check("最低余量合理", 0 <= (snap.get("min_percent") or -1) <= 100, snap.get("min_percent"))
        check("快照内含监控状态", isinstance(snap.get("monitor"), dict), snap.get("monitor"))

        print("=== 历史序列 ===")
        st, hist = call("/api/ink/history?hours=24")
        check("历史接口返回 200", st == 200, st)
        check("返回四色序列", set(hist.get("series", {}).keys()) == {"C", "M", "Y", "K"},
              list(hist.get("series", {}).keys()))
        check("序列均为非空", all(len(v) >= 1 for v in hist["series"].values()),
              {k: len(v) for k, v in hist["series"].items()})

        print("=== 监控状态 ===")
        st, status = call("/api/monitor/status")
        check("状态接口返回 200", st == 200, st)
        check("包含阈值配置", status["thresholds"]["low"] > 0, status.get("thresholds"))
        check("采样计数已累加", status["samples"] >= 4, status.get("samples"))

        print("=== 设备状态融合 ===")
        st, dev = call("/api/device/status")
        ink_block = dev.get("ink", {})
        check("墨量来源为 inkTank", ink_block.get("source") == "inkTank", ink_block.get("source"))
        check("纸张状态可判定", dev.get("paper_status", {}).get("has_paper") is not None,
              dev.get("paper_status"))

        print("=== 通知测试（未配置渠道应安全返回）===")
        st, res = call("/api/notify/test", "POST")
        check("通知接口不报错", st == 200, st)
        check("未配置时 delivered=false", res.get("delivered") is False, res)

        print("=== 首页含墨水监控元素 ===")
        html = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            f"http://127.0.0.1:{PORT}/", timeout=10).read().decode("utf-8")
        for kw in ("inkBars", "inkMonitor", "loadInk", "INK_COLORS"):
            check(f"页面包含 {kw}", kw in html, "缺失")

        print("=== 鉴权仍生效 ===")
        try:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                f"http://127.0.0.1:{PORT}/api/ink", timeout=5)
            check("无密钥访问 /api/ink 被拒绝", False, "居然通过了")
        except urllib.error.HTTPError as e:
            check("无密钥访问 /api/ink 被拒绝", e.code == 401, e.code)
    finally:
        proc.terminate()
        try:
            out = proc.communicate(timeout=8)[0]
        except subprocess.TimeoutExpired:
            proc.kill()
            out = ""
        print("\n=== 服务日志（末 12 行）===")
        print("\n".join(out.strip().splitlines()[-12:]))

    print(f"\n结果：{PASS} 通过，{FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
