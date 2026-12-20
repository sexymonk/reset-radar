# ResetRadar · AI 订阅重置雷达

极简、隐私优先的本机 **AI 订阅周额度与 PM 重置公告监控工具**，内置**原生 macOS 状态栏常驻应用 (`ResetRadar.app`)** 与单屏极简 Web 面板，聚焦 **Codex、Antigravity、Gemini Web、Cursor、Grok Bot** 的周/周期重置与负责人全局重置动态。

## 核心特点

- **原生 macOS 顶部状态栏独立应用**：右上角常驻语义色点与倒计时，点击弹出毛玻璃浮窗，支持独立主屏窗口；有新重置公告、倒计时临界或状态变化时立即发送 macOS 系统通知并在屏幕右上角弹出轻提示横幅。
- **一屏极简、聚焦有效信息**：默认不统计 5 小时滚动窗口（可在 `config.json` 中开启），只聚焦「**重置消息 + 周额度/周期**」，点击任意一行才展开完整时间、时区、变化量与原始证据。
- **内置 5 个免 Key 社区 PM 重置追踪源（开箱即用，无需 X API 或 Cookie）**：
  - `NextReset API`（含 GitHub 开源备用镜像 `Ibunao/codex-reset-data`）
  - `ResetBeacon API`
  - `AGYResets API`（含新模型上线后的实时重置预警）
  - `ResetGemini RSS`
  - `T Salon AI 重置雷达 RSS`
  - 叠加 `Google News RSS (site:x.com/<handle>)` 与 `OpenAI Status RSS`
- **自动发现可选本地官方 CLI**：若本机装有 `agy` 或 `magpie`，自动只读采集周/周期额度；未安装也能直接监控全部社区重置消息。
- **已重置自动清理**：一旦负责人发布重置完成确认（如 `Back to 100%` / `lifecycle: confirmed`）或实测额度恢复，该轮预告与过时冲突自动归档清出界面，同时保留 SQLite 审计与去重记录。
- **严格隐私与安全**：绝不读取密码、Cookie、令牌、API Key 或聊天会话；绝不消耗模型额度；日志自动脱敏邮箱与本机路径；Web 服务严格仅监听 `127.0.0.1`。

## 快速安装（macOS 一键部署）

```bash
git clone https://github.com/sexymonk/reset-radar.git
cd reset-radar
./install.sh
```

脚本会自动创建 `.venv`、生成本地 `config.json`、使用 `swiftc` 原生编译 `~/Applications/ResetRadar.app` 并配置 `launchd` 开机常驻。

## 常用命令

```bash
./scripts/service-ctl.sh status    # 查看常驻服务状态
./scripts/service-ctl.sh restart   # 修改 config.json 后重启生效
./scripts/service-ctl.sh logs      # 查看运行日志
./scripts/service-ctl.sh stop      # 停止所有后台服务
./uninstall.sh                     # 卸载 LaunchAgents 与 App（保留本地配置和数据）
```

如需配置多账号别名、切换显示时区（默认 `Asia/Shanghai`）、开启 5 小时窗口或屏蔽特定平台关键词，直接编辑本地 `config.json`（已加入 `.gitignore`，不会提交到 Git）即可。
