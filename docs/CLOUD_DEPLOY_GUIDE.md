# 云服务器部署指南（Oracle Cloud 甲骨文 / 海外 VPS + 手机公网安全访问）

本项目已内置**登录密码鉴权**（Cookie `HttpOnly` 会话 + 防爆破限流）、**PC/手机响应式界面**和 **Linux `systemd` 常驻部署模板**。

---

## 一、部署前先用 1 条命令体检你的 VPS

在 Xshell 的服务器终端执行：

```bash
uname -a && free -m && ldd --version | head -n1 && curl -fsSL --max-time 5 https://www.okx.com/api/v5/public/time && echo ""
```

重点看 4 项结果：
1. **能否直连 OKX**：最后能打印出 `{"code":"0","data":[{"ts":"..."}]}` 说明该节点可直接访问 OKX，无需挂代理。
   - **注意**：国内阿里云节点通常直连超时；甲骨文云（Oracle Cloud）如果选的是**韩国/日本/新加坡**等海外区通常可直连，但**美国区**部分 IP 会被 OKX 拦截，需以实际 `curl` 返回为准。
2. **内存（`free -m`）**：
   - 若为甲骨文 **ARM64 (Ampere)** 机型（常见 6GB~24GB 内存）：非常充裕。
   - 若为甲骨文免费 **AMD 1GB 内存小机**：同时开启 6 个独立仓进程容易内存吃紧，务必先开 **2GB Swap**：
     ```bash
     sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
     sudo mkswap /swapfile && sudo swapon /swapfile
     echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
     ```
3. **系统架构与 `glibc`**：`nautilus_trader` 官方提供 `x86_64` 与 `aarch64` 预编译轮子，推荐使用 **Ubuntu 22.04 / 24.04** 或 **Debian 12**（`glibc >= 2.35`）。

---

## 二、通过 GitHub 私有仓库同步代码

> 切勿创建公开仓库，虽然 `.gitignore` 已排除 `.env` 密钥、持仓账本 `state/` 和日志 `logs/`，私有仓库依然是最佳安全习惯。

### 1. 本地 Windows 首次推送到 GitHub
在 GitHub 网页新建一个 **Private** 空仓库（不要勾选 README / .gitignore），然后在本机项目目录执行：

```powershell
git remote add origin https://github.com/<你的用户名>/<私有仓库名>.git
git push -u origin main
```

### 2. 云端服务器拉取代码
在 Xshell 服务器终端执行：

```bash
git clone https://github.com/<你的用户名>/<私有仓库名>.git quant-lab
cd quant-lab
```

后续本地修改代码后，只需本地 `git push`，服务器端 `git pull && sudo systemctl restart quant-lab` 即可更新（不会覆盖服务器的 `.env` 与 `state/`）。

---

## 三、一键安装环境与启动常驻服务

### 1. 安装虚拟环境与依赖
```bash
bash deploy/install_linux.sh
```

### 2. 配置 `.env`（务必设置登录密码！）
编辑 `.env`：
```bash
nano .env
```
至少填写以下两项：
```env
QUANT_LAB_RELOAD=0
QUANT_LAB_AUTH_USER=admin
QUANT_LAB_AUTH_PASS=换成你的强密码
```
如果你有 OKX 模拟盘密钥，也可以一起填好（或登录后在网页「系统与密钥设置」里填）。

### 3. 注册为 systemd 后台服务（断掉 Xshell 也不停）
```bash
bash deploy/install_linux.sh --systemd
```
常用管理命令：
```bash
sudo systemctl status quant-lab     # 查看运行状态
sudo systemctl restart quant-lab    # 更新代码或改 .env 后重启
sudo journalctl -u quant-lab -f     # 实时查看服务输出
```

---

## 四、手机公网访问安全方案（二选一）

### 方案 A（推荐）：Nginx 反向代理 + HTTPS
1. 保持 `.env` 中 `QUANT_LAB_HOST=127.0.0.1`（不直接裸露 8001 端口）。
2. 参考 [`deploy/nginx-quant-lab.conf.example`](../deploy/nginx-quant-lab.conf.example) 配置 Nginx 反代到 `127.0.0.1:8001`，并配合 Certbot 申请免费 HTTPS 证书。
3. 手机浏览器访问 `https://你的域名`，通过内置登录页鉴权后即可正常使用。

### 方案 B（临时测试，无域名）：直接放行 `8001` 端口
1. 确保 `.env` 已配置强密码 `QUANT_LAB_AUTH_PASS`，并将 `QUANT_LAB_HOST=0.0.0.0`，重启服务。
2. 甲骨文云**必须同时放行两处防火墙**（缺一不可）：
   - **Oracle 控制台**：对应 VCN 子网的 Security List（Ingress Rule 放行 TCP `8001`）。
   - **Ubuntu 系统内部 `iptables`**：
     ```bash
     sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 8001 -j ACCEPT
     sudo netfilter-persistent save
     ```
3. 手机访问 `http://<服务器公网IP>:8001`，会先弹出登录页。

---

## 五、可选：同步本地历史回测数据（让云端回测图表直接有数据）
`.gitignore` 忽略了 `output/`，如希望云端工作台的「组合回测 / 敏感性 / 策略对比」页面直接显示结果，可以从本地上传 `output/*.csv`（或直接在云端跑一次对应脚本）：

```powershell
scp output/*.csv <用户名>@<服务器IP>:~/quant-lab/output/
```
