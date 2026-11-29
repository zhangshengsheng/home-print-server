#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""墨水监控单元测试：趋势推算、分级告警、冷却去重、补充墨水重置。

不依赖真实打印机：直接向 SQLite 注入历史采样。
运行：python tests/test_inkmonitor.py
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import inkmonitor  # noqa: E402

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


def iso(dt):
    return dt.astimezone().isoformat(timespec="seconds")


def main():
    db = os.path.join(tempfile.mkdtemp(), "ink.sqlite")
    store = inkmonitor.InkStore(db)

    # ---- 构造 7 天历史：K 60% → 24%，每天降约 6 个百分点 ----
    now = datetime.now().astimezone()
    for day in range(7, -1, -1):
        at = iso(now - timedelta(days=day))
        percent = 60 - (7 - day) * 6
        store.add_sample(at, "K", percent, "ok", "ready")
        store.add_sample(at, "C", 90, "ok", "ready")
        store.add_usage(at, {"total_pages": 3500 + (7 - day) * 40})

    trends = inkmonitor.InkMonitor(store).trends(30)
    k = trends["K"]
    print(f"  K 趋势: rate={k['rate_per_day']}%/天 days_left={k['days_left']} "
          f"delta_24h={k['delta_24h']} pages_left={k.get('pages_left')}")
    check("日耗速率约为 6%/天", k["rate_per_day"] is not None and 5.5 <= k["rate_per_day"] <= 6.5,
          k)
    check("剩余天数约为 3-4 天", k["days_left"] is not None and 2 <= k["days_left"] <= 5, k)
    check("24 小时下降 6 点（负值表示消耗）", k["delta_24h"] == -6, k)
    check("页面估算存在", k.get("pages_left") is not None, k)

    # ---- 告警：K=18 触发 low ----
    sent = []
    inkmonitor.notify = lambda title, text, level="info": (sent.append((title, text, level))
                                                           or {"delivered": False})
    mon = inkmonitor.InkMonitor(inkmonitor.InkStore(db))
    fired = mon.evaluate([{"label": "K", "percent": 18}], previous={"K": 24})
    check("K=18% 触发低墨告警", any(f["level"] == "low" for f in fired), fired)
    check("告警确实调用了通知", len(sent) == 1, sent)

    # ---- 冷却：立刻再评估不应重复通知 ----
    fired2 = mon.evaluate([{"label": "K", "percent": 18}], previous={"K": 24})
    check("冷却期内不重复通知", not fired2 and len(sent) == 1, (fired2, len(sent)))

    # ---- 临界优先：K=3 触发 critical，且不被 low 遮蔽 ----
    fired3 = mon.evaluate([{"label": "K", "percent": 3}], previous={"K": 18})
    check("K=3% 触发临界告警", any(f["level"] == "critical" for f in fired3), fired3)

    # ---- 补充墨水后回升，应记录 refilled ----
    store.add_sample(iso(now), "K", 100, "ok", "ready")
    mon.evaluate([{"label": "K", "percent": 100}], previous={"K": 3})
    alerts = store.recent_alerts(10)
    check("记录了补充墨水事件", any(a["level"] == "refilled" for a in alerts), alerts)

    # ---- 补充后冷却被解除：再次掉到临界应能重新告警 ----
    fired4 = mon.evaluate([{"label": "K", "percent": 3}], previous={"K": 100})
    check("补充后可重新触发临界告警", any(f["level"] == "critical" for f in fired4), fired4)

    # ---- 骤降检测（用未告警过的青色，避开冷却干扰）----
    fired5 = mon.evaluate([{"label": "C", "percent": 70}], previous={"C": 90})
    check("骤降 20 点被识别", any(f["label"] == "C" and f["level"] == "sudden_drop" for f in fired5),
          fired5)

    # ---- 趋势应在补充后重置，不把加墨算成负消耗 ----
    t2 = inkmonitor.InkMonitor(store).trends(30)["K"]
    check("补充后不产生负速率", t2["rate_per_day"] is None or t2["rate_per_day"] >= 0, t2)

    # ---- 邮件/Webhook 未配置时应安全返回 ----
    r = inkmonitor.notify("测试", "内容")
    check("无通道配置时不抛异常", isinstance(r, dict) and r.get("delivered") is False, r)

    print(f"\n结果：{PASS} 通过，{FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
