# 南航科技看板 · 掉线提醒（云端版）

电视上线/掉线 → **发邮件到指定邮箱**。由 GitHub Actions 每 5 分钟检查一次，**不依赖任何一台常开的电脑**。

## 谁在触发

GitHub 自带的 `schedule` 在公共仓库上会被大幅降频（实测十八小时才跑一次），不能靠。真正按点触发的是外部定时器：

| 角色 | 说明 |
| --- | --- |
| 定时器 | Netlify 站点 `whimsical-marshmallow-c97c5f` 的定时函数 `tick`，每 5 分钟调一次 GitHub API 的 `workflow_dispatch` |
| 函数源码 | `netlify/functions/tick.mjs`（`config.schedule = "*/5 * * * *"`），和 `netlify.toml` 一起部署 |
| 凭证 | 站点环境变量 `GH_TOKEN`；只需本仓库的 workflow 权限 |
| 兜底 | `check.yml` 里的 `schedule` 照旧保留，基本不跑，不冲突 |

链路里没有任何本地机器：Mac 关机、合盖、断网都不影响。

### 确认它还活着

公开仓库，不用登录：

```sh
curl -s "https://api.github.com/repos/zhangguangzela/signage-monitor/actions/runs?per_page=5" \
  | grep -E '"(created_at|event)"'
```

最近几条都是 5 分钟一档的 `workflow_dispatch` 就正常。**最后一次超过 15 分钟** = 定时器断了，此时邮件提醒也是停的。

### 修它

- **重新部署**：新建 Netlify 站点 → Drop 拖入一个 zip（内含 `netlify.toml` 与 `netlify/functions/tick.mjs`）→ 站点环境变量设 `GH_TOKEN` → Deploy。函数不需要有人访问网站也会按点跑。
- **换 token**：GitHub 生成 classic token（勾 `repo`、`workflow`），改站点环境变量 `GH_TOKEN`。线上函数里还留着一份写死的旧 token 当兜底，改环境变量不改代码也能覆盖它。
- **退回本机定时**：`launchctl enable gui/$UID/com.cangdu.signage-dispatch && launchctl load ~/Library/LaunchAgents/com.cangdu.signage-dispatch.plist`，脚本在 `~/个人/tools/signage-dispatch/dispatch.sh`。

## 怎么判断

- 播放端每 20 秒向 MQTT 主题 `nhkj/signage/v3/c7f19a2d/<设备>/state` 发布一条 retained 状态，字段 `ts` 是这次心跳的毫秒时间戳。
- 本仓库每轮订阅 `.../+/state`，读每台电视最后一次心跳：`现在 - ts > stale_offline`（默认 300 秒）就判为掉线。
- 于是：断电、拔网、关掉页面 → 心跳停了 → 报；刷新页面、网络抖动 → 20 秒内就有新心跳 → 不报。
- 只在「状态变化」时发信；恢复后补一封带中断时长的。三台一起断电就是一封信里列三行。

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
| `mail.host` / `mail.port` / `mail.ssl` | SMTP 服务器 | `smtp.qq.com` / `465` / `true` |
| `mail.from_name` | 发件人显示名 | `看板提醒` |
| `mail_env` | 各参数对应的环境变量名 | 见文件 |

想让提醒更早/更晚：调 `stale_offline`（例如 180 / 600）。用 163 邮箱：把 `mail.host` 改成 `smtp.163.com`，或设环境变量 `SMTP_HOST`。

## 邮箱凭据（仓库 secret）

| Secret | 内容 |
| --- | --- |
| `SMTP_USER` | 发件邮箱，如 `1234567@qq.com` |
| `SMTP_PASS` | 邮箱的 **SMTP 授权码**（不是登录密码） |
| `MAIL_TO` | 收件地址；留空则发给 `SMTP_USER` 自己 |

授权码获取：QQ 邮箱网页版 → 设置 → 账户 → 开启「POP3/SMTP 服务」→ 生成授权码（16 位）。163 邮箱同理。

## 手动跑

Actions → 工作流 → Run workflow → `mode` 选：

- `test`：发一封测试邮件，验证通道；
- `dry-run`：走判定但不发、不写状态；
- `run`：正常运行一轮（默认，定时任务也是这个）。

本地：

```sh
python3 check.py --once       # 当前快照
python3 check.py --dry-run    # 会发什么
SMTP_USER=… SMTP_PASS=… MAIL_TO=… python3 check.py --test
```

## 状态与提交

`state/status.json` 记住「哪台已经报过掉线」，用来去重、算中断时长、发每日汇总。每轮都会把 `checkedAt` 写回去提交一次（约 288 次/天），所以看提交时间就知道定时器有没有在跑；但**邮件只在状态变化或每日汇总时发**。

## 邮件长什么样

- 主题：`【看板】🔴 4号厅 737#1 掉线 20:31`、`【看板】🟢 4号厅 737#1 恢复 21:02`、`【看板】每日汇总 2026-12-11`
- 正文：每台一行 + 一行页脚说明判定规则。

## 局限

- 准点靠 Netlify 那个定时函数（实测每轮比整点晚 15～20 秒）；Netlify 挂了或 token 过期就退回到 GitHub 自己的 `schedule`，那个不可靠（可能十几小时才跑一次），期间掉线可能晚报几十分钟。判定看的是绝对静默时长，所以晚跑的下一轮会补报。
- 公开仓库：状态文件与 Actions 日志公开（只有设备名和时间戳）；邮箱与授权码只在 secret 里。
- 邮件进垃圾箱的话手机可能不弹通知：把发件人加入白名单即可。
- 想做到 1 分钟级：把 `check.py` 原样搬到任何常开设备（现场电脑 / NAS / 云主机），设好环境变量用 cron 每 1～2 分钟跑一次，代码不用改。
