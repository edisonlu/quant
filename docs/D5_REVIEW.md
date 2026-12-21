# D5 行情分析中心

从左侧菜单进入「AI 行情分析中心」（#/ai），手机端从「更多」进入。所有登录用户看到同一份公共模拟数据，与租户资金无关。页面只读 /api/desk/d5-review，可见期间每分钟更新，也可点击「刷新快照」。

## 运行

云端由 systemd 管理两个单实例服务，模板见 [quant-d5@.service](../deploy/quant-d5@.service)。云端账本为主，勿用旧的本地副本覆盖。检查状态与日志可运行

    systemctl status quant-d5@paper quant-d5@review
    sudo journalctl -u quant-d5@paper -u quant-d5@review -n 50

默认不调用模型。使用网页管理无需编辑服务配置。账本位于项目 output/momentum，分析服务每 120 秒刷新 checked，模拟账本 asof 按已收盘小时更新。系统服务要求已有 d5_paper.json，迁移时连同 analysis 目录一起备份和恢复。

仅在独立本地调试环境中，从项目目录手动启动分析进程

    .venv/Scripts/python.exe -X utf8 -m scripts.d5_review --watch

每两分钟检查一次。output/momentum/analysis 内按 UTC 日期保存快照，history.json 记录模拟开仓审核和结算，public.json 供显示。若账本断档导致错过整轮开平仓，停止推进并在日志报错，需核对历史。不要并行启动多个写入进程。

## 口径

D5 账本在 UTC 00:00 更新后，读取三个标的的已收盘日线。当时空仓且有方向，才在 01:00 模拟成交前记录决定。过时、已持仓、空信号不补评。各组采用相同的 D5 实际模拟成交量，整轮从空仓到再次空仓的权益差包含减仓、加仓、手续费和资金费。没有独立复利或提前再入场。

A 保留原成交。B 在四周期方向完全一致时接受。C 仅接受或跳过，缺失、超时、格式错误均不计入 C 及其对应基准。跳过记零。模型费用未扣，使用量随成功结果保存在本地。已有仓位不计入实验。

## 模型服务

管理员登录后进入「系统设置 → AI 模型管理」。先选供应商与模型，输入供应商 API Key。通义千问还需地域与工作空间 ID。测试连接会调用一次真实接口并验证返回格式，不保存配置。保存并应用会切换全局供应商，只有勾选启用才发起后续审核。留空保留已有密钥。删除正在使用的网页密钥会关闭审核，不会删除环境变量。其他兼容服务的 HTTPS 地址仍由服务器配置。

网页保存仅在 state/d5_provider.json 中保留密文与末四位掩码。首次保存时 Web 用户在 ~/.config/quant-lab/review.key 创建独立主密钥，权限 0600。两个服务使用同一用户，备份时分开保管密钥与密文。主密钥丢失后需重新录入凭证。网页未设置时沿用原有环境变量，网页配置优先。首次切换后旧版页面需刷新。建议仅在受信任的 HTTPS 管理页面使用。

|服务|专属凭证|默认模型|覆盖变量|
|---|---|---|---|
|openai|OPENAI_API_KEY|gpt-4.1-mini|D5_OPENAI_MODEL|
|gemini|GEMINI_API_KEY|gemini-4-hydrogen|D5_GEMINI_MODEL|
|deepseek|DEEPSEEK_API_KEY|deepseek-flash|D5_DEEPSEEK_MODEL|
|qwen|DASHSCOPE_API_KEY|qwen-plus|D5_QWEN_MODEL|
|compatible|D5_COMPATIBLE_API_KEY|必须指定|D5_COMPATIBLE_MODEL|

千问另需 D5_QWEN_WORKSPACE，D5_QWEN_REGION 默认 ap-southeast-1（新加坡），北京选 cn-beijing。工作空间、地域、模型权限和密钥必须对应。兼容模式需要受信任的 HTTPS D5_COMPATIBLE_BASE_URL（例如 https://example.org/v1），自动追加 /chat/completions，需支持 JSON Object、system 消息与 max_tokens。不要复用其他厂商的密钥。

仅发送币种、时间、收盘价、动量、ATR 比率及周期涨跌幅。每个币每个新候选最多尝试一次，可能产生费用。调用失败无重试或跨服务回退。网页显示已配置仅表示本地配置齐全，不保证连通。成功响应按供应商与返回模型分组，各自比较匹配的 A 组交易，不同期间不适宜直接排名。原历史记录缺少服务名时归为 OpenAI。未实现并行多模型投票或预算管理。
