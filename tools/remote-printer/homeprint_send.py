#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""家庭打印服务远程客户端 —— Windows 虚拟打印机发送器。

与 RedMon（Redirected Port Monitor）配合使用：
Windows 打印队列把虚拟打印机（PostScript 驱动）的输出发给本程序的标准输入，
本程序把 PostScript 数据上传到家庭打印服务（/api/print, type=file），
由服务端 CUPS 转 PDF/打印机语言后出纸。

工作模式（按命令行参数自动选择）:
  （无参数 + 标准输入是管道）          RedMon 打印任务模式：读 stdin，上传
  （无参数 + 标准输入是终端 / 无控制台） 打开配置界面
  --config                            打开配置界面
  --test                              发送测试页（文字）
  --pending                           重发待发文件夹里的历史任务
  --status                            查询服务状态
  <文件路径>                           直接上传指定文件（.ps/.pdf/.png/.jpg...）

配置存放在 %APPDATA%\\HomePrintRemote\\config.json（两个 exe 共用）。
"""
import base64
import json
import os
import re
import socket
import ssl
import sys
import time
import traceback
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

APP_NAME = "HomePrintRemote"
PRINTER_NAME = "家庭打印机（远程）"

if os.name == "nt":
    _base = os.environ.get("APPDATA") or str(Path.home())
    CONFIG_DIR = Path(_base) / APP_NAME
else:
    CONFIG_DIR = Path.home() / ("." + APP_NAME.lower())
CONFIG_FILE = CONFIG_DIR / "config.json"
LOG_FILE = CONFIG_DIR / "printclient.log"
PENDING_DIR = CONFIG_DIR / "pending"

DEFAULT_CONFIG = {
    "server_url": "",        # 如 https://print.example.com
    "api_key": "",           # 服务端密钥（X-API-Key）
    "copies": 1,
    "color_mode": "",        # ""=打印机默认, "color", "monochrome"
    "duplex": "",            # ""=打印机默认, "none", "long_edge", "short_edge"
    "printer": "",           # 服务端队列名，留空用默认
    "verify_tls": True,      # 自签名证书时设为 False
    "timeout_seconds": 120,  # 上传超时
    "poll_seconds": 90,      # 提交后跟踪结果的最长时间
}


# ---------------- 配置与日志 ----------------

def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k in DEFAULT_CONFIG:
                if k in data and data[k] is not None:
                    cfg[k] = data[k]
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_FILE)


def is_configured(cfg: dict) -> bool:
    return bool(str(cfg.get("server_url", "")).strip() and str(cfg.get("api_key", "")).strip())


def log(msg: str) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except OSError:
        pass


def log_exc(where: str, exc: BaseException) -> None:
    log(f"{where} 异常: {exc}\n{traceback.format_exc()}")


# ---------------- HTTP ----------------

def _ssl_ctx(cfg: dict) -> ssl.SSLContext:
    if cfg.get("verify_tls") is False:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context()


def _headers(cfg: dict) -> dict:
    return {
        "Content-Type": "application/json",
        "X-API-Key": str(cfg.get("api_key", "")),
    }


def _url(cfg: dict, path: str) -> str:
    base = str(cfg.get("server_url", "")).strip().rstrip("/")
    return base + path


def api_get(cfg: dict, path: str):
    req = urllib.request.Request(_url(cfg, path), headers=_headers(cfg))
    with urllib.request.urlopen(req, timeout=min(30, int(cfg.get("timeout_seconds") or 30)),
                                context=_ssl_ctx(cfg)) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def api_post(cfg: dict, path: str, payload: dict, extra_headers: dict | None = None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = _headers(cfg)
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(_url(cfg, path), data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=int(cfg.get("timeout_seconds") or 120),
                                context=_ssl_ctx(cfg)) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def test_connection(cfg: dict) -> tuple[bool, str]:
    try:
        status, data = api_get(cfg, "/api/system/status")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False, f"HTTP {e.code}: 密钥无效或未授权"
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:120]
        except Exception:
            pass
        return False, f"HTTP {e.code}: {body}"
    except Exception as e:
        return False, f"连接失败: {e}"
    msg = f"HTTP {status}，服务状态: {data.get('status', '')}"
    try:
        _, dev = api_get(cfg, "/api/device/status")
        if dev.get("available") or dev.get("online") is not None:
            msg += f"。打印机: {dev.get('printer', '')} {dev.get('state_label') or dev.get('state') or ''}"
            ink = dev.get("ink") or {}
            if ink.get("grade"):
                msg += f"（墨量: {ink['grade']}）"
    except Exception:
        pass
    return True, msg


TERMINAL_STATES = {"completed", "failed", "cancelled", "unknown"}


def upload(cfg: dict, data: bytes, filename: str, docname: str = "") -> dict:
    """上传一份文件到 /api/print，返回 {job_id, ...}。失败抛异常。"""
    payload = {
        "type": "file",
        "content": base64.b64encode(data).decode("ascii"),
        "filename": filename,
        "job_name": (docname or Path(filename).stem or "远程打印")[:120],
    }
    if int(cfg.get("copies") or 1) != 1:
        payload["copies"] = int(cfg["copies"])
    for key in ("color_mode", "duplex", "printer"):
        v = str(cfg.get(key) or "").strip()
        if v:
            payload[key] = v
    extra = {"Idempotency-Key": uuid.uuid4().hex}
    _, resp = api_post(cfg, "/api/print", payload, extra_headers=extra)
    return resp


def poll_job(cfg: dict, job_id: str) -> dict:
    """轮询任务状态直到终态或超时。返回最后看到的任务信息。"""
    deadline = time.monotonic() + int(cfg.get("poll_seconds") or 90)
    last: dict = {}
    while True:
        try:
            _, last = api_get(cfg, f"/api/jobs/{job_id}")
            if last.get("status") in TERMINAL_STATES:
                return last
        except Exception as e:
            log(f"轮询 {job_id} 失败: {e}")
        if time.monotonic() >= deadline:
            last.setdefault("status", "poll_timeout")
            return last
        time.sleep(2)


# ---------------- 桌面气泡通知 ----------------

def notify(title: str, text: str, seconds: int = 10) -> None:
    """托盘气泡通知；任何失败都只记日志，不影响主流程。"""
    log(f"通知: {title} | {text[:200]}")
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        import tkinter as tk

        root = tk.Tk()
        root.geometry("1x1+-3000+-3000")
        root.update()

        class NID(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", ctypes.c_wchar * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", ctypes.c_wchar * 256),
                ("uTimeout", wintypes.UINT),
                ("szInfoTitle", ctypes.c_wchar * 64),
                ("dwInfoFlags", wintypes.DWORD),
            ]

        user32 = ctypes.WinDLL("user32")
        shell32 = ctypes.WinDLL("shell32")
        hwnd = user32.GetParent(root.winfo_id())
        nid = NID()
        nid.cbSize = ctypes.sizeof(NID)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = 0x1 | 0x2 | 0x10  # NIF_MESSAGE | NIF_ICON | NIF_INFO
        nid.uCallbackMessage = 0x500
        nid.hIcon = user32.LoadIconW(None, 32516)  # IDI_INFORMATION
        nid.szTip = APP_NAME
        nid.szInfo = text[:255]
        nid.szInfoTitle = title[:63]
        nid.dwInfoFlags = 0x1  # NIIF_INFO
        ok = shell32.Shell_NotifyIconW(0x0, ctypes.byref(nid))  # NIM_ADD
        if ok:
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                root.update()
                time.sleep(0.1)
            shell32.Shell_NotifyIconW(0x2, ctypes.byref(nid))  # NIM_DELETE
        root.destroy()
    except Exception as e:
        log(f"气泡通知失败: {e}")


# ---------------- 打印任务模式（RedMon 调用） ----------------

_SAFE_STEM = re.compile(r'[\\/:*?"<>|\r\n\t]+')

def _safe_stem(name: str, default: str = "print") -> str:
    name = _SAFE_STEM.sub("_", name or "").strip(" ._")
    return (name or default)[:100]


def save_pending(data: bytes, stem: str) -> Path:
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    path = PENDING_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{_safe_stem(stem)}.ps"
    path.write_bytes(data)
    return path


def pending_count() -> int:
    try:
        return sum(1 for p in PENDING_DIR.iterdir() if p.is_file())
    except OSError:
        return 0


def stdin_job_mode() -> int:
    data = sys.stdin.buffer.read()
    log(f"收到打印数据 {len(data)} 字节 (docname={os.environ.get('REDMON_DOCNAME','')})")
    if not data:
        return 0

    docname = os.environ.get("REDMON_DOCNAME") or os.environ.get("REDMON_BASENAME") or ""
    stem = _safe_stem(docname, "print")
    filename = f"{stem}.ps"

    cfg = load_config()
    if not is_configured(cfg):
        path = save_pending(data, stem)
        notify("家庭打印机：未完成配置",
               "请运行「打印配置」填写服务器地址与密钥，然后点「重发待发文件」。"
               f"本次打印已保存: {path.name}")
        return 0

    try:
        resp = upload(cfg, data, filename, docname=docname)
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:150]
        except Exception:
            pass
        path = save_pending(data, stem)
        log(f"上传失败 HTTP {e.code}: {body}")
        notify(f"{PRINTER_NAME}：上传失败", f"HTTP {e.code}: {body}，已保存待发: {path.name}")
        return 0
    except Exception as e:
        path = save_pending(data, stem)
        log_exc("上传", e)
        notify(f"{PRINTER_NAME}：连接失败", f"{e}，文件已保存待发: {path.name}")
        return 0

    job_id = resp.get("job_id") or ""
    log(f"已提交 job_id={job_id}")
    if not job_id:
        notify(f"{PRINTER_NAME}：已提交", "服务已接收，但未返回任务号。")
        return 0

    job = poll_job(cfg, job_id)
    state = job.get("status") or "unknown"
    if state == "completed":
        pages = job.get("page_count")
        extra = f"，{pages} 页" if isinstance(pages, int) and pages > 0 else ""
        notify(f"{PRINTER_NAME}：打印完成{extra}", f"任务 {job_id} 已完成")
    elif state == "failed":
        msg = job.get("error_message") or job.get("error_code") or "未知原因"
        notify(f"{PRINTER_NAME}：打印失败", f"任务 {job_id}: {msg}")
        save_pending(data, stem)
    else:
        notify(f"{PRINTER_NAME}：结果待确认", f"任务 {job_id} 状态 {state}，可在 Web 页面查看")
    return 0


# ---------------- 命令行模式 ----------------

def _print_result(ok: bool, message: str) -> None:
    print(json.dumps({"ok": ok, "message": message}, ensure_ascii=False))


def send_path_mode(path_str: str) -> int:
    path = Path(path_str)
    if not path.is_file():
        _print_result(False, f"文件不存在: {path}")
        return 2
    cfg = load_config()
    if not is_configured(cfg):
        _print_result(False, "尚未配置，请先运行: homeprint-config.exe --config")
        return 2
    data = path.read_bytes()
    try:
        resp = upload(cfg, data, path.name)
    except Exception as e:
        detail = ""
        if isinstance(e, urllib.error.HTTPError):
            try:
                detail = e.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
        _print_result(False, f"上传失败: {e} {detail}")
        return 1
    job_id = resp.get("job_id") or ""
    print(json.dumps({"ok": True, "job_id": job_id}, ensure_ascii=False))
    if job_id:
        job = poll_job(cfg, job_id)
        print(json.dumps(job, ensure_ascii=False, default=str)[:500])
    return 0


def test_page_mode() -> int:
    cfg = load_config()
    if not is_configured(cfg):
        _print_result(False, "尚未配置")
        return 2
    content = (
        "==== 家庭打印服务测试页 ====\n"
        f"时间: {datetime.now():%Y-%m-%d %H:%M:%S}\n"
        f"电脑: {socket.gethostname()}\n"
        "如果你看到这页，说明远程打印机配置成功。\n"
    )
    payload = {"type": "text", "content": content, "encoding": "raw",
               "job_name": "远程打印机测试页"}
    try:
        _, resp = api_post(cfg, "/api/print", payload,
                           extra_headers={"Idempotency-Key": uuid.uuid4().hex})
    except Exception as e:
        _print_result(False, f"发送失败: {e}")
        return 1
    job_id = resp.get("job_id") or ""
    _print_result(True, f"测试页已提交 job_id={job_id}")
    return 0


def pending_mode() -> int:
    cfg = load_config()
    if not is_configured(cfg):
        _print_result(False, "尚未配置")
        return 2
    if not PENDING_DIR.is_dir():
        _print_result(True, "没有待发文件")
        return 0
    files = sorted(p for p in PENDING_DIR.iterdir() if p.is_file())
    if not files:
        _print_result(True, "没有待发文件")
        return 0
    sent, failed = 0, 0
    for p in files:
        try:
            resp = upload(cfg, p.read_bytes(), p.name)
            job_id = resp.get("job_id") or ""
            job = poll_job(cfg, job_id) if job_id else {"status": "submitted"}
            if job.get("status") == "completed":
                p.unlink(missing_ok=True)
                sent += 1
            else:
                failed += 1
                log(f"待发 {p.name} 状态 {job.get('status')}")
        except Exception as e:
            failed += 1
            log(f"待发 {p.name} 失败: {e}")
    _print_result(True, f"重发完成: 成功 {sent}，未完成 {failed}（保留在待发文件夹）")
    return 0


def status_mode() -> int:
    cfg = load_config()
    if not is_configured(cfg):
        _print_result(False, "尚未配置")
        return 2
    ok, msg = test_connection(cfg)
    _print_result(ok, msg)
    return 0 if ok else 1


# ---------------- 配置界面 ----------------

def gui_mode() -> int:
    import threading
    import tkinter as tk
    from tkinter import ttk, messagebox

    cfg = load_config()

    root = tk.Tk()
    root.title(f"{PRINTER_NAME} - 配置")
    root.resizable(False, False)

    frm = ttk.Frame(root, padding=16)
    frm.grid(row=0, column=0, sticky="nsew")

    row = 0
    ttk.Label(frm, text="服务器地址:").grid(row=row, column=0, sticky="e", pady=3)
    var_url = tk.StringVar(value=str(cfg.get("server_url", "")))
    ttk.Entry(frm, textvariable=var_url, width=42).grid(row=row, column=1, columnspan=2,
                                                        sticky="we", pady=3, padx=(6, 0))

    row += 1
    ttk.Label(frm, text="API 密钥:").grid(row=row, column=0, sticky="e", pady=3)
    var_key = tk.StringVar(value=str(cfg.get("api_key", "")))
    ttk.Entry(frm, textvariable=var_key, width=42, show="*").grid(row=row, column=1,
                                                                  columnspan=2, sticky="we",
                                                                  pady=3, padx=(6, 0))

    row += 1
    ttk.Label(frm, text="打印份数:").grid(row=row, column=0, sticky="e", pady=3)
    var_copies = tk.StringVar(value=str(int(cfg.get("copies") or 1)))
    ttk.Spinbox(frm, textvariable=var_copies, from_=1, to=99, width=6).grid(
        row=row, column=1, sticky="w", pady=3, padx=(6, 0))

    row += 1
    ttk.Label(frm, text="色彩:").grid(row=row, column=0, sticky="e", pady=3)
    var_color = tk.StringVar(value=str(cfg.get("color_mode") or ""))
    ttk.Combobox(frm, textvariable=var_color, width=12, state="readonly",
                 values=["", "color", "monochrome"]).grid(row=row, column=1, sticky="w",
                                                          pady=3, padx=(6, 0))

    row += 1
    ttk.Label(frm, text="双面:").grid(row=row, column=0, sticky="e", pady=3)
    var_duplex = tk.StringVar(value=str(cfg.get("duplex") or ""))
    ttk.Combobox(frm, textvariable=var_duplex, width=12, state="readonly",
                 values=["", "none", "long_edge", "short_edge"]).grid(row=row, column=1,
                                                                      sticky="w", pady=3,
                                                                      padx=(6, 0))

    row += 1
    ttk.Label(frm, text="服务端队列:").grid(row=row, column=0, sticky="e", pady=3)
    var_printer = tk.StringVar(value=str(cfg.get("printer", "")))
    ttk.Entry(frm, textvariable=var_printer, width=16).grid(row=row, column=1, sticky="w",
                                                            pady=3, padx=(6, 0))
    ttk.Label(frm, text="留空=默认").grid(row=row, column=2, sticky="w", padx=6)

    row += 1
    var_tls = tk.BooleanVar(value=cfg.get("verify_tls") is False)
    ttk.Checkbutton(frm, text="忽略 HTTPS 证书校验（自签名证书时勾选）",
                    variable=var_tls).grid(row=row, column=0, columnspan=3, sticky="w", pady=3)

    row += 1
    result_var = tk.StringVar(value="")
    lbl_result = ttk.Label(frm, textvariable=result_var, wraplength=380, foreground="#555")
    lbl_result.grid(row=row, column=0, columnspan=3, sticky="we", pady=(8, 4))

    row += 1
    btns = ttk.Frame(frm)
    btns.grid(row=row, column=0, columnspan=3, pady=(6, 0))

    def collect() -> dict:
        c = dict(cfg)
        c["server_url"] = var_url.get().strip()
        c["api_key"] = var_key.get().strip()
        try:
            c["copies"] = max(1, min(99, int(var_copies.get() or 1)))
        except ValueError:
            c["copies"] = 1
        c["color_mode"] = var_color.get()
        c["duplex"] = var_duplex.get()
        c["printer"] = var_printer.get().strip()
        c["verify_tls"] = not var_tls.get()
        return c

    busy = {"flag": False}

    def run_task(label: str, fn, after_done):
        if busy["flag"]:
            return
        busy["flag"] = True
        result_var.set(label + "…")
        for b in (btn_test, btn_save, btn_page, btn_pending):
            b.state(["disabled"])

        def worker():
            try:
                out = fn()
                err = None
            except Exception as e:
                out, err = None, e
            def done():
                busy["flag"] = False
                for b in (btn_test, btn_save, btn_page, btn_pending):
                    b.state(["!disabled"])
                if err is not None:
                    result_var.set(f"出错: {err}")
                else:
                    after_done(out)
            root.after(0, done)

        threading.Thread(target=worker, daemon=True).start()

    def do_test():
        run_task("测试连接", lambda: test_connection(collect()),
                 lambda r: result_var.set(("✔ " if r[0] else "✘ ") + r[1]))

    def do_save():
        run_task("保存", lambda: (save_config(collect()), "已保存配置"),
                 lambda _: result_var.set("✔ 已保存配置"))

    def do_page():
        def task():
            save_config(collect())
            test_page_mode()
            return None
        run_task("发送测试页", task,
                 lambda _: result_var.set("✔ 测试页已提交，请看打印结果与任务页面"))

    def do_pending():
        run_task("重发待发文件", pending_mode,
                 lambda r: result_var.set(r[1] if r else ""))

    btn_test = ttk.Button(btns, text="测试连接", command=do_test)
    btn_save = ttk.Button(btns, text="保存", command=do_save)
    btn_page = ttk.Button(btns, text="发送测试页", command=do_page)
    btn_pending = ttk.Button(btns, text="重发待发文件", command=do_pending)
    n = pending_count()
    if n:
        btn_pending.config(text=f"重发待发文件({n})")
    btn_test.grid(row=0, column=0, padx=4)
    btn_save.grid(row=0, column=1, padx=4)
    btn_page.grid(row=0, column=2, padx=4)
    btn_pending.grid(row=0, column=3, padx=4)

    row += 1
    ttk.Label(frm, text="使用方法：在任意软件的打印对话框中选择打印机"
                        f"「{PRINTER_NAME}」即可发到家里打印。",
              wraplength=380, foreground="#777").grid(row=row, column=0, columnspan=3,
                                                      sticky="w", pady=(10, 0))

    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()
    return 0


# ---------------- 入口 ----------------

def main(argv: list[str]) -> int:
    args = [a for a in argv if a.strip()]
    if args and args[0] in ("--config", "-c", "config"):
        return gui_mode()
    if args and args[0] in ("--test", "test"):
        return test_page_mode()
    if args and args[0] in ("--pending", "pending"):
        return pending_mode()
    if args and args[0] in ("--status", "status"):
        return status_mode()
    if args and args[0] in ("--help", "-h", "help"):
        print(__doc__)
        return 0
    if args:
        return send_path_mode(args[0])

    # 无参数：标准输入是管道 → RedMon 打印任务；否则打开配置界面
    try:
        interactive = sys.stdin is None or sys.stdin.isatty()
    except Exception:
        interactive = True
    if interactive:
        return gui_mode()
    return stdin_job_mode()


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except SystemExit:
        raise
    except Exception as exc:
        log_exc("main", exc)
        try:
            notify(f"{PRINTER_NAME}：出错", str(exc)[:200])
        except Exception:
            pass
        sys.exit(1)
