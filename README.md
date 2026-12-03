# NautilusTrader 加密货币最小回测实验

这是一个用于体验 **NautilusTrader** 事件驱动回测架构的最小本地量化项目，使用真实的币安（Binance）`BTCUSDT` 2024 年 1 小时现货 K 线数据，运行一个只做多（Long-Only）的双 EMA 均线交叉策略。

> 仅供研究与教学演示，**不包含任何 API 密钥或实盘下单功能**。

## 目录结构

```text
.
├── pyproject.toml                  # 项目依赖声明
├── .gitignore                      # 忽略虚拟环境、下载数据与回测报告
├── scripts/
│   └── download_binance_klines.py  # 从 data.binance.vision 下载历史 K 线并转为 UTC 收盘时间戳 CSV
├── strategies/
│   └── ema_cross_long.py           # 只做多双 EMA 交叉策略（NautilusTrader Strategy）
├── backtest_ema.py                 # 回测入口脚本（配置交易所、加载数据、输出报告）
├── data/                           # 下载的原始压缩包与清洗后的 K 线 CSV（运行后生成）
└── output/                         # 回测成交、持仓与账户明细 CSV（运行后生成）
```

## 环境准备与运行步骤

1. 创建虚拟环境并安装依赖（Windows PowerShell）：

```powershell
uv venv .venv
uv pip install --python .venv nautilus_trader pandas requests
```

2. 下载 2024 年币安 `BTCUSDT` 1 小时现货 K 线（公开免密钥数据）：

```powershell
.venv\Scripts\python scripts\download_binance_klines.py
```

可选参数：`--symbol`（默认 `BTCUSDT`）、`--interval`（默认 `1h`）、`--start`（默认 `2024-01`）、`--end`（默认 `2024-12`）、`--output`（默认 `data/<SYMBOL>-<INTERVAL>.csv`）。如果某个月份尚未生成月度打包文件（例如当月），脚本会自动回退下载该月的日度 K 线文件并合并。

例如下载 2026 年年初至今数据并回测：

```powershell
.venv\Scripts\python scripts\download_binance_klines.py --start 2026-01 --end 2026-11 --output data/BTCUSDT-1h-2026.csv
.venv\Scripts\python backtest_ema.py --data data/BTCUSDT-1h-2026.csv
```

3. 运行默认参数回测（`EMA(10, 30)`，单次固定下单 `0.01 BTC`）：

```powershell
.venv\Scripts\python backtest_ema.py
```

也可以自定义均线周期与下单量，例如：

```powershell
.venv\Scripts\python backtest_ema.py --fast 20 --slow 50 --size 0.01
```

运行完成后，控制台会打印收益、胜率、与同期买入持有（Buy & Hold）的对比，并在 `output/` 目录生成：

- `output/order_fills.csv`：逐笔成交明细与手续费
- `output/positions.csv`：每轮持仓开平仓时间与已实现盈亏
- `output/account.csv`：账户余额变化记录

## 方案 C：合约趋势（策略 A）vs 资金费率套利（策略 B）同台对比

针对 `1,000 USDT` 资金、币安 + OKX VIP0 手续费（Maker `0.02%` / Taker `0.05%`）、滑点与每 8 小时真实资金费率，新增了以下模块：

- [download_perp_and_funding.py](file:///d:/agyProject/量化/scripts/download_perp_and_funding.py)：下载币安永续 K 线与资金费率（2024 & 2026）及 OKX 永续 K 线与资金费率。
- [perp_atr_trend.py](file:///d:/agyProject/量化/strategies/perp_atr_trend.py) / [backtest_perp_trend.py](file:///d:/agyProject/量化/backtest_perp_trend.py)：**策略 A**（4h Donchian 突破 + EfficiencyRatio 过滤 + EMA 趋势过滤 + ATR 等风险定仓与移动止损）及 `PerpEMACross` 基准，支持币安（最小 `0.001 BTC` / `100U`）和 OKX（最小 `0.0001 BTC` / `5U`）合约规格。
- [backtest_funding_arb.py](file:///d:/agyProject/量化/backtest_funding_arb.py)：**策略 B**（`B1-Hold` / `B1-Filter` 期现套利 + `B2` 币安↔OKX 跨所永续资金费率差套利）。
- [compare_strategies.py](file:///d:/agyProject/量化/compare_strategies.py)：在 2024 年牛市与 2026 年初至今两段样本上同台运行并导出对比表至 `output/comparison_summary.csv`。

运行步骤：

```powershell
# 1. 下载双所永续行情与历史资金费率
.venv\Scripts\python scripts\download_perp_and_funding.py

# 2. 单独运行策略 A（可切换 --exchange binance 或 okx）
.venv\Scripts\python backtest_perp_trend.py --exchange okx --data data/OKX-BTC-SWAP-1h-2024.csv --funding data/BTCUSDT-funding-2024.csv

# 3. 运行策略 A + 策略 B + 基准的完整同台对比
.venv\Scripts\python compare_strategies.py

# 4. 运行 BTC + ETH + SOL 多币种组合回测与 27 组参数敏感性检验
.venv\Scripts\python backtest_portfolio_trend.py

# 5. 启动可视化量化工作台（内置密钥管理、模拟盘启停、交互式回测与参数热力图）
.venv\Scripts\python app.py
# 或直接双击 start_ui.bat，浏览器访问 http://127.0.0.1:8001

# 6. 命令行方式运行 OKX 模拟盘预检与节点（会自动读取本地 .env 密钥）
.venv\Scripts\python run_okx_demo.py --check
.venv\Scripts\python run_okx_demo.py
```

`backtest_portfolio_trend.py` 会将单币种 vs 3 币种组合对比以及 27 组 3D 参数网格结果导出至 `output/portfolio_comparison.csv` 与 `output/parameter_sensitivity_grid.csv`；模拟盘详细接入流程见 [OKX_DEMO_GUIDE.md](file:///d:/agyProject/量化/docs/OKX_DEMO_GUIDE.md)。

## 重要风险与局限提示

1. **回测不代表实盘表现**：历史收益无法保证未来收益，任何策略在不同市场状态下表现差异很大。
2. **交易成本与冲击简化**：本示例使用了 NautilusTrader 内置 `TestInstrumentProvider.btcusdt_binance()` 的 0.1% Maker/Taker 费率，但仅基于 1 小时 K 线撮合，**未建模盘口深度、真实滑点、网络延迟与资金冲击**。
3. **策略本身仅为教学示例**：双 EMA 交叉属于最基础的趋势跟踪示范，震荡市会频繁触发假信号并磨损手续费，**不能直接用于实盘盈利**。
4. **密钥安全**：如果未来接入交易所测试网或实盘，切勿将 API Key / Secret 写入代码或提交到版本库，应通过环境变量或密钥管理服务注入，且优先从只读权限与官方测试网（Testnet）开始验证。
