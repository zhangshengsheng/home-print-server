# 家庭打印机（远程）—— Windows 客户端

在远程 Windows 电脑上安装本包后，系统里会多出一台打印机 **「家庭打印机（远程）」**。
在任意软件（Word、浏览器、微信…）的打印对话框里选中它，文件就会通过你的
家庭打印服务（home-print-server）在家里打印出来 —— 不需要在远程电脑装任何
打印机驱动。

## 工作原理

```
远程电脑                              家里
┌─────────────────────────┐          ┌──────────────────────┐
│ 任意软件 → 打印对话框     │          │ home-print-server    │
│   ↓                      │  HTTPS   │  (/api/print)        │
│ 虚拟打印机(MS PS Class)  │ ───────► │   ↓ CUPS 转换        │
│   ↓ RedMon 重定向端口    │ PostScript│   ↓                 │
│ homeprint-send.exe       │          │ 家庭打印机出纸        │
└─────────────────────────┘          └──────────────────────┘
```

1. Windows 内置的 PostScript 驱动（Microsoft PS Class Driver）负责排版，
   输出标准 PostScript。
2. [RedMon](https://www.ghostgum.com.au/software/redmon19.htm) 重定向端口把
   PostScript 交给 `homeprint-send.exe` 的标准输入。
3. `homeprint-send.exe` 将数据 base64 后 POST 到服务端 `/api/print`
   （`type=file`，服务端按 `%!PS` 魔数识别为 postscript），CUPS 自动把
   PostScript 转成打印机格式出纸。

## 打包内容

| 文件 | 说明 |
| --- | --- |
| `installer.ps1` | 一键安装脚本（需管理员） |
| `uninstaller.ps1` | 卸载脚本（需管理员，`-Purge` 连配置一起删） |
| `homeprint-send.exe` | 发送器：接收打印数据并上传（控制台） |
| `homeprint-config.exe` | 配置界面：服务器地址 / 密钥 / 份数 / 黑白彩 / 双面、测试连接、发送测试页、重发待发文件 |
| `redmon/` | RedMon 1.9（含源码与许可，满足其再分发要求） |
| `build_exe.bat` | 从 `homeprint_send.py` 用 PyInstaller 重新打包 |

## 安装（远程电脑上）

1. 把整个 `remote-printer` 文件夹拷到远程电脑。
2. 管理员 PowerShell 运行：
   ```powershell
   powershell -ExecutionPolicy Bypass -File installer.ps1
   ```
3. 弹出的配置窗口里填 **服务器地址**（如 `https://print.example.com`）和
   **API 密钥**，点「测试连接」确认，然后「保存」。
4. 点「发送测试页」验证整条链路。

安装脚本做了：复制程序 → 注册 RedMon 端口监视器 → 建端口 `RPT1:` →
重启 Spooler → 用内置 PS 驱动建虚拟打印机 → 打开配置。

## 使用

- 任意软件里 Ctrl+P，选 **家庭打印机（远程）** 即可；份数/色彩/双面按
  配置界面里的默认值执行（打印对话框里选的份数会与配置叠加，以配置为准）。
- 失败或未配置时，打印内容自动存到 `%ProgramData%` 对应的
  `%APPDATA%\HomePrintRemote\pending\`，配置好后点「重发待发文件」即可补打。
- 每次打印结果会弹 Windows 通知（完成 / 失败原因 / 待确认）。

## 日志与排查

| 位置 | 内容 |
| --- | --- |
| `%APPDATA%\HomePrintRemote\printclient.log` | 客户端上传/结果日志 |
| `%APPDATA%\HomePrintRemote\redmon.log` | RedMon 端口日志（RedMon 是否把数据交给了 exe） |
| 服务端 Web「任务记录」 | 每个任务的 CUPS 提交与状态 |

常见问题：
- **打印对话框里没有这台打印机**：确认安装脚本第 5 步成功；或重启电脑后重跑安装脚本。
- **点了打印没反应**：先看 `redmon.log`（RedMon 是否启动了 exe），再看 `printclient.log`。
- **提示 413/文件过大**：PostScript 体积较大，服务端默认请求体上限 30MB，
  可在服务端用环境变量 `MAX_BODY_MB` 调大。
- **提示 429**：公网限流触发，稍等再打（一次打印仅 1~2 个请求，正常使用不会触发）。
- **HTTPS 自签名证书**：配置界面勾选「忽略 HTTPS 证书校验」。

## 卸载

```powershell
powershell -ExecutionPolicy Bypass -File uninstaller.ps1          # 保留配置
powershell -ExecutionPolicy Bypass -File uninstaller.ps1 -Purge   # 彻底清除
```

## 重新打包

修改 `homeprint_send.py` 后，在装有 Python 3.10+ 的机器上运行
`build_exe.bat`（先 `pip install pyinstaller`）。

## 注意事项

- RedMon 仅支持本地打印：不要在远程电脑上把这台打印机共享给局域网其它用户。
- 双面/色彩等参数是"每次打印都用配置值"：打印对话框里改的选项不会传到服务端。
  如需按次控制，先用「发送到桌面」导出 PDF，再拖给 `homeprint-send.exe` 上传
  （`homeprint-send.exe 文件路径` 也支持直接上传任意 pdf/png/ps 文件）。
- 服务端无需任何改动：`security.detect_file_kind` 已识别 `%!PS`，
  CUPS（cups-filters + ghostscript，Docker 镜像内已装）负责格式转换。
