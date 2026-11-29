# home-print-server · 家庭远程打印服务

把家里的 HP Smart Tank 750 变成可从外网调用的 HTTP 打印服务，部署在飞牛 NAS（ARM / x86 均可）的 Docker 容器中。代码推送到 GitHub 后，由 GitHub Actions 自动构建 **amd64 + arm64 双架构镜像**并推送到 GHCR，NAS 直接拉取即可，无需在本机安装 Docker。

工程还包含一个 **Android 客户端 App**（`android/` 目录），GitHub Actions 会自动构建 APK，手机安装后可直接调用打印服务。**APK 会随 Docker 镜像一起分发**：App 启动时检查服务端版本，发现更新会提示一键下载安装。详见 [`android/README.md`](android/README.md)。

## 功能特性

- **异步任务模型**：提交返回 `202 + job_id`，通过接口查询真实状态，不再误报"已打印完成"
- **9 态状态机**：queued → preparing → submitted → printing → completed / failed / cancelled / unknown
- **重启恢复**：容器重启后，状态不明的任务一律转为 `unknown`，绝不自动重打
- **多种打印方式**：文字、文件（PDF/图片/Office）、原始字节流（ESC/POS、PCL）、批量合并打印
- **打印参数**：双面、纸张尺寸、彩色/黑白、草稿/标准/高质量、缩放、页码范围（不支持的参数返回 422，不静默忽略）
- **能力探测**：未实测的能力标记为 `unknown`，扫描功能探测通过后才开放
- **安全**：API Key 鉴权、幂等键、限流、回调 URL SSRF 防护与 HMAC 签名、文件魔数检测、来源 IP 白名单
- **持久化**：SQLite 任务库、事件记录、用量统计、上传文件与扫描文件保留策略
- **App 在线更新**：APK 内置在镜像中，提供版本查询与下载接口，App 自动提示更新并校验 SHA-256
- **墨水长期监控**：常驻线程定时读取四色墨水箱真实余量，按日耗推算剩余天数，低墨/临界/骤降自动推送（Webhook 或邮件）
- **设置中心**：备份保留期、低墨阈值、通知渠道在网页设置里改；打印默认值（份数/彩色/A4/单面）直接改首页「打印选项」即自动保存。Web/App/API 共用一套（存 `data/settings.json`）
- **文件备份**：每份打印文件默认在 NAS 留档 365 天，可按任务号检索、下载、删除，避免「打完就没了」

详细需求见 [`docs/需求说明_V1.2.md`](docs/需求说明_V1.2.md)。
设备接口的完整实测清单见 [`docs/打印机接口能力清单.md`](docs/打印机接口能力清单.md)。

## 目录结构

```
.
├── app.py                    # HTTP 服务入口（全部接口）
├── config.py                 # 环境变量配置
├── errors.py                 # 统一错误码
├── store.py                  # SQLite 持久化、幂等、状态机、重启恢复
├── printer.py                # CUPS 能力探测、参数映射、打印执行
├── worker.py                 # FIFO 单并发队列、回调投递
├── security.py               # 文件名净化、魔数检测、SSRF 防护、分层鉴权、限流
├── settings.py               # 设置中心（打印默认值/备份保留/阈值/通知）
├── archive.py                # 打印文件备份仓库（落盘 + SQLite 登记 + 清理）
├── ipp.py                    # 标准库直连 IPP，查询设备状态与原因
├── ledm.py                   # 解析 HP LEDM XML：墨量、状态、纸张、用量、固件
├── inkmonitor.py             # 墨水常驻监控：采样、趋势、分级告警、通知
├── web/index.html            # Web 管理界面（纯静态，密钥走请求头）
├── client.py                 # 调用端示例脚本
├── tools/probe_printer.py    # 打印机接口探测工具
├── tests/                    # 安全、墨水监控、端到端验证脚本
├── Dockerfile                # amd64/arm64 兼容镜像
├── entrypoint.sh             # 启动 CUPS 并注册打印机
├── docker-compose.yml        # NAS 部署配置（需要修改）
├── apk/                      # 内置进镜像的 Android 客户端
│   ├── home-print.apk           # 云端构建后自动写回
│   ├── manifest.json            # 版本、更新说明、SHA-256、大小
│   ├── CHANGELOG.md             # 更新说明来源
│   └── update_manifest.py       # 生成 manifest 的脚本
├── .dockerignore
├── .github/workflows/
│   ├── docker-image.yml         # 自动构建并推送 GHCR 镜像
│   └── android-apk.yml          # 自动构建 Android APK
├── android/                     # Android 客户端 App（独立可打包）
│   ├── app/src/main/java/...    # 原生 Java 页面与网络客户端
│   ├── app/src/main/res/        # 布局与资源
│   ├── gradle/wrapper/          # Gradle 8.7
│   └── README.md                # APK 构建与使用说明
├── docs/
│   ├── 打印机接口能力清单.md     # 设备接口实测清单（哪些能调、哪些不开放）
│   ├── 需求说明_V1.2.md
│   └── 需求说明_V1.1.md
└── README.md
```

---

## 一、上传到 GitHub

本目录已经完成 `git init` 并生成首次提交，你只需要关联远程仓库并推送。

### 1. 新建 GitHub 仓库

打开 <https://github.com/new>：

- Repository name：`home-print-server`（**全小写**，GHCR 不接受大写仓库名）
- 建议选 **Public**（私有仓库在 NAS 拉取镜像时需要额外配置令牌）
- **不要**勾选 "Add a README file"、`.gitignore`、`license`（本目录已有，避免冲突）

### 2. 推送代码

在 Git Bash 中执行（把 `<你的用户名>` 换成实际用户名）：

```bash
cd "D:/workspace/home-print-server"
git remote add origin https://github.com/<你的用户名>/home-print-server.git
git branch -M main
git push -u origin main
```

如果之前误建过 remote，先执行 `git remote remove origin` 再添加。

推送时若提示输入密码：GitHub 已不再接受账号密码，需要用 **Personal Access Token**：
右上角头像 → Settings → Developer settings → Personal access tokens → Tokens (classic) → Generate new token，勾选 `repo` 与 `write:packages`，生成后把 token 当作密码粘贴（只显示一次，先保存好）。

> 如果 **write:packages** 没有勾选，Actions 推送镜像到 GHCR 会失败（403）。也可以不建 token，改用 GitHub 自动生成的 `GITHUB_TOKEN`——本项目的 workflow 已经声明 `packages: write`，通常无需额外配置。

### 3. 等待镜像构建完成

推送后进入仓库 → **Actions** 标签页，可看到「构建并推送打印服务镜像」任务在跑。首次构建 arm64 走 QEMU 模拟，约 10～20 分钟。

完成后在仓库主页右侧 **Packages** 中能看到镜像，地址为：

```
ghcr.io/<你的用户名>/home-print-server:latest
```

镜像同时会打上 commit SHA 标签，打 `v*` 标签时还会生成版本标签，方便回滚。

---

## 二、上传后在飞牛 NAS 上部署

### 1. 把本目录传到 NAS

通过 SMB / SCP / 飞牛文件管理器，把整个 `D:/workspace/home-print-server` 目录传到 NAS，例如 `/volume1/docker/home-print-server/`。

### 2. 修改 `docker-compose.yml`

必须改两处：

```yaml
image: ghcr.io/<你的用户名>/home-print-server:latest   # 改成你的实际地址

API_KEY: "CHANGE_ME_USE_A_LONG_RANDOM_STRING"          # 改成随机密钥
```

生成随机密钥：

```bash
openssl rand -hex 24
```

如果 NAS 所在网络访问不到打印机的 IPP 端口，把 `PRINTER_URI` 改成 socket 方式：

```yaml
PRINTER_URI: "socket://192.0.2.127:9100"
```

### 3. 启动服务

```bash
cd /volume1/docker/home-print-server
docker compose pull
docker compose up -d
```

也可以在飞牛 Docker 应用中用「项目」导入 `docker-compose.yml`。

### 4. 验证

```bash
curl http://NAS的IP:28090/health
# 期望：{"status":"ok"}
```

浏览器打开 `http://NAS的IP:28090/`，在页面里输入 API Key 即可手动上传打印。页面鉴权通过请求头传递密钥，无需在 URL 里带 `?key=`，`ALLOW_QUERY_KEY=false` 时也能正常使用。

> 私有仓库需要先在 NAS 上登录：`docker login ghcr.io -u 用户名 -p TOKEN`（token 需 `read:packages` 权限）。公开仓库可直接拉取。

---

## 三、调用接口

### 打印文字

```bash
curl -X POST http://NAS的IP:28090/api/print \
  -H 'X-API-Key: 你的密钥' \
  -H 'Content-Type: application/json' \
  -d '{"type":"text","content":"你好，远程打印测试\n第二行","encoding":"raw","copies":1}'
```

返回 `202` 和 `job_id`：

```json
{"job_id":"a1b2c3...","status":"queued"}
```

### 查询任务状态

```bash
curl -H 'X-API-Key: 你的密钥' http://NAS的IP:28090/api/jobs/a1b2c3...
```

### 打印文件（content 为 base64）

```bash
curl -X POST http://NAS的IP:28090/api/print \
  -H 'X-API-Key: 你的密钥' \
  -H 'Content-Type: application/json' \
  -d '{"type":"file","content":"<base64>","filename":"合同.pdf","duplex":"long_edge"}'
```

### 使用示例脚本

```bash
PRINT_SERVER_URL=http://NAS的IP:28090 PRINT_API_KEY=你的密钥 python client.py text "测试内容"
PRINT_SERVER_URL=http://NAS的IP:28090 PRINT_API_KEY=你的密钥 python client.py file ./合同.pdf
PRINT_SERVER_URL=http://NAS的IP:28090 PRINT_API_KEY=你的密钥 python client.py printers
```

### 其他接口

| 接口 | 说明 |
| --- | --- |
| `GET /health` | 健康检查（无需鉴权） |
| `GET /api/printers` | 打印机列表 |
| `GET /api/printers/{name}/capabilities` | 打印机能力探测结果 |
| `GET /api/jobs?limit=20` | 任务列表 |
| `DELETE /api/jobs/{id}` | 取消排队中的任务 |
| `GET /api/queue` | 队列状态 |
| `GET /api/usage` | 用量统计 |
| `GET /api/system/status` | 系统与设备状态 |
| `POST /api/print/batch` | 批量合并打印 |
| `POST /api/scan` | 远程扫描（需先探测通过） |
| `GET /api/app/version?current=1` | 内置 APK 的版本信息；传 `current` 时返回 `update_available` |
| `GET /api/app/download` | 下载内置 APK（需鉴权，也可用 `?key=`） |

### 幂等提交

防止网络重试造成重复打印，加上 `Idempotency-Key`：

```bash
curl -X POST http://NAS的IP:28090/api/print \
  -H 'X-API-Key: 你的密钥' \
  -H 'Idempotency-Key: order-12345' \
  -H 'Content-Type: application/json' \
  -d '{"type":"text","content":"不重复打印","encoding":"raw"}'
```

---

## 四、内外网分层安全（重点）

需求：**内网免验证、公网强制验证、且公网不可被攻击**。这三者要同时成立，关键在于"如何正确区分公网与内网请求"——直接看 IP 是否私网是**错误且危险**的：公网请求经反向代理/内网穿透进来后，源 IP 常变成 `127.0.0.1` 或代理容器 IP（都是内网地址），会被误判为内网而绕过验证；攻击者还能伪造 `X-Forwarded-For` 冒充内网。

### 4.1 三层判定模型（V1.3）

服务按以下优先级判定，默认公网、显式豁免内网：

| 层级 | 机制 | 作用 |
| --- | --- | --- |
| ① 公网标记头 | `PUBLIC_MARKER` | 反代注入（如 `X-Forwarded-Proto=https`），命中即判定公网，**即使来源是内网 IP 也不豁免** |
| ② 可信代理链 | `TRUSTED_PROXIES` | 只有直连来源命中时，才采信 `X-Forwarded-For` / `X-Real-IP`；直连的伪造头一律忽略 |
| ③ 内网网段 | `LOCAL_NETWORKS` | 真实来源命中 CIDR 且未带密钥 → 放行；其余一律要求密钥 |

配套防护：
- **公网禁 `?key=`**：`PUBLIC_DENY_QUERY_KEY=true`，密钥只能放 `X-API-Key` 头，不进日志/历史/Referer
- **错误密钥零豁免**：带了密钥就严格校验，错误密钥即使来自内网也 401，防止用网段掩盖撞库
- **防爆破**：`AUTH_FAIL_LIMIT` 次失败后临时封禁来源 IP（`AUTH_BAN_SECONDS`）
- **独立公网限流**：`PUBLIC_RATE_LIMIT_PER_MINUTE` 比内网更严格
- **安全响应头**：`nosniff` / `X-Frame-Options: DENY` / `no-referrer` / `no-store`

### 4.2 三种部署场景的配置

**场景 A：仅内网使用（最简单）**
```yaml
LOCAL_NETWORKS: "192.0.2.0/24"   # 你的内网网段
TRUSTED_PROXIES: ""                  # 无反代，留空
PUBLIC_MARKER: ""
```
内网设备不带密钥即可打印；其他来源全部 401。

**场景 B：公网用路由器端口转发（直连）**
```yaml
LOCAL_NETWORKS: "192.0.2.0/24"
TRUSTED_PROXIES: ""                  # 直连，绝不采信 XFF，伪造无效
PUBLIC_MARKER: ""
PUBLIC_DENY_QUERY_KEY: "true"
ALLOW_QUERY_KEY: "false"
```
公网来源 IP 不在内网网段 → 必须带 `X-API-Key`。**务必套 HTTPS**（见 4.3），否则密钥明文传输。

**场景 C：公网用反向代理 / Cloudflare Tunnel（推荐）**
```yaml
LOCAL_NETWORKS: "192.0.2.0/24"
TRUSTED_PROXIES: "172.18.0.0/16"     # 改成你的反代容器网段，或 127.0.0.1
PUBLIC_MARKER: "X-Forwarded-Proto=https"
PUBLIC_DENY_QUERY_KEY: "true"
```
反代把公网请求转发时注入 `X-Forwarded-Proto: https`，服务看到标记头即强制鉴权，**杜绝公网流量经代理后被当内网绕过**。这是最安全的公网方案。

### 4.3 公网 HTTPS 反向代理示例（Nginx）

公网开放前必须 HTTPS，否则密钥在网络上明文传输。假设 Nginx 与打印服务同机、反代容器 IP 为 `172.18.0.5`：

```nginx
server {
    listen 443 ssl http2;
    server_name print.example.com;
    ssl_certificate     /etc/letsencrypt/live/print.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/print.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:28090;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;   # 关键：公网标记头
    }
}
server {
    listen 80;
    server_name print.example.com;
    return 301 https://$host$request_uri;            # 强制跳 HTTPS
}
```
对应服务配置 `TRUSTED_PROXIES: "127.0.0.1"`、`PUBLIC_MARKER: "X-Forwarded-Proto=https"`。

**更推荐 Cloudflare Tunnel / 飞牛内网穿透**：不开放任何入站端口，公网流量经隧道进来，攻击面最小。此时入口侧同样注入标记头，配置同场景 C。

### 4.4 公网上线检查清单

- [ ] `API_KEY` 已换成随机长串（`openssl rand -hex 24`），且轮换后清理 `API_KEY_PREVIOUS`
- [ ] `ALLOW_QUERY_KEY: "false"`、`PUBLIC_DENY_QUERY_KEY: "true"`
- [ ] `LOCAL_NETWORKS` 只填真实内网网段，**不含** Docker 网桥网段（如 `172.17.0.0/16`）
- [ ] 经反代时正确配置 `TRUSTED_PROXIES` 与 `PUBLIC_MARKER`
- [ ] 已启用 HTTPS（证书 + 80→443 跳转）
- [ ] 已知来源固定时可用 `ALLOWED_IPS` 再收一层白名单
- [ ] 防爆破与限流参数按实际调整（默认 10 次失败封 15 分钟）
- [ ] 定期看 `docker logs` 中的"安全：鉴权失败"记录

### 4.5 验证命令

```bash
# 内网来源（模拟），无密钥应放行 200
curl -H 'X-Forwarded-For: 192.0.2.50' http://NAS:28090/api/jobs
# 公网来源，无密钥应 401
curl -H 'X-Forwarded-For: 8.8.8.8' http://NAS:28090/api/jobs
# 公网来源带密钥应 200
curl -H 'X-Forwarded-For: 8.8.8.8' -H 'X-API-Key: 你的密钥' http://NAS:28090/api/jobs
```
> 注：仅当 `TRUSTED_PROXIES` 命中你的直连来源时 XFF 才生效；直连测试请按 4.2 场景 B 配置。
> 单元与攻防测试见 `tests/test_security.py`（18 项全通过）。

---

## 五、墨水监控与低墨通知

HP Smart Tank 750 的四个墨水箱（C/M/Y/K）在 `/DevMgmt/ConsumableConfigDyn.xml` 中各自有独立百分比，服务内置常驻线程定期采样，**不需要打开 HP Smart**。设备接口的完整实测结论见 [`docs/打印机接口能力清单.md`](docs/打印机接口能力清单.md)。

### 5.1 开启与调参

`docker-compose.yml` 已带默认值，按需改：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `INK_MONITOR_ENABLED` | `true` | 关闭后仍可手动调用采样接口 |
| `INK_POLL_MINUTES` | `30` | 采样周期。过低会频繁唤醒打印机（省电模式下更费电） |
| `INK_LOW_THRESHOLD` | `20` | 低墨提示阈值（%） |
| `INK_CRITICAL_THRESHOLD` | `5` | 临界告警阈值（%） |
| `INK_FORECAST_DAYS` | `10` | 按日耗推算剩余不足 N 天时预警，`0` 关闭 |
| `INK_ALERT_COOLDOWN_HOURS` | `12` | 同色同级通知冷却，防刷屏 |
| `INK_SAMPLE_RETENTION_DAYS` | `180` | 采样保留天数 |

启停容器后在日志里应看到：

```
[INK] 墨水监控已启动：每 30 分钟采样，低墨 20% / 临界 5%
```

### 5.2 配置通知渠道

**Webhook（推荐，支持 8 种）**：填 `NOTIFY_WEBHOOK_URL` 并设置 `NOTIFY_WEBHOOK_TYPE`：

| 类型 | 值 | URL 示例 |
| --- | --- | --- |
| 企业微信群机器人 | `wecom` | `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx` |
| 钉钉群机器人 | `dingtalk` | `https://oapi.dingtalk.com/robot/send?access_token=xxx` |
| 飞书群机器人 | `feishu` | `https://open.feishu.cn/open-apis/bot/v2/hook/xxx` |
| Server酱 | `serverchan` | `https://sctapi.ftqq.com/xxx.send` |
| Bark（iOS） | `bark` | `https://api.day.app/你的key` |
| ntfy | `ntfy` | `https://ntfy.sh/你的主题` |
| Telegram | `telegram` | `https://api.telegram.org/bot<token>/sendMessage`，另需 `NOTIFY_TELEGRAM_CHAT_ID` |
| 自定义 | `generic` | 你的接收端，POST JSON `{title,text,level,source,at}` |

> **钉钉加签**：若机器人在钉钉后台勾选了「加签」，把 `SEC` 开头的密钥填到网页「设置 → 通知 → 钉钉加签密钥」（或环境变量 `NOTIFY_WEBHOOK_SECRET`）。服务会在每次推送时按 `timestamp + "\n" + secret` 做 HMAC-SHA256 并 URL 编码生成 `sign`，无需额外依赖。密钥只回显掩码，留空表示不修改；未开启加签的机器人保持原样发送。

**邮件（可选）**：`NOTIFY_EMAIL_ENABLED=true` 并填 `NOTIFY_EMAIL_HOST/PORT/USER/PASSWORD/TO`（QQ 邮箱用授权码，465 + SSL）。

改完执行 `docker compose up -d --force-recreate`，先发一条测试：

```bash
curl -X POST -H 'X-API-Key: 你的密钥' http://NAS的IP:28090/api/notify/test
# {"webhook":{"ok":true,"detail":"HTTP 200"},"delivered":true}
```

### 5.3 接口

| 接口 | 用途 |
| --- | --- |
| `GET /api/ink` | 四色当前余量 + 日耗速率 + 剩余天数 + 页面估算 |
| `GET /api/ink/history?hours=168&label=K` | 采样序列，供画趋势图 |
| `GET /api/monitor/status` | 监控开关、阈值、上次采样、最近 20 条告警 |
| `POST /api/monitor/poll` | 立即采样一次（不等周期） |
| `POST /api/notify/test` | 发送测试通知，验证渠道配置 |

示例输出：

```json
{
  "available": true,
  "min_percent": 100,
  "tanks": [
    {"label": "C", "name": "青色", "percent": 100, "rate_per_day": 0.4, "days_left": 250},
    {"label": "K", "name": "黑色", "percent": 100, "rate_per_day": 0.9, "days_left": 111}
  ]
}
```

> 说明：墨量百分比来自水箱水位测量，粒度为整数百分点，可能长时间不变后突然跳变。日耗速率因此采用 30 天窗口估算，并在检测到补墨（回升 ≥5 点）时自动重置计算区间。

---

### 5.4 为什么四个墨水箱都是 100%

不是我们填的常数，而是设备自己的上报值（`ConsumablePercentageLevelRemaining=100`，`ConsumableState=newGenuineHP`）。
墨仓机型的液位是**分档传感**，常见档位为 100 / 75 / 50 / 25 / 低，满箱时会在 100% 停留较长时间，
只有跨过档位阈值才会跳变。所以这里适合看「是否该加墨」，不适合算「还能打多少页」。
接口里 `ink.coarse=true`、`ink.grade=full` 就是标注这件事，页面上也直接写明了。

---

## 六、设置中心与文件备份（V1.6）

### 6.1 设置项在哪改

网页右上角 **设置**，或 App 的 **设置** 页。改动写入 `./data/settings.json`，容器重启后保留；
环境变量只作为出厂默认值，用户改过之后以文件为准。

| 分组 | 设置项 | 默认 | 影响范围 |
| --- | --- | --- | --- |
| 打印默认值 | 份数 / 颜色 / 纸张 / 单双面 | 1 / 彩色 / A4 / 单面 | 新建打印时预填；API 未传这些字段时由服务端补齐 |
| 文件与备份 | 保存副本、保留天数 | 开启、365 天 | 决定是否归档、何时清理 |
| 墨水监控 | 采样间隔、低墨/临界阈值、提前预警天数 | 30 分钟、20%、5%、10 天 | 后台采样与告警判定 |
| 通知 | 渠道类型、Webhook 地址 | 未配置 | 低墨推送，地址保存后只回显掩码 |

打印默认值属于建议值：设备探测到不支持时会降级尝试（`allow_fallback`），不会因为改了个默认纸张就把整单拒掉。
非法值（份数 0、临界阈值高于低墨阈值、颜色写成 rainbow）一律 400 拒绝，不做静默纠正。

**页码范围（本次打印）**：在首页「打印选项」的"页码范围"框（或 App 打印页同名输入框）填 `1-3,5,8`，
只打印指定页；仅对**文件打印**生效，文字/批量/RAW 打印不适用，也不会被存成默认值。
API 对应 `page_ranges` 字段（格式：数字、逗号、连字符），对非文件类型传该字段会返回 400。

### 6.2 文件备份

- 每份提交打印的文件在 `./data/backups/YYYY-MM/` 留一份副本，SQLite 登记 `sha256`、大小、任务号、页数
- 默认保留 **365 天**，每小时清理一次过期备份；上传临时目录仍只保留 24 小时
- 一个任务对应一份备份，可按任务号反查；文件被外部删掉时列表标「已清理」，不报错
- 关闭后不再归档新文件，历史备份仍按保留期清理

### 6.3 相关接口

| 接口 | 用途 |
| --- | --- |
| `GET /api/settings` | 读取设置（Webhook 只回掩码） |
| `POST /api/settings` | 局部更新，只传要改的分组 |
| `POST /api/settings/reset` | 恢复出厂默认 |
| `GET /api/files?limit=20&q=合同` | 备份列表，支持关键字与任务号筛选 |
| `GET /api/files/stats` | 数量、占用空间、今日新增、保留天数 |
| `GET /api/files/{id}/download` | 下载备份原件 |
| `DELETE /api/files/{id}` | 删除单份备份 |

---

## 七、Android 客户端 App

工程内置 `android/` 目录，是一个原生 Android App（Java + HttpURLConnection，零第三方依赖），可直接调用上面部署好的打印服务。

**自动出包**：推送到 `main` 后，仓库 Actions 页会同时运行「构建 Android APK」任务；完成后在本次运行的 **Artifacts** 区下载 `home-print-apk`，解压得到 `家庭打印-v<版本号>.apk`，传到手机安装即可（Android 7.0+）。

**APK 随镜像分发**：云端构建出的 APK 会自动写回 `apk/home-print.apk` 并更新 `apk/manifest.json`，这个提交再触发镜像重建。镜像启动后：

```bash
# 查询版本（current=手机上已装版本的 versionCode）
curl -H 'X-API-Key: 你的密钥' \
  'http://NAS的IP:28090/api/app/version?current=1'

# 下载 APK
curl -H 'X-API-Key: 你的密钥' \
  -o 家庭打印.apk 'http://NAS的IP:28090/api/app/download'
```

Web 首页直接访问 `http://NAS的IP:28090`（公网访问时在页面里填 API 密钥），侧栏「Android 客户端」卡片会显示当前内置版本并提供下载。当服务端换上更新版本的 APK 时，卡片会亮起「有新版本」角标并弹提示，网页每 5 分钟自动复查一次，点「下载」后角标消失。注意：卡片读的是**镜像内置**的 `apk/manifest.json`，所以 NAS 上必须先 `docker compose pull && docker compose up -d --force-recreate` 版本号才会变，光刷新浏览器或清缓存没有用。

**App 内功能**：服务器设置与连接测试、文字/文件/批量/原始字节四种打印、双面/颜色/纸张参数、任务列表与详情、取消任务、设备状态/墨量/用量/队列，以及启动时的版本检测与一键更新安装。

**预览都在应用内完成**：网页端 PDF 用内嵌 iframe、图片用 `img` 渲染，在弹窗里看，不新开标签页；App 端用系统 `PdfRenderer` 把 PDF 逐页画成位图、图片直接解码，支持双指缩放与翻页，**不调用 WPS / 相册等外部应用**。Word / Excel / PPT 浏览器无法渲染，会提示先转 PDF。

**从微信直接打印（v1.9 起）**：微信里长按图片或打开 PDF →「转发 / 用其他应用打开 / 分享」→ 选择「家庭打印」，会带着文件进入打印页，确认份数等参数后点「提交打印」。支持一次分享多张图片（按批量提交）。此前 APK 只声明了启动入口、没有注册接收分享的 intent-filter，所以分享面板和「用其他应用打开」里找不到这个 App。

**发新版本（完整流程）**：

1. 改 `android/app/build.gradle`：`versionCode` +1、`versionName` 递增；若同时改了 Web / 服务端代码，把 `config.py` 的 `VERSION` 也 +1。
2. 在 `apk/CHANGELOG.md` 顶部加对应版本的更新说明（CI 会自动写进 `apk/manifest.json` 的 `changelog`，App 弹窗时展示）。
3. `git add -A && git commit -m "说明" && git push origin main`。
4. 等 Actions 两条任务都变绿：「构建 Android APK」→ 自动写回 `apk/home-print.apk` 与 `apk/manifest.json`（产生新 commit）→ 自动派发「构建并推送打印服务镜像」**二次构建**。**必须等二次构建完成**，此时 `latest` 才真正含新 APK。
5. NAS 上 `docker compose pull && docker compose up -d --force-recreate`，用 `docker logs home-print-server | grep 版本` 确认新版本号。
6. 刷新 Web 首页，「Android 客户端」卡片显示新版本；老版 App 打开会自动提示一键更新。
7. 若维护了 GitHub Release：删掉旧 APK 附件再重新上传 `apk/home-print.apk`。每次构建 zip 时间戳不同、字节会变，不同步的话 Release 下载包与服务端内置包 SHA-256 对不上。

只改 Web / 服务端而不动 App 时，跳过第 1、2 步的版本号与 CHANGELOG，其余相同；这种提交不会触发 APK 构建，只有一次镜像构建。

**手机配置**：App 里分别填远程地址与本地地址（v1.12 起不内置任何默认地址，两条都需要自己填写，示例：公网 `http://print.example.com:28090`、局域网 `http://192.0.2.160:28090`，端口对应 `docker-compose.yml` 的 28090）以及 API 密钥，密钥与 `API_KEY` 一致。手机与 NAS 需网络互通；主页顶部胶囊可随时切换两条地址。

详细构建方式与排错见 [`android/README.md`](android/README.md)。

---

## 八、远程 / 本地双地址与更新链路（V1.6.6 / App v1.7）

### 8.1 两条地址，一套服务

同一个服务通常有两种访问路径，手机在外面和在家里应该走不同的那条：

| 场景 | 地址示例 | 特点 |
| --- | --- | --- |
| 远程（公网） | `http://print.example.com:28090`（示例，自行填写） | 走公网反代 / 端口映射，任何网络都能用，但绕外网、受上传带宽限制 |
| 本地（局域网） | `http://nas.example.com:28090`（示例，自行填写） | 内网域名在家解析到 NAS，也可直接写 `http://192.0.2.160:28090`（NAS 内网 IP），速度快、不消耗公网流量 |

App v1.7 起在「设置 → 连接」里分别保存这两条地址，并用分段按钮选择**当前使用**哪条：

- 主页品牌区右上角的「远程 / 本地」胶囊可直接切换，切换后立即重连，不用进设置；
- 主页连接检测失败时，会自动尝试另一条地址；成功就顺手切过去（例如回家后公网反代还没生效）；
- 「测试连接」会明确显示这次用的是远程还是本地，避免误判；
- 老版本只存过一个地址，升级后按是否内网 IP（`192.168.` / `10.` / `172.16-31` / `localhost`）自动归位；
- v1.12 起不再内置任何默认地址，升级到 v1.12 会清空旧版内置的地址记录，需要重新填写一次。

### 8.2 GitHub 编译完，Docker 怎么知道

**镜像不会自我更新。** GitHub Actions 只是把新镜像推到了 `ghcr.io`，NAS 上正在跑的容器仍是旧镜像 —— 这就是「网页版本号一直不变」的根本原因。判断与更新靠三步：

1. **镜像里烧入了构建号**：CI 构建时把提交 SHA 与构建时间写进 `BUILD_SHA` / `BUILD_TIME` 环境变量。
2. **网页能查**：首页侧栏「服务端」卡片显示当前版本与构建号，点「检查更新」会对比 GitHub `main` 的最新提交：
   - 一致 → 「已是最新」；
   - 有新提交 → 亮「有更新」角标并给出要执行的命令。
3. **手动拉取**：在 NAS 的项目目录执行

```bash
docker compose pull
docker compose up -d --force-recreate   # --force-recreate 不能省，否则可能仍跑旧镜像
docker image prune -f                   # 可选，清理旧层
```

对应接口（需 API Key）：

```bash
curl -H 'X-API-Key: 你的密钥' http://NAS的IP:28090/api/server/info
# {"version":"1.6.7","build":{"sha":"...","sha_short":"1f38dc4","time":"..."},"apk":{...},"update":{...}}

curl -H 'X-API-Key: 你的密钥' 'http://NAS的IP:28090/api/server/check-update?refresh=1'
# {"checked":true,"update_available":true,"local_sha_short":"1f38dc4",
#  "remote_sha_short":"a1b2c3d","pull_commands":["docker compose pull", ...]}
```

NAS 不能直连外网时，检查接口会返回 `checked:false` 并带 `reason` 与 `hint`，而不是抛错——这不影响使用，直接执行上面的 `pull` 即可。

#### 报「HTTP Error 403: rate limit exceeded」是怎么回事

这**不是断网**。GitHub 的 REST API 匿名配额是**按出口 IP** 算的 60 次/小时，家庭宽带（CGNAT）和机房出口往往成千上万人共用同一个 IP，配额早被用光了。旧版把这种 403 直接当成「无法访问 GitHub」，所以提示会误导。

现在的检查顺序是「越省配额越优先」，任一成功即返回：

| 顺序 | 数据源 | 需要 token | 配额 | 能拿到 |
|---|---|---|---|---|
| 1 | `UPDATE_CHECK_URL`（自定义） | 否 | 无 | 你自己返回的 sha / 版本号 |
| 2 | GitHub REST API | 是（`GITHUB_TOKEN`） | 5000 次/小时 | 提交号 + 提交说明 + 时间 |
| 3 | `github.com/<repo>/commits/main.atom` | 否 | **无** | 提交号 + 标题 + 时间 |
| 4 | `raw.githubusercontent.com` 的 `config.py` | 否 | 宽松 | 只能比版本号 |
| 5 | `cdn.jsdelivr.net` 的同一文件 | 否 | 宽松 | 只能比版本号 |

也就是说**默认不配任何东西，也会走第 3 条 Atom feed**，根本碰不到 API 配额。页面上「来源」一行会写明这次用的是哪条路。成功结果缓存 5 分钟、失败只挡 30 秒，避免连点反复打外网。

三种可选处理：

1. **什么都不做**：新版镜像已经能正常显示「已是最新」。先 `docker compose pull` 把镜像换到这一版。
2. **想看提交说明**：在 `docker-compose.yml` 填 `GITHUB_TOKEN`（fine-grained PAT，**不需要勾任何权限**，只用来提配额），然后 `up -d`。
3. **完全连不上 GitHub**：填 `UPDATE_CHECK_URL` 指向任一能访问的地址，返回下面任一形式即可：

```json
{"sha": "826139bf3cfcd456d76cb0e3aed695a71942d1c1", "version": "1.6.7"}
```

```text
826139bf3cfcd456d76cb0e3aed695a71942d1c1
```

**纯离线也能判断**：网页卡片上有当前镜像的构建号（`local_sha_short`），手机浏览器打开 `https://github.com/zhangshengsheng/home-print-server/commits/main` 看最新一条提交号，两者不一样就 `pull`。这条不依赖容器联网。

> 同样地：**能 pull 到 GHCR 镜像，就说明 NAS 出网没问题**，更新检查失败也不影响升级。

### 8.3 想让 NAS 自动跟随最新镜像（可选）

手动 `pull` 之外，可以加一个 watchtower 常驻容器，定时检查并重建：

```yaml
  watchtower:
    image: containrrr/watchtower
    container_name: watchtower
    restart: unless-stopped
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
    environment:
      # 只盯打印服务，别的容器不动
      WATCHTOWER_LABEL_ENABLE: "true"
      WATCHTOWER_CLEANUP: "true"
      WATCHTOWER_POLL_INTERVAL: "3600"   # 每小时检查一次
    # 需在 print-server 服务上加 labels: [com.centurylinklabs.watchtower.enable=true]
```

代价是容器可能在你打印时重启，所以默认不启用；推荐「网页看到有更新 → 自己挑时间 pull」。

### 8.4 APK 怎么更新

APK 的更新链路和镜像绑在一起，因为安装包是**打进镜像**的：

1. 改 `android/` 下的代码，`versionCode` +1、`versionName` 递增，更新 `apk/CHANGELOG.md`；
2. `git push` → 「构建 Android APK」构建并把新 APK 写回 `apk/home-print.apk` + `apk/manifest.json` → 自动触发镜像二次构建；
3. NAS 上 `docker compose pull && docker compose up -d --force-recreate`；
4. 此时才有「新版可用」：
   - **App**：冷启动或点主页「应用更新」→ 对比 `/api/app/version?current=<本机 versionCode>`，有新版本弹窗，点「立即更新」下载并校验 SHA-256 后调起系统安装器；
   - **网页**：侧栏「Android 客户端」卡片亮「有新版本」角标，点「下载」拿最新 APK（下载后角标清除）。

也就是说：**只 push 不 pull，App 永远收不到新版本提示**，因为提示读的是镜像里的 `manifest.json`。

### 8.5 预览：为什么放在服务端

Web 和 App 都能看图看 PDF，但两边的渲染引擎不一样（浏览器内置 PDF 插件 vs Android `PdfRenderer`）。PDF 的页面几何由文件本身决定，所以两边看到的页数和比例是一致的；真正会出偏差的是**需要转换的格式**（Word/Excel/PPT），所以原则是：**转换只在服务端做一次，预览和打印共用同一份产物**。

当前实现（V1.6.8）：

| 环节 | 做法 |
|---|---|
| 解析 | `PyMuPDF` 读页数、纸张尺寸（mm）、是否横向；缺失时降级到镜像自带 `pdfinfo` |
| 存储 | `data/previews/<preview_id>/`：`source.*`、`meta.json`、按需生成的 `page_XXX.png` 与 `thumb_XXX.jpg` |
| 渲染 | 服务端逐页出 PNG，Web 用 `img`、App 用 `Bitmap`，两端看到的是同一批像素 |
| 打印 | 提交时带 `preview_id` + `preview_sha256`，服务端校验哈希后**直接打印预览那份文件** |
| 清理 | 默认保留 24 小时，后台每小时清理；被任务引用的文件因已复制到上传目录，不受影响 |

接口（都需要 API Key，公网访问时尤其）：

```bash
# 1) 建预览（content 是 base64，和 /api/print 一致）
curl -X POST -H "X-API-Key: 你的密钥" -H "Content-Type: application/json" \
  -d '{"filename":"报告.pdf","content":"<base64>"}' \
  http://NAS:28090/api/preview
# 201 {"preview_id":"pv_ab12…","page_count":12,"page_size":{"width_mm":210,"height_mm":297},…}

# 2) 取元信息 / 整页图 / 缩略图 / 整份 PDF
curl -H "X-API-Key: …" http://NAS:28090/api/preview/pv_ab12
curl -H "X-API-Key: …" -o p1.png  http://NAS:28090/api/preview/pv_ab12/pages/1
curl -H "X-API-Key: …" -o t1.jpg  "http://NAS:28090/api/preview/pv_ab12/thumbnail?page=1"

# 3) 用这份预览打印（不再传 content）
curl -X POST -H "X-API-Key: …" -H "Content-Type: application/json" \
  -d '{"type":"file","preview_id":"pv_ab12","preview_sha256":"<上一步的 sha256>","copies":2}' \
  http://NAS:28090/api/print

# 4) 删除 / 统计
curl -X DELETE -H "X-API-Key: …" http://NAS:28090/api/preview/pv_ab12
curl -H "X-API-Key: …" http://NAS:28090/api/preview/stats
```

**Office 文件目前不支持预览**，接口会返回 `415 unsupported_format` 并提示先转 PDF。不是没做，是刻意不做：LibreOffice 在 ARM NAS 上会让镜像增加 600~800MB、单文件转换 5~10 秒，收益和代价不成比例。真要支持，见下一节的扩展位。

两个容易踩的点：

- **`preview_sha256` 是防串味的**：用户在另一台设备改了文件、或预览后又换了文件，哈希对不上会返回 `409 preview_mismatch`，避免「看的是一份、打的是另一份」。
- **`page_size` 是文档纸张，不是打印机能力**。打印机真实支持的纸张看 `/api/printers/{name}/capabilities`；两者不一致时以打印机为准（预览只反映文档本身）。

可调参数（`docker-compose.yml`）：

```yaml
PREVIEW_TTL_HOURS: "24"      # 预览保留时长
PREVIEW_RENDER_DPI: "110"    # 整页渲染清晰度，调高更清晰但 NAS 更吃力
MAX_PDF_PAGES: "500"         # 单个 PDF 页数上限，超过直接拒绝预览
```

> PyMuPDF 是给这个项目引入的第一个第三方运行依赖（约 40MB）。要退回纯标准库，删掉 `Dockerfile` 里的 `pip install pymupdf` 即可，预览会自动降级到 `pdfinfo`（只有页数与首页尺寸，缩略图会不可用）。

---

## 九、常见问题

**Q：Actions 构建失败，提示 `denied: permission denied for package`**
A：仓库 Settings → Actions → General → Workflow permissions，勾选 "Read and write permissions"。

**Q：NAS 拉不到镜像**
A：确认仓库是 Public；私有仓库需 `docker login ghcr.io`；确认镜像名大小写与用户名一致。

**Q：打印任务一直 `failed`，日志提示 CUPS 找不到打印机**
A：检查 `PRINTER_URI` 是否可达；把 `PRINTER_URI` 改为 `socket://192.0.2.127:9100` 后重启容器。

**Q：`capabilities` 显示 `unknown`**
A：这是设计行为——未实测的能力不会对外宣称支持。在 NAS 上实际打印一次后，能力探测结果会更新。

**Q：想更新代码**
A：修改后 `git add . && git commit -m "说明" && git push`，等待 Actions 构建完成，NAS 上执行 `docker compose pull && docker compose up -d --force-recreate`（`--force-recreate` 不能省，否则容器可能仍跑旧镜像）。若网页上 APK 版本号没变，几乎都是这一步没执行或容器没重建。

## 许可

仅供个人家庭使用。
