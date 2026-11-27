# TV Web Server · 局域网大屏轮播与远程播报服务

一个零第三方依赖（纯 Python 标准库 + SQLite）的局域网 TV / 大屏展示服务端，支持多端同步网页轮播、网页管理后台、管理员强制切页、远程成交祝贺播报与大转盘抽奖，并内置 `frpc` 内网穿透隧道管理。

## 核心功能

- **多端同步网页轮播（`/`）**：配置多个看板或报表链接按固定间隔自动轮播，所有大屏客户端通过配置版本号实时同步。
- **Web 管理面板（`/admin`）**：无需本地 GUI，浏览器内即可管理轮播 URL 列表、切换间隔、全屏选择器、音乐链接、强制跳转页面、抽奖规则/奖品及 `frpc` 隧道启停。
- **管理员强制切页广播**：在 `/admin` 一键广播，所有展示页立即切换到指定页面。
- **远程音乐与成交祝贺动效（`POST /api/remote/music`）**：支持外部系统触发庆祝音乐播放（自动本地缓存音频），传入 `salesperson` / `amount` / `deal_time` 时全屏弹出金色纸屑与烟花祝贺画面。
- **SQLite 抽奖大转盘系统**：按成交金额档位与时间窗口自动触发大转盘抽奖，服务端按权重抽取并扣减库存，完整记录抽奖历史（`lottery.db`）。
- **内置 `frpc` 隧道与启动自检**：默认随服务自动拉起本地 `frpc` 子进程并自动同步 `localPort`，启动后自动自检展示页、管理页、配置及隧道握手状态，退出时自动清理子进程。

## 环境要求

- Python 3.8+（仅使用标准库，**无需 `pip install` 任何第三方依赖**）
- 如需公网远程触发 API，可额外放置对应平台的 `frpc` 可执行文件及 `frpc.toml`

## 快速开始

### 1. 准备配置（可选）

首次启动会自动生成默认 `config.json`，也可以从模板复制：

```bash
cp config.example.json config.json
```

如需启用 frpc 内网穿透，复制隧道配置模板并填入你自己的服务端地址、端口和 Token：

```bash
cp frpc.toml.example frpc.toml
```

### 2. 启动服务

```bash
# 默认端口 8788，自动尝试拉起 frpc 隧道并执行启动自检
python3 server.py

# 仅局域网运行（不启动 frpc）
python3 server.py --no-frpc

# 指定端口
python3 server.py --port 9000 --no-frpc
```

### 3. 访问页面

- **大屏展示页**：`http://<本机局域网IP>:8788/`
- **Web 管理面板**：`http://<本机局域网IP>:8788/admin`

## 目录结构

```text
tv-webserver/
├── server.py             # 主服务端（HTTP API + 静态资源 + SQLite 抽奖 + frpc 管理）
├── static/
│   ├── index.html        # 大屏轮播展示页（含成交祝贺动效与大转盘抽奖 UI）
│   └── admin.html        # Web 管理面板
├── config.example.json   # 轮播与音乐配置模板（运行时使用本地 config.json）
├── frpc.toml.example     # frpc 隧道配置模板（运行时使用本地 frpc.toml）
├── api_examples.md       # 远程控制、frpc 管理与抽奖系统 API 调用文档
└── LICENSE
```

## API 文档

详细的远程音乐控制、成交祝贺播报、`frpc` 控制及大转盘抽奖接口说明请参阅 [api_examples.md](./api_examples.md)。

## 安全提示

- `config.json`、`frpc.toml`、`lottery.db` 及下载的音频缓存均已写入 `.gitignore`，切勿将包含真实业务链接或公网隧道凭据的文件提交到公开仓库。
- 服务接口默认面向可信局域网设计；如通过 `frpc` 暴露到公网，建议在反向代理层增加 IP 白名单或鉴权校验。

## 许可证

[MIT License](./LICENSE)
