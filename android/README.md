# 家庭打印 Android App

一个原生 Android 客户端，调用本工程的打印服务（`POST /api/print` 等接口）远程打印。全部使用 Android framework + HttpURLConnection，**零第三方依赖**，云端构建快、兼容性强。

## 功能

- **服务器设置**：填服务地址（局域网 IP 或公网域名）+ API 密钥，一键测试连接
- **文字打印**：直接输入文字，走 `encoding=raw`
- **文件打印**：从手机选文件（PDF/图片/Office），读成 base64 上传
- **批量合并**：选多个 PDF，走 `/api/print/batch` 合并成一个任务
- **原始字节流**：输入十六进制或 base64，走 9100 端口直发（小票机/PCL）
- **打印参数**：份数、双面（单面/长边/短边）、颜色（彩色/黑白）、纸张（A4/A5/Letter/B5）、不支持参数自动回退
- **任务管理**：列出最近 30 个任务、查看详情与事件链、取消排队任务
- **设备面板**：打印机列表、墨量/纸张状态、近 30 天用量、队列状态

## 构建 APK

### 方式一：GitHub Actions（推荐，无需本机 SDK）

推送到 `main` 分支后，仓库 **Actions** 页会出现「构建 Android APK」任务。完成后：

- 在本次运行的 **Artifacts** 区下载 `home-print-apk`，解压得到 `家庭打印-v1.0.apk`
- 手机浏览器打开该 Artifact 下载链接，或传到手机后点击安装

Artifact 保留 30 天。若打 tag（如 `git tag v1.0 && git push --tags`），APK 还会自动附到对应 Release。

> Debug 版 APK 使用系统默认签名，可直接安装；如需上架或长期分发，再换成正式签名。

### 方式二：本机构建（需 Android Studio / SDK）

```bash
cd android
# 设置 ANDROID_HOME 指向 SDK 后：
./gradlew assembleDebug      # Linux/Mac
gradlew.bat assembleDebug    # Windows
```

产物：`android/app/build/outputs/apk/debug/app-debug.apk`

## 安装与使用

1. 把 APK 传到 Android 手机（minSdk 24，即 Android 7.0+）安装。
2. 打开 App → **服务器设置**：
   - 服务地址：如 `http://192.0.2.10:18080`（手机与 NAS 在同一 WiFi），或公网地址 / 内网穿透地址
   - API 密钥：与 `docker-compose.yml` 中 `API_KEY` 一致
   - 打印机：留空用服务端默认队列
3. 点「测试连接」，看到 `{"status":"ok"}` 即配置成功。
4. 回到主界面即可打印、查任务、看设备状态。

## 常见问题

**连接失败 / 超时**：确认手机和 NAS 网络互通；公网地址需路由转发或穿透；服务地址不要带结尾斜杠。

**HTTP 明文被拦截**：工程已配置 `network_security_config.xml` 允许明文 HTTP，无需额外处理。若你改用 HTTPS 自签证书，需改为信任该证书。

**文件打印失败**：文件过大时服务端 `MAX_BODY_MB` 默认 30MB，超过会返回 413；调大该配置或压缩文件。

**参数不支持**：服务端能力探测未通过的参数会返回 `422 unsupported_option`；勾选「不支持的参数自动回退」可让服务端尽力降级处理。

## 目录结构

```
android/
├── app/src/main/
│   ├── java/com/zhangsheng/homeprint/
│   │   ├── MainActivity.java      主菜单
│   │   ├── SettingsActivity.java  设置
│   │   ├── PrintActivity.java     打印（四种类型）
│   │   ├── JobsActivity.java      任务列表/详情/取消
│   │   ├── DeviceActivity.java    设备状态/用量/队列
│   │   ├── ApiClient.java         HTTP 客户端
│   │   └── Config.java            配置持久化
│   └── res/                       布局、字符串、数组、网络安全配置
├── build.gradle / settings.gradle / gradle.properties
└── gradle/wrapper/                Gradle 8.7
```
