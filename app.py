#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""家庭远程打印服务 HTTP API（V1.2）。

V1.2 关键变化：
- 提交接口只登记任务并返回 202 / job_id，不表示打印完成。
- 任务状态通过 /api/jobs/{id} 查询，支持 SQLite 持久化与重启恢复。
- 统一错误码、幂等、能力探测、参数严格校验、回调安全与限流。
- 兼容 V1.1：响应中额外保留 id 字段；不传新参数时行为与旧版一致。
"""
import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import platform
import re
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import archive
import backup
import captcha
import config
import inkmonitor as ink
import ipgeo
import printer
import preview
import security
import settings
import updatecheck
from errors import (
    ApiError, conflicting_options, idempotency_conflict, internal_error,
    invalid_job_state, invalid_parameter, job_not_found, payload_too_large,
    queue_full, unauthorized, unsupported_format,
)
from store import JobStore, now_iso
from worker import WorkerManager

store = JobStore()
archive.init_db()
worker = WorkerManager(store)


def with_print_defaults(params: dict) -> dict:
    """用设置页的默认值补齐未指定的打印参数（空值表示沿用设备默认）。

    默认值属于"建议值"：设备若探测为不支持，按 allow_fallback 降级尝试而不是拒绝整单，
    避免用户改了默认纸张就把所有打印卡死。
    """
    injected = []
    for key in ("color_mode", "media_size", "duplex"):
        if not params.get(key):
            value = settings.get("print", key, "")
            if value:
                params[key] = value
                injected.append(key)
    if injected:
        params["allow_fallback"] = True
        log("已套用打印默认值: " + ", ".join(injected))
    return params
limiter = security.RateLimiter(config.RATE_LIMIT_PER_MINUTE, config.RATE_LIMIT_BURST)
public_limiter = security.RateLimiter(config.PUBLIC_RATE_LIMIT_PER_MINUTE,
                                      config.PUBLIC_RATE_LIMIT_BURST)
# F-58：累计鉴权失败达 AUTH_FAIL_LIMIT 次 → 永久封禁（落库持久化，重启不失效）
login_guard = security.LoginGuard(config.AUTH_FAIL_LIMIT,
                                  config.AUTH_FAIL_WINDOW_SECONDS,
                                  ban_hook=store.add_banned_ip)
login_guard.load_banned(store.list_banned_ips())
# F-59：访问记录节流（同一 IP 60 秒内多次访问只落库一次，避免高频写库）
_seen_throttle: dict[str, float] = {}
STARTED_AT = time.monotonic()
_scan_capabilities: dict = {"probed_at": None, "protocols": {}, "note": "尚未探测"}
_scan_lock = threading.Lock()
# 镜像更新检查结果缓存：(时间戳, 数据)，避免网页反复点击触发 GitHub 限流
_update_cache: dict = {"at": 0.0, "data": None, "fail_at": 0.0}
_update_lock = threading.Lock()
# APK 自动更新状态：网页检查服务端版本时顺带检查远端 APK，若更新则后台下载缓存。
# 状态机：idle → checking → (downloading) → downloaded / up_to_date / failed / unavailable
_apk_update_state: dict = {"status": "idle", "message": "", "remote_version": "",
                           "remote_code": 0, "checked_at": ""}
_apk_update_lock = threading.Lock()

log = lambda msg: print(f"[API] {msg}", flush=True)


def _apk_set_state(**kw) -> None:
    """更新 APK 自动更新状态（带锁）。"""
    with _apk_update_lock:
        _apk_update_state.update(kw)
        _apk_update_state["checked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")


def _apk_state_snapshot() -> dict:
    with _apk_update_lock:
        return dict(_apk_update_state)


def _apk_auto_update() -> None:
    """后台线程：拉远端 apk/manifest.json，远端 APK 更新就下载缓存到数据目录。

    下载全程校验 sha256（CI 写回 manifest 的值），CDN 缓存旧文件或传输损坏都进不来；
    失败只改状态不抛异常，不影响打印主流程。成功后 /api/app/version 与
    /api/app/download 会自动改用新 APK（_pick_apk 按 version_code 择优）。
    """
    try:
        _apk_set_state(status="checking", message="正在检查远端 APK 版本")
        remote = updatecheck.apk_manifest_remote(
            config.GITHUB_REPO, branch=config.GITHUB_BRANCH,
            timeout=config.UPDATE_CHECK_TIMEOUT)
        if not remote.get("ok"):
            _apk_set_state(status="unavailable",
                           message=f"远端 APK 版本不可读（{remote.get('reason')}）")
            return
        manifest = remote["manifest"]
        try:
            remote_code = int(manifest.get("version_code", 0) or 0)
        except (ValueError, TypeError):
            remote_code = 0
        remote_name = str(manifest.get("version_name", "?"))
        local_code = 0
        try:
            _p, lm, _s = Handler._pick_apk()
            local_code = int(lm.get("version_code", 0) or 0)
        except Exception:
            pass
        if remote_code <= local_code:
            _apk_set_state(status="up_to_date", message=f"APK 已是最新（v{remote_name}）",
                           remote_version=remote_name, remote_code=remote_code)
            return
        _apk_set_state(status="downloading",
                       message=f"发现新 APK v{remote_name}，服务端正在下载",
                       remote_version=remote_name, remote_code=remote_code)
        got = updatecheck.download_apk_file(
            config.GITHUB_REPO, branch=config.GITHUB_BRANCH, manifest=manifest,
            dest_dir=config.APK_UPDATES_DIR, timeout=config.APK_DOWNLOAD_TIMEOUT)
        if not got.get("ok"):
            _apk_set_state(status="failed",
                           message=f"APK 下载失败（{got.get('reason')}：{got.get('detail', '')[:80]}）",
                           remote_version=remote_name, remote_code=remote_code)
            log(f"APK 自动更新失败：{got.get('reason')} {got.get('detail', '')}")
            return
        # APK 落盘成功后再写 manifest 快照；只写 apk 不写 manifest 的中间态不会生效
        snapshot = dict(manifest)
        snapshot["downloaded_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        (config.APK_UPDATES_DIR / "manifest.json").write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        _apk_set_state(status="downloaded",
                       message=f"APK 已自动更新到 v{remote_name}，下载入口即为最新版",
                       remote_version=remote_name, remote_code=remote_code)
        log(f"APK 自动更新：v{remote_name} 已缓存到 {config.APK_UPDATES_DIR}")
    except Exception as exc:  # 任何意外都不能带崩后台线程
        _apk_set_state(status="failed", message=f"APK 自动更新异常：{exc}")
        log(f"APK 自动更新异常：{exc}")


def _maybe_start_apk_update() -> None:
    """检查更新时顺带启动 APK 版本检查线程；同一时间只允许一个在跑。"""
    if not config.APK_AUTO_UPDATE:
        return
    with _apk_update_lock:
        if _apk_update_state.get("status") in ("checking", "downloading"):
            return
        _apk_update_state["status"] = "checking"
    threading.Thread(target=_apk_auto_update, daemon=True,
                     name="apk-auto-update").start()


# ----------------------------- 网页界面 -----------------------------
INDEX_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>家庭远程打印 V1.6</title>
<style>
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1f2329;margin:0;padding:24px}
.wrap{max-width:820px;margin:0 auto;background:#fff;border-radius:12px;padding:24px;box-shadow:0 2px 12px #0000000d}
h1{font-size:20px;margin:0 0 4px}.sub{color:#8a9099;font-size:13px;margin-bottom:20px}
label{display:block;font-size:13px;margin:12px 0 6px;font-weight:600}
input,select,textarea{width:100%;padding:9px 11px;border:1px solid #d8dce3;border-radius:7px;font-size:14px;font-family:inherit}
textarea{min-height:90px;resize:vertical}
button{margin-top:16px;background:#2563eb;color:#fff;border:0;border-radius:7px;padding:10px 22px;font-size:14px;cursor:pointer}
button:hover{background:#1d4ed8}
.row{display:flex;gap:12px;flex-wrap:wrap}.row>*{flex:1;min-width:150px}
#msg{margin-top:14px;font-size:13px;white-space:pre-wrap}.ok{color:#15803d}.err{color:#dc2626}
.card{background:#fafbfc;border:1px solid #e8ebf0;border-radius:10px;padding:14px;margin-top:14px}
.devhead{display:flex;align-items:center;gap:8px;font-size:14px;flex-wrap:wrap}
.dot{width:9px;height:9px;border-radius:50%;background:#cbd5e1;display:inline-block;flex:none}
.dot.ok{background:#16a34a;box-shadow:0 0 0 3px #16a34a22}
.dot.warn{background:#f59e0b;box-shadow:0 0 0 3px #f59e0b22}
.dot.err{background:#dc2626;box-shadow:0 0 0 3px #dc262622}
.muted{color:#8a9099;font-size:12px}
.inks{display:flex;gap:16px;flex-wrap:wrap;margin-top:13px}
.ink{flex:1;min-width:150px}
.inktop{display:flex;justify-content:space-between;font-size:12px;margin-bottom:5px;gap:8px}
.bar{height:8px;background:#e8ebf0;border-radius:5px;overflow:hidden}
.bar>i{display:block;height:100%;border-radius:5px;transition:width .35s ease}
.devinfo{display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:7px 16px;margin-top:13px;font-size:12px;color:#6b7280}
.devinfo b{color:#1f2329;font-weight:600}
table{width:100%;border-collapse:collapse;font-size:12px;margin-top:8px}
th,td{text-align:left;padding:6px;border-bottom:1px solid #eee}
.badge{display:inline-block;padding:2px 7px;border-radius:10px;background:#eef2ff;color:#3730a3}
</style></head><body><div class="wrap">
<h1>家庭远程打印 <span class="badge">V1.6</span></h1>
<div class="sub">任务异步执行 · 提交后请通过任务 ID 查询状态</div>
<label>API Key</label><input id="key" type="password" placeholder="输入访问密钥">
<div id="apkbox" style="background:#eff6ff;border:1px solid #dbeafe;border-radius:8px;padding:10px 12px;margin-top:12px;font-size:13px;display:flex;align-items:center;gap:10px;flex-wrap:wrap">
<span>Android 客户端：<b id="apkver">检测中…</b></span>
<button id="apkdl" style="margin:0;padding:6px 14px">下载 APK</button></div>
<div class="card">
<div class="devhead"><span class="dot" id="devdot"></span><b>设备状态</b>
<span id="devstate" style="color:#2563eb">加载中…</span>
<span class="muted" id="devmodel"></span></div>
<div class="inks" id="inkrow"><span class="muted">读取墨量…</span></div>
<div class="devinfo" id="devinfo"></div>
</div>
<div class="row"><div><label>打印方式</label><select id="type">
<option value="text">文字</option><option value="file">文件 (PDF/图片/Office)</option>
<option value="raw">原始数据 (PCL/ESC-POS)</option></select></div>
<div><label>打印机（留空默认）</label><input id="printer" placeholder="默认"></div></div>
<div id="textbox"><label>文字内容</label><textarea id="text" placeholder="要打印的文字…"></textarea></div>
<div id="filebox" style="display:none"><label>选择文件</label><input id="file" type="file"></div>
<div id="rawbox" style="display:none"><label>原始数据（十六进制或 base64）</label><textarea id="raw" placeholder="1B401B6101…"></textarea>
<label>数据用途</label><select id="rawfmt"><option value="escpos">ESC/POS</option><option value="pcl">PCL</option><option value="other">其他</option></select></div>
<div class="row"><div><label>份数</label><input id="copies" type="number" value="1" min="1" max="50"></div>
<div><label>双面</label><select id="duplex"><option value="">不指定（设备默认）</option><option value="none">单面</option><option value="long_edge">长边双面</option><option value="short_edge">短边双面</option></select></div>
<div><label>颜色</label><select id="color"><option value="">不指定</option><option value="color">彩色</option><option value="monochrome">黑白</option></select></div>
<div><label>纸张</label><select id="media"><option value="">不指定</option><option>A4</option><option>A5</option><option>B5</option><option>Letter</option></select></div></div>
<label>任务名（可选）</label><input id="jobname" placeholder="远程打印任务">
<button id="submit">提交打印</button><div id="msg"></div>
<div class="row" style="margin-top:20px"><div><button id="refresh">刷新任务</button></div><div><button id="devbtn">设备状态</button></div><div><button id="capbtn">打印能力</button></div></div>
<div id="extra" style="font-size:12px;color:#555;margin-top:10px;white-space:pre-wrap"></div>
<h3 style="font-size:14px;margin-top:24px">最近任务</h3><table id="jobs"><thead><tr><th>任务 ID</th><th>时间</th><th>类型</th><th>状态</th><th>文件</th></tr></thead><tbody></tbody></table>
</div><script>
const $=id=>document.getElementById(id);
$('type').onchange=e=>{const t=e.target.value;$('textbox').style.display=t==='text'?'':'none';$('filebox').style.display=t==='file'?'':'none';$('rawbox').style.display=t==='raw'?'':'none';};
const b64=s=>btoa(String.fromCharCode(...new TextEncoder().encode(s)));
function hexToBytes(h){h=h.replace(/[\\s,]/g,'');if(h.length%2)throw Error('十六进制长度必须为偶数');const a=new Uint8Array(h.length/2);for(let i=0;i<a.length;i++)a[i]=parseInt(h.substr(i*2,2),16);return a;}
async function req(path,opts={}){const k=$('key').value.trim();opts.headers=Object.assign({},opts.headers||{},{'X-API-Key':k});const r=await fetch(path,opts);const j=await r.json();if(!r.ok)throw Error((j.error&&j.error.message)||JSON.stringify(j));return j;}
function bytesToB64(bs){let s='';for(let i=0;i<bs.length;i+=32768)s+=String.fromCharCode(...bs.subarray(i,i+32768));return btoa(s);}
$('submit').onclick=async()=>{
 const msg=$('msg');msg.textContent='提交中…';msg.className='';
 try{
  const t=$('type').value;let body;
  if(t==='text'){body={type:'text',content:$('text').value,encoding:'raw'};}
  else if(t==='file'){const f=$('file').files[0];if(!f)throw Error('请先选择文件');body={type:'file',content:bytesToB64(new Uint8Array(await f.arrayBuffer())),filename:f.name};}
  else{const v=$('raw').value.trim();let bs;if(/^[0-9a-fA-F\\s,]+$/.test(v))bs=hexToBytes(v);else{const s=atob(v);bs=new Uint8Array(s.length);for(let i=0;i<s.length;i++)bs[i]=s.charCodeAt(i);}body={type:'raw',content:bytesToB64(bs),raw_format:$('rawfmt').value};}
  body.printer=$('printer').value.trim();body.copies=+$('copies').value;body.job_name=$('jobname').value;
  if($('duplex').value)body.duplex=$('duplex').value;
  if($('color').value)body.color_mode=$('color').value;
  if($('media').value)body.media_size=$('media').value;
  const r=await req('/api/print',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  msg.className='ok';msg.textContent='任务已登记：'+r.job_id+'（状态 '+r.status+'）';loadJobs();
 }catch(e){msg.className='err';msg.textContent='失败：'+e.message;}
};
async function loadJobs(){try{const d=await req('/api/jobs?limit=20');$('jobs').querySelector('tbody').innerHTML=d.jobs.map(j=>`<tr><td>${j.job_id}</td><td>${j.created_at}</td><td>${j.type}</td><td>${j.status}</td><td>${j.filename||'-'}</td></tr>`).join('');}catch(e){}}
$('refresh').onclick=loadJobs;
$('devbtn').onclick=async()=>{await loadDevice();$('extra').textContent=JSON.stringify(await req('/api/device/status?refresh=1'),null,2);};
$('capbtn').onclick=async()=>{$('extra').textContent=JSON.stringify(await req('/api/printers/'+(($('printer').value.trim()||'homeprinter'))+'/capabilities'),null,2);};
async function loadDevice(){
 try{
  const d=await req('/api/device/status');
  const ink=d.ink||{},us=d.usage||{},dev=d.device||{};
  const mp=ink.min_percent;
  const dot=$('devdot');
  dot.className='dot '+(d.online?(mp!==null&&mp!==undefined&&mp<=10?'warn':'ok'):'err');
  $('devstate').textContent=d.state_label||d.state||'未知';
  $('devmodel').textContent=dev.model?('· '+dev.model):'';
  const items=ink.items||[];
  $('inkrow').innerHTML=items.length?items.map(i=>{
   const p=i.percent,c=p===null||p===undefined?'#94a3b8':(p<=10?'#dc2626':(p<=25?'#f59e0b':i.color));
   const w=p===null||p===undefined?0:Math.max(2,p);
   return `<div class="ink"><div class="inktop"><span>${i.name}${i.cartridge?' · '+i.cartridge:''}</span>
<span style="font-weight:600;color:${c}">${p===null||p===undefined?'未知':p+'%'}</span></div>
<div class="bar"><i style="width:${w}%;background:${c}"></i></div></div>`;
  }).join(''):'<span class="muted">该机型未通过接口提供墨量</span>';
  const rows=[
   ['型号',dev.model],['序列号',dev.serial],['固件',dev.firmware],
   ['双面单元',dev.duplex_unit==='Installed'?'已安装':dev.duplex_unit],
   ['累计页数',us.total_pages],['黑白 / 彩色',us.total_pages?`${us.monochrome_pages} / ${us.color_pages}`:null],
   ['卡纸次数',us.jam_events],['默认纸张',d.media_default],
   ['队列任务',d.queued_jobs],['接受任务',d.accepting_jobs===null||d.accepting_jobs===undefined?null:(d.accepting_jobs?'是':'否')]
  ].filter(r=>r[1]!==null&&r[1]!==undefined&&r[1]!=='');
  $('devinfo').innerHTML=rows.map(r=>`<div>${r[0]}：<b>${r[1]}</b></div>`).join('');
 }catch(e){$('devdot').className='dot err';$('devstate').textContent='读取失败：'+e.message;}
}
async function loadApk(){try{const d=await req('/api/app/version');$('apkver').textContent=d.available?('v'+d.version_name+'（'+Math.round(d.size/1024)+' KB，'+d.sha256.slice(0,12)+'…）'):'未内置';
$('apkdl').onclick=async()=>{try{const k=$('key').value.trim();const r=await fetch('/api/app/download',{headers:{'X-API-Key':k}});if(!r.ok){const j=await r.json().catch(()=>({}));throw Error((j.error&&j.error.message)||('HTTP '+r.status));}const b=await r.blob();const u=URL.createObjectURL(b);const a=document.createElement('a');a.href=u;a.download=(r.headers.get('Content-Disposition','').match(/filename="([^"]+)"/)||[])[1]||'home-print.apk';document.body.appendChild(a);a.click();a.remove();URL.revokeObjectURL(u);}catch(e){$('apkver').textContent='下载失败：'+e.message;}};}catch(e){$('apkver').textContent='不可用';}}
loadJobs();loadApk();loadDevice();setInterval(loadJobs,15000);setInterval(loadDevice,30000);
</script></body></html>"""


_INDEX_FILE = Path(__file__).resolve().parent / "web" / "index.html"


def _load_index() -> str:
    """优先读取独立前端文件；容器漏拷 web/ 时回退到内置页面。"""
    try:
        return _INDEX_FILE.read_text(encoding="utf-8")
    except OSError:
        return INDEX_HTML


# ----------------------------- 请求处理 -----------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = f"HomePrint/{config.VERSION}"

    def log_message(self, fmt, *args):
        # F-53：访问日志不打印 query string，防止 ALLOW_QUERY_KEY 开启时 ?key= 泄漏进日志
        args = tuple(str(a).split("?")[0] if i == 0 and isinstance(a, str) else a
                     for i, a in enumerate(args))
        log("%s - %s" % (self.address_string(), fmt % args))

    def _send(self, code: int, obj: dict, extra_headers: list | None = None):
        # F-53：成功响应统一带 request_id，客户端可用 X-Request-ID 关联与排障
        if isinstance(obj, dict) and "request_id" not in obj and getattr(self, "_rid", ""):
            obj = {**obj, "request_id": self._rid}
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for name, value in extra_headers:
                self.send_header(name, value)
        # 安全响应头：防 MIME 嗅探、防点击劫持、防缓存敏感数据
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _html(self, text: str):
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def send_response(self, code, message=None):
        # 记录"响应已开始发送"：中途异常时不能再补发第二个状态行（会污染连接）
        self._response_started = True
        super().send_response(code, message)

    @staticmethod
    def _content_disposition(disposition: str, filename: str) -> str:
        """RFC 6266/5987：HTTP 头只允许 latin-1，非 ASCII 文件名必须用 filename* 编码，
        否则 send_header 会抛 UnicodeEncodeError，下载/预览直接失败。"""
        name = str(filename)
        ascii_name = (name.encode("ascii", "replace").decode("ascii")
                      .replace("\\", "_").replace('"', "_").replace("\r", "").replace("\n", ""))
        quoted = quote(name, safe="")
        return f'{disposition}; filename="{ascii_name}"; filename*=UTF-8\'\'{quoted}'

    def _send_binary(self, data: bytes, mime: str,
                     filename: str = "", inline: bool = True, cache_seconds: int = 0):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        if filename:
            disposition = "inline" if inline else "attachment"
            self.send_header("Content-Disposition",
                             self._content_disposition(
                                 disposition, security.sanitize_filename(filename)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if cache_seconds > 0:
            # 预览内容不可变（preview_id 绑定一个文件），可放心短缓存
            self.send_header("Cache-Control", f"private, max-age={cache_seconds}")
        else:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _download(self, path: Path, filename: str,
                  mime: str = "application/octet-stream"):
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Disposition",
                         self._content_disposition("attachment",
                                                   security.sanitize_filename(filename)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _request_id(self) -> str:
        return self.headers.get("X-Request-ID", secrets.token_hex(6))[:64]

    def _client_key(self) -> str:
        return self.headers.get("X-API-Key") or self.client_address[0]

    def _context(self) -> tuple[str, bool]:
        """返回 (真实客户端 IP, 是否公网)。"""
        ip = security.client_ip(self.client_address[0], self.headers)
        return ip, security.is_public_client(ip, self.headers)

    def _authorized(self, query: dict, ip: str, is_public: bool) -> bool:
        """分层鉴权：公网强制密钥；内网显式网段可免密钥。

        - 带密钥时：一律严格校验，错误密钥直接拒绝（含内网）。
        - 未带密钥时：仅内网网段豁免；公网一律 401。
        - 公网禁止 ?key= 传密钥，防止密钥出现在日志/历史/Referer。
        - ALLOWED_IPS 是全局白名单，最严格。
        """
        if config.ALLOWED_IPS and ip not in config.ALLOWED_IPS:
            return False
        supplied = self.headers.get("X-API-Key", "")
        if not supplied and config.ALLOW_QUERY_KEY and not (is_public and config.PUBLIC_DENY_QUERY_KEY):
            supplied = (query.get("key") or [""])[0]
            if supplied:
                log("警告：使用查询参数传递密钥，建议改用 X-API-Key 请求头")
        if supplied:
            ok = hmac.compare_digest(supplied, config.API_KEY)
            if not ok and config.API_KEY_PREVIOUS:
                ok = hmac.compare_digest(supplied, config.API_KEY_PREVIOUS)
            return ok
        return not is_public  # 未带密钥：只有内网可豁免

    def _body(self, max_mb: float | None = None) -> dict:
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise invalid_parameter("Content-Length 无效")
        if n <= 0:
            raise invalid_parameter("请求体为空")
        limit_mb = config.MAX_BODY_MB if max_mb is None else max_mb
        if n > limit_mb * 1024 * 1024:
            raise payload_too_large(f"请求体超过 {limit_mb:.0f} MB")
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise invalid_parameter("请求体不是合法 JSON")
        if not isinstance(data, dict):
            raise invalid_parameter("请求体必须是 JSON 对象")
        return data

    def _guard(self, query: dict):
        ip, is_public = self._context()
        self._track_visit(ip)
        # 防爆破：被临时封禁的来源直接 429
        login_guard.check(ip)
        if not self._authorized(query, ip, is_public):
            # 只有确实提交了密钥（提交错误）才计为爆破失败；
            # 公网未带密钥属于门禁常态（首次访问页面），由限流挡量、不计失败
            has_key = bool(self.headers.get("X-API-Key", "")) or bool(
                config.ALLOW_QUERY_KEY
                and not (is_public and config.PUBLIC_DENY_QUERY_KEY)
                and (query.get("key") or [""])[0])
            if has_key:
                login_guard.record_failure(ip)
            log(f"安全：鉴权失败 ip={ip} 公网={is_public} path={self.path}")
            raise unauthorized()
        login_guard.clear(ip)
        # 公网使用更严格的独立限流
        (public_limiter if is_public else limiter).check(self._client_key())
        self._is_public = is_public
        self._client_ip = ip

    def _throttle_gate(self):
        """门禁接口（captcha/auth-verify）不走密钥鉴权，仅按来源限流防刷。"""
        ip, is_public = self._context()
        self._track_visit(ip)
        (public_limiter if is_public else limiter).check(ip)
        self._client_ip = ip

    def _track_visit(self, ip: str):
        """F-59：记录访问 IP（60 秒节流，失败不影响请求处理）。"""
        now = time.monotonic()
        if now - _seen_throttle.get(ip, 0) < 60:
            return
        _seen_throttle[ip] = now
        if len(_seen_throttle) > 10000:
            _seen_throttle.clear()
        try:
            store.touch_seen_ip(ip)
        except Exception:
            pass

    def _auth_verify(self) -> dict:
        """Web 门禁验证：校验密钥；失败次数达阈值后强制先过验证码。

        与 /api/* 的常规鉴权共用 login_guard 失败计数：
        - 累计错 CAPTCHA_FAIL_THRESHOLD 次后，必须携带有效验证码才校验密钥；
        - 验证码一次性（防重放），验证码错误同样计一次失败，累计达 AUTH_FAIL_LIMIT 次永久封禁。
        """
        payload = self._body(max_mb=0.1)
        key = str(payload.get("key", ""))
        ip = getattr(self, "_client_ip", self.client_address[0])
        login_guard.check(ip)
        need_captcha = login_guard.fail_count(ip) >= config.CAPTCHA_FAIL_THRESHOLD
        if need_captcha:
            if not captcha.verify(str(payload.get("captcha_id", "")),
                                  str(payload.get("captcha_code", ""))):
                login_guard.record_failure(ip)
                log(f"安全：门禁验证码错误 ip={ip}")
                raise ApiError(403, "captcha_invalid",
                               "验证码错误，请输入新验证码后重试",
                               {"captcha_required": True})
        key_ok = bool(key) and (
            hmac.compare_digest(key, config.API_KEY)
            or bool(config.API_KEY_PREVIOUS) and hmac.compare_digest(key, config.API_KEY_PREVIOUS)
        )
        if not key_ok:
            login_guard.record_failure(ip)
            log(f"安全：门禁密钥错误 ip={ip}")
            raise ApiError(401, "unauthorized", "API Key 不正确",
                           {"captcha_required":
                            login_guard.fail_count(ip) >= config.CAPTCHA_FAIL_THRESHOLD})
        login_guard.clear(ip)
        log(f"安全：门禁验证通过 ip={ip}")
        return {"ok": True}

    def _handle(self, method: str):
        self._response_started = False  # 每个请求独立判断是否已开始发送响应
        parsed = urlparse(self.path)
        path, query = parsed.path, parse_qs(parsed.query)
        rid = self._request_id()
        self._rid = rid  # F-53：成功响应也会带上，客户端可用 X-Request-ID 关联
        try:
            if method == "GET" and path == "/health":
                return self._send(200, {
                    "status": "ok",
                    "version": config.VERSION,
                    "components": {"api": "ok", "database": "ok", "scheduler": "ok"},
                })
            # 首页是不含密钥的静态表单，放行；密钥只在 API 请求头中传递，
            # 这样即使 ALLOW_QUERY_KEY=false，浏览器也能打开界面并正常调用。
            if method == "GET" and path == "/":
                return self._html(_load_index())
            if method == "GET" and path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            # ---- Web 门禁（免鉴权但限流）：先验密钥再看页面；错 3 次强制验证码 ----
            if method == "GET" and path == "/api/captcha":
                self._throttle_gate()
                return self._send(200, captcha.new())
            if method == "POST" and path == "/api/auth/verify":
                self._throttle_gate()
                return self._send(200, self._auth_verify())
            self._guard(query)

            if method == "GET" and path == "/api/system/status":
                return self._send(200, self._system_status())
            # ---- 服务端版本与镜像更新（V1.6.6）----
            if method == "GET" and path == "/api/server/info":
                return self._send(200, self._server_info())
            if method == "GET" and path == "/api/server/check-update":
                return self._send(200, self._server_update_check(
                    refresh="refresh=1" in query))
            if method == "GET" and path == "/api/app/version":
                return self._send(200, self._app_version(query))
            if method == "GET" and path == "/api/app/download":
                return self._download_apk()
            if method == "GET" and path == "/api/printers":
                return self._send(200, {"printers": printer.list_printers()})
            if method == "GET" and path == "/api/device/status":
                return self._send(200, printer.get_device_status(refresh="refresh=1" in query))
            # ---- 墨水监控 ----
            if method == "GET" and path == "/api/ink":
                return self._send(200, ink.get_monitor().snapshot())
            if method == "GET" and path == "/api/ink/history":
                try:
                    hours = max(1, min(24 * 365, int(query.get("hours", ["168"])[0])))
                except ValueError:
                    hours = 168
                label = (query.get("label", [""])[0] or "").upper()
                return self._send(200, self._ink_history(hours, label))
            if method == "GET" and path == "/api/monitor/status":
                monitor = ink.get_monitor()
                return self._send(200, {**monitor.status(), "alerts": monitor.store.recent_alerts(20)})
            if method == "POST" and path == "/api/monitor/poll":
                return self._send(200, ink.get_monitor().poll_once(notify_enabled=True))
            if method == "POST" and path == "/api/notify/test":
                result = ink.notify(
                    "家庭打印服务 · 通知测试",
                    f"这是一条测试通知。\n设备：{config.PRINTER_HOST}\n版本：{config.VERSION}",
                    "info",
                )
                return self._send(200, result)
            # ---- 设置中心 ----
            if method == "GET" and path == "/api/settings":
                return self._send(200, settings.public())
            if method == "POST" and path == "/api/settings":
                try:
                    settings.patch(self._body())
                except ValueError as exc:
                    raise invalid_parameter(str(exc))
                log("设置已更新: " + json.dumps(settings.load(), ensure_ascii=False))
                return self._send(200, settings.public())
            if method == "POST" and path == "/api/settings/reset":
                settings.reset()
                log("设置已恢复出厂默认值")
                return self._send(200, settings.public())
            # ---- 打印文件备份 ----
            if method == "GET" and path == "/api/files/stats":
                return self._send(200, archive.stats(settings.get("files", "keep_days", 365)))
            if method == "GET" and path == "/api/files":
                return self._send(200, archive.list(
                    limit=int((query.get("limit", ["50"])[0]) or 50),
                    offset=int((query.get("offset", ["0"])[0]) or 0),
                    keyword=(query.get("q", [""])[0] or "").strip(),
                    job_id=(query.get("job_id", [""])[0] or "").strip(),
                ))
            m = re.fullmatch(r"/api/files/([0-9a-f]{6,32})/download", path)
            if method == "GET" and m:
                item = archive.get(m.group(1))
                if not item or not item["exists"]:
                    raise ApiError(404, "not_found", "备份文件不存在或已被清理")
                # stored_path 为相对 BACKUPS_DIR 的路径（V1.4 起兼容旧绝对路径记录）
                stored_raw = Path(item["stored_path"])
                stored = (stored_raw if stored_raw.is_absolute()
                          else config.BACKUPS_DIR / stored_raw).resolve()
                if not stored.is_relative_to(config.BACKUPS_DIR.resolve()):
                    raise ApiError(403, "forbidden", "非法路径")
                return self._download(stored, item["filename"])
            # 备份服务端预览：备份文件直接过统一预览引擎，客户端只拉页面图片
            m = re.fullmatch(r"/api/files/([0-9a-f]{6,32})/preview", path)
            if method == "POST" and m:
                item = archive.get(m.group(1))
                if not item or not item["exists"]:
                    raise ApiError(404, "not_found", "备份文件不存在或已被清理")
                stored_raw = Path(item["stored_path"])
                stored = (stored_raw if stored_raw.is_absolute()
                          else config.BACKUPS_DIR / stored_raw).resolve()
                if not stored.is_relative_to(config.BACKUPS_DIR.resolve()):
                    raise ApiError(403, "forbidden", "非法路径")
                data = stored.read_bytes()
                try:
                    meta = preview.create(item.get("filename") or "backup.pdf", data)
                except preview.PreviewError as e:
                    raise ApiError(e.status, e.code, e.message, e.extra)
                meta["source"] = "backup"
                log(f"备份 {m.group(1)} 已生成服务端预览 {meta.get('preview_id')}")
                return self._send(201, meta)
            m = re.fullmatch(r"/api/files/([0-9a-f]{6,32})", path)
            if method == "DELETE" and m:
                if not archive.delete(m.group(1)):
                    raise ApiError(404, "not_found", "备份文件不存在")
                return self._send(200, {"deleted": True, "id": m.group(1)})
            if method == "GET" and path == "/api/usage":
                try:
                    days = int(query.get("days", ["30"])[0])
                except ValueError:
                    days = 30
                return self._send(200, store.usage_stats(days))
            if method == "GET" and path == "/api/jobs":
                return self._send(200, self._list_jobs(query))
            if method == "GET" and path == "/api/queue":
                rows = store.list_jobs(status="queued", limit=200)
                return self._send(200, {"queue": [
                    {"job_id": r["job_id"], "created_at": r["created_at"], "type": r["type"],
                     "printer": r["printer"], "filename": r["filename"]} for r in rows
                ], "queued_count": store.queued_count()})
            if method == "POST" and path == "/api/print":
                return self._send(202, self._submit_print(query))
            # ---- 预览：Web/App 看的是服务端渲染的同一份，打印也用它 ----
            if method == "POST" and path == "/api/preview":
                return self._send(201, self._create_preview())
            if path.startswith("/api/preview/"):
                return self._preview_route(method, path, query)
            if method == "POST" and path == "/api/print/batch":
                return self._send(202, self._submit_batch(query))
            if method == "POST" and path == "/api/scan":
                return self._send(202, self._submit_scan())
            if method == "POST" and path == "/api/admin/scan-capabilities":
                return self._send(200, self._probe_scan())
            if method == "GET" and path.startswith("/download/"):
                return self._download_file(unquote(path[len("/download/"):]))
            if method == "GET" and path.startswith("/api/jobs/"):
                return self._send(200, self._job_detail(unquote(path[len("/api/jobs/"):])))
            if method == "DELETE" and path.startswith("/api/jobs/"):
                return self._send(200, self._cancel_job(unquote(path[len("/api/jobs/"):])))
            m = re.fullmatch(r"/api/jobs/([0-9a-f]+)/retry", path)
            if method == "POST" and m:
                return self._send(202, self._retry_job(m.group(1)))
            # F-47：unknown 任务人工修订（A-44）
            m = re.fullmatch(r"/api/jobs/([0-9a-f]+)/confirm", path)
            if method == "POST" and m:
                return self._send(200, self._confirm_job(m.group(1)))
            # F-55：数据库备份状态 / 立即备份 / 完整性校验
            if method == "GET" and path == "/api/admin/backup":
                return self._send(200, backup.status())
            if method == "POST" and path == "/api/admin/backup":
                return self._send(200, backup.backup_now())
            m = re.fullmatch(r"/api/admin/backup/verify", path)
            if method == "POST" and m:
                payload = self._body(max_mb=1)
                return self._send(200, backup.verify(str(payload.get("dir", "")).strip()))
            # F-58：封禁 IP 管理（查看 / 手动封禁 / 解封）
            if method == "GET" and path == "/api/admin/bans":
                bans = store.list_banned_ips()
                for b in bans:  # 封禁列表顺带带上已缓存的归属地
                    geo = store.get_geo(b["ip"])
                    if geo:
                        b["geo"] = {k: geo.get(k) for k in
                                    ("country", "region", "city", "isp", "source")}
                return self._send(200, {
                    "bans": bans,
                    "threshold": config.AUTH_FAIL_LIMIT,
                    "window_seconds": config.AUTH_FAIL_WINDOW_SECONDS,
                })
            if method == "POST" and path == "/api/admin/bans":
                return self._send(200, self._ban_ip_body())
            m = re.fullmatch(r"/api/admin/bans/([^/]+)", path)
            if method == "DELETE" and m:
                return self._send(200, self._unban_ip(unquote(m.group(1))))
            # F-59：访问 IP 列表与归属地查询
            if method == "GET" and path == "/api/admin/ips":
                return self._send(200, {"ips": store.list_seen_ips(200),
                                        "enabled": config.IP_GEO_ENABLED})
            if method == "POST" and path == "/api/admin/ips/lookup":
                return self._send(200, self._ip_lookup())
            if method == "GET" and path.startswith("/api/scan/"):
                return self._send(200, self._job_detail(unquote(path[len("/api/scan/"):]), expect_scan=True))
            m = re.fullmatch(r"/api/printers/([^/]+)/capabilities", path)
            if method == "GET" and m:
                return self._send(200, printer.get_capabilities(unquote(m.group(1)),
                                                                refresh="refresh=1" in query))
            raise ApiError(404, "not_found", "接口不存在")
        except ApiError as e:
            if getattr(self, "_response_started", False):
                # 响应头已发出（如下载中途出错），再发第二个状态行会污染连接，只能断开
                log(f"[{rid}] 响应中途失败，丢弃错误响应: {e.message}")
            else:
                headers = []
                if e.http_status == 429:
                    retry_after = 60
                    details = e.details if isinstance(e.details, dict) else {}
                    if details.get("retry_after_seconds"):
                        retry_after = int(details["retry_after_seconds"])
                    headers.append(("Retry-After", str(retry_after)))
                self._send(e.http_status, e.to_dict(rid), extra_headers=headers)
        except Exception as e:
            log(f"[{rid}] 未处理异常: {type(e).__name__}: {e}")
            if not getattr(self, "_response_started", False):
                self._send(500, internal_error().to_dict(rid))

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")

    # ---- 任务提交 ----
    def _validate_common(self, payload: dict) -> dict:
        type_ = str(payload.get("type", "")).lower()
        if type_ not in ("text", "file", "raw"):
            raise invalid_parameter("type 只能是 text / file / raw")
        copies = payload.get("copies")
        if copies is None:
            copies = settings.get("print", "copies", 1)
        try:
            copies = int(copies)
        except (ValueError, TypeError):
            raise invalid_parameter("copies 必须是整数")
        if not 1 <= copies <= 50:
            raise invalid_parameter("copies 必须在 1–50 之间")

        raw_socket = bool(payload.get("raw_socket", False))
        if raw_socket and type_ != "raw":
            raise invalid_parameter("raw_socket=true 只能与 type=raw 一起使用")
        if payload.get("fit_to_page") and payload.get("scale") is not None:
            raise conflicting_options("fit_to_page 与 scale 不能同时使用")

        media = payload.get("media_size")
        if media == "custom":
            w, h = payload.get("custom_width_mm"), payload.get("custom_height_mm")
            try:
                w, h = float(w), float(h)
            except (ValueError, TypeError):
                raise invalid_parameter("media_size=custom 时必须提供自定义宽高")
            if not 88.9 <= w <= 215.9 or not 127 <= h <= 355.6:
                raise invalid_parameter("自定义纸张尺寸超出设备支持范围")

        params = {}
        for key in ("duplex", "media_size", "media_type", "color_mode", "print_quality",
                    "orientation", "borderless", "fit_to_page", "scale", "page_ranges",
                    "allow_fallback", "job_name", "raw_format", "custom_width_mm",
                    "custom_height_mm", "document_title"):
            if key in payload:
                params[key] = payload[key]
        params = with_print_defaults(params)
        if type_ in ("text", "file"):
            printer.build_lp_options(params, allow_fallback=bool(payload.get("allow_fallback", False))
                                     or bool(params.get("allow_fallback")))
        return {"type": type_, "copies": copies, "params": params, "raw_socket": raw_socket}

    def _write_upload(self, data: bytes, filename: str, type_: str) -> Path:
        security.check_storage()
        name = security.sanitize_filename(filename, "job.bin")
        path = config.UPLOADS_DIR / f"{secrets.token_hex(12)}_{name}"
        path.write_bytes(data)
        if type_ in ("file", "raw"):
            kind, mime, confidence = security.detect_file_kind(path)
            if kind == "unknown" and type_ == "file":
                path.unlink(missing_ok=True)
                raise unsupported_format("无法识别文件类型", {"filename": name})
            if type_ == "raw" and kind in ("pdf", "office", "image"):
                path.unlink(missing_ok=True)
                raise invalid_parameter("type=raw 不允许发送 PDF/Office/图片，请使用 type=file")
        return path

    # ---- 预览：一次解析，Web / App 看到的是服务端同一份，打印也用它 ----

    @staticmethod
    def _public_meta(meta: dict) -> dict:
        """对外结构：去掉服务端绝对路径，补前端要用的 URL（都需带鉴权头访问）。"""
        pid = str(meta.get("preview_id", ""))
        out = {k: v for k, v in meta.items() if k != "source_path"}
        out["urls"] = {
            "meta": f"/api/preview/{pid}",
            "document": f"/api/preview/{pid}/document.pdf",
            "page": f"/api/preview/{pid}/pages/{{page}}",
            "thumbnail": f"/api/preview/{pid}/thumbnail?page={{page}}",
        }
        return out

    def _create_preview(self) -> dict:
        # base64 会把体积放大 1.33 倍，按解码后的上限放宽请求体
        payload = self._body(max_mb=config.MAX_BODY_MB * 1.45)
        filename = security.sanitize_filename(str(payload.get("filename", "")), "preview.pdf")
        try:
            data = base64.b64decode(str(payload.get("content", "")), validate=True)
        except (binascii.Error, ValueError):
            raise invalid_parameter("content 不是合法 base64")
        # F-56：orientation 参数可覆盖图片横竖自动判定（portrait/landscape，留空自动）
        orientation = str(payload.get("orientation", "")).strip().lower()
        try:
            meta = preview.create(filename, data, client=getattr(self, "_client_ip", ""),
                                  orientation=orientation)
        except preview.PreviewError as e:
            raise ApiError(e.status, e.code, e.message, e.extra)
        log(f"预览 {meta['preview_id']} 已创建：{filename} "
            f"{meta['page_count']} 页 {meta['page_size']['width_mm']}×{meta['page_size']['height_mm']}mm")
        return self._public_meta(meta)

    def _preview_route(self, method: str, path: str, query: dict):
        rest = unquote(path[len("/api/preview/"):])
        parts = rest.split("/")
        pid = parts[0] if parts else ""
        if len(parts) == 1 and pid == "stats" and method == "GET":
            return self._send(200, preview.stats())
        try:
            if len(parts) == 1:
                if method == "GET":
                    return self._send(200, self._public_meta(preview.get(pid)))
                if method == "DELETE":
                    return self._send(200, {"deleted": preview.delete(pid), "preview_id": pid})
                raise ApiError(405, "method_not_allowed", "不支持的方法")
            if len(parts) == 2 and parts[1] == "document.pdf":
                data, name = preview.document_pdf(pid)
                return self._send_binary(data, "application/pdf", name,
                                         inline=True, cache_seconds=300)
            if len(parts) == 3 and parts[1] == "pages":
                data = preview.render_page(pid, int(parts[2]))
                return self._send_binary(data, "image/png", cache_seconds=3600)
            if len(parts) == 2 and parts[1] == "thumbnail":
                page_no = int((query.get("page") or ["1"])[0] or 1)
                data = preview.render_thumb(pid, page_no)
                mime = "image/jpeg" if data[:2] == b"\xff\xd8" else "image/png"
                return self._send_binary(data, mime, cache_seconds=3600)
            raise ApiError(404, "not_found", "接口不存在")
        except preview.PreviewError as e:
            raise ApiError(e.status, e.code, e.message, e.extra)
        except (TypeError, ValueError):
            raise invalid_parameter("页码必须是整数")

    def _submit_print(self, query: dict) -> dict:
        payload = self._body(max_mb=config.MAX_BODY_MB * 1.45)
        info = self._validate_common(payload)
        idempotency_key = self.headers.get("Idempotency-Key", "").strip()[:200]
        force_new = bool(payload.get("force_new", False))
        req_hash = security.request_hash(payload)

        # ---- F-46：幂等（唯一索引 + TTL + 并发兜底）----
        if idempotency_key and not force_new:
            existing = store.find_idempotency(idempotency_key, req_hash,
                                              ttl_hours=config.IDEMPOTENCY_TTL_HOURS)
            if existing and existing.get("__conflict__"):
                raise idempotency_conflict("相同 Idempotency-Key 对应不同请求内容")
            if existing:
                return self._job_response(existing, reused=True)

        if store.queued_count() >= config.MAX_QUEUE_LENGTH:
            raise queue_full()

        type_ = info["type"]
        preview_meta = None
        print_data: bytes | None = None
        preview_id = str(payload.get("preview_id", "")).strip()
        if preview_id:
            # 用预览时确认过的那份文件打印，杜绝「预览 A、实际打 B」
            if type_ != "file":
                raise invalid_parameter("preview_id 仅适用于 type=file")
            # F-49：SHA-256 从可选变必填，用户确认的就是即将打印的
            expect = str(payload.get("preview_sha256", "")).strip().lower()
            if not expect:
                raise invalid_parameter(
                    "带 preview_id 提交时必须携带 preview_sha256（预览响应中有）")
            try:
                data, preview_meta = preview.source_bytes(preview_id)
            except preview.PreviewError as e:
                raise ApiError(e.status, e.code, e.message, e.extra)
            if expect != str(preview_meta.get("sha256", "")).lower():
                raise ApiError(409, "preview_mismatch",
                               "文件内容与预览时不一致，请重新预览后再提交")
            filename = security.sanitize_filename(
                str(preview_meta.get("filename") or "preview.pdf"), "preview.pdf")
            # F-49：图片任务固定用服务端排版好的 document.pdf（Web 预览的就是这份），
            # 避免「预览是 A4 排版、CUPS 自己排另一版」的所见非所印
            if preview_meta.get("format") == "image":
                print_data, _ = preview.document_pdf(preview_id)
        elif type_ == "text":
            encoding = str(payload.get("encoding", "base64")).lower()
            if encoding == "base64":
                try:
                    data = base64.b64decode(str(payload.get("content", "")), validate=True)
                except (binascii.Error, ValueError):
                    raise invalid_parameter("content 不是合法 base64")
            else:
                data = str(payload.get("content", "")).encode("utf-8")
            filename = "job.txt"
        else:
            try:
                data = base64.b64decode(str(payload.get("content", "")), validate=True)
            except (binascii.Error, ValueError):
                raise invalid_parameter("content 不是合法 base64")
            filename = security.sanitize_filename(str(payload.get("filename", "")), "job.bin")

        if not data:
            raise invalid_parameter("打印内容为空")
        if len(data) > config.MAX_BODY_MB * 1024 * 1024:
            raise payload_too_large()

        if type_ == "raw" and str(info["params"].get("raw_format", "")).lower() not in ("pcl", "escpos", "other"):
            raise invalid_parameter("type=raw 时必须显式声明 raw_format（pcl / escpos / other）")
        if payload.get("page_ranges") and type_ != "file":
            raise invalid_parameter("page_ranges 仅适用于可解析页数的文件")
        if payload.get("callback_url"):
            security.validate_callback_url(str(payload["callback_url"]))

        # F-46：无幂等键时的短窗重复提交保护（同文件+份数+打印机）；
        # force_new=true 表示用户明确要再打一份
        if not idempotency_key and not force_new and type_ in ("file", "text"):
            dup = store.find_duplicate(
                hashlib.sha256(data).hexdigest(), info["copies"],
                str(payload.get("printer") or config.PRINTER_NAME),
                config.DUPLICATE_WINDOW_MINUTES)
            if dup:
                return self._job_response(dup, reused=True)

        printer_name = str(payload.get("printer") or config.PRINTER_NAME)
        if print_data is not None:
            # 打印文件 = 服务端排版 PDF（与预览同一份）
            path = self._write_upload(print_data, f"document_{preview_id}.pdf", "file")
            params_for_task = {**info["params"],
                               "source_sha256": preview_meta["sha256"],
                               "document_sha256": hashlib.sha256(print_data).hexdigest(),
                               "printed_document": True}
        else:
            path = self._write_upload(data, filename, type_)
            params_for_task = dict(info["params"])
            if type_ == "file":
                params_for_task["source_sha256"] = hashlib.sha256(data).hexdigest()
        if preview_meta:
            params_for_task["page_count"] = preview_meta.get("page_count", 1)
            params_for_task["preview_id"] = preview_meta["preview_id"]
            params_for_task["preview_sha256"] = preview_meta["sha256"]
            params_for_task["preview_format"] = preview_meta.get("format")
        else:
            params_for_task["page_count"] = self._page_count(path) if type_ == "file" else 1

        job_id = secrets.token_hex(8)
        job = {
            "job_id": job_id,
            "idempotency_key": idempotency_key or None,
            "request_hash": req_hash,
            "type": "print",
            "status": "queued",
            "status_source": "api",
            "stage": "queued",
            "printer": printer_name,
            "filename": path.name,
            "file_path": str(path),
            "file_sha256": security.sha256_file(path),
            "file_size": len(print_data if print_data is not None else data),
            "file_type": info["type"],
            "copies": info["copies"],
            "params_json": params_for_task,
            "client_reference": str(payload.get("client_reference", ""))[:200],
            "callback_url": str(payload.get("callback_url", "")),
            "callback_status": "pending" if payload.get("callback_url") else None,
        }
        if idempotency_key:
            created, existing = store.insert_job_idempotent(job)
            if not created and existing and not existing.get("__conflict__"):
                # 并发同键：唯一索引兜底，返回已存在的任务
                if existing.get("request_hash") != req_hash:
                    raise idempotency_conflict("相同 Idempotency-Key 对应不同请求内容")
                return self._job_response(existing, reused=True)
        else:
            store.create_job(job)
        log(f"任务 {job_id} 已登记 type={info['type']}"
            + ("（打印 document.pdf）" if print_data is not None else ""))
        archived = archive.save(path, filename=filename, job_id=job_id, file_type=info["type"],
                                pages=params_for_task.get("page_count"),
                                printer=printer_name)
        if archived:
            log(f"任务 {job_id} 原件已备份 archive={archived['id']} ({archived['size']} bytes)")
        return self._job_response(store.get_job(job_id))

    def _submit_batch(self, query: dict) -> dict:
        """V1.4 F-51：batch_id + 逐文件明细（batch_items）+ 幂等 + skip_invalid。

        语义保持「合并为一份 PDF 打印」（审计决策 4）：顺序由 seq 保证，逐文件
        status 记录 merged / skipped_invalid / failed；整体打印状态由合并 job 承载。
        """
        payload = self._body(max_mb=config.MAX_BATCH_TOTAL_MB * 1.45)
        idempotency_key = self.headers.get("Idempotency-Key", "").strip()[:200]
        req_hash = security.request_hash(payload)
        if idempotency_key:
            existing = store.find_idempotency(idempotency_key, req_hash,
                                              ttl_hours=config.IDEMPOTENCY_TTL_HOURS)
            if existing and existing.get("__conflict__"):
                raise idempotency_conflict("相同 Idempotency-Key 对应不同批次内容")
            if existing:
                return self._job_response(existing, reused=True)
        if store.queued_count() >= config.MAX_QUEUE_LENGTH:
            raise queue_full()

        files = payload.get("files")
        if not isinstance(files, list) or not files:
            raise invalid_parameter("files 必须是非空数组")
        if len(files) > config.MAX_FILES_PER_BATCH:
            raise payload_too_large(f"批量文件数超过 {config.MAX_FILES_PER_BATCH}")
        fail_fast = bool(payload.get("fail_fast", True))
        skip_invalid = str(payload.get("mode", "")) == "skip_invalid"
        written: list[tuple[int, Path]] = []   # (files 下标, 落盘路径)
        items: list[dict] = []
        total = 0
        merged: Path | None = None     # 在 try 前初始化，finally 安全引用
        committed = False              # 任务登记成功后才为 True
        try:
            for idx, item in enumerate(files):
                name = str(item.get("filename", f"file{idx + 1}.pdf"))
                try:
                    data = base64.b64decode(str(item.get("content", "")), validate=True)
                except (binascii.Error, ValueError):
                    if fail_fast:
                        raise invalid_parameter(
                            f"第 {idx + 1} 个文件 content 不是合法 base64")
                    items.append({"seq": idx, "filename": name, "status": "failed",
                                  "error": "base64 解码失败"})
                    continue
                total += len(data)
                if total > config.MAX_BATCH_TOTAL_MB * 1024 * 1024:
                    raise payload_too_large("批量文件总大小超限")
                # 先落盘，再用 pdfinfo 逐文件校验（poppler 的 pdfinfo 不支持 stdin）
                path = self._write_upload(data, name, "file")
                written.append((idx, path))
                pages = None
                if not config.DRY_RUN:
                    try:
                        pinfo = subprocess.run(["pdfinfo", str(path)], capture_output=True,
                                               text=True, timeout=20)
                        m = re.search(r"Pages:\s+(\d+)", pinfo.stdout)
                        pages = int(m.group(1)) if m else None
                        if pinfo.returncode != 0:
                            msg = f"不是有效 PDF（{(pinfo.stderr or '').strip()[:120]}）"
                            if skip_invalid:
                                items.append({"seq": idx, "filename": name, "size": len(data),
                                              "status": "skipped_invalid", "error": msg})
                                continue
                            raise unsupported_format(f"无法处理 {name}：{msg}")
                    except (FileNotFoundError, subprocess.TimeoutExpired):
                        pass  # poppler 缺失时退回魔数检测
                items.append({"seq": idx, "filename": name,
                              "sha256": hashlib.sha256(data).hexdigest(),
                              "size": len(data), "pages": pages, "status": "merged"})
            if not written:
                raise unsupported_format("没有可用文件")
            for idx, p in written:
                kind, _, _ = security.detect_file_kind(p)
                if p.suffix.lower() != ".pdf" or kind != "pdf":
                    if skip_invalid:
                        next(it for it in items if it["seq"] == idx).update(
                            status="skipped_invalid", error="魔数检测不是 PDF")
                        continue
                    raise unsupported_format(f"批量合并仅支持 PDF，无法处理 {p.name}")
            written = [(i, p) for i, p in written
                       if next((it for it in items if it["seq"] == i), {}).get("status") == "merged"]
            if not written:
                raise unsupported_format("所有文件均无效，无法合并")

            merged = config.UPLOADS_DIR / f"batch_{secrets.token_hex(12)}.pdf"
            if not config.DRY_RUN:
                r = subprocess.run(["pdfunite"] + [str(p) for _, p in written] + [str(merged)],
                                   capture_output=True, text=True, timeout=120)
                if r.returncode != 0:
                    raise unsupported_format("PDF 合并失败", {"detail": r.stderr[:300]})
            else:
                merged.write_bytes(written[0][1].read_bytes())

            params = {k: payload[k] for k in payload if k in (
                "duplex", "media_size", "color_mode", "print_quality", "copies", "allow_fallback")}
            params = with_print_defaults(params)
            self._validate_common({"type": "file", **params})
            params["page_count"] = self._page_count(merged)
            batch_id = "b" + secrets.token_hex(10)
            job_id = secrets.token_hex(8)
            job = {
                "job_id": job_id, "idempotency_key": idempotency_key or None,
                "request_hash": req_hash, "type": "batch", "status": "queued",
                "status_source": "api", "stage": "queued",
                "printer": str(payload.get("printer") or config.PRINTER_NAME),
                "filename": merged.name, "file_path": str(merged),
                "file_sha256": security.sha256_file(merged),
                "file_size": merged.stat().st_size,
                "copies": int(payload.get("copies") or settings.get("print", "copies", 1)),
                "params_json": params,
                "client_reference": str(payload.get("client_reference", ""))[:200],
                "batch_id": batch_id,
            }
            if idempotency_key:
                created, existing = store.insert_job_idempotent(job)
                if not created and existing and not existing.get("__conflict__"):
                    if existing.get("request_hash") != req_hash:
                        raise idempotency_conflict("相同 Idempotency-Key 对应不同批次内容")
                    return self._job_response(existing, reused=True)
            else:
                store.create_job(job)
            committed = True
            store.add_batch_items(batch_id, items)
            log(f"批量任务 {job_id}（batch={batch_id}）已登记："
                f"{len([i for i in items if i['status'] == 'merged'])}/{len(files)} 个文件合并")
            archive.save(merged, filename=f"批量合并_{batch_id}.pdf", job_id=job_id,
                         file_type="batch", pages=params.get("page_count"),
                         printer=job["printer"])
            resp = self._job_response(store.get_job(job_id))
            resp["batch_id"] = batch_id
            resp["items"] = store.get_batch_items(batch_id)
            resp["item_counts"] = store.batch_counts(batch_id)
            return resp
        finally:
            # F-51：任务未成功登记时，本次落盘的临时文件与合并稿立即清理（不留垃圾）
            if not committed:
                for _, p in written:
                    p.unlink(missing_ok=True)
                if merged is not None:
                    merged.unlink(missing_ok=True)
            elif not config.DRY_RUN:
                # 已登记：被合并的原件不再需要，只保留合并稿
                for _, p in written:
                    p.unlink(missing_ok=True)

    def _page_count(self, path: Path) -> int:
        if config.DRY_RUN:
            return 1
        try:
            r = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True, timeout=20)
            m = re.search(r"Pages:\s+(\d+)", r.stdout)
            if m:
                n = int(m.group(1))
                if n > config.MAX_PDF_PAGES:
                    raise payload_too_large("PDF 页数超限")
                return n
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        return 1

    def _submit_scan(self) -> dict:
        raise ApiError(503, "scan_not_verified", "扫描后端尚未完成实机验证，未开放扫描接口；请先调用 /api/admin/scan-capabilities")

    def _probe_scan(self) -> dict:
        import socket
        results = {}
        probes = {
            "escl_http": (config.PRINTER_HOST, 80, "/eSCL/ScannerCapabilities"),
            "escl_https": (config.PRINTER_HOST, 443, "/eSCL/ScannerCapabilities"),
            "ews_http": (config.PRINTER_HOST, 80, "/"),
            "wsd_http": (config.PRINTER_HOST, 5357, "/wsdapi"),
        }
        for name, (host, port, path) in probes.items():
            entry = {"available": False, "scan_tested": False, "detail": ""}
            try:
                with socket.create_connection((host, port), timeout=3):
                    entry["available"] = True
                    entry["detail"] = f"tcp {port} 可达（协议内容未验证）"
            except OSError as e:
                entry["detail"] = str(e)[:120]
            results[name] = entry
        with _scan_lock:
            _scan_capabilities.update({
                "probed_at": now_iso(),
                "protocols": results,
                "note": "端口可达不等于扫描能力可用；scan_tested=false 时不会开放扫描接口。",
            })
        return _scan_capabilities

    def _job_response(self, job: dict, reused: bool = False) -> dict:
        return {
            "job_id": job["job_id"],
            "id": job["job_id"],
            "status": job["status"],
            "accepted": True,
            "reused": reused,
            "created_at": job["created_at"],
            "printer": job.get("printer"),
            "filename": job.get("filename"),
            "status_url": f"/api/jobs/{job['job_id']}",
        }

    def _job_detail(self, jid: str, expect_scan: bool = False) -> dict:
        job = store.get_job(jid)
        if not job or (expect_scan and job.get("type") != "scan"):
            raise job_not_found(jid)
        try:
            params = json.loads(job.get("params_json") or "{}")
        except (ValueError, TypeError):
            params = {}
        result = {
            "job_id": job["job_id"], "type": job["type"], "status": job["status"],
            "status_source": job.get("status_source"), "printer": job.get("printer"),
            "filename": job.get("filename"), "copies": job.get("copies"),
            "created_at": job.get("created_at"), "started_at": job.get("started_at"),
            "updated_at": job.get("updated_at"), "finished_at": job.get("finished_at"),
            "backend_job_id": job.get("backend_job_id"), "error_code": job.get("error_code"),
            "error_message": job.get("error_message"),
            "client_reference": job.get("client_reference"),
            "callback_status": job.get("callback_status"),
            "retryable": (job["type"] == "print"
                          and job["status"] in ("failed", "cancelled", "unknown")),
            "params": params, "events": store.get_events(jid),
        }
        if job["type"] == "scan" and job["status"] == "completed":
            result["download_url"] = f"/download/{jid}"
        return result

    def _list_jobs(self, query: dict) -> dict:
        def first(name, default=""):
            return query.get(name, [default])[0]
        try:
            limit = int(first("limit", "50"))
        except ValueError:
            limit = 50
        jobs = store.list_jobs(
            limit=limit, status=first("status"), type_=first("type"),
            since=first("since"), until=first("until"),
            client_reference=first("client_reference"), cursor=first("cursor"),
        )
        return {
            "jobs": [{
                "job_id": j["job_id"], "type": j["type"], "status": j["status"],
                "created_at": j["created_at"], "updated_at": j["updated_at"],
                "printer": j.get("printer"), "filename": j.get("filename"),
                "copies": j.get("copies"), "error_code": j.get("error_code"),
                "error_message": j.get("error_message"),
            } for j in jobs],
            "next_cursor": jobs[-1]["created_at"] if len(jobs) >= limit else None,
        }

    def _cancel_job(self, jid: str) -> dict:
        result = store.request_cancel(jid)
        if result == "job_not_found":
            raise job_not_found(jid)
        if result == "cannot_cancel":
            raise invalid_job_state("任务已处于终态，不能取消")
        return {"job_id": jid, "cancel_result": result, "status_url": f"/api/jobs/{jid}"}

    def _retry_job(self, jid: str) -> dict:
        """失败任务一键重试：用原始文件新建一个任务，历史任务保持原样可追溯。"""
        job = store.get_job(jid)
        if not job:
            raise job_not_found(jid)
        if job["type"] != "print":
            raise invalid_job_state("仅打印任务支持重试")
        if job["status"] not in ("failed", "cancelled", "unknown"):
            raise invalid_job_state("只有失败、已取消或状态未知的任务可以重试")

        # 优先用原始上传文件；已被清理时退回打印文件备份（保留期见设置页 keep_days）
        source = None
        upload = Path(job.get("file_path") or "")
        if upload.is_file():
            source = upload
        else:
            items = (archive.list(limit=1, job_id=jid) or {}).get("items") or []
            if items and items[0].get("exists"):
                raw = Path(items[0]["stored_path"])
                candidate = raw if raw.is_absolute() else config.BACKUPS_DIR / raw
                if candidate.is_file():
                    source = candidate
        if source is None:
            raise ApiError(409, "source_missing",
                           "原始文件已被清理，无法重试；请重新上传该文件后再打印")

        data = source.read_bytes()
        try:
            params = json.loads(job.get("params_json") or "{}")
        except (ValueError, TypeError):
            params = {}
        filename = security.sanitize_filename(job.get("filename") or source.name, "retry.pdf")
        security.check_storage()
        new_id = secrets.token_hex(8)
        target = config.UPLOADS_DIR / f"{secrets.token_hex(12)}_{filename}"
        target.write_bytes(data)
        store.create_job({
            "job_id": new_id,
            "type": "print",
            "status": "queued",
            "status_source": "api",
            "stage": "queued",
            "printer": job.get("printer") or config.PRINTER_NAME,
            "filename": target.name,
            "file_path": str(target),
            "file_sha256": hashlib.sha256(data).hexdigest(),
            "file_size": len(data),
            "file_type": job.get("file_type") or "file",
            "copies": job.get("copies") or 1,
            "params_json": params,
            "client_reference": f"retry-of:{jid}"[:200],
        })
        store.add_event(new_id, "retry", f"由失败任务 {jid} 重试创建")
        archive.save(target, filename=filename, job_id=new_id,
                     file_type=job.get("file_type") or "file",
                     pages=params.get("page_count"), printer=job.get("printer") or "")
        log(f"任务 {new_id} 由 {jid} 重试创建（源: {source}）")
        return {"job_id": new_id, "retry_of": jid, "status": "queued",
                "status_url": f"/api/jobs/{new_id}"}

    def _confirm_job(self, jid: str) -> dict:
        """F-47：把 unknown 任务人工修订为 completed / failed（仅 unknown 可修订）。"""
        payload = self._body(max_mb=1)
        decision = str(payload.get("decision", "")).strip().lower()
        note = str(payload.get("note", "")).strip()[:300]
        if decision not in ("completed", "failed"):
            raise invalid_parameter("decision 只能是 completed / failed")
        job = store.get_job(jid)
        if not job:
            raise job_not_found(jid)
        if job["status"] != "unknown":
            raise invalid_job_state(
                f"只有 unknown 状态的任务可以人工确认（当前 {job['status']}）")
        ok = store.confirm_unknown(jid, decision, note)
        if not ok:
            raise invalid_job_state("确认失败，任务状态已变化")
        log(f"任务 {jid} 人工确认 → {decision}（{note or '无备注'}）")
        return {"job_id": jid, "status": decision, "confirmed": True}

    # ---- 封禁 IP 管理（F-58）----
    def _ban_ip_body(self) -> dict:
        payload = self._body(max_mb=0.1)
        ip = str(payload.get("ip", "")).strip()
        note = str(payload.get("note", "")).strip()[:200]
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            raise invalid_parameter("ip 不是合法的 IP 地址")
        newly = login_guard.ban(ip, note or "手动封禁")
        store.add_banned_ip(ip, note or "手动封禁")  # 幂等 upsert，保证备注一致
        log(f"安全：IP {ip} 手动封禁（{note or '无备注'}）")
        return {"ip": ip, "banned": True, "already_banned": not newly}

    def _unban_ip(self, ip: str) -> dict:
        removed_db = store.remove_banned_ip(ip)
        removed_mem = login_guard.unban(ip)
        if not (removed_db or removed_mem):
            raise ApiError(404, "not_found", f"{ip} 不在封禁列表中")
        log(f"安全：IP {ip} 已解封")
        return {"ip": ip, "unbanned": True}

    def _ip_lookup(self) -> dict:
        """F-59：归属地查询。缺省解析所有缺失/过期记录，单次最多 15 个，
        避免触碰免费源的每分钟额度；ipgeo 结果写 store.ip_geo 缓存。"""
        payload = self._body(max_mb=0.1)
        if not config.IP_GEO_ENABLED:
            return {"resolved": 0, "enabled": False}
        rows = store.list_seen_ips(500)
        requested = payload.get("ips")
        if isinstance(requested, list) and requested:
            want = {str(x).strip() for x in requested[:50]}
            targets = [r for r in rows if r["ip"] in want]
        else:
            targets = rows
        resolved = 0
        for r in targets:
            if r.get("geo") and ipgeo.geo_fresh(r["geo"]):
                continue
            info = ipgeo.lookup(r["ip"])
            if info:
                store.put_geo(r["ip"], info)
                resolved += 1
            if resolved >= 15:
                break
        return {"resolved": resolved, "enabled": True}

    # ---- 内置 Android 客户端分发 ----
    @staticmethod
    def _pick_apk() -> tuple[Path, dict, str]:
        """在内置 APK 与「检查更新时自动下载的 APK」之间选 version_code 更高的一份。

        镜像更新往往滞后于仓库里的 APK（CI 先发 APK 再回写 manifest、镜像重新构建
        需要时间），自动下载的新 APK 缓存在数据卷里，取两者中版本号高的对外提供。
        返回 (路径, manifest, 来源)；一份都没有时抛 404。
        """
        candidates = []
        for source, manifest_path, dir_path in (
            ("bundled", config.APK_MANIFEST, config.APK_DIR),
            ("downloaded", config.APK_UPDATES_DIR / "manifest.json", config.APK_UPDATES_DIR),
        ):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            name = security.sanitize_filename(
                str(manifest.get("apk_file") or "home-print.apk"), "home-print.apk")
            path = dir_path / name
            try:
                if not path.is_file() or not str(path.resolve()).startswith(str(dir_path.resolve())):
                    continue
            except OSError:
                continue
            try:
                code = int(manifest.get("version_code", 0) or 0)
            except (ValueError, TypeError):
                code = 0
            candidates.append((code, path, manifest, source))
        if not candidates:
            raise ApiError(404, "apk_not_available", "服务端未内置 Android 客户端")
        candidates.sort(key=lambda c: c[0], reverse=True)
        code, path, manifest, source = candidates[0]
        return path, manifest, source

    def _apk_path(self) -> tuple[Path, dict]:
        """返回 (APK 路径, manifest)；未内置时抛出 404。"""
        path, manifest, _source = self._pick_apk()
        return path, manifest

    def _app_version(self, query: dict) -> dict:
        path, manifest, source = self._pick_apk()
        try:
            code = int(manifest.get("version_code", 0) or 0)
        except (ValueError, TypeError):
            code = 0
        result = {
            "version_code": code,
            "version_name": str(manifest.get("version_name", "0.0")),
            "changelog": str(manifest.get("changelog", "")),
            "published_at": str(manifest.get("published_at", "")),
            "available": True,
            # bundled=镜像内置；downloaded=检查更新时自动下载的新版
            "source": source,
            "download_url": "/api/app/download",
            "size": path.stat().st_size,
            "sha256": security.sha256_file(path),
        }
        current = query.get("current", [None])[0]
        if current is not None:
            try:
                result["update_available"] = code > int(current)
            except (ValueError, TypeError):
                result["update_available"] = False
        return result

    def _download_apk(self):
        path, manifest = self._apk_path()
        name = security.sanitize_filename(
            str(manifest.get("apk_file") or "home-print.apk"), "home-print.apk")
        return self._download(path, name, "application/vnd.android.package-archive")

    def _download_file(self, file_id: str):
        job = store.get_job(file_id)
        if not job or job["type"] != "scan" or job["status"] != "completed":
            raise job_not_found(file_id)
        path = Path(job.get("file_path") or "")
        if not path.exists() or not str(path.resolve()).startswith(str(config.SCANS_DIR.resolve())):
            raise job_not_found(file_id)
        return self._download(path, job.get("filename") or "scan.pdf")

    def _system_status(self) -> dict:
        import shutil
        free = shutil.disk_usage(config.BASE_DIR).free / (1024 * 1024)
        return {
            "status": "ok",
            "uptime_seconds": int(time.monotonic() - STARTED_AT),
            "components": {
                "api": "ok", "database": "ok",
                "scheduler": "ok" if worker._threads else "error",
                "storage": "ok" if free > 50 else "low",
            },
            "queue": store.count_status(),
            "storage_free_mb": round(free, 1),
            "scan_probe_at": _scan_capabilities.get("probed_at"),
            "archive": archive.stats(settings.get("files", "keep_days", 365)),
        }

    # ---------------------- 版本与镜像更新（V1.6.6） ----------------------
    @staticmethod
    def _pull_commands() -> list:
        """更新镜像的标准命令，网页与 App 都直接展示这几条。"""
        return [
            "docker compose pull",
            "docker compose up -d --force-recreate",
        ]

    def _server_info(self) -> dict:
        apk: dict = {"available": False}
        try:
            path, manifest, source = self._pick_apk()
            apk = {
                "available": True,
                "version_code": int(manifest.get("version_code", 0) or 0),
                "version_name": str(manifest.get("version_name", "")),
                "source": source,
                "size": path.stat().st_size,
            }
        except (ApiError, ValueError, TypeError):
            pass
        sha = config.BUILD_SHA
        return {
            "version": config.VERSION,
            "build": {"sha": sha, "sha_short": sha[:7], "time": config.BUILD_TIME},
            "image": config.IMAGE_REF,
            "python": platform.python_version(),
            "uptime_seconds": int(time.monotonic() - STARTED_AT),
            "apk": apk,
            "update": {
                "enabled": bool(sha),
                "repo": config.GITHUB_REPO,
                "branch": config.GITHUB_BRANCH,
                "commits_url": f"https://github.com/{config.GITHUB_REPO}/commits/{config.GITHUB_BRANCH}",
                "has_token": bool(config.GITHUB_TOKEN),
                "custom_url": bool(config.UPDATE_CHECK_URL),
                "pull_commands": self._pull_commands(),
            },
        }

    def _server_update_check(self, refresh: bool = False) -> dict:
        """对比镜像内烧入的提交号与 GitHub 分支最新提交，判断是否需要重新 pull 镜像。

        镜像不会自我更新：GitHub 构建完成只代表 registry 里的 latest 变了，
        NAS 上的容器仍是旧镜像，必须 pull + up -d --force-recreate 才会换。

        远端信息由 updatecheck 多源探测（自定义地址 → 带 token 的 API → Atom feed →
        raw → jsDelivr），避免 NAS 共享出口 IP 被 GitHub 匿名 API 限流后误报断网。
        """
        local_sha = config.BUILD_SHA
        commits_url = f"https://github.com/{config.GITHUB_REPO}/commits/{config.GITHUB_BRANCH}"
        base = {
            "local_sha": local_sha,
            "local_sha_short": local_sha[:7],
            "local_version": config.VERSION,
            "image": config.IMAGE_REF,
            "repo": config.GITHUB_REPO,
            "branch": config.GITHUB_BRANCH,
            "commits_url": commits_url,
            "pull_commands": self._pull_commands(),
        }
        if not local_sha:
            return {**base, "checked": False, "reason": "no_build_sha",
                    "message": "当前镜像没有构建号（本地构建或 1.6.6 之前的镜像），没法比对提交。",
                    "hint": "直接执行下面的拉取命令即可更新；拉取后本卡片会显示构建号。"}

        now = time.time()
        with _update_lock:
            cached = _update_cache["data"]
            if cached and not refresh:
                if cached.get("checked"):
                    if now - _update_cache["at"] < config.UPDATE_CHECK_TTL:
                        # 缓存命中也附带最新的 APK 更新状态（后台下载可能刚完成）
                        return {**cached, "apk_update": _apk_state_snapshot()}
                elif now - _update_cache["fail_at"] < 30:
                    # 失败只挡 30 秒，避免网页连点反复打外网
                    return {**cached, "apk_update": _apk_state_snapshot()}

        got = updatecheck.check(
            config.GITHUB_REPO,
            branch=config.GITHUB_BRANCH,
            token=config.GITHUB_TOKEN,
            custom_url=config.UPDATE_CHECK_URL,
            timeout=config.UPDATE_CHECK_TIMEOUT,
        )

        # 远端可达时顺带检查 APK 是否有新版本：有则后台下载缓存到数据卷，
        # 即使镜像没更新，网页 / App 的下载入口也能拿到最新 APK
        if got.get("ok"):
            _maybe_start_apk_update()

        if not got.get("ok"):
            reason = got.get("reason") or "unknown"
            hints = {
                "rate_limited": "GitHub API 对这个出口 IP 限流了（NAS 多是运营商共享 IP，匿名配额只有 60 次/小时）。"
                                "三个免配额源（Atom / raw / jsDelivr）也都没成功。"
                                "可在 docker-compose.yml 里加 GITHUB_TOKEN 提到 5000 次/小时，"
                                "或设 UPDATE_CHECK_URL 指向自己的中转；不处理也不影响使用，直接执行下面的命令即可。",
                "network": "这个容器访问不到 GitHub（DNS 污染、没有外网或防火墙拦截）。"
                           "可设 UPDATE_CHECK_URL 指向能访问的中转/内网静态文件；"
                           "或直接执行下面的拉取命令，NAS 能拉到 GHCR 镜像就够了。",
            }
            result = {
                **base,
                "checked": False,
                "reason": reason,
                "message": hints.get(reason, "检查失败，所有数据源都不可用。"),
                "hint": "手动比对：把下面的镜像构建号与本机浏览器打开的 "
                        f"{commits_url} 最新提交号对照，不同就执行拉取命令。",
                "attempts": got.get("attempts", []),
                "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "apk_update": _apk_state_snapshot(),
            }
            # 失败只短暂缓存，避免网页连点反复打外网
            with _update_lock:
                _update_cache["fail_at"] = now
                _update_cache["data"] = result
            return result

        remote_sha = got.get("sha") or ""
        remote_version = got.get("version") or ""
        if remote_sha:
            same = remote_sha[:12] == local_sha[:12]
            compare_by = "commit"
        elif remote_version:
            same = remote_version == config.VERSION
            compare_by = "version"
        else:
            same = True
            compare_by = "unknown"

        # F-54：GitHub main 有新提交 ≠ 镜像已发布。核对 GHCR latest 的 revision 注解，
        # Actions 构建期间（revision 落后于 main）不误报可升级，避免用户 pull 到旧镜像。
        ghcr_info = {"checked": False, "revision": "", "revision_short": "",
                     "image_matches_commit": None}
        image_publishing = False
        if compare_by == "commit" and remote_sha and not same:
            ghcr = updatecheck.ghcr_revision(config.GITHUB_REPO,
                                             timeout=config.UPDATE_CHECK_TIMEOUT)
            if ghcr.get("ok"):
                rev = str(ghcr.get("revision", ""))
                ghcr_info = {
                    "checked": True,
                    "revision": rev,
                    "revision_short": rev[:7],
                    "image_matches_commit": rev[:12] == remote_sha[:12],
                }
                if rev[:12] != remote_sha[:12]:
                    image_publishing = True

        if same:
            message = ("已是最新，镜像与 GitHub main 一致（%s）。" % local_sha[:7]
                       if compare_by == "commit"
                       else "已是最新（远端 V%s，本地 V%s）。" % (remote_version, config.VERSION))
        elif image_publishing:
            message = ("GitHub main 已有新提交，但 GHCR 上的 latest 镜像还在构建中"
                       "（镜像是 %s，目标是 %s）。稍等几分钟再检查，构建完成后 pull 才能拿到新版。"
                       % (ghcr_info.get("revision_short") or "?", remote_sha[:7]))
        elif compare_by == "commit":
            message = ("GitHub main 已有新提交，重新 pull 镜像即可更新服务端（含内置 APK）。")
        else:
            message = ("远端 V%s 与本地 V%s 不一致，重新 pull 镜像即可更新。"
                       % (remote_version, config.VERSION))

        result = {
            **base,
            "checked": True,
            "source": got.get("source", ""),
            "source_label": got.get("source_label", ""),
            "compare_by": compare_by,
            "remote_sha": remote_sha,
            "remote_sha_short": remote_sha[:7],
            "remote_version": remote_version,
            "remote_message": got.get("message", ""),
            "remote_date": got.get("date", ""),
            "html_url": got.get("html_url") or commits_url,
            "compare_url": (f"https://github.com/{config.GITHUB_REPO}/compare/"
                            f"{local_sha[:12]}...{remote_sha[:12]}") if remote_sha else "",
            # 镜像仍在构建中时不算可升级，防止 pull 拿到旧镜像
            "update_available": not same and not image_publishing,
            "image_publishing": image_publishing,
            "ghcr": ghcr_info,
            "attempts": got.get("attempts", []),
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "apk_update": _apk_state_snapshot(),
            "message": message,
        }
        with _update_lock:
            _update_cache["at"] = now
            _update_cache["data"] = result
        return result

    def _ink_history(self, hours: int, label: str = "") -> dict:
        """返回指定时间窗内的墨量采样序列，供前端画趋势图。"""
        store_ = ink.get_monitor().store
        labels = [label] if label in ink.LABELS else list(ink.LABELS)
        out = {}
        for lb in labels:
            pts = store_.samples(lb, days=max(1, (hours + 23) // 24))
            out[lb] = [{"at": a, "percent": p} for a, p in pts][-500:]
        return {
            "hours": hours,
            "labels": labels,
            "series": out,
            "usage": [{"at": a, "total_pages": p}
                      for a, p in store_.usage_series(days=max(1, (hours + 23) // 24))][-500:],
            "thresholds": {"low": config.INK_LOW_THRESHOLD,
                           "critical": config.INK_CRITICAL_THRESHOLD},
        }


def main():
    recovery = store.recover_on_startup()
    # F-47：submitted/printing 任务对照 CUPS 复核，能确认的确认，不能的转 unknown
    cups_recovery = worker.recover_with_cups()
    problems = worker.preflight()
    log(f"服务启动，任务恢复: {recovery} CUPS复核: {cups_recovery}")
    log(f"鉴权模式：内网免密钥网段={config.LOCAL_NETWORKS or '无(全部需密钥)'}；"
        f"可信代理={config.TRUSTED_PROXIES or '无'}；公网标记={config.PUBLIC_MARKER or '未启用'}；"
        f"公网禁止?key={config.PUBLIC_DENY_QUERY_KEY}")
    for p in problems:
        log(f"预检警告: {p}")
    worker.start()
    monitor = ink.get_monitor()
    monitor.start()
    if config.INK_MONITOR_ENABLED:
        log(f"墨水监控：每 {config.INK_POLL_MINUTES} 分钟采样；低墨 {config.INK_LOW_THRESHOLD}%、"
            f"临界 {config.INK_CRITICAL_THRESHOLD}%、预测 {config.INK_FORECAST_DAYS} 天；"
            f"通知渠道={config.NOTIFY_WEBHOOK_TYPE if config.NOTIFY_WEBHOOK_URL else '未配置'}"
            f"{'/邮件' if config.NOTIFY_EMAIL_ENABLED else ''}")
    server = ThreadingHTTPServer((config.LISTEN_HOST, config.LISTEN_PORT), Handler)
    server.daemon_threads = True
    log(f"HTTP 服务监听 {config.LISTEN_HOST}:{config.LISTEN_PORT} 版本 {config.VERSION}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        monitor.stop()
        worker.stop()
        log("服务已停止")


if __name__ == "__main__":
    main()
