#!/bin/bash
# 晓寒AI回复系统 · Oracle Cloud Always Free（或任意 Ubuntu 22.04/24.04）一键安装
# 用法：把整个 xiaohan-ai-reply 目录上传到服务器后，在该目录执行：bash oracle/install.sh
set -e

APP_DIR=/opt/xiaohan-ai-reply
APP_USER=xiaohan
SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"

echo "== 1/6 安装系统依赖 =="
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip nginx \
  tesseract-ocr tesseract-ocr-chi-sim poppler-utils

echo "== 2/6 创建运行用户与目录 =="
id -u $APP_USER >/dev/null 2>&1 || sudo useradd -m -s /usr/sbin/nologin $APP_USER
sudo mkdir -p $APP_DIR
sudo cp -r "$SRC_DIR"/. $APP_DIR/
sudo mkdir -p $APP_DIR/data
sudo chown -R $APP_USER:$APP_USER $APP_DIR

echo "== 3/6 创建虚拟环境并安装 Python 依赖 =="
sudo -u $APP_USER python3 -m venv $APP_DIR/.venv
sudo -u $APP_USER $APP_DIR/.venv/bin/pip install -q --upgrade pip
sudo -u $APP_USER $APP_DIR/.venv/bin/pip install -q -r $APP_DIR/requirements.txt

echo "== 4/6 注册 systemd 服务（开机自启、崩溃自动重启） =="
sudo cp "$SRC_DIR/oracle/xiaohan-ai-reply.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now xiaohan-ai-reply

echo "== 5/6 配置 nginx 反向代理（80 端口） =="
sudo cp "$SRC_DIR/oracle/nginx-xiaohan.conf" /etc/nginx/sites-available/xiaohan-ai-reply
sudo ln -sf /etc/nginx/sites-available/xiaohan-ai-reply /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx

echo "== 6/6 放行防火墙 =="
sudo ufw allow 80/tcp 2>/dev/null || true
sudo ufw allow 443/tcp 2>/dev/null || true
# Oracle 镜像默认 iptables 也可能拦截，放行 80/443（无 ufw 时同样生效）
sudo iptables -I INPUT -p tcp --dport 80 -j ACCEPT 2>/dev/null || true
sudo iptables -I INPUT -p tcp --dport 443 -j ACCEPT 2>/dev/null || true

sleep 2
echo
echo "安装完成。健康检查："
curl -s http://127.0.0.1:8765/api/health | head -c 200; echo
echo
echo "下一步："
echo "1) 在 Oracle 控制台「虚拟云网络 → 安全列表」放行入站 80、443 端口（不做这步外网打不开）。"
echo "2) 浏览器打开 http://服务器公网IP/ 登录后台（admin / xiaohan2026，首次登录改密）。"
echo "3) 有域名后启用 HTTPS（微信客服回调必须）："
echo "   sudo apt install -y certbot python3-certbot-nginx"
echo "   先把 oracle/nginx-xiaohan.conf 里的 server_name 改成你的域名并 reload nginx，再执行："
echo "   sudo certbot --nginx -d 你的域名"
echo "常用命令：sudo systemctl status xiaohan-ai-reply | sudo journalctl -u xiaohan-ai-reply -f"
