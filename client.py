#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""调用端示例（V1.2）—— 纯标准库，支持异步状态查询与幂等提交。

配置（环境变量）:
  PRINT_SERVER_URL  服务地址，如 https://print.example.com 或 http://192.168.1.10:18080
  PRINT_API_KEY     服务密钥

用法:
  python client.py printers
  python client.py caps
  python client.py devices
  python client.py status
  python client.py text "你好，远程打印测试"
  python client.py file ./合同.pdf --duplex long_edge --color monochrome
  python client.py file ./合同.pdf --key my-idempotency-key
  python client.py raw "1B401B6101"                 # ESC/POS 十六进制
  python client.py batch ./a.pdf ./b.pdf
  python client.py job <job_id>                     # 查询任务状态
  python client.py jobs                             # 最近任务
  python client.py cancel <job_id>                  # 取消任务
  python client.py queue                            # 当前队列
  python client.py usage                            # 用量统计
  python client.py scan-probe                       # 扫描能力探测
"""
import base64
import json
import os
import sys
import urllib.error
import urllib.request

URL = os.getenv("PRINT_SERVER_URL", "http://127.0.0.1:18080").rstrip("/")
KEY = os.getenv("PRINT_API_KEY", "")


def call(path: str, payload=None, method=None, extra_headers=None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json", "X-API-Key": KEY}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(URL + path, data=data, headers=headers,
                                 method=method or ("POST" if data else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(raw)
            err = parsed.get("error", {})
            raise RuntimeError(f"HTTP {e.code}: [{err.get('code','')}] {err.get('message','')}") from e
        except ValueError:
            raise RuntimeError(f"HTTP {e.code}: {raw[:200]}") from e


def b64file(path: str) -> str:
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


def show(status, data):
    print(f"HTTP {status}")
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd, args = sys.argv[1], sys.argv[2:]
    printer = ""
    copies = 1
    idem = ""
    duplex = ""
    color = ""
    for flag in ("--printer", "--copies", "--key", "--duplex", "--color"):
        if flag in args:
            i = args.index(flag)
            value = args[i + 1]
            del args[i:i + 2]
            if flag == "--printer":
                printer = value
            elif flag == "--copies":
                copies = int(value)
            elif flag == "--key":
                idem = value
            elif flag == "--duplex":
                duplex = value
            elif flag == "--color":
                color = value

    if cmd == "printers":
        return show(*call("/api/printers"))
    if cmd == "caps":
        return show(*call(f"/api/printers/{printer or 'homeprinter'}/capabilities"))
    if cmd == "devices":
        return show(*call("/api/device/status"))
    if cmd == "status":
        return show(*call("/api/system/status"))
    if cmd == "usage":
        return show(*call("/api/usage?days=30"))
    if cmd == "queue":
        return show(*call("/api/queue"))
    if cmd == "jobs":
        return show(*call("/api/jobs?limit=20"))
    if cmd == "job":
        if not args:
            raise SystemExit("请提供 job_id")
        return show(*call(f"/api/jobs/{args[0]}"))
    if cmd == "cancel":
        if not args:
            raise SystemExit("请提供 job_id")
        return show(*call(f"/api/jobs/{args[0]}", method="DELETE"))
    if cmd == "scan-probe":
        return show(*call("/api/admin/scan-capabilities", {}, method="POST"))

    headers = {"Idempotency-Key": idem} if idem else None
    if cmd == "text":
        if not args:
            raise SystemExit("请提供要打印的文字")
        payload = {"type": "text", "content": args[0], "encoding": "raw",
                   "job_name": "远程文字打印"}
    elif cmd == "file":
        if not args:
            raise SystemExit("请提供文件路径")
        path = args[0]
        payload = {"type": "file", "content": b64file(path),
                   "filename": os.path.basename(path)}
    elif cmd == "raw":
        if not args:
            raise SystemExit("请提供十六进制或 base64 数据")
        v = args[0].strip()
        try:
            raw = bytes.fromhex(v.replace(" ", ""))
        except ValueError:
            raw = base64.b64decode(v)
        payload = {"type": "raw", "content": base64.b64encode(raw).decode("ascii"),
                   "raw_format": "escpos", "raw_socket": True}
    elif cmd == "batch":
        if not args:
            raise SystemExit("请提供至少一个 PDF 文件")
        payload = {"files": [
            {"content": b64file(p), "filename": os.path.basename(p)} for p in args
        ]}
    else:
        raise SystemExit(f"未知命令: {cmd}")

    payload.update({k: v for k, v in (
        ("printer", printer), ("copies", copies), ("duplex", duplex), ("color_mode", color)
    ) if v})
    status, data = call("/api/print" if cmd != "batch" else "/api/print/batch", payload,
                        extra_headers=headers)
    show(status, data)
    if "job_id" in data:
        print(f"\n查询状态: PRINT_SERVER_URL={URL} python client.py job {data['job_id']}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"错误: {exc}", file=sys.stderr)
        sys.exit(1)
