# Quant Lab · OKX 永续量化交易工作台

面向 **OKX 永续合约（USDT-SWAP）** 的多租户量化交易与策略研发平台：把「策略研究 → 回测体检 → 模拟盘前向验证 → 交易总台监控 → 归因复盘」串成一条闭环。

- **执行引擎**：`NautilusTrader`，每个启用币种作为一个独立子进程运行，负责行情订阅、历史 K 线预热、下单与本地账本落盘。
- **Web 后端**：`FastAPI + Uvicorn`（默认 `127.0.0.1:8001`），提供多用户认证、策略工坊、历史回测、交易总台、币种/仓位管理与 OKX 8h 资金费率自动同步。
- **前端界面**：原生 HTML/CSS/JS（无构建步骤，静态文件直出 + ECharts），支持亮/暗/跟随系统主题与移动端布局。
- **数据存储**：SQLite（WAL 模式）+ 每仓 JSON 账本 + 按仓独立的控制台日志。

> ⚠️ 本项目目前**只用于离线研究、OKX 模拟盘与纸面账本验证**，不包含实盘资金操作，也未通过实盘验收。

---

## 一、核心能力

| 模块 | 说明 |
| :--- | :--- |
| **交易总台** | 实时权益曲线、OKX 实时 USDT 余额（8s 缓存）、成交明细（按订单聚合拆分撮合）、持仓与止损止盈进度、事件时间线与中文日志解析 |
| **策略中心** | 策略工坊（可视化配置 1~3 个 AND 入场条件 + 风控/出场）、一键试跑回测（5M/15M/1H/4H/1D × 多币种）、币种管理（一币一仓）、参数热力图、策略 5 状态生命周期 |
| **AI 中心** | 市场状态（ER/波动率分组）、诊断与归因表、AI 旁路审核记分卡（同意/反对/等待，默认不拦截成交）、历史影子回放、D5 行情分析中心 |
| **账本与对账** | `pod_fills` 持久化账本（同订单部分成交聚合）、`FUNDING` / `ADJUSTMENT` 非交易流水（计入净盈亏但不污染胜率与 Maker 占比）、对账校准脚本 |
| **多租户** | 多用户登录，按 `user_id` 隔离策略、密钥、仓位、账本与日志；共享的用户表与自定义策略表 |
| **研究流水线** | 成本真实的回测引擎、参数敏感性扫描、组合回测、市场状态与单因子条件收益研究、可复现快照与研究报告 |

---

## 二、架构

```text
浏览器 (ui/, 原生 SPA + ECharts)
   │  /api/*
   ▼
FastAPI (app.py, 127.0.0.1:8001)
   ├── web/routers/auth.py        登录 / 用户管理 / OKX 密钥与白名单
   ├── web/routers/strategies.py  策略工坊 CRUD + 试跑回测
   ├── web/routers/pods.py        币种管理 / 单仓与全仓启停 / 一键全平
   ├── web/routers/desk.py        交易总台 / 成交流水 / 资金费率同步
   ├── web/routers/platform.py    市场状态 / 生命周期 / 诊断 / AI 审核与回放
   ├── web/routers/backtest.py    组合基准与自定义回测
   │
   ├── lifespan 后台协程 ── shadow_loop()（影子审核）
   │                     └─ funding_sync_loop()（每天 00:05/08:05/16:05 同步 OKX 8h 资金费）
   ▼
策略子进程 (run_okx_demo.py → NautilusTrader TradingNode)
   └── strategies/ 规则引擎 ── 下单 / 账本 / 熔断 / K 线看门狗
```

---

## 三、目录结构

```text
.
├── app.py                      # FastAPI 入口、鉴权中间件、静态资源与后台任务
├── run_okx_demo.py             # 单仓策略独立子进程入口（TradingNode）
├── backtest_pods.py            # 统一回测引擎（含 OKX VIP0 手续费、滑点、8h 资金费）
├── backtest_*.py               # 各策略/组合的历史回测与参数敏感性脚本
├── compare_*.py / tune_*.py    # 跨策略对比与参数调优
├── fills_db.py                 # pod_fills 持久化账本（SQLite）
├── pods_store.py               # pods.json 配置与每仓 JSON 账本读写
├── strategies_store.py         # 自定义策略定义与校验
├── users_store.py              # 用户表与多租户工作区解析
├── config_store.py             # .env 加载与配置存取
├── strategies/                 # 策略实现与注册表
├── web/                        # 后端运行时状态、路由与平台服务
│   └── routers/                # auth / strategies / pods / desk / platform / backtest
├── ui/                         # 原生前端 SPA（index.html + css/ + js/ + vendor/）
├── scripts/                    # 数据下载、研究流水线、AI 执行器、对账与运维脚本
├── tests/                      # Python(unittest) 与 JS(node --test) 离线测试
├── deploy/                     # Linux 安装脚本与 systemd 服务模板
├── docs/                       # 研究规范、研究历史、部署与接入指南
├── data/                       # 历史行情与资金费率缓存（gitignore）
├── output/                     # 回测报告、研究归档与 AI 账本（gitignore）
├── state/                      # SQLite 库、仓位账本与租户工作区（gitignore）
└── logs/                       # 应用与各仓控制台日志（gitignore）
```

---

## 四、快速开始

### 1. 环境准备

需要 **Python ≥ 3.12**。推荐使用 `uv`：

```powershell
uv venv .venv
uv pip install --python .venv cryptography nautilus_trader pandas requests fastapi uvicorn
```

或直接使用 `pip`：

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install cryptography nautilus_trader pandas requests fastapi uvicorn
```

### 2. 启动 Web 工作台

```powershell
.venv\Scripts\python.exe app.py
# 或双击 start_ui.bat
```

浏览器访问 <http://127.0.0.1:8001>，页面左侧进入「系统设置」填写 OKX 模拟盘密钥（写入本地 `.env`，已被 `.gitignore` 忽略）。

主要环境变量（完整见 `.env.example`）：

| 变量 | 说明 |
| :--- | :--- |
| `OKX_DEMO_API_KEY` / `_SECRET` / `_PASSPHRASE` | OKX **模拟盘**专用密钥（与实盘密钥不通用） |
| `OKX_PROXY_URL` | 可选 HTTP/SOCKS 代理 |
| `QUANT_LAB_HOST` / `QUANT_LAB_PORT` | 服务监听地址与端口（默认 `127.0.0.1:8001`） |
| `QUANT_LAB_RELOAD` | 是否开启热重载（云端部署置 `0`） |
| `QUANT_LAB_AUTH_USER` / `_PASS` / `_SECRET` | 初始管理员账号与可选的会话签名密钥 |

### 3. 下载历史数据

```powershell
# 币安现货 K 线（公开免密钥）
.venv\Scripts\python.exe scripts\download_binance_klines.py --symbol BTCUSDT --interval 1h --start 2026-01 --end 2026-11

# 币安 / OKX 永续 K 线与资金费率
.venv\Scripts\python.exe scripts\download_perp_and_funding.py
```

### 4. 命令行回测

```powershell
# 统一引擎：跑当前 pods.json 中的全部仓位
.venv\Scripts\python.exe backtest_pods.py

# 单策略趋势回测（可切换 --exchange binance / okx）
.venv\Scripts\python.exe backtest_perp_trend.py --exchange okx

# 多币种组合回测 + 参数敏感性网格
.venv\Scripts\python.exe backtest_portfolio_trend.py

# 多策略同台对比
.venv\Scripts\python.exe compare_strategies.py
```

结果输出到 `output/`（`*.csv` / 交互式 HTML 报告）。

### 5. OKX 模拟盘

```powershell
# 只读预检：校验密钥、合约规格与节点配置
.venv\Scripts\python.exe run_okx_demo.py --check

# 启动命令行交易节点（不动 Web 工作台已管理的仓位）
.venv\Scripts\python.exe run_okx_demo.py
```

默认**不开启** `--close-on-stop`：重启进程不会强平已有仓位，引擎会通过 `reconciliation=True` 自动对账接管。详细接入流程见 [docs/OKX_DEMO_GUIDE.md](docs/OKX_DEMO_GUIDE.md)。

---

## 五、策略库

内置策略（`strategies/`，由 [strategies/registry.py](strategies/registry.py) 注册）：

| ID | 名称 | 逻辑概要 |
| :--- | :--- | :--- |
| `perp_atr_trend` | Strategy A — ATR 趋势突破 | 唐奇安突破 + ER 效率过滤 + EMA 趋势过滤 + ATR 风险定仓与移动止损 |
| `perp_candle_flip` | Strategy B — 15M 顺势首根翻转 | 顺势方向的首根实体翻转 + 固定保证金占比收益止盈止损 |
| `perp_trend_grid` | Strategy C — 1H 顺势动态 ATR 网格 | Post-Only Maker 挂单 + ER 趋势暂停 + 破位止损重置 |
| `perp_tsmom` | Strategy D — 1D 多周期动量 (D5) | 多周期时序动量与风险预算分散 |
| `perp_macd_ema` | Strategy E — 4H MACD EMA Trend V1 | MACD 与 EMA 组合趋势信号 |
| 自定义 | `perp_rule_tpsl` 规则引擎 | 1~3 个 AND 入场条件（神经动量 / 鳄鱼碎形 / 高周期 EMA / RSI / EMA 交叉 / 布林 / 唐奇安 / ER 过滤）+ 分批止盈、保本、ATR 移动止盈 + 风险/保证金定仓 |

公共基座 [strategies/base.py](strategies/base.py) 提供虚拟子账本、成交实时入库、日亏损熔断、K 线看门狗重放（防 WS 漏推）与合约张数取整。

---

## 六、研究规范与文档

研究流程、验收门槛与已证伪结论均**强制归档**，开工前请先读规范再查历史，避免重复踩坑：

| 文档 | 内容 |
| :--- | :--- |
| [docs/RESEARCH_SOP.md](docs/RESEARCH_SOP.md) | 研究红线（逻辑先行、全成本、防未来函数、单次盲测、跨币种不改参、参数高原…） |
| [docs/STRATEGY_SOP.md](docs/STRATEGY_SOP.md) | 十项验收标准与结果卡格式 |
| [docs/RESEARCH_HISTORY.md](docs/RESEARCH_HISTORY.md) | 历史研究轮次总览与**禁止重跑**的已淘汰方向 |
| [docs/STRATEGY_AUDIT_001.md](docs/STRATEGY_AUDIT_001.md) | 策略体检报告（MFE/MAE、成本占比、去最优后收益、分市场状态表现） |
| [docs/HANDOFF.md](docs/HANDOFF.md) | 系统交接文档：代码地图、交易机制与易误解设计点 |
| [docs/OKX_DEMO_GUIDE.md](docs/OKX_DEMO_GUIDE.md) | OKX 模拟盘接入与观察清单 |
| [docs/CLOUD_DEPLOY_GUIDE.md](docs/CLOUD_DEPLOY_GUIDE.md) | 云端部署（Nginx + systemd） |
| [docs/D5_REVIEW.md](docs/D5_REVIEW.md) | D5 行情分析中心的运行与口径 |

---

## 七、测试

离线、无网络依赖：

```powershell
# Python（unittest，34 个测试文件）
.venv\Scripts\python.exe -m unittest discover -s tests

# 前端（node --test，需 Node.js 18+）
node --test tests/
```

改动后的最低验证要求：

```powershell
.venv\Scripts\python.exe -m py_compile <改动的 .py 文件>
node --check ui/js/<改动的 .js 文件>
```

静态资源（CSS/JS）变更需同步递增 [ui/index.html](ui/index.html) 中的 `?v=N` 版本号。

---

## 八、部署

`deploy/` 提供 Linux（Ubuntu 22.04/24.04、Debian 12）安装与守护方案：

```bash
bash deploy/install_linux.sh              # 安装 .venv、依赖与 .env 模板
bash deploy/install_linux.sh --systemd    # 额外安装并启用 systemd 服务
```

`deploy/` 内的服务模板：`quant-lab.service.example`（Web 工作台）、`quant-active.service`（AI 模拟盘执行器）、`quant-d5@.service`（D5 worker）；Nginx 反向代理样例见 `deploy/nginx-quant-lab.conf.example`，完整步骤见 [docs/CLOUD_DEPLOY_GUIDE.md](docs/CLOUD_DEPLOY_GUIDE.md)。

---

## 九、关键机制与注意事项

1. **OKX 按「张」下单**：`BTC-USDT-SWAP` 1 张 = `0.01 BTC`，`ETH` 1 张 = `0.1 ETH`，`SOL` 1 张 = `1 SOL`。所有下单量必须按合约步长取整。
2. **风险定仓 ≠ 满杠杆**：`risk_pct` 模式下 `名义开仓额 = 本金 × 风险% ÷ 止损幅度%`，实效杠杆 ≈ `风险% ÷ 止损幅度%`；配置里的杠杆只是名义天花板。
3. **8h 资金费不走 `OrderFilled`**：由后台协程每天北京时间 00:05 / 08:05 / 16:05 拉取 OKX 账单幂等入库，计入总净盈亏但不影响交易笔数、胜率与 Maker 占比。
4. **持仓安全**：重启任何策略进程前先确认该仓为空仓（`virtual_qty == 0.0`），避免持仓期间粗暴重启。
5. **密钥安全**：OKX 模拟盘密钥与实盘密钥完全独立；**严禁勾选「提币」权限**；`.env` 已被 `.gitignore` 忽略，切勿提交任何真实密钥。
6. **提交约定**：工作区存在未跟踪的账本类文件（如 `fills.db`），**不要执行 `git add .`**，必须显式指定文件名。

---

## 十、风险与局限

1. **回测不代表实盘表现**：历史收益无法保证未来收益，策略在不同市场状态（趋势/震荡/高波动）下差异极大。
2. **成交假设偏乐观**：回测基于 K 线撮合，未完整建模盘口深度、真实滑点、网络延迟与市场冲击；模拟撮合价格也可能偏离触发价。
3. **强依赖少数大单**：当前主力趋势策略胜率集中在 35%~45%，盈利来自少数趋势单，去掉前 5% 盈利交易后可能转负——这是已知特性，不是 bug。
4. **不构成投资建议**：本项目为研究与教学用途，未通过实盘验收前不得投入真实资金。
