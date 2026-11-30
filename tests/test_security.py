#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安全模块单元测试：真实 IP 判定、内外网划分、防爆破。不依赖网络。"""
import ipaddress
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 固定配置，避免受宿主机环境变量干扰
os.environ.update({
    "API_KEY": "testsecret",
    "ALLOW_QUERY_KEY": "true",
    "LOCAL_NETWORKS": "192.0.2.0/24,10.0.0.0/8",
    "TRUSTED_PROXIES": "127.0.0.1,172.18.0.0/16",
    "PUBLIC_MARKER": "X-Forwarded-Proto=https",
    "PUBLIC_DENY_QUERY_KEY": "true",
    "AUTH_FAIL_LIMIT": "3",
    "AUTH_FAIL_WINDOW_SECONDS": "60",
})

import config
import security
from errors import ApiError

PASS, FAIL = 0, 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}")


class H(dict):
    """模拟 HTTP 头，大小写不敏感。"""
    def get(self, k, default=None):
        for kk, vv in self.items():
            if kk.lower() == k.lower():
                return vv
        return default


print("\n[1] client_ip：直连来源不可信时忽略 XFF 伪造")
h = H({"X-Forwarded-For": "192.0.2.100", "X-Real-IP": "192.0.2.100"})
check("不可信来源 + 伪造 XFF -> 保留真实公网来源",
      security.client_ip("8.8.8.8", h) == "8.8.8.8")
check("不可信内网来源 + 伪造公网 XFF -> 保留真实内网来源",
      security.client_ip("192.0.2.50", H({"X-Forwarded-For": "1.1.1.1"})) == "192.0.2.50")

print("\n[2] client_ip：可信代理下正确解析 XFF 链")
check("可信代理 + XFF 单跳 -> 取客户端",
      security.client_ip("127.0.0.1", H({"X-Forwarded-For": "203.0.113.9"})) == "203.0.113.9")
check("可信代理 + 多跳 XFF -> 跳过所有可信代理取最右非可信",
      security.client_ip("127.0.0.1", H({"X-Forwarded-For": "203.0.113.9, 172.18.0.5, 127.0.0.1"})) == "203.0.113.9")
check("可信代理 + XFF 含内网跳(非可信代理) -> 该内网跳即真实来源",
      security.client_ip("127.0.0.1", H({"X-Forwarded-For": "203.0.113.9, 10.1.1.1, 172.18.0.5"})) == "10.1.1.1")
check("可信代理 + X-Real-IP 兜底",
      security.client_ip("127.0.0.1", H({"X-Real-IP": "198.51.100.7"})) == "198.51.100.7")
check("可信代理 + 无转发头 -> 用直连来源",
      security.client_ip("127.0.0.1", H()) == "127.0.0.1")

print("\n[3] is_public_client：默认公网，显式内网才豁免")
check("内网网段 -> 内网", security.is_public_client("192.0.2.50", H()) is False)
check("另一内网网段 -> 内网", security.is_public_client("10.5.6.7", H()) is False)
check("公网 IP -> 公网", security.is_public_client("8.8.8.8", H()) is True)
check("未配置网段的其他私网 -> 公网（不任意豁免）",
      security.is_public_client("172.16.1.1", H()) is True)
check("非法 IP -> 公网（保守）", security.is_public_client("garbage", H()) is True)
check("公网标记头命中 -> 强制公网",
      security.is_public_client("192.0.2.50", H({"X-Forwarded-Proto": "https"})) is True)
check("公网标记头值不符 -> 按 IP 判定",
      security.is_public_client("192.0.2.50", H({"X-Forwarded-Proto": "http"})) is False)

print("\n[4] LoginGuard：累计失败永久封禁 + 解封（F-58）")
hooked = []
g = security.LoginGuard(3, 60, ban_hook=lambda ip, note: hooked.append((ip, note)))
for _ in range(2):
    g.record_failure("8.8.8.8")
try:
    g.check("8.8.8.8")
    check("未达阈值不封禁", True)
except ApiError:
    check("未达阈值不封禁", False)
g.record_failure("8.8.8.8")
check("达累计阈值后进入永久封禁", g.is_banned("8.8.8.8"))
check("封禁触发 ban_hook 落库回调", hooked == [("8.8.8.8", "累计鉴权失败 3 次")])
try:
    g.check("8.8.8.8")
    check("封禁后 check 抛 403 ip_banned", False)
except ApiError as e:
    check("封禁后 check 抛 403 ip_banned",
          e.http_status == 403 and e.code == "ip_banned")
g.clear("8.8.8.8")
check("clear 不解除永久封禁", g.is_banned("8.8.8.8"))
g.unban("8.8.8.8")
try:
    g.check("8.8.8.8")
    check("unban 后恢复访问", True)
except ApiError:
    check("unban 后恢复访问", False)
check("解封后计数清零", g.fail_count("8.8.8.8") == 0)

print("\n[5] RateLimiter：公网独立限流生效")
r = security.RateLimiter(3, 3)
for _ in range(3):
    r.check("ip")
try:
    r.check("ip")
    check("超限触发 429", False)
except ApiError as e:
    check("超限触发 429", e.http_status == 429)

print("\n[6] RateLimiter：burst 是每秒而非每分钟累计（回归用例）")# 历史缺陷：写成「窗口内累计命中 >= burst 就要求 1 秒间隔」，
# 导致用户刷新几次页面后（累计命中 > burst）正常请求被大面积 429。
_real_monotonic = security.time.monotonic
try:
    now = [0.0]
    security.time.monotonic = lambda: now[0]
    r2 = security.RateLimiter(60, 20)
    ok = 0
    for _ in range(30):          # 30 次、每 0.2 秒一次：累计已超 burst
        now[0] += 0.2
        try:
            r2.check("ip")
            ok += 1
        except ApiError:
            pass
    check("累计超 burst 但速率正常 -> 全部放行", ok == 30)

    now[0] += 0.2
    ok = 0
    for _ in range(25):          # 同一瞬间 25 次：应被 burst 挡住
        try:
            r2.check("burst")
            ok += 1
        except ApiError:
            pass
    check("同一秒内 25 次突发 -> 仅放行 burst 个", ok == 20)
finally:
    security.time.monotonic = _real_monotonic

print("\n[7] LoginGuard.fail_count：门禁验证码触发计数")
g2 = security.LoginGuard(10, 60)
check("初始失败计数为 0", g2.fail_count("9.9.9.9") == 0)
for _ in range(3):
    g2.record_failure("9.9.9.9")
check("记录 3 次后计数为 3", g2.fail_count("9.9.9.9") == 3)
g2.clear("9.9.9.9")
check("clear 后计数归零", g2.fail_count("9.9.9.9") == 0)
g3 = security.LoginGuard(0, 60, 900)   # limit=0 表示不启用
g3.record_failure("9.9.9.9")
check("limit=0 时不计数", g3.fail_count("9.9.9.9") == 0)

print("\n[8] captcha：算术验证码生成/校验/一次性/过期")
import captcha as _captcha
cap = _captcha.new()
check("返回 captcha_id 与 SVG", cap.get("captcha_id", "").startswith("cap_") and "<svg" in cap.get("svg", ""))
toks = re.findall(r">(\d+|[+\u2212])<", cap["svg"])
check("SVG 中可按序解析出题目", len(toks) >= 3)
a, b, op = "", "", None
for t in toks:
    if t in "+\u2212":
        op = t
    elif op is None:
        a += t
    else:
        b += t
answer = int(a) + int(b) if op == "+" else int(a) - int(b)
check("答案不小于 1（减法保证非负）", answer >= 1)
check("正确答案校验通过", _captcha.verify(cap["captcha_id"], str(answer)) is True)
check("同一验证码不可重放", _captcha.verify(cap["captcha_id"], str(answer)) is False)
cap2 = _captcha.new()
check("错误答案校验失败", _captcha.verify(cap2["captcha_id"], str(answer)) is False)
check("同一 id 错误后也作废", _captcha.verify(cap2["captcha_id"], str(answer)) is False)
check("非法输入不抛异常且拒绝", _captcha.verify("", "") is False and _captcha.verify("cap_x", "abc") is False)
cap3 = _captcha.new()
import captcha as _c
with _c._lock:
    ans, _ = _c._store[cap3["captcha_id"]]
    _c._store[cap3["captcha_id"]] = (ans, 0.0)   # 直接置为已过期
check("过期验证码被拒绝", _captcha.verify(cap3["captcha_id"], "1") is False)

print("\n[9] ipgeo：内网/非法 IP 不出网查询（F-59）")
import ipgeo as _ipgeo
check("回环地址判定为本地", _ipgeo.is_private("127.0.0.1") is True)
check("内网地址判定为本地", _ipgeo.is_private("192.168.1.10") is True)
check("公网地址可出网判定", _ipgeo.is_private("8.8.8.8") is False)
check("文档保留段也判为不可查（TEST-NET）", _ipgeo.is_private("203.0.113.9") is True)
check("非法 IP 保守判本地", _ipgeo.is_private("garbage") is True)
info = _ipgeo.lookup("192.168.1.10")
check("内网查询返回 local 标注", info and info.get("source") == "local"
      and info.get("country") == "内网/本地")
check("空 IP 返回 None", _ipgeo.lookup("") is None)
fake = {"source": "ip-api", "queried_at": int(time.time())}
check("新鲜缓存判定", _ipgeo.geo_fresh(fake) is True)
old = {"source": "ip-api", "queried_at": int(time.time()) - 8 * 24 * 3600}
check("过期缓存判定", _ipgeo.geo_fresh(old) is False)
check("空缓存判定", _ipgeo.geo_fresh(None) is False)

print(f"\n结果：{PASS} 通过 / {FAIL} 失败\n")
sys.exit(1 if FAIL else 0)
