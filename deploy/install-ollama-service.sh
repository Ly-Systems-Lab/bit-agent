#!/usr/bin/env bash
# Agent-Ops-Ollama-Bridge · systemd 安装脚本（本地 AI 实例，独立服务名，不与 CC 桥冲突）
#
# 用法（在 /home/pi/Agent-Ops-Ollama-Bridge 目录）：
#   sudo bash deploy/install-ollama-service.sh install      # 安装并启动
#   sudo bash deploy/install-ollama-service.sh status       # 看状态
#   sudo bash deploy/install-ollama-service.sh logs         # 看最近日志
#   sudo bash deploy/install-ollama-service.sh uninstall    # 停掉并删除 unit
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE="agent-ops-ollama.service"
UNIT="/etc/systemd/system/$SERVICE"
ACTION="${1:-install}"

if [[ "$(id -u)" -ne 0 ]]; then
    echo "需要 root：sudo bash deploy/install-ollama-service.sh $ACTION" >&2
    exit 1
fi

RUN_USER="${SUDO_USER:-$(id -un)}"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
if [[ -z "$RUN_HOME" || ! -d "$RUN_HOME" ]]; then
    echo "取不到用户 $RUN_USER 的 HOME" >&2
    exit 1
fi

case "$ACTION" in
  install)
    if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
        echo "找不到 $ROOT/.venv/bin/python —— 先建 venv 并装依赖：" >&2
        echo "  cd $ROOT && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
        exit 1
    fi
    cat > "$UNIT" <<EOF
[Unit]
Description=Agent-Ops Ollama Bridge (本地 AI)
After=network-online.target ollama.service
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
Group=$RUN_USER
WorkingDirectory=$ROOT
Environment=HOME=$RUN_HOME
Environment=LANG=C.UTF-8
Environment=PYTHONUNBUFFERED=1
ExecStart=$ROOT/.venv/bin/python -X utf8 $ROOT/app/bridge.py
Restart=always
RestartSec=5
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
EOF
    chmod 644 "$UNIT"
    systemctl daemon-reload
    systemctl enable --now "$SERVICE"
    echo "已安装并启动：$SERVICE（用户 $RUN_USER，目录 $ROOT）"
    systemctl --no-pager --lines=20 status "$SERVICE" || true
    ;;
  status)
    systemctl --no-pager --lines=40 status "$SERVICE" || true
    ;;
  logs)
    journalctl -u "$SERVICE" -n 200 --no-pager
    ;;
  uninstall)
    systemctl disable --now "$SERVICE" || true
    rm -f "$UNIT"
    systemctl daemon-reload
    echo "已卸载 $SERVICE（.env / data/ 未动）"
    ;;
  *)
    echo "用法：sudo bash deploy/install-ollama-service.sh {install|status|logs|uninstall}" >&2
    exit 2
    ;;
esac
