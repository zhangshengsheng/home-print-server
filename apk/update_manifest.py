#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""根据 android/app/build.gradle 与 apk/CHANGELOG.md 生成 apk/manifest.json。

由 GitHub Actions 在 APK 构建完成后调用，也可在本地手动执行：
    python apk/update_manifest.py
"""
import hashlib
import json
import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APK_DIR = ROOT / "apk"
APK_FILE = APK_DIR / "home-print.apk"
MANIFEST = APK_DIR / "manifest.json"
GRADLE = ROOT / "android" / "app" / "build.gradle"
CHANGELOG = APK_DIR / "CHANGELOG.md"


def main():
    if not APK_FILE.is_file():
        raise SystemExit("找不到 apk/home-print.apk")

    gradle_text = GRADLE.read_text(encoding="utf-8")
    m_code = re.search(r"versionCode\s+(\d+)", gradle_text)
    m_name = re.search(r"versionName\s+['\"]([^'\"]+)", gradle_text)
    if not m_code or not m_name:
        raise SystemExit("无法从 build.gradle 读取 versionCode / versionName")
    version_code = int(m_code.group(1))
    version_name = m_name.group(1)

    changelog = ""
    if CHANGELOG.is_file():
        text = CHANGELOG.read_text(encoding="utf-8")
        pattern = r"##\s*v?" + re.escape(version_name) + r"\b[^\n]*\n+(.*?)(?=\n##\s|\Z)"
        m = re.search(pattern, text, re.S)
        if m:
            changelog = m.group(1).strip()

    old = {}
    if MANIFEST.is_file():
        try:
            old = json.loads(MANIFEST.read_text(encoding="utf-8"))
        except ValueError:
            old = {}

    data = APK_FILE.read_bytes()
    manifest = {
        "version_code": version_code,
        "version_name": version_name,
        "changelog": changelog or str(old.get("changelog", "")),
        "apk_file": "home-print.apk",
        "published_at": date.today().isoformat(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }
    MANIFEST.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"manifest 已更新：v{version_name} ({version_code}), {len(data)} bytes")


if __name__ == "__main__":
    main()
