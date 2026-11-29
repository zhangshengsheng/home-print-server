#!/bin/sh
# 容器启动脚本：先启动 CUPS 并配置好打印机，再拉起 HTTP 服务
set -e

PRINTER_NAME="${PRINTER_NAME:-homeprinter}"
PRINTER_URI="${PRINTER_URI:-ipp://192.0.2.127:631/ipp/print}"

mkdir -p /run/cups/certs /var/cache/cups /var/spool/cups /var/log/cups
chmod 755 /run/cups

# V1.2：持久化目录（任务数据库、扫描文件、上传、日志）
mkdir -p /app/data/db /app/data/scans /app/data/uploads /app/data/temp /app/data/logs /app/data/backups

# 启动 CUPS 守护进程（不监听外部端口，只通过本地 socket 通信）
cupsd

# 等待 CUPS 就绪
i=0
until lpstat -r >/dev/null 2>&1; do
  i=$((i + 1))
  if [ "$i" -gt 30 ]; then
    echo "[ERROR] CUPS 启动超时" >&2
    exit 1
  fi
  sleep 1
done

# 配置打印机队列（已存在则跳过）
if ! lpstat -p "$PRINTER_NAME" >/dev/null 2>&1; then
  echo "[INIT] 配置打印机 $PRINTER_NAME -> $PRINTER_URI"
  lpadmin -p "$PRINTER_NAME" -E -v "$PRINTER_URI" -m everywhere 2>/dev/null \
    || lpadmin -p "$PRINTER_NAME" -E -v "$PRINTER_URI" -m drv:///sample.drv/generic.ppd
fi
lpadmin -d "$PRINTER_NAME"

echo "[INIT] 打印机列表:"
lpstat -p -d || true

exec python -u app.py
