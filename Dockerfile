# 家庭远程打印服务 —— 支持 amd64 / arm64（飞牛 NAS ARM 可直接构建）
FROM python:3.13-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

# cups/cups-filters/ghostscript: 打印队列与格式转换
# poppler-utils: pdfinfo（页数统计）与 pdfunite（批量合并）
RUN apt-get update && apt-get install -y --no-install-recommends \
        cups \
        cups-client \
        cups-filters \
        ghostscript \
        poppler-utils \
    && rm -rf /var/lib/apt/lists/*

# 构建标识：由 GitHub Actions 传入提交号与构建时间，容器内可用 /api/server/info 查看
ARG BUILD_SHA=""
ARG BUILD_TIME=""
ENV BUILD_SHA=${BUILD_SHA} \
    BUILD_TIME=${BUILD_TIME} \
    IMAGE_REF="ghcr.io/zhangshengsheng/home-print-server:latest"

# PyMuPDF：预览用的 PDF 解析与逐页渲染（ARM64 官方有 manylinux wheel，无需编译）
# poppler-utils 仍然保留，作为 PyMuPDF 不可用时的降级解析路径
RUN pip install --no-cache-dir "pymupdf==1.24.14"

WORKDIR /app
COPY config.py errors.py security.py captcha.py ipgeo.py store.py ipp.py ledm.py inkmonitor.py settings.py archive.py preview.py backup.py printer.py worker.py updatecheck.py app.py entrypoint.sh ./
COPY web/ ./web/
COPY apk/ ./apk/
RUN chmod +x entrypoint.sh

# NAS 持久化目录：任务数据库、扫描文件、上传、日志
VOLUME ["/app/data"]

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)" || exit 1

ENTRYPOINT ["./entrypoint.sh"]
