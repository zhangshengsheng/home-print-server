#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""设置中心与文件备份的端到端验证（单进程内起服务，避免后台进程被回收）。

运行：python tests/e2e_settings.py
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = "8199"
KEY = "testkey"
DATA = os.path.join(ROOT, "data-e2e-settings")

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


def call(path, method="GET", body=None, raw=False):
    url = f"http://127.0.0.1:{PORT}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"X-API-Key": KEY, "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=60) as r:
            payload = r.read()
            return r.status, (payload if raw else json.loads(payload.decode()))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def main():
    shutil.rmtree(DATA, ignore_errors=True)
    env = dict(os.environ)
    env.update({
        "API_KEY": KEY,
        "LISTEN_PORT": PORT,
        "ALLOW_QUERY_KEY": "false",
        "LOCAL_NETWORKS": "",
        "PUBLIC_RATE_LIMIT_PER_MINUTE": "600",
        "PUBLIC_RATE_LIMIT_BURST": "400",
        "DATA_DIR": DATA,
        "DRY_RUN": "true",
        "INK_MONITOR_ENABLED": "false",
        "PYTHONUNBUFFERED": "1",
    })
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        env.pop(var, None)

    # 日志写文件而不是 PIPE：服务端 print 到满的管道会阻塞，测试会莫名超时
    log_path = DATA + "-server.log"
    log_file = open(log_path, "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, env=env,
                            stdout=log_file, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=1).read()
                break
            except Exception:
                time.sleep(0.3)
        else:
            print("服务未启动")
            log_file.flush()
            print(open(log_path, encoding="utf-8", errors="replace").read()[-2000:])
            return 1

        print("=== 默认设置 ===")
        st, data = call("/api/settings")
        s = data.get("settings", {})
        check("GET /api/settings 返回 200", st == 200, st)
        check("默认份数 1", s["print"]["copies"] == 1, s["print"])
        check("默认彩色", s["print"]["color_mode"] == "color", s["print"])
        check("默认 A4", s["print"]["media_size"] == "A4", s["print"])
        check("默认单面", s["print"]["duplex"] == "none", s["print"])
        check("备份默认开启且 365 天", s["files"]["archive_enabled"] and s["files"]["keep_days"] == 365,
              s["files"])
        check("Webhook 只回显掩码", "webhook_url" not in s["notify"], s["notify"])

        print("=== 修改设置 ===")
        st, data = call("/api/settings", "POST", {"print": {"copies": 2, "color_mode": "monochrome",
                                                            "duplex": "long_edge"},
                                                  "files": {"keep_days": 180},
                                                  "monitor": {"low_threshold": 25, "critical_threshold": 8}})
        check("POST /api/settings 返回 200", st == 200, st)
        s = data["settings"]
        check("份数已改 2", s["print"]["copies"] == 2, s["print"])
        check("单双面已改长边", s["print"]["duplex"] == "long_edge", s["print"])
        check("保留天数已改 180", s["files"]["keep_days"] == 180, s["files"])
        check("低墨阈值已改 25", s["monitor"]["low_threshold"] == 25, s["monitor"])

        print("=== 非法值被拒 ===")
        st, err = call("/api/settings", "POST", {"print": {"copies": 0}})
        check("份数 0 被拒（400）", st == 400, (st, err))
        st, err = call("/api/settings", "POST", {"monitor": {"low_threshold": 10, "critical_threshold": 30}})
        check("阈值倒挂被拒（400）", st == 400, (st, err))
        st, err = call("/api/settings", "POST", {"print": {"color_mode": "rainbow"}})
        check("非法颜色被拒（400）", st == 400, (st, err))

        print("=== 默认值作用于打印请求 ===")
        st, job = call("/api/print", "POST", {"type": "text", "content": "默认值测试", "encoding": "raw"})
        check("提交打印 202", st == 202, (st, job))
        jid = job.get("job_id")
        st, detail = call(f"/api/jobs/{jid}")
        params = detail.get("params") or {}
        check("未传 copies 时用设置值 2", detail.get("copies") == 2, detail.get("copies"))
        check("未传颜色时补 monochrome", params.get("color_mode") == "monochrome", params)
        check("未传双面时补 long_edge", params.get("duplex") == "long_edge", params)
        check("未传纸张时补 A4", params.get("media_size") == "A4", params)

        print("=== 文件备份 ===")
        st, files = call("/api/files?limit=10")
        check("备份列表 200", st == 200, st)
        check("提交后自动生成 1 份备份", files.get("total") == 1, files)
        item = (files.get("items") or [{}])[0]
        check("备份记录了任务号", item.get("job_id") == jid, item.get("job_id"))
        check("备份文件实际存在", item.get("exists") is True, item)
        check("备份有 sha256", len(item.get("sha256") or "") == 64, item.get("sha256"))

        st, blob = call(f"/api/files/{item['id']}/download", raw=True)
        check("下载备份 200", st == 200, st)
        check("下载内容非空", isinstance(blob, bytes) and len(blob) > 0, len(blob) if isinstance(blob, bytes) else blob)

        st, stats = call("/api/files/stats")
        check("统计数量一致", stats.get("count") == 1, stats)
        check("统计返回保留天数", stats.get("keep_days") == 180, stats)

        print("=== 关闭备份后不再归档 ===")
        call("/api/settings", "POST", {"files": {"archive_enabled": False}})
        call("/api/print", "POST", {"type": "text", "content": "不备份", "encoding": "raw"})
        st, files2 = call("/api/files?limit=10")
        check("关闭备份后数量不变", files2.get("total") == 1, files2)
        call("/api/settings", "POST", {"files": {"archive_enabled": True}})

        print("=== 删除备份 ===")
        st, _ = call(f"/api/files/{item['id']}", "DELETE")
        check("删除返回 200", st == 200, st)
        st, files3 = call("/api/files?limit=10")
        check("删除后列表为空", files3.get("total") == 0, files3)
        st, _ = call(f"/api/files/{item['id']}", "DELETE")
        check("重复删除返回 404", st == 404, st)

        print("=== 恢复默认 ===")
        st, data = call("/api/settings/reset", "POST")
        s = data["settings"]
        check("恢复后份数 1", s["print"]["copies"] == 1, s["print"])
        check("恢复后保留 365 天", s["files"]["keep_days"] == 365, s["files"])

        print("=== 显式单面不被未知能力误拒（回归） ===")
        st, job = call("/api/print", "POST", {"type": "text", "content": "单面回归",
                                              "encoding": "raw", "duplex": "none"})
        check("显式 duplex=none 提交成功", st == 202, (st, job))
        if st == 202:
            st, detail = call("/api/jobs/" + job["job_id"])
            check("单面参数被保留", (detail.get("params") or {}).get("duplex") == "none",
                  detail.get("params"))

        print("=== 页码范围参数下发（回归） ===")
        # 最小可解析 PDF（1 页），页码范围仅对文件类型生效
        pdf_b64 = ("JVBERi0xLjQKMSAwIG9iajw8L1R5cGUvQ2F0YWxvZy9QYWdlcyAyIDAgUj4+ZW5kb2JqCjIgMCBvYmo8PC9UeXBlL1BhZ2VzL0tpZHNbMyAwIFJdL0NvdW50IDE+PmVuZG9iagozIDAgb2JqPDwvVHlwZS9QYWdlL1BhcmVudCAyIDAgUi9NZWRpYUJveFswIDAgNTk1IDg0Ml0+PmVuZG9iagp0cmFpbGVyPDwvUm9vdCAxIDAgUj4+CiUlRU9G")
        st, job = call("/api/print", "POST", {"type": "file", "filename": "range.pdf",
                                              "content": pdf_b64, "page_ranges": "1-3,5,8"})
        check("带 page_ranges 文件提交成功", st == 202, (st, job))
        if st == 202:
            st, detail = call("/api/jobs/" + job["job_id"])
            check("页码范围参数被保留", (detail.get("params") or {}).get("page_ranges") == "1-3,5,8",
                  detail.get("params"))
        st, bad = call("/api/print", "POST", {"type": "file", "filename": "bad.pdf",
                                              "content": pdf_b64, "page_ranges": "abc"})
        check("非法页码范围被拒", st == 400, (st, bad))
        st, bad2 = call("/api/print", "POST", {"type": "text", "content": "文字不该带页码",
                                               "encoding": "raw", "page_ranges": "1-2"})
        check("文字类型带页码被拒", st == 400, (st, bad2))

        print("=== 服务端版本与更新检查 ===")
        st, health = call("/health")
        check("/health 带版本号", st == 200 and bool(health.get("version")), health)
        st, info = call("/api/server/info")
        check("/api/server/info 返回 200", st == 200, st)
        check("返回服务端版本", bool(info.get("version")), info)
        check("返回构建信息结构", isinstance(info.get("build"), dict), info.get("build"))
        check("返回内置 APK 版本", info.get("apk", {}).get("available") is True, info.get("apk"))
        check("返回拉取命令", "docker compose pull" in info.get("update", {}).get("pull_commands", []),
              info.get("update"))
        check("返回 GitHub 提交页地址", "github.com/" in info.get("update", {}).get("commits_url", ""),
              info.get("update"))
        check("返回检查源开关", "has_token" in info.get("update", {}) and
              "custom_url" in info.get("update", {}), info.get("update"))
        # 测试环境没注入 BUILD_SHA，应优雅降级而不是报错
        st, upd = call("/api/server/check-update")
        check("无构建号时检查接口仍返回 200", st == 200, st)
        check("无构建号时给出原因", upd.get("checked") is False and upd.get("reason") == "no_build_sha", upd)
        check("无构建号时给出手动比对提示", bool(upd.get("hint")) and bool(upd.get("commits_url")), upd)

        print("=== 首页含设置入口 ===")
        html = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            f"http://127.0.0.1:{PORT}/", timeout=10).read().decode()
        for kw in ("settingsBtn", "settingsModal", "s_keep", "device-meta", "loadBackups",
                   "pagerange", "previewBtn", "previewRow", "PARAM_VALUES", "formatParamValue",
                   "apkBadge", "APK_VERSION_KEY", "writeSeenApkCode", "setInterval(loadApk",
                   "srvCard", "loadServerInfo", "checkServerUpdate", "traceText", "已尝试"):
            check(f"首页含 {kw}", kw in html)
        # 预览必须在页面内完成，不能新开标签页
        for kw in ('id="previewModal"', "pvBody", "showPreview", "previewBackup", "closePreview",
                   "在页面内预览"):
            check(f"首页含 {kw}", kw in html)
        check("预览不再 window.open 新标签", "window.open(state.previewUrl" not in html)
        # 服务端预览：页数、纸张、翻页、缩略图
        for kw in ("ensurePreview", "showServerPreview", "formatPageSize",
                   "pvThumbs", "pvPrev", "pvNext", "preview_sha256"):
            check(f"首页含 {kw}", kw in html)
        # 参数值中文映射：none 应显示为单面
        check("单双面 none 显示为中文单面", 'none: "单面"' in html)
        check("颜色 color 显示为中文彩色", 'color: "彩色"' in html)

        print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
        return 0 if FAIL == 0 else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()
        shutil.rmtree(DATA, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
