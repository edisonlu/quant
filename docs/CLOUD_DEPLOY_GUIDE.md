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

## 六、升级前账本检查与平仓异常恢复

- 管理员账本位于项目的 `state/`，其他用户位于 `state/tenants/u<id>/`。先确认租户、仓位和合约。
- 检查旧合并账本 `pods_state.json`。文件不存在可跳过。若内容为 `{}`，严格校验会拒绝读取，相关接口可能返回 HTTP 409。确认旧文件无有效记录、没有进程写入且逐仓账本与交易所一致后，将空壳文件移到备份目录。保留所有非空记录，损坏文件应单独对账。不要将此处理用于 `pod_<id>.json` 或其备份。

### 手动平仓后出现待对账锁

1. 确认对应策略已停止，备份逐仓 JSON 和成交库。记录目标合约行的 `reconciliation`，它是平仓请求的客户订单号 `clOrdId`。
2. 在对应 OKX 模拟账户核实订单终态、累计成交量、均价、手续费及剩余持仓。订单状态不明时保留锁，不重复下单。
3. 核对本地持仓、已实现盈亏、手续费和成交流水，先处理差异并避免重复补录。只清空锁字段不会修复账实差异。
4. 全部一致后，仅将该合约行的 `reconciliation` 改为 `""`，保存后复查账本及持仓。`rule_state.pending` 属于策略减仓订单，需另行核实，不要一并清除。

## 七、交易总台持仓对账

在「实时持仓与执行台」查看「持仓对账」。进入总台后发起只读查询，页面可见且停留在总台时约每 30 秒重新核对。手动点击「立即核对」可提前刷新，单仓平仓和一键全平操作结束后也会触发查询。

- 核对当前租户 OKX 模拟账户的 USDT 永续合约，比较方向、持仓张数及保证金模式。已停用但仍有仓位的账本、没有本地配置的交易所持仓、待核实订单都会列出。
- 发现差异时展开明细。一个合约有多条记录时逐条显示，避免多空相抵掩盖异常。成交期间两侧快照可能存在时间差，请在订单终态后复核。
- 「一致」仅表示本次持仓核对通过。此处不核对开仓均价、成交历史、余额或资金费率，不会改仓、补账、清除锁或自动停止策略。页面关闭时不进行这项轮询。
- 「未核实」表示本次读取失败，不能据此认定空仓。若有待对账锁，按第六节处理。

在项目根目录执行离线回归测试，使用临时目录、合成行情及模拟接口。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
node --test tests/desk_positions.test.js
```
