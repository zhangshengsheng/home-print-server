#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""预览链路的端到端验证：创建 → 元信息 → 逐页图 → 缩略图 → 打印联动 → 过期清理。

运行：python tests/e2e_preview.py
依赖 PyMuPDF 生成测试 PDF；未安装时自动跳过并返回 0。
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = "8197"
KEY = "testkey"
DATA = os.path.join(ROOT, "data-e2e-preview")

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
                                 headers={"X-API-Key": KEY, "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=60) as r:
            raw = r.read()
            ctype = r.headers.get("Content-Type", "")
            return r.status, (json.loads(raw) if "json" in ctype else raw)
    except urllib.error.HTTPError as e:
        body_text = e.read().decode() or "{}"
        try:
            return e.code, json.loads(body_text)
        except json.JSONDecodeError:
            return e.code, {"raw": body_text}


def make_pdf(pages=3):
    try:
        import fitz
    except Exception:
        return None
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=595, height=842)  # A4
        page.insert_text((72, 110), f"Preview test page {i + 1}", fontsize=22)
        page.insert_text((72, 150), "home-print-server", fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def make_png(portrait=False):
    try:
        import fitz
    except Exception:
        return None
    w, h = (100, 160) if portrait else (160, 100)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, w, h))
    pix.set_rect(pix.irect, (40, 120, 200))
    return pix.tobytes("png")


def main():
    pdf = make_pdf(3)
    if pdf is None:
        print("未安装 PyMuPDF，跳过预览测试")
        return 0

    shutil.rmtree(DATA, ignore_errors=True)
    env = dict(os.environ)
    env.update({
        "API_KEY": KEY,
        "LISTEN_PORT": PORT,
        "LOCAL_NETWORKS": "",
        "DATA_DIR": DATA,
        "DRY_RUN": "true",
        "INK_MONITOR_ENABLED": "false",
        "PREVIEW_TTL_HOURS": "24",
        "RATE_LIMIT_PER_MINUTE": "2000",
        "RATE_LIMIT_BURST": "500",
        "PUBLIC_RATE_LIMIT_PER_MINUTE": "2000",
        "PUBLIC_RATE_LIMIT_BURST": "500",
        "PYTHONUNBUFFERED": "1",
    })
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        env.pop(var, None)

    # 日志写文件：PIPE 塞满会让服务端 print 阻塞，表现为测试超时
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

        print("=== 创建预览 ===")
        st, meta = call("/api/preview", "POST", {
            "filename": "季度报告.pdf",
            "content": base64.b64encode(pdf).decode(),
        })
        check("POST /api/preview 返回 201", st == 201, (st, meta))
        pid = meta.get("preview_id", "")
        check("返回 preview_id", pid.startswith("pv_"), pid)
        check("页数为 3", meta.get("page_count") == 3, meta.get("page_count"))
        size = meta.get("page_size") or {}
        check("纸张接近 A4", abs(size.get("width_mm", 0) - 210) < 1.5
              and abs(size.get("height_mm", 0) - 297) < 1.5, size)
        check("返回 SHA-256", len(meta.get("sha256", "")) == 64, meta.get("sha256"))
        check("返回过期时间", bool(meta.get("expires_at")), meta.get("expires_at"))
        check("不暴露服务端路径", "source_path" not in meta, list(meta.keys()))

        print("=== 元信息与资源 ===")
        st, m2 = call(f"/api/preview/{pid}")
        check("GET 元信息 200", st == 200, st)
        check("哈希一致", m2.get("sha256") == meta.get("sha256"))
        check("有预览 URL", "/api/preview/" + pid + "/document.pdf" in
              (m2.get("urls") or {}).get("document", ""), m2.get("urls"))

        st, png = call(f"/api/preview/{pid}/pages/1")
        check("第 1 页返回 PNG", st == 200 and isinstance(png, bytes)
              and png[:8] == b"\x89PNG\r\n\x1a\n", st)
        st, jpg = call(f"/api/preview/{pid}/thumbnail?page=2")
        check("缩略图返回图片", st == 200 and isinstance(jpg, bytes)
              and jpg[:2] in (b"\xff\xd8", b"\x89P"), st)
        st, doc = call(f"/api/preview/{pid}/document.pdf")
        check("document.pdf 可用", st == 200 and isinstance(doc, bytes)
              and doc[:5] == b"%PDF-", st)

        st, err = call(f"/api/preview/{pid}/pages/99")
        check("越界页码返回 400", st == 400 and err.get("error", {}).get("code") == "invalid_parameter", st)
        st, err = call("/api/preview/pv_0000000000000000")
        check("不存在的预览返回 404", st == 404, st)

        print("=== 打印联动 ===")
        st, job = call("/api/print", "POST", {
            "type": "file", "preview_id": pid, "preview_sha256": meta.get("sha256", ""),
            "copies": 1,
        })
        check("用 preview_id 提交打印 202", st == 202, (st, job))
        jid = job.get("job_id", "")
        st, detail = call(f"/api/jobs/{jid}")
        params = detail.get("params") or {}
        check("任务记录 preview_id", params.get("preview_id") == pid, params)
        check("任务页数取自预览", params.get("page_count") == 3, params.get("page_count"))

        st, err = call("/api/preview", "POST", {
            "filename": "x.pdf", "content": base64.b64encode(pdf).decode()})
        pid2 = err.get("preview_id")
        st, err2 = call("/api/print", "POST", {
            "type": "file", "preview_id": pid2, "preview_sha256": "0" * 64})
        check("哈希不匹配时拒绝打印", st == 409
              and err2.get("error", {}).get("code") == "preview_mismatch", st)

        st, err3 = call("/api/print", "POST", {"type": "text", "preview_id": pid,
                                               "content": "aGk=", "encoding": "base64"})
        check("文字打印带 preview_id 被拒", st == 400, st)

        print("=== 不支持格式与图片 ===")
        st, bad = call("/api/preview", "POST", {
            "filename": "合同.docx",
            "content": base64.b64encode(b"PK\x03\x04 fake docx").decode()})
        check("Office 返回 415 并提示转 PDF", st == 415
              and "PDF" in bad.get("error", {}).get("message", ""), bad)

        png_data = make_png()
        if png_data:
            st, im = call("/api/preview", "POST", {
                "filename": "扫描.png",
                "content": base64.b64encode(png_data).decode()})
            check("图片预览 201", st == 201, (st, im))
            check("图片按 1 页 + 横图自动横版(F-56)", im.get("page_count") == 1
                  and im.get("orientation") == "landscape"
                  and im.get("page_size", {}).get("width_mm") == 297, im)
            png_p = make_png(portrait=True)
            if png_p:
                st, im2 = call("/api/preview", "POST", {
                    "filename": "竖图.png",
                    "content": base64.b64encode(png_p).decode()})
                check("竖图自动竖版(F-56)", st == 201
                      and im2.get("orientation") == "portrait"
                      and im2.get("page_size", {}).get("height_mm") == 297, im2)
                call(f"/api/preview/{im2.get('preview_id')}", "DELETE")
                st, im3 = call("/api/preview", "POST", {
                    "filename": "覆盖.png",
                    "content": base64.b64encode(png_p).decode(),
                    "orientation": "landscape"})
                check("orientation 参数覆盖(F-56)", st == 201
                      and im3.get("orientation") == "landscape"
                      and im3.get("orientation_auto") == "portrait", im3)
                call(f"/api/preview/{im3.get('preview_id')}", "DELETE")
            st, imbad = call("/api/preview", "POST", {
                "filename": "扫描.png",
                "content": base64.b64encode(png_data).decode(),
                "orientation": "diagonal"})
            check("非法 orientation 返回 400", st == 400, st)
            st, ipdf = call(f"/api/preview/{im.get('preview_id')}/document.pdf")
            check("图片可转 PDF 供打印", st == 200 and ipdf[:5] == b"%PDF-", st)

        print("=== 删除与统计 ===")
        st, stt = call("/api/preview/stats")
        check("统计可用且列出引擎", st == 200 and stt.get("engine") in ("pymupdf", "poppler"), stt)
        st, de = call(f"/api/preview/{pid}", "DELETE")
        check("删除成功", st == 200 and de.get("deleted") is True, de)
        st, gone = call(f"/api/preview/{pid}")
        check("删除后 404", st == 404, st)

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
