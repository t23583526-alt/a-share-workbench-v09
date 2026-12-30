# A股中线趋势决策与自我进化工作台（v0.9.5）Ubuntu 云服务器部署指南

目标访问域名：**`A.jiamanyou.com.cn`**（兼容小写 `a.jiamanyou.com.cn`）。

---

## 一、Ubuntu 原生一键自动部署（推荐，无需 Docker）

适用于 Ubuntu 20.04 / 22.04 / 24.04 云服务器，脚本会自动完成：
1. 安装 `git`、`python3`、`python3-venv`、`nginx`、`curl`，并将服务器时区设为 `Asia/Shanghai`；
2. 克隆或平滑更新仓库代码至 `/opt/a-share-workbench-v09`；
3. 创建独立 Python 虚拟环境并安装依赖（优先使用清华 PyPI 镜像加速，失败自动回退官方源）；
4. 首次部署自动同步 400+ 只中证活跃股池真实前复权日线并回放初始化；再次运行则执行断点增量同步，**保留个人持仓与历史台账**；
5. 注册并启动 `systemd` 守护服务（`a-share-workbench`，开机自启、异常自动重启，内置工作日 17:15 盘后自动同步）；
6. 自动写入 Nginx 反向代理配置并重载，绑定域名 `A.jiamanyou.com.cn` → `127.0.0.1:8000`。

### 方式 A：直接一行远程执行（最省心）

```bash
curl -fsSL https://raw.githubusercontent.com/t23583526-alt/a-share-workbench-v09/main/deploy/install_ubuntu.sh | sudo bash -s -- --domain A.jiamanyou.com.cn --port 8000
```

### 方式 B：先克隆仓库再运行安装脚本

```bash
git clone https://github.com/t23583526-alt/a-share-workbench-v09.git /opt/a-share-workbench-v09
cd /opt/a-share-workbench-v09
sudo bash deploy/install_ubuntu.sh --domain A.jiamanyou.com.cn --port 8000
```

> 如需顺便自动申请 Let's Encrypt HTTPS 证书，在命令末尾追加 `--ssl` 参数即可（需提前将 `A.jiamanyou.com.cn` 的 DNS A 记录解析至云服务器公网 IP，并放行 80/443 安全组端口）。

---

## 二、常见运维与更新命令

```bash
# 1. 查看服务运行状态与实时日志
sudo systemctl status a-share-workbench
sudo journalctl -u a-share-workbench -f

# 2. 后续代码升级（自动拉最新代码、断点补齐行情并重启服务，不丢失个人持仓）
sudo bash /opt/a-share-workbench-v09/deploy/install_ubuntu.sh --domain A.jiamanyou.com.cn

# 3. 单独配置/续期 HTTPS 证书（Ubuntu）
sudo apt-get install -y certbot python3-certbot-nginx
sudo certbot --nginx -d a.jiamanyou.com.cn

# 4. 验收检查
curl -s http://127.0.0.1:8000/api/v09/dashboard | head -c 300
curl -I http://A.jiamanyou.com.cn/
```
