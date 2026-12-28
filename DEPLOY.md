# A股中线趋势决策与自我进化工作台（v0.9.5）云服务器部署指南

目标访问域名：**`A.jiamanyou.com.cn`**（建议同时兼容小写 `a.jiamanyou.com.cn` 并配置 HTTPS 证书）。

## 方式一：Docker Compose 一键部署（推荐）

```bash
git clone https://github.com/t23583526-alt/a-share-workbench-v09.git /opt/a-share-workbench-v09
cd /opt/a-share-workbench-v09
docker compose up -d --build
```

容器首次启动会自动执行 `python backend/seed_mock_data.py --mode live` 同步中证活跃股池真实前复权日线并回放策略流水线，随后监听 `127.0.0.1:8000`，工作日 17:15 自动断点增量同步最新实盘日线。

## 方式二：Python 虚拟环境 + systemd 部署

```bash
git clone https://github.com/t23583526-alt/a-share-workbench-v09.git /opt/a-share-workbench-v09
cd /opt/a-share-workbench-v09
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
.venv/bin/python backend/seed_mock_data.py --mode live

cp deploy/a-share-workbench.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now a-share-workbench
```

## Nginx 反向代理与域名绑定（A.jiamanyou.com.cn）

1. 将域名 `A.jiamanyou.com.cn` 的 DNS A 记录解析至云服务器公网 IP。
2. 部署 Nginx 站点配置并启用 HTTPS：

```bash
cp /opt/a-share-workbench-v09/deploy/nginx-A.jiamanyou.com.cn.conf /etc/nginx/conf.d/a-share-workbench.conf
nginx -t && systemctl reload nginx

# 如服务器已安装 certbot，建议一键签发 HTTPS 证书：
certbot --nginx -d a.jiamanyou.com.cn
```

## 上线验证

```bash
curl -s http://127.0.0.1:8000/api/v09/dashboard | head -c 300
curl -I http://A.jiamanyou.com.cn/
```
