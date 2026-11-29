#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""updatecheck 单元测试：验证多源降级与失败原因归类（不联网）。"""

import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, ".")
import updatecheck  # noqa: E402

ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>x</title>
<entry><id>tag:github.com,2008:Grit::Commit/aaaaaaaabbbbbbbbccccccccddddddddeeeeeeee</id>
<title>feat: 测试提交</title><updated>2026-11-29T12:00:00Z</updated>
<link rel="alternate" type="text/html" href="https://github.com/o/r/commit/aaaaaaaabbbbbbbbccccccccddddddddeeeeeeee"/>
</entry></feed>"""

CONFIG_PY = 'VERSION = "1.6.9"\nOTHER = 1\n'

API_JSON = ('{"sha": "1111111122222222333333334444444455555555",'
            ' "html_url": "https://github.com/o/r/commit/1111",'
            ' "commit": {"message": "fix: api 提交\\n\\nbody",'
            ' "committer": {"date": "2026-11-29T10:00:00Z"}}}')


def _http_error(code, body=""):
    import io
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(body.encode()))


class UpdateCheckTest(unittest.TestCase):
    def test_atom_used_when_no_token(self):
        calls = []

        def fake_get(url, timeout, accept="text/plain, */*"):
            calls.append(url)
            return ATOM

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.check("o/r", "main")
        self.assertTrue(got["ok"])
        self.assertEqual(got["source"], "atom")
        self.assertEqual(got["sha"], "aaaaaaaabbbbbbbbccccccccddddddddeeeeeeee")
        self.assertEqual(got["message"], "feat: 测试提交")
        # 没有 token 就不该打 API
        self.assertFalse(any("api.github.com" in u for u in calls))

    def test_api_first_when_token(self):
        def fake_get(url, timeout, accept="text/plain, */*"):
            if "api.github.com" in url:
                return API_JSON
            return ATOM

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.check("o/r", "main", token="t")
        self.assertEqual(got["source"], "api")
        self.assertEqual(got["sha"], "1111111122222222333333334444444455555555")
        self.assertEqual(got["message"], "fix: api 提交")
        self.assertEqual(got["date"], "2026-11-29T10:00:00Z")

    def test_fallback_to_version_file(self):
        def fake_get(url, timeout, accept="text/plain, */*"):
            if "api.github.com" in url:
                raise updatecheck._Fail("rate_limited", "HTTP 403 配额用尽")
            if url.endswith(".atom"):
                raise updatecheck._Fail("http_403", "HTTP 403")
            return CONFIG_PY

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.check("o/r", "main", token="t")
        self.assertTrue(got["ok"])
        self.assertEqual(got["source"], "raw")
        self.assertEqual(got["version"], "1.6.9")
        self.assertEqual(got["sha"], "")
        self.assertEqual(len(got["attempts"]), 3)

    def test_jsdelivr_last_resort(self):
        def fake_get(url, timeout, accept="text/plain, */*"):
            if "jsdelivr" in url:
                return CONFIG_PY
            raise updatecheck._Fail("network", "getaddrinfo failed")

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.check("o/r", "main")
        self.assertTrue(got["ok"])
        self.assertEqual(got["source"], "jsdelivr")

    def test_rate_limited_reason_wins(self):
        def fake_get(url, timeout, accept="text/plain, */*"):
            raise _http_error(403, '{"message":"API rate limit exceeded"}')

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.check("o/r", "main", token="t")
        self.assertFalse(got["ok"])
        self.assertEqual(got["reason"], "rate_limited")

    def test_all_network_down(self):
        def fake_get(url, timeout, accept="text/plain, */*"):
            raise urllib.error.URLError("getaddrinfo failed")

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.check("o/r", "main")
        self.assertFalse(got["ok"])
        self.assertEqual(got["reason"], "network")
        self.assertEqual(len(got["attempts"]), 3)

    def test_custom_url_plain_text(self):
        def fake_get(url, timeout, accept="application/json, text/plain"):
            return "826139bf3cfcd456d76cb0e3aed695a71942d1c1\n"

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.check("o/r", "main", custom_url="http://nas.local/ver")
        self.assertTrue(got["ok"])
        self.assertEqual(got["source"], "custom")
        self.assertEqual(got["sha"], "826139bf3cfcd456d76cb0e3aed695a71942d1c1")

    def test_custom_url_json(self):
        def fake_get(url, timeout, accept="application/json, text/plain"):
            return '{"sha": "deadbeef", "version": "v1.7.0", "message": "中转"}'

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.check("o/r", "main", custom_url="http://nas.local/ver.json")
        self.assertEqual(got["sha"], "deadbeef")
        self.assertEqual(got["version"], "1.7.0")
        self.assertEqual(got["message"], "中转")

    def test_bad_custom_url_falls_through_to_atom(self):
        def fake_get(url, timeout, accept="text/plain, */*"):
            if url.startswith("http://nas.local"):
                return "garbage without version"
            return ATOM

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.check("o/r", "main", custom_url="http://nas.local/ver")
        self.assertTrue(got["ok"])
        self.assertEqual(got["source"], "atom")
        self.assertFalse(got["attempts"][0]["ok"])


APK_MANIFEST = '{"apk_file": "home-print.apk", "version_code": 16, "version_name": "1.15", ' \
               '"sha256": "%s", "size": 11}'
APK_BYTES = b"APK-PAYLOAD"


class ApkRemoteTest(unittest.TestCase):
    """apk_manifest_remote / download_apk_file：远端 APK 清单与下载校验。"""

    def test_manifest_from_raw(self):
        def fake_get(url, timeout, accept="application/json, text/plain"):
            assert "apk/manifest.json" in url
            return APK_MANIFEST % ("0" * 64,)

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.apk_manifest_remote("o/r", "main")
        self.assertTrue(got["ok"])
        self.assertEqual(got["source"], "raw")
        self.assertEqual(got["manifest"]["version_code"], 16)

    def test_manifest_falls_back_to_jsdelivr(self):
        def fake_get(url, timeout, accept="application/json, text/plain"):
            if "raw.githubusercontent" in url:
                raise updatecheck._Fail("network", "getaddrinfo failed")
            return APK_MANIFEST % ("0" * 64,)

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.apk_manifest_remote("o/r", "main")
        self.assertTrue(got["ok"])
        self.assertEqual(got["source"], "jsdelivr")

    def test_manifest_all_down(self):
        def fake_get(url, timeout, accept="application/json, text/plain"):
            raise urllib.error.URLError("getaddrinfo failed")

        with mock.patch.object(updatecheck, "_http_get", fake_get):
            got = updatecheck.apk_manifest_remote("o/r", "main")
        self.assertFalse(got["ok"])
        self.assertEqual(got["reason"], "network")

    def test_manifest_bad_repo(self):
        got = updatecheck.apk_manifest_remote("not a repo", "main")
        self.assertFalse(got["ok"])
        self.assertEqual(got["reason"], "bad_repo")

    def test_download_sha_ok_and_atomic_write(self):
        import hashlib
        import json
        import tempfile
        from pathlib import Path

        sha = hashlib.sha256(APK_BYTES).hexdigest()
        manifest = json.loads(APK_MANIFEST % (sha,))
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(updatecheck, "_http_get_bytes",
                                   lambda url, timeout, accept="application/octet-stream, */*", headers=None: APK_BYTES):
                got = updatecheck.download_apk_file(
                    "o/r", "main", manifest=manifest, dest_dir=Path(tmp))
            self.assertTrue(got["ok"])
            self.assertEqual(got["source"], "raw")
            self.assertEqual(got["sha256"], sha)
            self.assertEqual(Path(got["path"]).read_bytes(), APK_BYTES)
            # .part 临时文件不能残留
            self.assertNotIn(".part", [p.name for p in Path(tmp).iterdir()])

    def test_download_sha_mismatch_rejected(self):
        import json
        import tempfile
        from pathlib import Path

        manifest = json.loads(APK_MANIFEST % ("f" * 64,))
        with tempfile.TemporaryDirectory() as tmp:
            def fake_bytes(url, timeout, accept="application/octet-stream, */*", headers=None):
                if "jsdelivr" in url:
                    raise updatecheck._Fail("network", "getaddrinfo failed")
                return APK_BYTES

            with mock.patch.object(updatecheck, "_http_get_bytes", fake_bytes):
                got = updatecheck.download_apk_file(
                    "o/r", "main", manifest=manifest, dest_dir=Path(tmp))
            self.assertFalse(got["ok"])
            self.assertEqual(got["reason"], "sha_mismatch")
            # 校验失败绝不落盘
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_download_rejects_path_traversal(self):
        got = updatecheck.download_apk_file(
            "o/r", "main", manifest={"apk_file": "../evil.apk", "sha256": ""})
        self.assertFalse(got["ok"])
        self.assertEqual(got["reason"], "bad_name")

    def test_download_falls_back_to_jsdelivr(self):
        import hashlib
        import json
        import tempfile
        from pathlib import Path

        sha = hashlib.sha256(APK_BYTES).hexdigest()
        manifest = json.loads(APK_MANIFEST % (sha,))
        with tempfile.TemporaryDirectory() as tmp:
            def fake_bytes(url, timeout, accept="application/octet-stream, */*", headers=None):
                if "raw.githubusercontent" in url:
                    raise updatecheck._Fail("http_404", "HTTP 404")
                return APK_BYTES

            with mock.patch.object(updatecheck, "_http_get_bytes", fake_bytes):
                got = updatecheck.download_apk_file(
                    "o/r", "main", manifest=manifest, dest_dir=Path(tmp))
            self.assertTrue(got["ok"])
            self.assertEqual(got["source"], "jsdelivr")


SHA = "1111111122222222333333334444444455555555"
INDEX_JSON = ('{"mediaType":"application/vnd.oci.image.index.v1+json","manifests":'
              '[{"digest":"sha256:abc","platform":{"architecture":"amd64","os":"linux"}},'
              '{"digest":"sha256:att","platform":{"architecture":"unknown"}}]}')
SUB_ANNOT = ('{"mediaType":"application/vnd.oci.image.manifest.v1+json",'
             '"config":{"digest":"sha256:cfg","annotations":{}},'
             '"annotations":{"org.opencontainers.image.revision":"%s"}}' % SHA)
SUB_LABEL = '{"mediaType":"x","config":{"digest":"sha256:cfg"}}'
LABEL_BLOB = '{"config":{"Labels":{"org.opencontainers.image.revision":"%s"}}}' % SHA


class GhcrRevisionTest(unittest.TestCase):
    """ghcr_revision：多架构 index → amd64 子 manifest → 注解/Labels 双路径。"""

    def _fake_bytes_factory(self, sub_manifest):
        def fake_bytes(url, timeout, accept="application/octet-stream, */*", headers=None):
            if "ghcr.io/token" in url:
                return b'{"token":"t"}'
            if url.endswith("/manifests/latest"):
                return INDEX_JSON.encode()
            if url.endswith("/manifests/sha256:abc"):
                return sub_manifest.encode()
            if url.endswith("/blobs/sha256:cfg"):
                return LABEL_BLOB.encode()
            raise updatecheck._Fail("http_404", "HTTP 404")
        return fake_bytes

    def test_revision_from_annotation(self):
        with mock.patch.object(updatecheck, "_http_get_bytes",
                               self._fake_bytes_factory(SUB_ANNOT)):
            got = updatecheck.ghcr_revision("o/r")
        self.assertTrue(got["ok"])
        self.assertEqual(got["revision"], SHA)

    def test_revision_from_config_labels(self):
        # 子 manifest 无注解 → 回退读 config blob 的 Labels
        with mock.patch.object(updatecheck, "_http_get_bytes",
                               self._fake_bytes_factory(SUB_LABEL)):
            got = updatecheck.ghcr_revision("o/r")
        self.assertTrue(got["ok"])
        self.assertEqual(got["revision"], SHA)

    def test_no_revision_anywhere(self):
        import json as _json
        sub = '{"mediaType":"x","config":{"digest":"sha256:cfg"}}'
        blob = '{"config":{"Labels":{}}}'
        def fake_bytes(url, timeout, accept="application/octet-stream, */*", headers=None):
            if "ghcr.io/token" in url:
                return b'{"token":"t"}'
            if url.endswith("/manifests/latest"):
                return INDEX_JSON.encode()
            if url.endswith("/manifests/sha256:abc"):
                return sub.encode()
            if url.endswith("/blobs/sha256:cfg"):
                return blob.encode()
            raise updatecheck._Fail("http_404", "HTTP 404")
        with mock.patch.object(updatecheck, "_http_get_bytes", fake_bytes):
            got = updatecheck.ghcr_revision("o/r")
        self.assertFalse(got["ok"])
        self.assertEqual(got["reason"], "no_revision")

    def test_bad_repo(self):
        got = updatecheck.ghcr_revision("bad repo")
        self.assertFalse(got["ok"])
        self.assertEqual(got["reason"], "bad_repo")


if __name__ == "__main__":
    unittest.main(verbosity=2)
