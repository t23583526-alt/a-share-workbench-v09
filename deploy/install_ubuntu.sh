#!/usr/bin/env bash
# ==============================================================================
# A股中线趋势决策与自我进化工作台（v0.9.5）Ubuntu 原生一键安装与升级脚本
# 适用系统：Ubuntu 20.04 / 22.04 / 24.04 (非 Docker 环境)
# 默认安装目录：/opt/a-share-workbench-v09
# 默认绑定域名：A.jiamanyou.com.cn（同时兼容小写 a.jiamanyou.com.cn）
# 用法：
#   sudo bash deploy/install_ubuntu.sh
#   sudo bash deploy/install_ubuntu.sh --domain A.jiamanyou.com.cn --port 8000 --ssl
# ==============================================================================

set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/t23583526-alt/a-share-workbench-v09.git}"
APP_DIR="${APP_DIR:-/opt/a-share-workbench-v09}"
DOMAIN="${DOMAIN:-A.jiamanyou.com.cn}"
PORT="${PORT:-8000}"
ENABLE_SSL="${ENABLE_SSL:-0}"
SERVICE_NAME="a-share-workbench"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain) DOMAIN="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --dir) APP_DIR="$2"; shift 2 ;;
    --ssl) ENABLE_SSL="1"; shift ;;
    *) echo "[提示] 忽略未知参数: $1"; shift ;;
  esac
done

DOMAIN_LOWER="$(echo "$DOMAIN" | tr '[:upper:]' '[:lower:]')"

if [[ $EUID -ne 0 ]]; then
  echo "[错误] 请使用 root 或 sudo 运行此脚本，例如: sudo bash $0"
  exit 1
fi

echo "============================================================"
echo "  A股趋势决策工作台 v0.9.5 —— Ubuntu 原生一键部署"
echo "  安装路径: ${APP_DIR}"
echo "  目标域名: ${DOMAIN} (兼容 ${DOMAIN_LOWER})"
echo "  后端端口: 127.0.0.1:${PORT}"
echo "============================================================"

echo "[1/6] 安装 Ubuntu 基础依赖 (git / python3 / venv / nginx / curl)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y git python3 python3-venv python3-pip nginx curl tzdata
timedatectl set-timezone Asia/Shanghai 2>/dev/null || ln -sf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime

echo "[2/6] 拉取或更新最新代码..."
if [[ -d "${APP_DIR}/.git" ]]; then
  git -C "${APP_DIR}" fetch origin main
  git -C "${APP_DIR}" reset --hard origin/main
else
  mkdir -p "$(dirname "${APP_DIR}")"
  git clone --depth=1 "${REPO_URL}" "${APP_DIR}"
fi

echo "[3/6] 配置 Python 独立虚拟环境并安装依赖..."
cd "${APP_DIR}"
if [[ ! -d "${APP_DIR}/.venv" ]]; then
  python3 -m venv "${APP_DIR}/.venv"
fi

PIP_BIN="${APP_DIR}/.venv/bin/pip"
PY_BIN="${APP_DIR}/.venv/bin/python"
UVICORN_BIN="${APP_DIR}/.venv/bin/uvicorn"

# 优先使用清华 PyPI 镜像加速国内 Ubuntu 云服务器安装，失败自动回退官方源
"${PIP_BIN}" install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple || "${PIP_BIN}" install --upgrade pip
"${PIP_BIN}" install -r "${APP_DIR}/backend/requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple \
  || "${PIP_BIN}" install -r "${APP_DIR}/backend/requirements.txt"

echo "[4/6] 初始化或断点增量同步实盘 A 股前复权数据..."
mkdir -p "${APP_DIR}/data"
if [[ ! -f "${APP_DIR}/data/workbench_v09.db" ]]; then
  "${PY_BIN}" "${APP_DIR}/backend/seed_mock_data.py" --mode live
else
  echo "  检测到已有数据库，执行断点增量补齐（保留个人持仓与历史记录）..."
  "${PY_BIN}" "${APP_DIR}/backend/run_daily_pipeline.py" --incremental
fi

echo "[5/6] 配置并启动 systemd 守护服务 (${SERVICE_NAME})..."
cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=A-Share Trend Workbench v0.9.5 (FastAPI + Uvicorn)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
Environment=TZ=Asia/Shanghai
Environment=PYTHONUNBUFFERED=1
ExecStart=${UVICORN_BIN} backend.api_server:app --host 127.0.0.1 --port ${PORT}
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"

# 等待后端健康就绪
echo "  等待后端接口 127.0.0.1:${PORT} 就绪..."
READY=0
for _ in $(seq 1 20); do
  if curl -fsS "http://127.0.0.1:${PORT}/api/v09/dashboard" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 1
done

if [[ "${READY}" -ne 1 ]]; then
  echo "[警告] 服务启动检查超时，最近日志如下："
  journalctl -u "${SERVICE_NAME}" -n 30 --no-pager || true
  exit 1
fi
echo "  后端服务健康检查通过 (HTTP 200)！"

echo "[6/6] 配置 Ubuntu Nginx 反向代理 (${DOMAIN})..."
NGINX_CONF_CONTENT="server {
    listen 80;
    server_name ${DOMAIN} ${DOMAIN_LOWER};

    client_max_body_size 10m;

    location / {
        proxy_pass http://127.0.0.1:${PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 120s;
    }
}
"

if [[ -d /etc/nginx/sites-available && -d /etc/nginx/sites-enabled ]]; then
  NGINX_TARGET="/etc/nginx/sites-available/${SERVICE_NAME}.conf"
  printf "%s" "${NGINX_CONF_CONTENT}" > "${NGINX_TARGET}"
  ln -sf "${NGINX_TARGET}" "/etc/nginx/sites-enabled/${SERVICE_NAME}.conf"
else
  NGINX_TARGET="/etc/nginx/conf.d/${SERVICE_NAME}.conf"
  printf "%s" "${NGINX_CONF_CONTENT}" > "${NGINX_TARGET}"
fi

# 检查是否有其他 Nginx 配置冲突占用同一域名
CONFLICTS="$(grep -Ril "${DOMAIN_LOWER}" /etc/nginx/sites-enabled /etc/nginx/conf.d 2>/dev/null | grep -v "${SERVICE_NAME}.conf" || true)"
if [[ -n "${CONFLICTS}" ]]; then
  echo "[注意] 检测到以下旧 Nginx 配置也包含 ${DOMAIN_LOWER}，若旧版冲突请检查禁用："
  echo "${CONFLICTS}"
fi

nginx -t
systemctl enable nginx
systemctl reload nginx

if [[ "${ENABLE_SSL}" == "1" ]]; then
  if command -v certbot >/dev/null 2>&1; then
    echo "  正在通过 certbot 为 ${DOMAIN_LOWER} 申请/续期 HTTPS 证书..."
    certbot --nginx -d "${DOMAIN_LOWER}" --non-interactive --agree-tos --register-unsafely-without-email --redirect \
      || echo "[提示] certbot 自动签发失败，请确认域名 DNS 已解析到本机公网 IP 且 80/443 端口已放行。"
  else
    echo "[提示] 未安装 certbot，如需 HTTPS 可运行: apt-get install -y certbot python3-certbot-nginx && certbot --nginx -d ${DOMAIN_LOWER}"
  fi
fi

echo "============================================================"
echo "  部署完成！"
echo "  - 后端服务状态: systemctl status ${SERVICE_NAME}"
echo "  - 实时日志查看: journalctl -u ${SERVICE_NAME} -f"
echo "  - 本地接口验证: http://127.0.0.1:${PORT}/api/v09/dashboard"
echo "  - 外网访问地址: http://${DOMAIN} (配 HTTPS 后访问 https://${DOMAIN_LOWER})"
echo "  - 自动盘后同步: 已内置工作日 17:15 自动增量同步最新实盘日线"
echo "============================================================"
