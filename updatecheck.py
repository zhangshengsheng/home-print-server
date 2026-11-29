#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""服务端更新检查：查「远端 main 现在到哪个提交」，用于判断 NAS 上的镜像该不该 pull。

为什么不用单一的 GitHub REST API：
NAS 通常走运营商 NAT 或机房共享出口，匿名 API 配额是「按 IP」算的 60 次/小时，
随便几个请求就会被 403 rate limit exceeded —— 明明网络是通的，却被误报成「不能访问 GitHub」。

这里按「越省事越优先」的顺序逐个试，任一成功即返回：
1. 自定义 URL（UPDATE_CHECK_URL）：自己搭的中转、静态文件、或内网 git 服务的裸版本信息
2. GitHub REST API：仅在配了 GITHUB_TOKEN 时使用（5000 次/小时，能拿到提交说明）
3. github.com 的 Atom feed：不走 API，没有配额，能拿到提交号与标题
4. raw.githubusercontent.com 的 config.py：读 VERSION，只能比版本号
5. cdn.jsdelivr.net 的同一文件：国内可达率更高，作为最后兜底

所有请求都显式禁用系统代理（NAS 上残留的 http_proxy 会让请求卡住）。
"""

import hashlib
import html
import json
import os
import re
import time
import urllib.error
import urllib.request

USER_AGENT = "home-print-server-update-check"


class _Fail(Exception):
    """单个数据源失败，带原因码，便于前端区分「限流」与「真不可达」。"""

    def __init__(self, reason, detail=""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


def _classify(exc):
    """把任意异常翻译成带原因码的 _Fail，便于区分限流 / 断网 / 其他。"""
    if isinstance(exc, _Fail):
        return exc
    if isinstance(exc, urllib.error.HTTPError):
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        low = body.lower()
        if exc.code == 429 or (exc.code == 403 and ("rate limit" in low or "abuse" in low)):
            return _Fail("rate_limited", f"HTTP {exc.code} 配额用尽")
        if exc.code == 404:
            return _Fail("not_found", "HTTP 404")
        return _Fail(f"http_{exc.code}", f"HTTP {exc.code}")
    if isinstance(exc, urllib.error.URLError):
        return _Fail("network", str(getattr(exc, "reason", exc))[:120])
    return _Fail("network", f"{type(exc).__name__}: {exc}"[:120])


def _http_get(url, timeout, accept="text/plain, */*"):
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    req = urllib.request.Request(url, headers=headers)
    # 显式空 ProxyHandler：忽略环境变量里的代理设置
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise _classify(exc)
    except urllib.error.URLError as exc:
        raise _classify(exc)
    except Exception as exc:  # 超时、DNS、TLS 等
        raise _classify(exc)


def _http_get_bytes(url, timeout, accept="application/octet-stream, */*", headers=None):
    """二进制下载：与 _http_get 同样的直连与降级策略，返回原始 bytes。"""
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        **(headers or {}),
    }
    req = urllib.request.Request(url, headers=req_headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        raise _classify(exc)
    except urllib.error.URLError as exc:
        raise _classify(exc)
    except Exception as exc:  # 超时、DNS、TLS 等
        raise _classify(exc)


def _pick_version(text):
    """从 config.py / JSON 文本里取版本号，1.6.6 这种。"""
    m = re.search(r'"version"\s*:\s*"([0-9]+(?:\.[0-9]+)+)"', text)
    if not m:
        m = re.search(r"^\s*VERSION\s*=\s*[\"']([0-9]+(?:\.[0-9]+)+)[\"']", text, re.M)
    if not m:
        m = re.search(r"\b[vV]?([0-9]+\.[0-9]+\.[0-9]+)\b", text)
    return m.group(1) if m else ""


def _src_api(repo, branch, token, timeout):
    url = f"https://api.github.com/repos/{repo}/commits/{branch}"
    body = _http_get(url, timeout, "application/vnd.github+json")
    data = json.loads(body)
    commit = data.get("commit") or {}
    sha = str(data.get("sha") or "")
    if not sha:
        raise _Fail("bad_response", "返回里没有 sha")
    return {
        "source": "api",
        "source_label": "GitHub API（已带 token）",
        "sha": sha,
        "version": "",
        "message": (commit.get("message") or "").splitlines()[0][:160],
        "date": ((commit.get("committer") or {}).get("date") or ""),
        "html_url": data.get("html_url") or f"https://github.com/{repo}/commit/{sha}",
    }


def _src_atom(repo, branch, timeout):
    url = f"https://github.com/{repo}/commits/{branch}.atom"
    body = _http_get(url, timeout, "application/atom+xml, application/xml, text/xml")
    m = re.search(r"<entry>(.*?)</entry>", body, re.S)
    if not m:
        raise _Fail("bad_response", "feed 里没有 entry")
    entry = m.group(1)
    sha_m = re.search(r"Grit::Commit/([0-9a-f]{40})", entry)
    if not sha_m:
        raise _Fail("bad_response", "entry 里没有提交号")
    title_m = re.search(r"<title>(.*?)</title>", entry, re.S)
    updated_m = re.search(r"<updated>(.*?)</updated>", entry)
    link_m = re.search(r'href="(https://github\.com/[^"]+/commit/[0-9a-f]+)"', entry)
    sha = sha_m.group(1)
    title = html.unescape(title_m.group(1)).strip() if title_m else ""
    title = re.sub(r"\s+", " ", re.sub(r"<!\[CDATA\[|\]\]>", "", title))[:160]
    return {
        "source": "atom",
        "source_label": "GitHub Atom（免 API 配额）",
        "sha": sha,
        "version": "",
        "message": title,
        "date": updated_m.group(1) if updated_m else "",
        "html_url": link_m.group(1) if link_m else f"https://github.com/{repo}/commit/{sha}",
    }


def _src_versions_file(repo, branch, timeout, host, source, label):
    if host == "raw":
        url = f"https://raw.githubusercontent.com/{repo}/{branch}/config.py"
    else:
        url = f"https://cdn.jsdelivr.net/gh/{repo}@{branch}/config.py"
    body = _http_get(url, timeout)
    version = _pick_version(body)
    if not version:
        raise _Fail("bad_response", "文件里没找到 VERSION")
    return {
        "source": source,
        "source_label": label,
        "sha": "",
        "version": version,
        "message": "",
        "date": "",
        "html_url": f"https://github.com/{repo}/blob/{branch}/config.py",
    }


def _src_custom(url, timeout):
    body = _http_get(url, timeout, "application/json, text/plain")
    sha = ""
    version = ""
    message = ""
    try:
        data = json.loads(body)
        if isinstance(data, dict):
            sha = str(data.get("sha") or data.get("commit") or "").strip()
            version = str(data.get("version") or "").strip().lstrip("vV")
            message = str(data.get("message") or "")[:160]
    except Exception:
        pass
    if not sha:
        m = re.search(r"\b([0-9a-f]{40})\b", body)
        sha = m.group(1) if m else ""
    if not version:
        version = _pick_version(body)
    if not sha and not version:
        raise _Fail("bad_response", "自定义地址没返回 sha 或 version")
    return {
        "source": "custom",
        "source_label": "自定义检查地址",
        "sha": sha,
        "version": version,
        "message": message,
        "date": "",
        "html_url": "",
    }


def check(repo, branch="main", token="", custom_url="", timeout=5):
    """依次尝试各数据源，返回统一结果字典。

    返回字段：
      ok/source/source_label/sha/version/message/date/html_url/attempts
      reason：全部失败时的主因（rate_limited / network / 其他），成功时为空
    """
    repo = (repo or "").strip()
    branch = (branch or "main").strip() or "main"
    attempts = []
    errors = []

    plan = []
    if custom_url:
        plan.append(("custom", lambda t: _src_custom(custom_url, t)))
    if token:
        plan.append(("api", lambda t: _src_api(repo, branch, token, t)))
    if re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        plan.append(("atom", lambda t: _src_atom(repo, branch, t)))
        plan.append(("raw", lambda t: _src_versions_file(
            repo, branch, t, "raw", "raw", "raw.githubusercontent（读 VERSION）")))
        plan.append(("jsdelivr", lambda t: _src_versions_file(
            repo, branch, t, "jsdelivr", "jsdelivr", "jsDelivr CDN（读 VERSION）")))

    # 总预算：避免 NAS 完全不通时逐个源各等 timeout，把网页卡住太久
    deadline = time.monotonic() + max(6.0, float(timeout) * 2.0)
    for name, fn in plan:
        left = deadline - time.monotonic()
        if left < 1.0:
            attempts.append({"source": name, "ok": False,
                             "reason": "budget", "detail": "总超时预算用完，已跳过"})
            errors.append(_Fail("network", "总超时预算用完"))
            continue
        per = max(1.5, min(float(timeout), left))
        try:
            data = fn(per)
        except _Fail as exc:
            attempts.append({"source": name, "ok": False,
                             "reason": exc.reason, "detail": exc.detail})
            errors.append(exc)
            continue
        except Exception as exc:  # HTTPError/URLError/解析失败等
            fail = _classify(exc)
            attempts.append({"source": name, "ok": False,
                             "reason": fail.reason, "detail": fail.detail})
            errors.append(fail)
            continue
        attempts.append({"source": name, "ok": True, "reason": "", "detail": ""})
        data.update({"ok": True, "attempts": attempts, "reason": ""})
        return data

    # 全失败：把「限流」的优先级抬高，因为它最容易被误判成断网
    reasons = [e.reason for e in errors]
    if any(r == "rate_limited" for r in reasons):
        reason = "rate_limited"
    elif all(r == "network" for r in reasons) and reasons:
        reason = "network"
    else:
        reason = reasons[-1] if reasons else "unknown"
    return {"ok": False, "reason": reason, "attempts": attempts,
            "source": "", "source_label": "", "sha": "", "version": "",
            "message": "", "date": "", "html_url": ""}


def apk_manifest_remote(repo, branch="main", timeout=5):
    """读仓库里 CI 写回的 apk/manifest.json（raw → jsDelivr 降级，免 API 配额）。

    用于「网页检查更新时顺带检查 APK 版本」：CI 每次 APK 构建完成后会把
    manifest.json（version_code / version_name / sha256 / apk_file）提交回仓库。
    返回 {"ok": True, "manifest": {...}, "source": "raw|jsdelivr"}
         或 {"ok": False, "reason": "...", "detail": "..."}
    """
    repo = (repo or "").strip("/")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return {"ok": False, "reason": "bad_repo", "detail": repo}
    urls = [
        ("raw", f"https://raw.githubusercontent.com/{repo}/{branch}/apk/manifest.json"),
        ("jsdelivr", f"https://cdn.jsdelivr.net/gh/{repo}@{branch}/apk/manifest.json"),
    ]
    errors = []
    for source, url in urls:
        try:
            body = _http_get(url, timeout, "application/json, text/plain")
            manifest = json.loads(body)
            if not isinstance(manifest, dict) or not manifest.get("apk_file"):
                raise _Fail("bad_response", "manifest 缺少 apk_file 字段")
            return {"ok": True, "manifest": manifest, "source": source}
        except _Fail as exc:
            errors.append(exc)
        except Exception as exc:  # JSON 解析失败、网络等
            errors.append(_classify(exc))
    err = errors[0] if errors else _Fail("unknown", "")
    return {"ok": False, "reason": err.reason, "detail": err.detail}


def download_apk_file(repo, branch="main", manifest=None, dest_dir=None, timeout=60):
    """按远端 manifest 下载 APK，sha256 校验通过后原子写入 dest_dir。

    sha256 以 manifest 里 CI 写回的值为准：CDN 缓存旧文件、传输损坏都会在校验
    这一步被拦下，绝不会把坏包当新版本提供给用户。
    返回 {"ok": True, "path": ..., "size": ..., "sha256": ..., "source": ...}
         或 {"ok": False, "reason": "...", "detail": "..."}
    """
    manifest = manifest or {}
    name = str(manifest.get("apk_file") or "home-print.apk")
    # 只允许简单文件名，防止路径穿越
    if not re.fullmatch(r"[\w.\- ]+", name) or ".." in name:
        return {"ok": False, "reason": "bad_name", "detail": name[:80]}
    expect = str(manifest.get("sha256") or "").strip().lower()
    repo = (repo or "").strip("/")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return {"ok": False, "reason": "bad_repo", "detail": repo}
    urls = [
        ("raw", f"https://raw.githubusercontent.com/{repo}/{branch}/apk/{name}"),
        ("jsdelivr", f"https://cdn.jsdelivr.net/gh/{repo}@{branch}/apk/{name}"),
    ]
    errors = []
    for source, url in urls:
        try:
            data = _http_get_bytes(url, timeout)
        except _Fail as exc:
            errors.append(exc)
            continue
        except Exception as exc:
            errors.append(_classify(exc))
            continue
        if not data:
            errors.append(_Fail("bad_response", "空响应"))
            continue
        actual = hashlib.sha256(data).hexdigest()
        if expect and actual != expect:
            errors.append(_Fail("sha_mismatch",
                                f"期望 {expect[:12]}…，实际 {actual[:12]}…（CDN 缓存旧文件或传输损坏）"))
            continue
        dest = os.path.join(str(dest_dir), name)
        os.makedirs(str(dest_dir), exist_ok=True)
        tmp = dest + ".part"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dest)  # 原子落盘：写一半不会留下半个 APK
        return {"ok": True, "path": dest, "size": len(data),
                "sha256": actual, "source": source}
    err = errors[0] if errors else _Fail("unknown", "")
    return {"ok": False, "reason": err.reason, "detail": err.detail}


def ghcr_revision(repo, timeout=8):
    """F-54：读 GHCR latest 镜像的构建提交号（org.opencontainers.image.revision）。

    GitHub main 有新提交 ≠ 镜像已经发布：Actions 构建那几分钟里 pull 到的还是旧镜像，
    只比提交号会误报「可升级」。此函数返回 GHCR latest 实际构建自的提交号：
      {"ok": True, "revision": "<40位sha>"}   公共包匿名 token 即可查询
      {"ok": False, "reason": "...", "detail": "..."}

    提交号可能藏在两处（都试）：
    1. manifest / config 的 annotations（OCI 注解）
    2. 镜像 config blob 的 Labels（metadata-action 默认写在这里）
    多架构镜像会先解 index，再取 amd64 平台的单架构 manifest。
    注意：镜像刚推送完的一两分钟内 GHCR 可能临时 404（发布传播延迟），属正常现象。
    """
    repo = (repo or "").strip("/")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return {"ok": False, "reason": "bad_repo", "detail": repo}
    lower = repo.lower()
    try:
        # 匿名 token：GHCR 对公共包发放 pull scope 的空权限 token
        req_body = _http_get_bytes(
            f"https://ghcr.io/token?scope=repository:{lower}:pull", timeout, "application/json")
        token = json.loads(req_body.decode("utf-8", "replace")).get("token", "")
        accept = ("application/vnd.oci.image.index.v1+json, "
                  "application/vnd.docker.distribution.manifest.list.v2+json, "
                  "application/vnd.oci.image.manifest.v1+json, "
                  "application/vnd.docker.distribution.manifest.v2+json")
        auth = {"Authorization": f"Bearer {token}"} if token else {}
        manifest = json.loads(_http_get_bytes(
            f"https://ghcr.io/v2/{lower}/manifests/latest", timeout, accept, auth))
        # 多架构：latest 是 index，取 amd64 子 manifest（跳过 attestation 的 unknown 平台）
        if isinstance(manifest.get("manifests"), list):
            subs = manifest["manifests"]
            sub = next((m for m in subs
                        if (m.get("platform") or {}).get("architecture") == "amd64"),
                       next((m for m in subs if m.get("platform")), None))
            if not sub or not sub.get("digest"):
                return {"ok": False, "reason": "bad_response", "detail": "索引里没有可用平台"}
            manifest = json.loads(_http_get_bytes(
                f"https://ghcr.io/v2/{lower}/manifests/{sub['digest']}", timeout, accept, auth))
        annotations = (manifest.get("config", {}).get("annotations") or {})
        annotations.update(manifest.get("annotations") or {})
        revision = str(annotations.get("org.opencontainers.image.revision", "")).strip()
        if not revision:
            # 兜底：读镜像 config blob 的 OCI Labels
            digest = (manifest.get("config") or {}).get("digest") or ""
            if digest:
                blob = json.loads(_http_get_bytes(
                    f"https://ghcr.io/v2/{lower}/blobs/{digest}", timeout,
                    "application/octet-stream", auth))
                labels = (blob.get("config") or {}).get("Labels") or {}
                revision = str(labels.get("org.opencontainers.image.revision", "")).strip()
        if not revision:
            return {"ok": False, "reason": "no_revision",
                    "detail": "latest 镜像没有 revision 注解或标签（旧镜像）"}
        return {"ok": True, "revision": revision}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "reason": f"http_{exc.code}", "detail": str(exc.code)}
    except Exception as exc:
        return {"ok": False, "reason": "network", "detail": str(exc)[:120]}
