#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite 任务持久化（V1.2 F-26/F-30/F-31）：状态机、幂等、事件、重启恢复与清理。"""
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from config import DB_PATH

TERMINAL_STATES = {"completed", "failed", "cancelled", "unknown"}
ALL_STATES = {
    "queued", "preparing", "submitted", "printing", "completed",
    "failed", "cancelled", "cancel_requested", "unknown",
}

log_store = lambda msg: print(f"[STORE] {msg}", flush=True)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_iso(value: str):
    try:
        return datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None


class JobStore:
    def __init__(self, path: Path = DB_PATH):
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self):
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id            TEXT PRIMARY KEY,
                    idempotency_key   TEXT,
                    request_hash      TEXT,
                    type              TEXT NOT NULL,
                    status            TEXT NOT NULL,
                    status_source     TEXT,
                    stage             TEXT,
                    created_at        TEXT NOT NULL,
                    updated_at        TEXT NOT NULL,
                    started_at        TEXT,
                    finished_at       TEXT,
                    printer           TEXT,
                    filename          TEXT,
                    file_path         TEXT,
                    file_sha256       TEXT,
                    file_size         INTEGER,
                    file_type         TEXT,
                    copies            INTEGER,
                    params_json       TEXT,
                    client_reference  TEXT,
                    backend_job_id    TEXT,
                    error_code        TEXT,
                    error_message     TEXT,
                    callback_url      TEXT,
                    callback_status   TEXT,
                    cancel_requested  INTEGER DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_jobs_idem ON jobs(idempotency_key);
                CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
                CREATE INDEX IF NOT EXISTS idx_jobs_ref ON jobs(client_reference);

                CREATE TABLE IF NOT EXISTS events (
                    id      INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id  TEXT NOT NULL,
                    at      TEXT NOT NULL,
                    stage   TEXT,
                    status  TEXT,
                    message TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_events_job ON events(job_id);

                CREATE TABLE IF NOT EXISTS callbacks (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id        TEXT NOT NULL,
                    attempt       INTEGER NOT NULL,
                    at            TEXT NOT NULL,
                    status        TEXT,
                    response_code TEXT,
                    error         TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_callbacks_job ON callbacks(job_id);
                """
            )
            self._migrate()

    def _migrate(self):
        """V1.4 迁移：batch_id 列、batch_items 表、幂等唯一索引。全部幂等可重跑。"""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "batch_id" not in cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN batch_id TEXT")
            log_store("已迁移：jobs 增加 batch_id 列")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_batch ON jobs(batch_id)"
        )
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS batch_items (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id  TEXT NOT NULL,
                seq       INTEGER NOT NULL,
                job_id    TEXT,
                filename  TEXT NOT NULL,
                sha256    TEXT,
                size      INTEGER,
                pages     INTEGER,
                status    TEXT NOT NULL,
                error     TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_batch_items ON batch_items(batch_id, seq);
            """
        )
        try:
            self._conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_idem_unique "
                "ON jobs(idempotency_key) "
                "WHERE idempotency_key IS NOT NULL AND idempotency_key <> ''"
            )
        except sqlite3.IntegrityError:
            # 历史数据存在重复幂等键时（此前无并发校验，理论不出现），跳过索引保证服务可启动
            log_store("警告：历史数据存在重复 Idempotency-Key，唯一索引未创建，回退查询校验")
        # V1.6.12 F-58：永久封禁 IP 持久化（重启不失效，设置页可管理）
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS banned_ips ("
            " ip        TEXT PRIMARY KEY,"
            " banned_at TEXT NOT NULL,"
            " note      TEXT)"
        )
        # V1.6.12 F-59：访问 IP 记录 + 归属地缓存（免费源查询结果存库，7 天刷新）
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS seen_ips ("
            " ip        TEXT PRIMARY KEY,"
            " first_seen TEXT NOT NULL,"
            " last_seen TEXT NOT NULL,"
            " hits      INTEGER NOT NULL DEFAULT 1)"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS ip_geo ("
            " ip        TEXT PRIMARY KEY,"
            " country   TEXT, region TEXT, city TEXT, isp TEXT,"
            " lat REAL, lon REAL, source TEXT,"
            " queried_at INTEGER)"
        )

    # ---- 永久封禁 IP（F-58）----

    def add_banned_ip(self, ip: str, note: str = "") -> bool:
        """写入永久封禁；已存在时更新备注，返回是否新增。"""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO banned_ips (ip, banned_at, note) VALUES (?,?,?) "
                "ON CONFLICT(ip) DO UPDATE SET note=excluded.note",
                (ip, now_iso(), (note or "")[:200]),
            )
            return cur.rowcount > 0

    def remove_banned_ip(self, ip: str) -> bool:
        with self._lock, self._conn:
            return self._conn.execute(
                "DELETE FROM banned_ips WHERE ip=?", (ip,)
            ).rowcount > 0

    def list_banned_ips(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ip, banned_at, note FROM banned_ips ORDER BY banned_at DESC"
            ).fetchall()
        return [{"ip": r["ip"], "banned_at": r["banned_at"], "note": r["note"] or ""}
                for r in rows]

    def is_banned_ip(self, ip: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM banned_ips WHERE ip=?", (ip,)
            ).fetchone() is not None

    # ---- 访问 IP 记录与归属地（F-59）----

    def touch_seen_ip(self, ip: str) -> None:
        """记录一次访问；已存在的 IP 累计次数并刷新最近访问时间。"""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO seen_ips (ip, first_seen, last_seen, hits) VALUES (?,?,?,1) "
                "ON CONFLICT(ip) DO UPDATE SET last_seen=excluded.last_seen, hits=hits+1",
                (ip, now_iso(), now_iso()),
            )

    def list_seen_ips(self, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.ip, s.first_seen, s.last_seen, s.hits,"
                " g.country, g.region, g.city, g.isp, g.lat, g.lon, g.source, g.queried_at"
                " FROM seen_ips s LEFT JOIN ip_geo g ON g.ip = s.ip"
                " ORDER BY s.last_seen DESC LIMIT ?", (limit,),
            ).fetchall()
        return [{
            "ip": r["ip"], "first_seen": r["first_seen"], "last_seen": r["last_seen"],
            "hits": r["hits"],
            "geo": ({"country": r["country"], "region": r["region"], "city": r["city"],
                     "isp": r["isp"], "lat": r["lat"], "lon": r["lon"],
                     "source": r["source"], "queried_at": r["queried_at"]}
                    if r["source"] else None),
        } for r in rows]

    def get_geo(self, ip: str) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT country, region, city, isp, lat, lon, source, queried_at"
                " FROM ip_geo WHERE ip=?", (ip,),
            ).fetchone()
        if not r:
            return None
        return {"country": r["country"], "region": r["region"], "city": r["city"],
                "isp": r["isp"], "lat": r["lat"], "lon": r["lon"],
                "source": r["source"], "queried_at": r["queried_at"]}

    def put_geo(self, ip: str, info: dict) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO ip_geo (ip, country, region, city, isp, lat, lon, source, queried_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(ip) DO UPDATE SET country=excluded.country,"
                " region=excluded.region, city=excluded.city, isp=excluded.isp,"
                " lat=excluded.lat, lon=excluded.lon, source=excluded.source,"
                " queried_at=excluded.queried_at",
                (ip, info.get("country"), info.get("region"), info.get("city"),
                 info.get("isp"), info.get("lat"), info.get("lon"),
                 info.get("source"), info.get("queried_at", 0)),
            )

    # ---------------- 写入 ----------------
    def create_job(self, job: dict) -> None:
        cols = [
            "job_id", "idempotency_key", "request_hash", "type", "status",
            "status_source", "stage", "created_at", "updated_at", "printer",
            "filename", "file_path", "file_sha256", "file_size", "file_type",
            "copies", "params_json", "client_reference", "callback_url", "callback_status",
        ]
        values = {c: job.get(c) for c in cols}
        if values.get("status") is None:
            values["status"] = "queued"
        if values.get("stage") is None:
            values["stage"] = "queued"
        if values.get("created_at") is None:
            values["created_at"] = now_iso()
        if values.get("updated_at") is None:
            values["updated_at"] = values["created_at"]
        if isinstance(values.get("params_json"), dict):
            values["params_json"] = json.dumps(values["params_json"], ensure_ascii=False)
        with self._lock, self._conn:
            keys = list(values.keys())
            sql = f"INSERT INTO jobs ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})"
            self._conn.execute(sql, [values[k] for k in keys])
            self._conn.execute(
                "INSERT INTO events (job_id, at, stage, status, message) VALUES (?,?,?,?,?)",
                (job["job_id"], values["created_at"], "queued", "queued", "任务已登记"),
            )

    def find_idempotency(self, key: str, request_hash: str = "",
                         ttl_hours: int = 0) -> Optional[dict]:
        """按 Idempotency-Key 查重。

        - request_hash 非空时校验内容一致，不一致视为冲突（调用方负责报 409）；
        - ttl_hours > 0 时，超过有效期的旧键先解除绑定（置 NULL），允许重新创建任务；
        - request_hash 为空时仅按 key 匹配（兼容旧调用）。
        """
        with self._lock:
            if ttl_hours > 0:
                cutoff = (datetime.now().astimezone()
                          - timedelta(hours=ttl_hours)).isoformat(timespec="seconds")
                self._conn.execute(
                    "UPDATE jobs SET idempotency_key=NULL WHERE idempotency_key=? AND created_at<?",
                    (key, cutoff),
                )
                self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE idempotency_key=? ORDER BY created_at DESC LIMIT 1",
                (key,),
            ).fetchone()
            if not row:
                return None
            job = dict(row)
            if request_hash and job.get("request_hash") != request_hash:
                return {"__conflict__": True, "job": job}
            return job

    def insert_job_idempotent(self, job: dict) -> tuple[bool, Optional[dict]]:
        """带唯一索引的幂等插入；并发同键时返回 (False, 已存在任务)。"""
        try:
            self.create_job(job)
            return True, None
        except sqlite3.IntegrityError:
            existing = self.find_idempotency(job.get("idempotency_key", ""))
            return False, existing

    def find_duplicate(self, file_sha256: str, copies: int, printer: str,
                       window_minutes: int) -> Optional[dict]:
        """无幂等键时的短窗去重：同文件+份数+打印机的未失败任务视为重复提交。

        网络重试/手抖会命中；用户换参数或换文件不会命中；明确要重打时传 force_new。
        """
        if window_minutes <= 0 or not file_sha256:
            return None
        cutoff = (datetime.now().astimezone()
                  - timedelta(minutes=window_minutes)).isoformat(timespec="seconds")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE file_sha256=? AND COALESCE(copies,1)=? "
                "AND COALESCE(printer,'')=? AND created_at>=? "
                "AND status NOT IN ('failed','cancelled') "
                "ORDER BY created_at DESC LIMIT 1",
                (file_sha256, int(copies or 1), printer or "", cutoff),
            ).fetchone()
            return dict(row) if row else None

    def update_job(self, job_id: str, **fields) -> None:
        if not fields:
            return
        fields["updated_at"] = now_iso()
        with self._lock, self._conn:
            sets = ",".join(f"{k}=?" for k in fields)
            self._conn.execute(
                f"UPDATE jobs SET {sets} WHERE job_id=?",
                list(fields.values()) + [job_id],
            )

    def set_status(self, job_id: str, status: str, *, source: str = "", stage: str = "",
                   error_code: str = "", error_message: str = "", backend_job_id: str = "",
                   force: bool = False) -> bool:
        """设置状态；终态默认不可被普通轮询覆盖。返回是否实际更新。"""
        if status not in ALL_STATES:
            raise ValueError(f"未知状态: {status}")
        ts = now_iso()
        with self._lock, self._conn:
            row = self._conn.execute("SELECT status FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if not row:
                return False
            current = row["status"]
            if current in TERMINAL_STATES and not force:
                return False
            fields = {"status": status, "updated_at": ts}
            if source:
                fields["status_source"] = source
            if stage:
                fields["stage"] = stage
            if error_code:
                fields["error_code"] = error_code
            if error_message:
                fields["error_message"] = error_message
            if backend_job_id:
                fields["backend_job_id"] = backend_job_id
            if status in TERMINAL_STATES:
                fields["finished_at"] = ts
            sets = ",".join(f"{k}=?" for k in fields)
            self._conn.execute(f"UPDATE jobs SET {sets} WHERE job_id=?", list(fields.values()) + [job_id])
            self._conn.execute(
                "INSERT INTO events (job_id, at, stage, status, message) VALUES (?,?,?,?,?)",
                (job_id, ts, stage or status, status, error_message or status),
            )
            return True

    def add_event(self, job_id: str, stage: str, message: str):
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO events (job_id, at, stage, status, message) VALUES (?,?,?,?,?)",
                (job_id, now_iso(), stage, "", message),
            )

    def claim_next(self) -> Optional[dict]:
        """原子领取下一个 queued 任务（FIFO），转为 preparing。"""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT * FROM jobs WHERE status='queued' AND cancel_requested=0 "
                    "ORDER BY created_at ASC, rowid ASC LIMIT 1"
                ).fetchone()
                if not row:
                    self._conn.commit()
                    return None
                ts = now_iso()
                self._conn.execute(
                    "UPDATE jobs SET status='preparing', stage='preparing', started_at=?, updated_at=? WHERE job_id=?",
                    (ts, ts, row["job_id"]),
                )
                self._conn.execute(
                    "INSERT INTO events (job_id, at, stage, status, message) VALUES (?,?,?,?,?)",
                    (row["job_id"], ts, "preparing", "preparing", "任务开始执行"),
                )
                self._conn.commit()
                job = dict(row)
                job["status"] = "preparing"
                return job
            except Exception:
                self._conn.rollback()
                raise

    def request_cancel(self, job_id: str) -> str:
        """返回 cancelled / cancel_requested / cannot_cancel。"""
        with self._lock, self._conn:
            row = self._conn.execute("SELECT status FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if not row:
                return "job_not_found"
            status = row["status"]
            if status in TERMINAL_STATES:
                return "cannot_cancel"
            if status == "queued":
                self.set_status(job_id, "cancelled", stage="cancelled", source="api")
                return "cancelled"
            self.update_job(job_id, cancel_requested=1)
            self.set_status(job_id, "cancel_requested", stage="cancel", source="api")
            return "cancel_requested"

    def recover_on_startup(self) -> dict:
        """F-31/F-47 启动恢复：queued/preparing/非法状态就地处理；
        submitted/printing/cancel_requested 交给 worker.recover_with_cups() 对照 CUPS 后端复核。"""
        report = {"queued": 0, "preparing_failed": 0, "unknown": 0, "cancelled": 0,
                  "terminal": 0, "deferred_to_cups": 0}
        with self._lock, self._conn:
            rows = self._conn.execute("SELECT job_id, status FROM jobs").fetchall()
            for row in rows:
                jid, status = row["job_id"], row["status"]
                if status == "queued":
                    report["queued"] += 1
                elif status == "preparing":
                    self.set_status(jid, "failed", stage="recover", source="startup",
                                    error_code="recovery_incomplete",
                                    error_message="服务重启时准备阶段未完成，无法确认数据完整性", force=True)
                    report["preparing_failed"] += 1
                elif status in ("submitted", "printing", "cancel_requested"):
                    report["deferred_to_cups"] += 1
                elif status in TERMINAL_STATES:
                    report["terminal"] += 1
                else:
                    self.set_status(jid, "failed", stage="recover", source="startup",
                                    error_code="recovery_invalid_state",
                                    error_message="未知状态，恢复时标记失败", force=True)
        return report

    def recovery_candidates(self) -> list[dict]:
        """重启时需要对照 CUPS 复核的任务（submitted/printing/cancel_requested）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT job_id, status, backend_job_id, printer FROM jobs "
                "WHERE status IN ('submitted','printing','cancel_requested')"
            ).fetchall()
            return [dict(r) for r in rows]

    def confirm_unknown(self, job_id: str, decision: str, note: str = "") -> bool:
        """F-47 人工修订：仅 unknown 状态可被管理员确认为 completed / failed。"""
        if decision not in ("completed", "failed"):
            raise ValueError("decision 只能是 completed / failed")
        with self._lock, self._conn:
            row = self._conn.execute("SELECT status FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if not row or row["status"] != "unknown":
                return False
        self.set_status(job_id, decision, stage="confirm", source="admin",
                        error_message=("人工确认: " + note)[:500] if note else "人工确认",
                        force=True)
        return True

    def active_preview_ids(self) -> set:
        """F-48：未终结任务引用的 preview_id 集合（预览清理时排除）。"""
        ids = set()
        with self._lock:
            rows = self._conn.execute(
                "SELECT params_json, file_sha256 FROM jobs WHERE status NOT IN "
                "('completed','failed','cancelled')"
            ).fetchall()
        for r in rows:
            try:
                pid = (json.loads(r["params_json"] or "{}") or {}).get("preview_id")
                if pid:
                    ids.add(str(pid))
            except (ValueError, TypeError):
                continue
        return ids

    # ---------------- 批量明细（F-51）----------------
    def add_batch_items(self, batch_id: str, items: list[dict]) -> None:
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO batch_items (batch_id, seq, job_id, filename, sha256, size, pages, status, error)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                [(batch_id, it.get("seq", i), it.get("job_id"), it.get("filename", ""),
                  it.get("sha256"), it.get("size"), it.get("pages"),
                  it.get("status", "merged"), it.get("error", ""))
                 for i, it in enumerate(items)],
            )

    def get_batch_items(self, batch_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, filename, sha256, size, pages, status, error "
                "FROM batch_items WHERE batch_id=? ORDER BY seq ASC",
                (batch_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def batch_counts(self, batch_id: str) -> dict:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS n FROM batch_items WHERE batch_id=? GROUP BY status",
                (batch_id,),
            ).fetchall()
        counts = {r["status"]: r["n"] for r in rows}
        counts["total"] = sum(counts.values())
        return counts

    # ---------------- 查询 ----------------
    def get_job(self, job_id: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            return dict(row) if row else None

    def get_events(self, job_id: str, limit: int = 100) -> list:
        with self._lock:
            rows = self._conn.execute(
                "SELECT at, stage, status, message FROM events WHERE job_id=? ORDER BY id DESC LIMIT ?",
                (job_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_jobs(self, *, limit: int = 50, status: str = "", type_: str = "",
                  since: str = "", until: str = "", client_reference: str = "",
                  cursor: str = "") -> list:
        where, args = [], []
        if status:
            where.append("status=?")
            args.append(status)
        if type_:
            where.append("type=?")
            args.append(type_)
        if since:
            where.append("created_at>=?")
            args.append(since)
        if until:
            where.append("created_at<=?")
            args.append(until)
        if client_reference:
            where.append("client_reference=?")
            args.append(client_reference)
        if cursor:
            where.append("created_at<?")
            args.append(cursor)
        sql = "SELECT * FROM jobs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        args.append(max(1, min(500, limit)))
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    def count_status(self) -> dict:
        with self._lock:
            rows = self._conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status").fetchall()
            return {r["status"]: r["n"] for r in rows}

    def queued_count(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) AS n FROM jobs WHERE status='queued'").fetchone()["n"]

    def add_callback_record(self, job_id: str, attempt: int, status_value: str,
                            response_code: str = "", error: str = ""):
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO callbacks (job_id, attempt, at, status, response_code, error) VALUES (?,?,?,?,?,?)",
                (job_id, attempt, now_iso(), status_value, response_code, error[:500]),
            )

    def usage_stats(self, days: int = 30) -> dict:
        since = (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec="seconds")
        with self._lock:
            rows = self._conn.execute(
                "SELECT type, status, copies, params_json, created_at FROM jobs WHERE created_at>=?",
                (since,),
            ).fetchall()
        result = {
            "period_days": days,
            "basis": "estimated",
            "note": "页数为文档页数×份数的估算值，非设备计数器实测值",
            "tasks": 0, "submitted_pages": 0, "color_tasks": 0, "mono_tasks": 0,
        }
        for r in rows:
            if r["status"] in ("completed", "submitted", "printing", "unknown"):
                result["tasks"] += 1
                try:
                    params = json.loads(r["params_json"] or "{}")
                except (ValueError, TypeError):
                    params = {}
                pages = int(params.get("page_count") or 1)
                result["submitted_pages"] += pages * int(r["copies"] or 1)
                if params.get("color_mode") == "monochrome":
                    result["mono_tasks"] += 1
                else:
                    result["color_tasks"] += 1
        return result

    def referenced_files(self) -> set:
        with self._lock:
            rows = self._conn.execute(
                "SELECT file_path FROM jobs WHERE file_path IS NOT NULL AND file_path<>''"
            ).fetchall()
            return {r["file_path"] for r in rows}

    def cleanup(self, job_retention_days: int) -> dict:
        cutoff = (datetime.now().astimezone() - timedelta(days=job_retention_days)).isoformat(timespec="seconds")
        with self._lock, self._conn:
            n_jobs = self._conn.execute("DELETE FROM jobs WHERE created_at<?", (cutoff,)).rowcount
            n_events = self._conn.execute(
                "DELETE FROM events WHERE job_id NOT IN (SELECT job_id FROM jobs)"
            ).rowcount
            n_cbs = self._conn.execute(
                "DELETE FROM callbacks WHERE job_id NOT IN (SELECT job_id FROM jobs)"
            ).rowcount
        return {"deleted_jobs": n_jobs, "deleted_events": n_events, "deleted_callbacks": n_cbs}

    def close(self):
        with self._lock:
            self._conn.close()
