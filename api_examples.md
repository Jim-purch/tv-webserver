# TV Web Server - 远程音乐控制 API

服务器默认运行在 **8788** 端口（可用 `python3 server.py --port <端口>` 覆盖）。

## 启动行为与自检

- `python3 server.py` 启动服务时**默认自动拉起 frpc 隧道**，并用 `--no-frpc` 可关闭；
- 启动后在后台执行一轮自检并把结果打印到控制台：展示页 `/`、管理页 `/admin`、配置接口 `/api/config`、config.json 有效性、frpc 隧道握手状态（就绪 / 报错 / 未确认）；
- 服务器退出（Ctrl+C / SIGTERM）时会自动结束由它启动的 frpc 进程。

## 端点

```
POST /api/remote/music
Content-Type: application/json
```

## 通过 frpc 隧道访问

启动 frpc 后，外部可通过云服务器访问：

```
POST http://<your-frp-host>:<remote-port>/api/remote/music
```

---

## 播放音乐（含成交祝贺展示）

使用 config.json 中已配置的音乐链接，并展示成交祝贺页面：

```bash
curl -X POST http://<your-frp-host>:<remote-port>/api/remote/music \
  -H "Content-Type: application/json" \
  -d '{
    "action": "play",
    "salesperson": "张三",
    "amount": "128000",
    "deal_time": "2026-06-30 14:30:00"
  }'
```

### 参数说明

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| action | string | ✅ | 固定为 `"play"` |
| music_url | string | ❌ | 音乐链接，不传则使用 config 中已配置的 |
| salesperson | string | ❌ | 成交销售员姓名，展示在祝贺页面 |
| amount | string | ❌ | 销售额（纯数字），前端自动格式化为 ¥128,000 |
| deal_time | string | ❌ | 成交时间，如 `"2026-06-30 14:30:00"` |

> 当传入 `salesperson` 或 `amount` 时，客户端会展示全屏祝贺页面（金色纸屑 + 烟花动效）。
> 不传这些参数时，行为与之前一致（跳转到第一个网页）。

指定音乐链接播放（会覆盖 config 中的 music_url）：

```bash
curl -X POST http://<your-frp-host>:<remote-port>/api/remote/music \
  -H "Content-Type: application/json" \
  -d '{
    "action": "play",
    "music_url": "https://example.com/music.mp3",
    "salesperson": "李四",
    "amount": "256000",
    "deal_time": "2026-06-30 15:00:00"
  }'
```

### 成功响应 (200)

```json
{
  "status": "ok",
  "action": "play",
  "message": "音乐播放指令已发送",
  "music_url": "https://example.com/audio/congratulations.mp3",
  "cache_url": "/cache/music_abc123.mp3",
  "celebration": {
    "salesperson": "张三",
    "amount": "128000",
    "deal_time": "2026-06-30 14:30:00"
  }
}
```

### 失败响应 - 未配置链接 (400)

```json
{
  "status": "error",
  "action": "play",
  "message": "未配置音乐链接，请先在config或请求中提供music_url"
}
```

### 失败响应 - 下载失败 (500)

```json
{
  "status": "error",
  "action": "play",
  "message": "音乐下载失败: HTTP Error 404: Not Found"
}
```

---

## 停止音乐

停止音乐播放并关闭祝贺页面，恢复正常网页轮播：

```bash
curl -X POST http://<your-frp-host>:<remote-port>/api/remote/music \
  -H "Content-Type: application/json" \
  -d '{"action": "stop"}'
```

### 成功响应 (200)

```json
{
  "status": "ok",
  "action": "stop",
  "message": "音乐已停止"
}
```

---

## 错误情况

### 无效的 action (400)

```bash
curl -X POST http://<your-frp-host>:<remote-port>/api/remote/music \
  -H "Content-Type: application/json" \
  -d '{"action": "pause"}'
```

```json
{
  "status": "error",
  "message": "无效的action: 'pause'，支持: play, stop"
}
```

### 无效的 JSON (400)

```bash
curl -X POST http://<your-frp-host>:<remote-port>/api/remote/music \
  -H "Content-Type: application/json" \
  -d 'not json'
```

```json
{
  "status": "error",
  "message": "请求体必须是有效的JSON"
}
```

---

## POST 原文 (Raw HTTP)

### 播放（含祝贺数据）

```http
POST /api/remote/music HTTP/1.1
Host: <your-frp-host>:<remote-port>
Content-Type: application/json

{"action": "play", "salesperson": "张三", "amount": "128000", "deal_time": "2026-06-30 14:30:00"}
```

### 停止

```http
POST /api/remote/music HTTP/1.1
Host: <your-frp-host>:<remote-port>
Content-Type: application/json
Content-Length: 18

{"action": "stop"}
```

### 指定链接播放

```http
POST /api/remote/music HTTP/1.1
Host: <your-frp-host>:<remote-port>
Content-Type: application/json

{"action": "play", "music_url": "https://example.com/music.mp3", "salesperson": "王五", "amount": "88000", "deal_time": "2026-06-30 16:00:00"}
```

---

## 本地测试（不经过 frpc）

```bash
# 播放（含祝贺展示）
curl -X POST http://localhost:8788/api/remote/music \
  -H "Content-Type: application/json" \
  -d '{
    "action": "play",
    "salesperson": "测试员",
    "amount": "99999",
    "deal_time": "2026-06-30 12:00:00"
  }'

# 停止
curl -X POST http://localhost:8788/api/remote/music \
  -H "Content-Type: application/json" \
  -d '{"action": "stop"}'
```

---

## frpc 隧道管理（管理面板 /admin 也提供同名按钮）

### 启动隧道

启动本地 frpc 子进程；启动前会自动把 frpc.toml 的 localPort 同步为当前服务器端口：

```bash
curl -X POST http://localhost:8788/api/frpc_control \
  -H "Content-Type: application/json" \
  -d '{"action": "start"}'
```

成功响应 (200)：

```json
{"status": "ok", "action": "start", "message": "frpc 已启动"}
```

已在运行时返回 (400)：`{"status": "error", "action": "start", "message": "frpc 已在运行中"}`

### 停止隧道

```bash
curl -X POST http://localhost:8788/api/frpc_control \
  -H "Content-Type: application/json" \
  -d '{"action": "stop"}'
```

### 查询隧道状态

```bash
curl http://localhost:8788/api/frpc_status
```

```json
{"running": false, "tunnel_url": "http://<your-frp-host>:<remote-port>"}
```

> 服务器进程退出（Ctrl+C / SIGTERM）时会自动结束由它启动的 frpc 隧道。

---

## 🎡 抽奖系统（SQLite + 大转盘）

抽奖数据保存在服务器目录下的 `lottery.db`（SQLite），全部通过 `/admin` 管理面板配置，也可用 API 操作。

### 自动触发流程

外部系统 `POST /api/remote/music`（`action: play`）携带 `amount` 时，服务器会检查抽奖规则：

1. **金额档位**：成交金额落在某条规则的 `amount_min ~ amount_max` 区间（最高金额留空 = 不限）；
2. **时间区间**：当前时间在该规则的 `time_start ~ time_end` 内（支持跨天，如 `20:00 ~ 02:00`）。

两个条件都满足时进入待抽奖状态，所有展示页在庆祝页面展示数秒后自动弹出**大转盘抽奖页**；点击"开始抽奖"后由**服务器按权重抽取**并落盘记录，关闭结果后自动停止音乐、恢复轮播。提前停止音乐会自动取消尚未抽奖的待抽奖状态。

### 抽奖相关端点

| 方法 | 端点 | 说明 |
|------|------|------|
| GET | `/api/lottery/state` | 展示页轮询：状态/触发信息/可抽奖品/设置 |
| GET | `/api/lottery/config` | 管理页读取：规则 + 奖品 + 设置 |
| GET | `/api/lottery/records?limit=200` | 抽奖记录（倒序）+ 统计 |
| POST | `/api/lottery/rules` | 整体保存规则列表 `{"rules":[...]}` |
| POST | `/api/lottery/prizes` | 整体保存奖品列表 `{"prizes":[...]}` |
| POST | `/api/lottery/settings` | 保存设置（旋转时长/弹出延迟/结果展示时长） |
| POST | `/api/lottery/draw` | 抽奖（服务器按权重抽取并入库） |
| POST | `/api/lottery/close` | 结束/撤销当前抽奖 |
| POST | `/api/lottery/trigger` | 手动触发一次抽奖（测试用） |

### 示例

```bash
# 播放庆祝音乐并携带金额（命中规则时响应里 lottery_triggered=true）
curl -X POST http://localhost:8788/api/remote/music \
  -H "Content-Type: application/json" \
  -d '{"action":"play","salesperson":"张三","amount":"52000"}'

# 手动触发一次抽奖（同样走金额/时间规则匹配）
curl -X POST http://localhost:8788/api/lottery/trigger \
  -H "Content-Type: application/json" \
  -d '{"salesperson":"测试员","amount":"52000"}'

# 抽奖（展示页转盘自动调用；返回中奖结果）
curl -X POST http://localhost:8788/api/lottery/draw

# 查看记录
curl "http://localhost:8788/api/lottery/records?limit=20"
```

### 数据表（lottery.db）

- `lottery_rules`：触发规则（名称、金额区间、时间区间、启用）
- `lottery_prizes`：奖品（名称、图标、权重、库存、是否"谢谢参与"、启用）
- `lottery_draws`：抽奖记录（触发规则、销售员、金额、奖品、是否中奖、时间）
- `lottery_settings`：转盘设置（`spin_duration` / `show_delay` / `result_display`）

> 概率说明：实际概率 = 奖品权重 ÷ 所有已启用且权重>0 奖品的总权重；库存 -1 表示不限，库存扣完自动退出奖池；"谢谢参与"不占库存。

