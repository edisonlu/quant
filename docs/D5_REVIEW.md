# D5 行情分析中心

从左侧菜单进入「AI 行情分析中心」（#/ai），手机端从「更多」进入。所有登录用户看到同一份公共模拟数据，与租户资金无关。页面只读 /api/desk/d5-review，可见期间每分钟更新，也可点击「刷新快照」。

## 运行

保持 scripts.d5_paper 正常运行，分析进程从项目目录单实例启动。当前为本地进程，未设置开机自启。

    .venv/Scripts/python.exe -X utf8 -m scripts.d5_review --watch

每两分钟检查一次。output/momentum/analysis 内按 UTC 日期保存快照，history.json 记录模拟开仓审核和结算，public.json 供显示。若账本断档导致错过整轮开平仓，停止推进并在日志报错，需核对历史。不要并行启动多个写入进程。

## 口径

D5 账本在 UTC 00:00 更新后，读取三个标的的已收盘日线。当时空仓且有方向，才在 01:00 模拟成交前记录决定。过时、已持仓、空信号不补评。各组采用相同的 D5 实际模拟成交量，整轮从空仓到再次空仓的权益差包含减仓、加仓、手续费和资金费。没有独立复利或提前再入场。

A 保留原成交。B 在四周期方向完全一致时接受。C 仅接受或跳过，缺失、超时、格式错误均不计入 C 及其对应基准。跳过记零。模型费用未扣，使用量随成功结果保存在本地。已有仓位不计入实验。

## 模型服务

仅分析进程需要凭证。通过该进程的环境变量或云端 systemd 的 EnvironmentFile 注入，不要将密钥写入仓库或网页。默认 D5_ENABLE_AI 关闭。设为 1 才允许请求。服务选择优先读取 state/d5_provider.json，其次读取 D5_PROVIDER，缺省 openai。管理员可在设置 → 多用户管理 → D5 模拟审核中保存全局选择（含 off），Web 与分析进程需共享此文件。环境变更需重启分析进程，网页切换在下一次刷新生效。

|服务|专属凭证|默认模型|覆盖变量|
|---|---|---|---|
|openai|OPENAI_API_KEY|gpt-4.1-mini|D5_OPENAI_MODEL|
|gemini|GEMINI_API_KEY|gemini-4-hydrogen|D5_GEMINI_MODEL|
|deepseek|DEEPSEEK_API_KEY|deepseek-flash|D5_DEEPSEEK_MODEL|
|qwen|DASHSCOPE_API_KEY|qwen-plus|D5_QWEN_MODEL|
|compatible|D5_COMPATIBLE_API_KEY|必须指定|D5_COMPATIBLE_MODEL|

千问另需 D5_QWEN_WORKSPACE，D5_QWEN_REGION 默认 ap-southeast-1（新加坡），北京选 cn-beijing。工作空间、地域、模型权限和密钥必须对应。兼容模式需要受信任的 HTTPS D5_COMPATIBLE_BASE_URL（例如 https://example.org/v1），自动追加 /chat/completions，需支持 JSON Object、system 消息与 max_tokens。不要复用其他厂商的密钥。

仅发送币种、时间、收盘价、动量、ATR 比率及周期涨跌幅。每个币每个新候选最多尝试一次，可能产生费用。调用失败无重试或跨服务回退。网页显示已配置仅表示本地配置齐全，不保证连通。成功响应按供应商与返回模型分组，各自比较匹配的 A 组交易，不同期间不适宜直接排名。原历史记录缺少服务名时归为 OpenAI。未实现并行多模型投票或预算管理。
