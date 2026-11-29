#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据备份与恢复（V1.4 F-55）。

备份范围（全部落在 data/ 持久化卷内）：
  jobs.sqlite   任务/事件/回调/墨水采样（在线 backup API 快照，不锁库）
  archive.sqlite 备份登记库（同上）
  settings.json 设置中心

输出 data/backups/db/<YYYY-MM-DD_HHMMSS>/，附 MANIFEST.json（文件名+sha256+大小）。
恢复流程见 docs/需求与设计_V1.4.md §8：停容器 → 用备份副本替换 data/db/ 与 settings.json
→ 启容器 → GET /api/system/status 与 /api/files 验证。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

import config

_LOCK = threading.Lock()
_last_backup_at = ""       # 本进程内最近一次备份时间（ISO）
_last_backup_result = ""   # ok / failed
_last_backup_dir = ""

_BACKUP_ROOT = config.BACKUPS_DIR / "db"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot_sqlite(src: Path, dst: Path) -> None:
    """SQLite 在线一致性备份：backup API 在页面级复制，不阻塞业务连接。"""
    if not src.exists():
        return
    src_conn = sqlite3.connect(str(src), timeout=30)
    try:
        dst_conn = sqlite3.connect(str(dst))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def backup_now() -> dict:
    """立即执行一次备份，返回备份报告；失败不影响业务。"""
    global _last_backup_at, _last_backup_result, _last_backup_dir
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    target = _BACKUP_ROOT / stamp
    try:
        with _LOCK:
            target.mkdir(parents=True, exist_ok=True)
            files: list[dict] = []
            # SQLite 在线快照（backup API，页面级复制，不阻塞业务连接）
            for db in (config.DB_PATH, config.DB_DIR / "archive.sqlite"):
                try:
                    _snapshot_sqlite(db, target / db.name)
                    p = target / db.name
                    files.append({"name": db.name, "size": p.stat().st_size,
                                  "sha256": _sha256(p)})
                except Exception as exc:
                    files.append({"name": db.name, "size": None, "sha256": None,
                                  "error": str(exc)[:200]})
            settings_file = config.BASE_DIR / "settings.json"
            if settings_file.exists():
                shutil.copy2(settings_file, target / settings_file.name)
                p = target / settings_file.name
                files.append({"name": settings_file.name, "size": p.stat().st_size,
                              "sha256": _sha256(p)})
            manifest = {
                "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "version": config.VERSION,
                "files": files,
            }
            (target / "MANIFEST.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            _last_backup_at = manifest["created_at"]
            _last_backup_result = "ok"
            _last_backup_dir = str(target)
            cleanup_old()
            return {"ok": True, "dir": str(target), "files": files,
                    "created_at": manifest["created_at"]}
    except Exception as exc:
        _last_backup_at = datetime.now().astimezone().isoformat(timespec="seconds")
        _last_backup_result = "failed"
        _last_backup_dir = str(target)
        print(f"[BACKUP] 备份失败: {exc}", flush=True)
        return {"ok": False, "dir": str(target), "error": str(exc)[:300]}


def auto_backup_if_due() -> dict | None:
    """worker 清理循环调用：距上次成功备份超过 BACKUP_INTERVAL_HOURS 才执行。"""
    if not config.BACKUP_ENABLED:
        return None
    if _last_backup_result == "ok" and _last_backup_at:
        try:
            last = datetime.fromisoformat(_last_backup_at)
            if datetime.now().astimezone() - last < timedelta(hours=config.BACKUP_INTERVAL_HOURS):
                return None
        except ValueError:
            pass
    else:
        # 进程刚启动：若今天已有备份目录则视为已备份
        today = datetime.now().strftime("%Y-%m-%d")
        if _BACKUP_ROOT.exists() and any(d.name.startswith(today) for d in _BACKUP_ROOT.iterdir()):
            return None
    result = backup_now()
    if result.get("ok"):
        print(f"[BACKUP] 自动备份完成: {result['dir']}", flush=True)
    return result


def cleanup_old(keep_days: int | None = None) -> int:
    keep = keep_days if keep_days is not None else config.BACKUP_KEEP_DAYS
    if keep <= 0 or not _BACKUP_ROOT.exists():
        return 0
    cutoff = (datetime.now() - timedelta(days=keep)).strftime("%Y-%m-%d")
    removed = 0
    for d in sorted(_BACKUP_ROOT.iterdir()):
        if d.is_dir() and d.name[:10] < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
    return removed


def verify(dir_name: str = "") -> dict:
    """按 MANIFEST 校验备份完整性；dir_name 为空时校验最近一次。"""
    root = _BACKUP_ROOT
    if not root.exists():
        return {"ok": False, "error": "没有备份"}
    target = root / dir_name if dir_name else (root / max((d.name for d in root.iterdir()), default=""))
    manifest_file = target / "MANIFEST.json"
    if not target.exists() or not manifest_file.exists():
        return {"ok": False, "error": "备份目录或清单不存在", "dir": str(target)}
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except ValueError as exc:
        return {"ok": False, "error": f"清单损坏: {exc}", "dir": str(target)}
    files = []
    ok = True
    for f in manifest.get("files", []):
        p = target / f.get("name", "")
        entry = {"name": f.get("name"), "expected_sha256": f.get("sha256")}
        if not p.is_file():
            entry["status"] = "missing"
            ok = False
        else:
            actual = _sha256(p)
            entry["actual_sha256"] = actual
            entry["status"] = "ok" if actual == f.get("sha256") else "mismatch"
            if actual != f.get("sha256"):
                ok = False
        files.append(entry)
    return {"ok": ok, "dir": str(target), "created_at": manifest.get("created_at"),
            "files": files}


def status() -> dict:
    dirs = sorted(d.name for d in _BACKUP_ROOT.iterdir()) if _BACKUP_ROOT.exists() else []
    return {
        "enabled": config.BACKUP_ENABLED,
        "interval_hours": config.BACKUP_INTERVAL_HOURS,
        "keep_days": config.BACKUP_KEEP_DAYS,
        "root": str(_BACKUP_ROOT),
        "backups": dirs[-30:],
        "last_backup_at": _last_backup_at,
        "last_result": _last_backup_result,
        "last_dir": _last_backup_dir,
    }
