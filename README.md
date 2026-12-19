> **已停用（2026-12-19）**：看板掉线提醒已迁到 K30 Pro 上常驻的微信小桥 App —— 手机直接看 MQTT 心跳，并由小号微信通知「十列车的盐」。本仓库的 `tv-monitor` workflow 已禁用，不再发 issue / 邮件。原代码与 state 保留作回退：GitHub Actions → `tv-monitor` → Enable workflow 后可恢复云端通知。新链路说明见 `~/个人/wechat-alt-bridge/README.md`。

# 南航科技看板 · 掉线提醒（云端版）

电视上线/掉线 → **在 GitHub issue 里提醒，由 GitHub 发邮件**。由 GitHub Actions 每 5 分钟检查一次，**不依赖任何一台常开的电脑**。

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

最近几条都是 5 分钟一档的 `workflow_dispatch` 就正常。**最后一次超过 15 分钟** = 定时器断了，此时通知也是停的。

### 修它

- **重新部署**：新建 Netlify 站点 → Drop 拖入一个 zip（内含 `netlify.toml` 与 `netlify/functions/tick.mjs`）→ 站点环境变量设 `GH_TOKEN` → Deploy。函数不需要有人访问网站也会按点跑。
- **换 token**：GitHub 生成 classic token（勾 `repo`、`workflow`），改站点环境变量 `GH_TOKEN`。线上函数里还留着一份写死的旧 token 当兜底，改环境变量不改代码也能覆盖它。
- **退回本机定时**：`launchctl enable gui/$UID/com.cangdu.signage-dispatch && launchctl load ~/Library/LaunchAgents/com.cangdu.signage-dispatch.plist`，脚本在 `~/个人/tools/signage-dispatch/dispatch.sh`。

## 怎么判断

- 播放端每 20 秒向 MQTT 主题 `nhkj/signage/v3/c7f19a2d/<设备>/state` 发布一条 retained 状态，字段 `ts` 是这次心跳的毫秒时间戳。
- 本仓库每轮订阅 `.../+/state`，读每台电视最后一次心跳：`现在 - ts > stale_offline`（默认 300 秒）就判为掉线。
- 于是：断电、拔网、关掉页面 → 心跳停了 → 报；刷新页面、网络抖动 → 20 秒内就有新心跳 → 不报。
- 只在「状态变化」时发通知；恢复后补一条带中断时长的。三台一起断电就是一条里列三行。

### 提醒掉线但画面正常？

先看画面：如果电视还在播、只是后台「最后在线」停在很久以前，那是**状态上报（心跳）断了**，不是电视掉线。播放和上报是两条独立的通道：翻页照常，心跳这路 MQTT 连接可以单独断掉。

2026-12-16 已在播放器里加了看门狗：每 10 秒自检，连续 45 秒连不上/发不出就换新连接，脚本没加载成功就整页重载（退避 1 / 5 / 15 分钟）。之前 12-14 那次「已静默 46 小时」就是心跳断掉没自愈，画面一直在播。

再遇到时：让这台电视重新载入播放器（后台重新发布一次会广播 reload，或重启播放器）就能恢复上报；恢复后提醒会自动发一条「恢复」。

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
想让提醒更早/更晚：调 `stale_offline`（例如 180 / 600）。

## 通知通道（GitHub）

不再把任何邮箱密码、授权码或收件地址放到仓库或 Actions。`notify_github` 使用 Actions 每次运行临时发放的 `GITHUB_TOKEN`（只需 `issues: write`），在仓库的固定 issue 里 @仓库所有者，由 GitHub 按账号的邮件通知设置发邮件。

- 固定的 issue 标题是 `【看板】掉线 / 恢复提醒`；第一条提醒会创建它，此后掉线、恢复和每日汇总都作为评论追加。
- 如果它被关闭，下一条通知会自动重开；请尽量保持订阅（Comments）开启。
- issue 是公开的，通知正文（设备名、时间、在线状态）也会公开；状态文件本来就公开，不要把秘密或验证码写进设备名、标题等配置。
- GitHub 通知邮件需要账号已验证邮箱，并且在 GitHub 通知设置中启用相关邮件。收不到时先看垃圾箱和 GitHub 的 Notifications 设置。
- 以后若要改回邮件直发，应使用专用发信身份或仅发信 API；不要把主邮箱授权码再交给自动化。

## 手动跑

Actions → 工作流 → Run workflow → `mode` 选：

- `test`：发一条 GitHub 通知测试（issue 里会 @你），验证通道；
- `dry-run`：走判定但不发、不写状态；
- `run`：正常运行一轮（默认，定时任务也是这个）。

本地：

```sh
python3 check.py --once       # 当前快照
python3 check.py --dry-run    # 会发什么
# 本地测试通知需要：GITHUB_TOKEN（issues: write）、GITHUB_REPOSITORY=owner/repo
```

## 状态与提交

`state/status.json` 记住「哪台已经报过掉线」，用来去重、算中断时长、发每日汇总。每轮都会把 `checkedAt` 写回去提交一次（约 288 次/天），所以看提交时间就知道定时器有没有在跑；但**通知只在状态变化或每日汇总时发**。

## 通知长什么样

- 每条评论第一行是提醒标题，如 `【看板】🔴 4号厅 737#1 掉线 20:31`、`【看板】🟢 4号厅 737#1 恢复 21:02`、`【看板】每日汇总 2026-12-11`；邮件主题由 GitHub 按其通知格式生成。
- 正文：每台一行 + 一行页脚说明判定规则。

## 局限

- 准点靠 Netlify 那个定时函数（实测每轮比整点晚 15～20 秒）；Netlify 挂了或 token 过期就退回到 GitHub 自己的 `schedule`，那个不可靠（可能十几小时才跑一次），期间掉线可能晚报几十分钟。判定看的是绝对静默时长，所以晚跑的下一轮会补报。
- 公开仓库：状态文件、Actions 日志和通知 issue 都公开（只有设备名、状态和时间戳）；已不再保存邮箱凭据。
- 如果 GitHub 通知进垃圾箱或被关掉，手机可能不弹提醒：检查 GitHub 邮件通知设置并把发件人加入白名单。也可以直接订阅那个提醒 issue。
- 想做到 1 分钟级：把 `check.py` 原样搬到任何常开设备（现场电脑 / NAS / 云主机），设好环境变量用 cron 每 1～2 分钟跑一次，代码不用改。
