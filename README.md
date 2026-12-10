# ChatGPT Usage Analytics

用于 Windows 的本机 ChatGPT / Codex 用量审计看板（支持通过 `config.json` 自定义监听端口、基线截止时间与各本地日志数据源路径）。看板在浏览器中提供主窗口、次窗口、具体周期、档位、模型、价格日期和长上下文规则筛选。

## 访问和更新

在 PowerShell 7 中运行 `./Start-Analytics.ps1`。启动器会复用已有服务，缺少运行环境时用 uv 建立 Python 环境并安装 Zstandard 支持。默认地址为 [本机看板](http://127.0.0.1:18473/)。

- **启动时的历史快照 → 增量复核** 按同一截止点重读变化的来源，重新核对去重、分档、价格与周期。
- **后续增量快照 → 更新至现在** 生成另一套数据库和看板快照。打开页面默认展示后续增量快照；尚未生成时回退到启动快照。启动时的历史审计仍可独立查看。
- 本次更新将 GPT-6.2 Astra 与 GPT-6 Luna 的历史计价核实范围延长至 **2026-12-01 UTC**，来源为官方 Standard 价目表，费率与 11 月 28 日固定快照相同。其他模型保留原核实日期限制，避免延用已到期的促销价。
- **额度周期** 可查看首次用尽、自然到期、重置锚点、订阅分段及切档判据。选择“完整管至首见 100%”可限定计量终点。同一笔请求可以关联五小时桶和周桶，任何单一视图中只计一次。
- [完整周期列表](http://127.0.0.1:18473/#complete) 逐管显示美元 API 等值，默认采用 Standard 基础价。选择“启用长上下文溢价”可并排核对调整后的金额和基础价。档位、模型、价目日期与首见 100% 的截止范围均参与计算。混合订阅按档列出估值，整管合计使用舍入前金额。计价覆盖率以当前已关联 Token 为分母，缺价及归属待定的用量单列。
- **价格与社区实测** 提供公开来源、单位与覆盖条件。匹配严格的记录有比值，邻近样本列出两侧实测和影响比较的因素。

## 数据与复算

采集器读取 Codex 当前与归档 rollout（支持 Zstandard）、元数据状态库、CC Switch 请求与备份、CodexPool 用量表和桌面端数值计量。旧测速报告、聚合日桶、运行错误和 ChatGPT 目录只用于可归属的恢复或交叉核对。可用 `USAGE_ROLLOUT_ROOTS` 提供其他 rollout 目录，以系统路径分隔符分开。

在项目根目录运行以下命令可以独立重建或检查。

```powershell
.private/ingest-env/Scripts/python.exe dashboard.py
.private/ingest-env/Scripts/python.exe -m unittest discover -v
node --test test_cycle_price_ui.js
```

主账本位于 `.private/usage.sqlite3`，前端数据位于 `.private/dashboard.json`。按请求计价后再汇总，无法确认的请求边界使用区间。原始日志、数值缓存、审计结果和本次启动记录由 Git 忽略。服务只监听 IPv4 回环地址，按路由提供前端和数值汇总，原始数据库没有下载路由。

`.private/initial-audit/` 单独保存首次发布的固定截止账本与聚合快照，供以后回溯。原生会话的增量缓存保存数值投影。其他来源会按可用的本机数据库及其历史备份复核；旧代理库或测速报表被轮换后，可与这份固定底稿对照。


## 本地路径与端口配置

可将 `config.example.json` 复制为 `config.json`（已加入 `.gitignore`），自定义 `port`、`baseline_cutoff`、`codex_home`、`rollout_roots`、`cc_switch_dir`、`codexpool_db`、`codex_desktop_logs_dir` 及 `token_speed_report_js`；未配置时自动回退至当前系统的标准用户目录（`~/.codex`、`%LOCALAPPDATA%` 等）。

## 开源许可

MIT License
