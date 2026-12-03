# OKX 模拟盘（Demo Trading）接入与运行指南

本指南用于在 **0 真实资金风险** 的前提下，将回测验证通过的 3 币种趋势策略（`BTC-USDT-SWAP`、`ETH-USDT-SWAP`、`SOL-USDT-SWAP`，4 小时周期）接入 OKX 模拟盘自动运行。

---

## 1. 申请 OKX 模拟盘专用 API Key

> **注意**：OKX 的**实盘 API Key** 与**模拟盘（Demo Trading）API Key** 是完全独立的两套密钥，不能混用。

1. 登录 OKX 网页端，在顶部导航栏点击「**交易**」→ 选择「**模拟交易**」（进入模拟盘环境，账户内会自带模拟 USDT 资金；如果没有，可以在模拟交易页面免费一键领取模拟资产）。
2. 在**模拟交易**模式下，点击右上角头像 → **API** → **创建 V5 API Key**。
3. 权限配置建议：
   - **用途**：绑定第三方应用 / API 交易（自定义名称如 `nautilus-demo`）。
   - **权限**：仅勾选 **「读取」** 和 **「交易」**，**严禁勾选「提币」**（即使在实盘也必须如此）。
   - **密码（Passphrase）**：自己设置一个口令并记住（创建后无法再次查看）。
   - **IP 白名单**：如果你是在固定服务器运行，强烈建议绑定服务器 IP。
4. 创建完成后保存好 3 个字段：`API Key`、`Secret Key`、`Passphrase`。
5. 在模拟交易页面把合约账户的持仓模式设为 **单向持仓（买卖模式 / Net mode）**（与代码中的 `OmsType.NETTING` 对齐）。

---

## 2. 在可视化工作台（或本地 `.env`）保存密钥

不需要在命令行手动配置系统环境变量。推荐直接启动本地可视化工作台，在页面中填写并保存到本地 `.env`（已被 `.gitignore` 忽略，不会上传）：

```powershell
.venv\Scripts\python app.py
```

或者直接双击项目根目录的 `start_ui.bat`，浏览器打开 `http://127.0.0.1:8001` 后，在首页左侧「OKX 模拟盘密钥设置」表单中填入 `API Key`、`Secret Key`、`Passphrase` 并点击 **「保存密钥到 .env」** 即可。

如果你习惯手动编辑文件，也可以复制 `.env.example` 为 `.env` 并填入对应字段。

---

## 3. 先做只读预检（`--check`）

在真正启动交易节点前，先跑一次预检，确认环境变量已读取、OKX Demo 公共合约规格可达、节点配置无误：

```powershell
.venv\Scripts\python run_okx_demo.py --check
```

看到以下输出即表示连通性与配置均已就绪：
- 3 个环境变量均显示 `[OK]`
- `BTC-USDT-SWAP.OKX` / `ETH-USDT-SWAP.OKX` / `SOL-USDT-SWAP.OKX` 显示 `[OK]` 及各自的 `multiplier`（例如 BTC `0.01`、ETH `0.1`、SOL `1`）
- 底部提示 `[READY]`

---

## 4. 启动模拟盘自动交易节点

确认预检通过后，去掉 `--check` 启动节点（默认参数为经过 27 组敏感性检验的稳健配置：`donchian=25`、`er=0.28`、`trail=3.0`、单币风险 `0.6%`、单币最高杠杆 `0.8x`、单日亏损 `3%` 自动熔断）：

```powershell
.venv\Scripts\python run_okx_demo.py
```

可选参数示例：

```powershell
# 调整单笔风险比例或单日熔断阈值
.venv\Scripts\python run_okx_demo.py --risk 0.005 --daily-loss-limit 0.03

# 如果你是欧洲或美国/澳洲合规账户，可指定 --region eea 或 --region us
.venv\Scripts\python run_okx_demo.py --region global --margin-mode cross
```

> 默认不开启 `--close-on-stop`，这样按 `Ctrl+C` 重启或更新程序时，**不会强行平掉模拟盘上正在持有的仓位**，重新启动后引擎会通过 `reconciliation=True` 自动对账接管现有持仓。

---

## 5. 运行后去哪里看日志 & 1~2 周观察清单

- **实时日志**：终端输出 + `logs/okx_demo.log`（或带日期后缀的日志文件）。
- 启动后几秒内，观察日志中是否出现：
  1. `Historical warmup finished (initialized=True, ...)` —— 说明已拉取最近 500 小时（约 21 天）历史 4h K 线完成指标预热，无需干等十几天。
  2. 账户余额与历史委托/持仓对账成功（Reconciliation），无报错。
- **建议模拟盘至少跑满 1~2 周，重点核对这 4 件事**：
  1. **实盘成交价 vs 信号收盘价**：市价 IOC 成交均价的真实滑点是否明显高于回测假设的 1 tick。
  2. **跨整点 4 小时收线稳定性**：北京时间 00:00、04:00、08:00、12:00、16:00、20:00 过后，WebSocket 是否准时推送新收线的 4h Bar 并触发策略逻辑。
  3. **断线重连恢复**：电脑休眠或网络波动后，NautilusTrader 是否能自动重连并同步仓位状态。
  4. **合约张数精度**：观察首次下单时日志打印的 `Submitting BUY/SELL qty=...` 是否与 OKX 模拟交易页面的持仓数量完全一致。
