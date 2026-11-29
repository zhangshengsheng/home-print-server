"""打印文件备份仓库。

背景：上传目录只保留 24 小时（UPLOAD_RETENTION_HOURS），任务重试/排查都需要原件，
所以提交打印时把文件副本落到 backups/YYYY-MM/ 并登记元数据，默认保留一年。

设计要点：
1. 独立 SQLite（archive.sqlite），不复用任务库，避免清理任务时互相牵连；
2. 按年月分目录，单目录文件过多时浏览器/文件管理器也不至于卡死；
3. 删除同时删库与文件，且只允许删除仓库内的路径，防止路径穿越；
4. 文件被外部删除时列表标 missing，不抛错。
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import config
import security
import settings

_DB_PATH = config.DB_DIR / "archive.sqlite"
_LOCK = threading.RLock()


def _now() -> datetime:
    return datetime.now().astimezone()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_DB_PATH), timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    with _LOCK, _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS archives (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                size INTEGER NOT NULL,
                sha256 TEXT,
                job_id TEXT,
                file_type TEXT,
                pages INTEGER,
                printer TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_archives_created ON archives(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_archives_job ON archives(job_id);
            """
        )
        _migrate_relative_paths(conn)


def _migrate_relative_paths(conn: sqlite3.Connection) -> None:
    """V1.4：存量记录的 stored_path 是绝对路径，迁移/换卷后会全部 missing。
    统一改为相对 BACKUPS_DIR 的路径；_row_to_dict 解析时再拼回。"""
    root = str(config.BACKUPS_DIR)
    rows = conn.execute(
        "SELECT id, stored_path FROM archives WHERE stored_path LIKE ?", (root + "%",)
    ).fetchall()
    changed = 0
    for row in rows:
        rel = Path(row["stored_path"]).relative_to(root).as_posix()
        conn.execute("UPDATE archives SET stored_path=? WHERE id=?", (rel, row["id"]))
        changed += 1
    if changed:
        print(f"[ARCHIVE] 已迁移 {changed} 条备份记录为相对路径", flush=True)


def _resolve(stored_path: str) -> Path:
    p = Path(stored_path)
    return p if p.is_absolute() else config.BACKUPS_DIR / p


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def save(src: Path, *, filename: str = "", job_id: str | None = None,
         file_type: str = "file", pages: int | None = None, printer: str = "") -> dict | None:
    """把已落盘的上传文件复制一份进仓库；返回登记记录，失败返回 None（不影响打印）。"""
    try:
        if not settings.get("files", "archive_enabled", True):
            return None
        src = Path(src)
        if not src.is_file():
            return None
        created = _now()
        month = created.strftime("%Y-%m")
        target_dir = config.BACKUPS_DIR / month
        target_dir.mkdir(parents=True, exist_ok=True)

        display = security.sanitize_filename(filename or src.name, "print.bin")
        stored = target_dir / f"{created.strftime('%d%H%M%S')}_{uuid.uuid4().hex[:6]}_{display}"
        shutil.copy2(src, stored)

        record = {
            "id": uuid.uuid4().hex[:12],
            "created_at": created.isoformat(timespec="seconds"),
            "filename": display,
            "stored_path": stored.relative_to(config.BACKUPS_DIR).as_posix(),
            "size": stored.stat().st_size,
            "sha256": _sha256(stored),
            "job_id": job_id,
            "file_type": file_type,
            "pages": pages,
            "printer": printer,
        }
        with _LOCK, _connect() as conn:
            conn.execute(
                "INSERT INTO archives (id, created_at, filename, stored_path, size, sha256, job_id, file_type, pages, printer)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (record["id"], record["created_at"], record["filename"], record["stored_path"],
                 record["size"], record["sha256"], record["job_id"], record["file_type"],
                 record["pages"], record["printer"]),
            )
        return record
    except Exception as exc:  # 备份失败绝不能阻断打印
        print(f"[ARCHIVE] 备份失败 {filename}: {exc}", flush=True)
        return None


def attach_job(archive_id: str | None, job_id: str) -> None:
    if not archive_id:
        return
    try:
        with _LOCK, _connect() as conn:
            conn.execute("UPDATE archives SET job_id=? WHERE id=?", (job_id, archive_id))
    except Exception:
        pass


def _row_to_dict(row: sqlite3.Row) -> dict:
    item = dict(row)
    path = _resolve(item["stored_path"])
    item["exists"] = path.is_file()
    item["size_mb"] = round(item["size"] / 1048576, 2)
    return item


def list(limit: int = 50, offset: int = 0, keyword: str = "", job_id: str = "") -> dict:
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    where, args = [], []
    if keyword:
        where.append("filename LIKE ?")
        args.append(f"%{keyword}%")
    if job_id:
        where.append("job_id = ?")
        args.append(job_id)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with _LOCK, _connect() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM archives{clause}", args).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM archives{clause} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
    return {"items": [_row_to_dict(r) for r in rows], "total": total,
            "limit": limit, "offset": offset}


def get(archive_id: str) -> dict | None:
    with _LOCK, _connect() as conn:
        row = conn.execute("SELECT * FROM archives WHERE id=?", (archive_id,)).fetchone()
    return _row_to_dict(row) if row else None


def delete(archive_id: str) -> bool:
    item = get(archive_id)
    if not item:
        return False
    path = _resolve(item["stored_path"])
    # 只允许删除备份目录内的文件，避免被构造路径删掉系统文件
    try:
        if path.resolve().is_relative_to(config.BACKUPS_DIR.resolve()):
            path.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass
    with _LOCK, _connect() as conn:
        conn.execute("DELETE FROM archives WHERE id=?", (archive_id,))
    return True


def cleanup(keep_days: int) -> dict:
    """删除超过保留期的备份。keep_days <= 0 视为不清理。"""
    if keep_days <= 0:
        return {"removed": 0, "keep_days": keep_days}
    cutoff = (_now() - timedelta(days=keep_days)).isoformat(timespec="seconds")
    removed = 0
    with _LOCK, _connect() as conn:
        rows = conn.execute("SELECT id, stored_path FROM archives WHERE created_at < ?", (cutoff,)).fetchall()
        for row in rows:
            path = _resolve(row["stored_path"])
            try:
                if path.resolve().is_relative_to(config.BACKUPS_DIR.resolve()):
                    path.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
            conn.execute("DELETE FROM archives WHERE id=?", (row["id"],))
            removed += 1
    _drop_empty_dirs()
    return {"removed": removed, "keep_days": keep_days}

def _drop_empty_dirs() -> None:
    try:
        for d in sorted(config.BACKUPS_DIR.glob("*"), reverse=True):
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
    except OSError:
        pass


def stats(keep_days: int = 365) -> dict:
    with _LOCK, _connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(size),0) AS bytes, MIN(created_at) AS oldest,"
            " MAX(created_at) AS newest FROM archives"
        ).fetchone()
        today = _now().strftime("%Y-%m-%d")
        today_count = conn.execute(
            "SELECT COUNT(*) FROM archives WHERE created_at LIKE ?", (today + "%",)
        ).fetchone()[0]
    return {
        "count": row["n"],
        "total_mb": round(row["bytes"] / 1048576, 2),
        "oldest": row["oldest"],
        "newest": row["newest"],
        "today": today_count,
        "keep_days": keep_days,
        "dir": str(config.BACKUPS_DIR),
    }


# 导入即确保表结构存在，避免调用方忘记初始化
init_db()
