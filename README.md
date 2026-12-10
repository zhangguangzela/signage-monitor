# 南航科技看板 · 掉线提醒（云端版）

电视上线/掉线 → 企业微信群机器人。由 GitHub Actions 每 5 分钟检查一次，**不依赖任何一台常开的电脑**。

## 怎么判断

- 播放端每 20 秒向 MQTT 主题 `nhkj/signage/v3/c7f19a2d/<设备>/state` 发布一条 retained 状态，字段 `ts` 是这次心跳的毫秒时间戳。
- 本仓库每轮订阅 `.../+/state`，读每台电视最后一次心跳：`现在 - ts > stale_offline`（默认 300 秒）就判为掉线。
- 于是：断电、拔网、关掉页面 → 心跳停了 → 报；刷新页面、网络抖动 → 20 秒内就有新心跳 → 不报。
- 只在「状态变化」时发消息；恢复后补一条带中断时长的消息。三台一起断电就是在同一条消息里列三行。

## 配置

`config.json`：

| 字段 | 含义 | 默认 |
| --- | --- | --- |
| `brokers` | MQTT 地址，按顺序重试 | `broker.emqx.io:1883`、`broker-cn.emqx.io:1883` |
| `topic_root` | 看板主题前缀 | `nhkj/signage/v3/c7f19a2d` |
| `stale_offline` | 静默多少秒算掉线 | `300` |
| `collect_seconds` | 每轮订阅后收多久 | `6` |
| `quiet_hours` | 免打扰时段，如 `[23, 7]`；`null` 不启用 | `null` |
| `digest_at` | 每日汇总时间（本地时间）；`null` 关闭 | `"08:00"` |
| `manifest_url` | 设备名来源（看板后台生成的清单） | `…/signage-display/manifest.json` |
| `state_file` | 状态文件 | `state/status.json` |
| `webhook_env` | webhook 所在环境变量名 | `WECOM_WEBHOOK` |
| `title` | 消息前缀 | `看板` |

想让提醒更早/更晚：调 `stale_offline`（例如 180 / 600）。

## 企业微信群机器人

群设置 → 群机器人 → 添加 → 复制 webhook 地址，存成仓库 secret `WECOM_WEBHOOK`（整个 URL，含 `key=`）。

## 手动跑

Actions → 工作流 → Run workflow → `mode` 选：

- `test`：发一条测试消息，验证通道；
- `dry-run`：走判定但不发、不写状态；
- `run`：正常运行一轮（默认，定时任务也是这个）。

本地：

```sh
python3 check.py --once       # 当前快照
python3 check.py --dry-run    # 会发什么
WECOM_WEBHOOK='https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…' python3 check.py --test
```

## 状态与提交

`state/status.json` 记住「哪台已经报过掉线」，用来去重、算中断时长、发每日汇总；只在状态变化或每日汇总时才提交，不会每轮刷提交。

## 局限

- GitHub 定时任务不保证准点：通常 5 分钟一轮，忙时可能延迟到 15 分钟，偶发整轮跳过（下一轮会补，因为判定看的是绝对静默时长）。
- 公开仓库：状态文件与 Actions 日志公开（只有设备名和时间戳）；webhook 只放在 secret 里。
- 想做到 1 分钟级：把 `check.py` 原样搬到任何常开设备（现场电脑 / NAS / 云主机），设好 `WECOM_WEBHOOK` 用 cron 每 1～2 分钟跑一次，代码不用改。
