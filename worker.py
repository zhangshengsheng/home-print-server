#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台任务调度器（V1.2 §5）：FIFO、单并发、状态机、取消、回调与清理。"""
import json
import shutil
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import archive
import backup
import config
import preview
import printer
import security
import settings
from errors import ApiError
from store import JobStore, TERMINAL_STATES

log = lambda msg: print(f"[WORKER] {msg}", flush=True)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "重定向已被禁止", headers, fp)


class WorkerManager:
    def __init__(self, store: JobStore):
        self.store = store
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.callback_opener = urllib.request.build_opener(_NoRedirect)

    def start(self):
        n = max(1, config.MAX_CONCURRENT_PRINTS)
        for i in range(n):
            t = threading.Thread(target=self._loop, name=f"print-worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        t = threading.Thread(target=self._cleanup_loop, name="cleanup", daemon=True)
        t.start()
        self._threads.append(t)
        log(f"启动 {n} 个打印执行线程（FIFO 串行）")

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                job = self.store.claim_next()
                if not job:
                    self._stop.wait(0.5)
                    continue
                self._execute(job)
            except Exception as e:
                log(f"调度循环异常: {e}")
                self._stop.wait(1)

    def _execute(self, job: dict):
        jid = job["job_id"]
        try:
            type_ = job["type"]
            if type_ in ("print", "batch"):
                # batch 在提交时已合并为单个 PDF，执行路径与 print 相同
                self._execute_print(job)
            elif type_ == "scan":
                # V1.2：扫描能力未实测前不得宣称支持，也不伪造扫描结果
                self.store.set_status(
                    jid, "failed", stage="scan", source="system",
                    error_code="scan_not_verified",
                    error_message="扫描后端尚未在实机验证，任务未执行；请先完成能力探测",
                    force=True,
                )
            else:
                self.store.set_status(
                    jid, "failed", stage="dispatch", source="system",
                    error_code="unsupported_task_type",
                    error_message=f"未知任务类型: {type_}", force=True,
                )
        except Exception as e:
            self.store.set_status(
                jid, "failed", stage="error", source="system",
                error_code="internal_error", error_message=str(e)[:500], force=True,
            )
            log(f"任务 {jid} 失败: {e}")
        finally:
            self._deliver_callback_if_needed(jid)

    def _cancelled(self, jid: str) -> bool:
        row = self.store.get_job(jid)
        return bool(row and row.get("cancel_requested"))

    # ---------------- F-47：重启恢复对照 CUPS ----------------
    def recover_with_cups(self) -> dict:
        """重启后复核 submitted/printing/cancel_requested 任务：
        - CUPS 报已完成 → confirmed_completed（不再误标 unknown）
        - CUPS 报仍活动中 → 保持状态并恢复轮询跟踪（不重新打印）
        - 无后端任务号 / 查询失败 / 查不到 → unknown（待人工确认）
        """
        report = {"confirmed_completed": 0, "resumed_tracking": 0, "unknown": 0}
        self._tracking: list[tuple[str, str]] = []
        for c in self.store.recovery_candidates():
            jid = c["job_id"]
            bid = c.get("backend_job_id") or ""
            pname = c.get("printer") or config.PRINTER_NAME
            state = ""
            if bid and not config.DRY_RUN:
                try:
                    state = printer.check_backend_state(pname, bid)
                except Exception as e:
                    log(f"恢复复核 {jid} 查询 CUPS 失败: {e}")
                    state = ""
            if state == "completed":
                self.store.set_status(jid, "completed", stage="recover", source="cups",
                                      error_message="重启恢复：CUPS 确认任务已完成", force=True)
                report["confirmed_completed"] += 1
            elif state in ("submitted", "printing"):
                self.store.add_event(jid, "recover", f"重启恢复：CUPS 报告任务仍在 {state}，继续跟踪")
                self._tracking.append((jid, bid))
                report["resumed_tracking"] += 1
            else:
                self.store.set_status(jid, "unknown", stage="recover", source="startup",
                                      error_code="recovery_unknown",
                                      error_message="服务重启导致打印结果无法确认，不自动重打；"
                                                    "可通过 POST /api/jobs/{id}/confirm 人工修订",
                                      force=True)
                report["unknown"] += 1
        if self._tracking:
            t = threading.Thread(target=self._tracking_loop, name="recovery-tracking", daemon=True)
            t.start()
            self._threads.append(t)
        if any(report.values()):
            log(f"重启恢复复核: {report}")
        return report

    def _tracking_loop(self):
        """恢复跟踪：轮询 CUPS 直到任务终结或超出预算，不重新提交打印。"""
        deadline = time.monotonic() + config.PRINT_TIMEOUT_SECONDS
        while not self._stop.is_set() and time.monotonic() < deadline and self._tracking:
            for jid, bid in list(self._tracking):
                job = self.store.get_job(jid)
                if not job or job["status"] in TERMINAL_STATES:
                    self._tracking.remove((jid, bid))
                    continue
                try:
                    state = printer.check_backend_state(job.get("printer") or config.PRINTER_NAME, bid)
                except Exception:
                    continue
                if state == "completed":
                    self.store.set_status(jid, "completed", stage="printing", source="cups", force=True)
                    self._tracking.remove((jid, bid))
                elif state == "printing":
                    self.store.set_status(jid, "printing", stage="printing", source="cups")
                elif state == "unknown":
                    self.store.set_status(jid, "unknown", stage="verify", source="cups",
                                          error_code="backend_state_unknown",
                                          error_message="后端任务已不在活动队列，无法确认实际出纸结果",
                                          force=True)
                    self._tracking.remove((jid, bid))
            self._stop.wait(2)

    def _execute_print(self, job: dict):
        jid = job["job_id"]
        params = json.loads(job.get("params_json") or "{}")
        printer_name = job.get("printer") or config.PRINTER_NAME

        if self._cancelled(jid):
            self.store.set_status(jid, "cancelled", stage="cancel", source="worker", force=True)
            return

        path = job.get("file_path") or ""
        if not path or not Path(path).exists():
            self.store.set_status(
                jid, "failed", stage="preparing", source="worker",
                error_code="file_missing", error_message="待打印文件不存在或已被清理", force=True,
            )
            return

        allow_fallback = bool(params.get("allow_fallback", False))
        # 提交给 CUPS
        try:
            result = printer.print_file(path, printer_name, int(job.get("copies") or 1), params,
                                        allow_fallback=allow_fallback)
        except ApiError as e:
            # 提交阶段失败：把 CUPS 的原始报错完整落到任务上，任务详情与日志都能直接看到
            details = e.details if isinstance(e.details, dict) else {}
            detail = str(details.get("detail") or "").strip()
            self.store.add_event(jid, "submit_failed",
                                 (detail or e.message)[:2000])
            self.store.set_status(
                jid, "failed", stage="submit", source="cups",
                error_code="print_backend_rejected",
                error_message=(e.message or "打印队列拒绝任务")[:1000],
                force=True,
            )
            log(f"任务 {jid} 提交失败: {e.message} | 详情: {detail[:300]}")
            return
        backend_id = result["backend_job_id"]

        if self._cancelled(jid):
            printer.cancel_backend_job(printer_name, backend_id)
            self.store.set_status(jid, "cancelled", stage="cancel", source="worker", force=True)
            return

        self.store.set_status(
            jid, "submitted", stage="submitted", source="cups",
            backend_job_id=backend_id,
        )
        self.store.add_event(jid, "submitted", "; ".join(result.get("options", [])) or "已提交给 CUPS")

        # 轮询后端状态；无法确认时转 unknown，不自动重打
        deadline = time.monotonic() + config.PRINT_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self._cancelled(jid):
                ok = printer.cancel_backend_job(printer_name, backend_id)
                self.store.set_status(
                    jid, "cancelled", stage="cancel", source="cups",
                    error_message="" if ok else "已请求取消，但无法确认设备是否停止出纸",
                    force=True,
                )
                return
            state = printer.check_backend_state(printer_name, backend_id)
            if state == "completed":
                self.store.set_status(jid, "completed", stage="printing", source="cups", force=True)
                return
            if state == "printing":
                self.store.set_status(jid, "printing", stage="printing", source="cups")
            if state == "unknown":
                self.store.add_event(
                    jid, "verify_failed",
                    f"CUPS 中查不到后端任务 {backend_id}（既不在活动队列也不在完成列表）；"
                    "可能打印队列被清空或任务被后端中止，无法确认实际出纸结果")
                self.store.set_status(
                    jid, "unknown", stage="verify", source="cups",
                    error_code="backend_state_unknown",
                    error_message=f"后端任务 {backend_id} 已不在活动队列，无法确认实际出纸结果；"
                                  "确认未出纸后可直接重试",
                    force=True,
                )
                return
            self._stop.wait(2)

        self.store.set_status(
            jid, "unknown", stage="timeout", source="worker",
            error_code="backend_timeout", error_message="等待后端状态超时", force=True,
        )

    def _deliver_callback_if_needed(self, jid: str):
        job = self.store.get_job(jid)
        if not job or not job.get("callback_url"):
            return
        url = job["callback_url"]
        body = json.dumps({
            "job_id": jid,
            "status": job["status"],
            "error_code": job.get("error_code"),
            "client_reference": job.get("client_reference"),
            "timestamp": job.get("updated_at"),
        }, ensure_ascii=False).encode("utf-8")
        timestamp = str(int(time.time()))
        signature = security.sign_callback(body + timestamp.encode("ascii"))
        for attempt in range(1, config.CALLBACK_MAX_RETRIES + 1):
            try:
                req = urllib.request.Request(url, data=body, method="POST", headers={
                    "Content-Type": "application/json",
                    "X-Print-Signature": signature,
                    "X-Print-Timestamp": timestamp,
                })
                with self.callback_opener.open(req, timeout=config.CALLBACK_TIMEOUT_SECONDS) as resp:
                    code = str(resp.status)
                    self.store.add_callback_record(jid, attempt, "delivered", code)
                    self.store.update_job(jid, callback_status="delivered")
                    return
            except urllib.error.HTTPError as e:
                self.store.add_callback_record(jid, attempt, "failed", str(e.code), str(e.reason)[:200])
            except Exception as e:
                self.store.add_callback_record(jid, attempt, "failed", "", str(e)[:200])
            if attempt < config.CALLBACK_MAX_RETRIES:
                self._stop.wait(2 ** attempt)
        self.store.update_job(jid, callback_status="failed")
        # 回调失败不改变任务终态

    def _cleanup_loop(self):
        first = True
        while not self._stop.is_set():
            if not first:
                self._stop.wait(config.CLEANUP_INTERVAL_SECONDS)
            first = False
            if self._stop.is_set():
                return
            try:
                self._cleanup_files()
                result = self.store.cleanup(config.JOB_RETENTION_DAYS)
                keep_days = settings.get("files", "keep_days", 365)
                archived = archive.cleanup(int(keep_days))
                # F-48：预览清理排除未终结任务引用的 preview_id
                expired_previews = preview.purge_expired(referenced=self.store.active_preview_ids())
                # F-55：每日一次数据库备份（用 24h 内是否已有备份判断）
                backup.auto_backup_if_due()
                log(f"清理完成: {result} 备份清理: {archived} 过期预览: {expired_previews}")
            except Exception as e:
                log(f"清理异常: {e}")

    def _cleanup_files(self):
        referenced = self.store.referenced_files()
        now = time.time()
        cleaned = 0
        for directory, ttl in (
            (config.TEMP_DIR, config.TEMP_RETENTION_HOURS * 3600),
            (config.UPLOADS_DIR, config.UPLOAD_RETENTION_HOURS * 3600),
            (config.SCANS_DIR, config.SCAN_RETENTION_DAYS * 86400 if not config.SCAN_RETENTION_FOREVER else None),
        ):
            if ttl is None:
                continue
            for p in directory.iterdir():
                if not p.is_file():
                    continue
                if str(p.resolve()) in referenced:
                    continue
                if now - p.stat().st_mtime > ttl:
                    try:
                        p.unlink()
                        cleaned += 1
                    except OSError:
                        pass
        if cleaned:
            log(f"清理过期文件 {cleaned} 个")

    def preflight(self) -> list[str]:
        """F-38 启动配置检查，返回问题列表。"""
        problems = []
        if not config.API_KEY or config.API_KEY.startswith("CHANGE_ME"):
            problems.append("API_KEY 未设置或仍为默认值")
        for d in (config.DB_DIR, config.SCANS_DIR, config.UPLOADS_DIR, config.TEMP_DIR, config.LOGS_DIR):
            if not d.exists() or not d.is_dir():
                problems.append(f"目录不可写或不存在: {d}")
        if config.PRINT_BACKEND == "cups" and not config.DRY_RUN:
            for cmd in ("lp", "lpstat", "lpoptions"):
                if shutil.which(cmd) is None:
                    problems.append(f"缺少 CUPS 命令: {cmd}")
        if not config.DRY_RUN:
            s = printer.get_device_status(refresh=True)
            if not s["online"]:
                problems.append(f"打印机不可达: {config.PRINTER_HOST}")
        return problems
