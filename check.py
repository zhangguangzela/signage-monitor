#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""南航科技看板：电视上线/掉线 → 邮件提醒（云端版）。

设计要点
--------
- 由 GitHub Actions 每 5 分钟跑一次，不依赖任何一台常开的电脑。
- 订阅 MQTT 看板状态主题（retained），读每台电视最后一次心跳的 `ts`。
  判定只看「现在 - ts」是否超过 stale_offline（默认 300 秒）：
  断电、拔网、关页面都会让 ts 停止更新，刷新页面/网络抖动则 20 秒内就有新 ts。
- 有变化才发企业微信群机器人，并把状态写回仓库（跨次运行记忆）。

用法
----
    python3 check.py            # 正常运行（定时任务用）
    python3 check.py --once     # 只打印当前快照
    python3 check.py --dry-run  # 走判定但不发消息、不写状态
    python3 check.py --test     # 发一条测试消息
    python3 check.py --test-github  # 只测试 GitHub issue 通知
    python3 check.py --reset    # 清空状态文件
"""

import json
import os
import random
import smtplib
import socket
import struct
import sys
import time
import urllib.error
import urllib.request
from email.header import Header
from email.message import EmailMessage
from email.utils import formataddr, formatdate

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(HERE, "config.json")
TZ_OFFSET = 8 * 3600                     # Asia/Shanghai，固定 UTC+8

DEFAULTS = {
    "brokers": [["broker.emqx.io", 1883], ["broker-cn.emqx.io", 1883]],
    "topic_root": "nhkj/signage/v3/c7f19a2d",
    "stale_offline": 300,                # 静默超过这么多秒算掉线
    "collect_seconds": 6,                # 每轮订阅后收多久
    "quiet_hours": None,                 # 例 [23, 7]：23:00–07:00 不发提醒
    "digest_at": "08:00",                # 每日汇总时间（本地时区），null 关闭
    "manifest_url": "https://zhangguangzela.github.io/signage-display/manifest.json",
    "state_file": "state/status.json",
    "title": "看板",
    # 邮件通道：host/port 可被环境变量覆盖，账号密码只走 secret
    "mail": {
        "host": "smtp.qq.com",
        "port": 465,
        "ssl": True,
        "starttls": False,
        "from_name": "看板提醒",
    },
    "mail_env": {
        "host": "SMTP_HOST",
        "port": "SMTP_PORT",
        "user": "SMTP_USER",
        "pass": "SMTP_PASS",
        "to": "MAIL_TO",
    },
}


# ------------------------------------------------------------------ 小工具

def local_time(ts=None):
    return time.gmtime((ts if ts is not None else time.time()) + TZ_OFFSET)


def stamp(ts=None):
    return time.strftime("%Y-%m-%d %H:%M", local_time(ts))


def clock(ts):
    return time.strftime("%H:%M", local_time(ts))


def iso(ts=None):
    return str(int(ts if ts is not None else time.time()))


def log(*parts):
    print(time.strftime("%H:%M:%S", local_time()) + " " + " ".join(str(p) for p in parts),
          flush=True)


def span(minutes):
    minutes = int(minutes)
    if minutes < 1:
        return "不到 1 分钟"
    if minutes < 60:
        return "{} 分钟".format(minutes)
    hours, rest = divmod(minutes, 60)
    return "{} 小时".format(hours) if not rest else "{} 小时 {} 分钟".format(hours, rest)


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as handle:
            cfg.update(json.load(handle) or {})
    except FileNotFoundError:
        pass
    except Exception as err:
        log("config.json 读取失败，用默认值：", err)
    return cfg


# -------------------------------------------------------------- 极简 MQTT

def _utf8(text):
    raw = text.encode("utf-8")
    return struct.pack("!H", len(raw)) + raw


def _remaining_length(size):
    out = bytearray()
    while True:
        byte = size % 128
        size //= 128
        if size > 0:
            byte |= 0x80
        out.append(byte)
        if size == 0:
            return bytes(out)


class Mqtt(object):
    """够用的 MQTT 3.1.1 客户端：CONNECT / SUBSCRIBE / PUBLISH / PING。"""

    def __init__(self):
        self.sock = None
        self.buf = b""
        self.pid = 0
        self.last_send = 0

    def connect(self, host, port, client_id):
        self.close()
        sock = socket.create_connection((host, port), timeout=20)
        sock.settimeout(5)
        header = _utf8("MQTT") + bytes([4, 0x02]) + struct.pack("!H", 60)
        body = header + _utf8(client_id)
        sock.sendall(b"\x10" + _remaining_length(len(body)) + body)
        self.sock = sock
        self.buf = b""
        self.last_send = time.time()
        self._read_packet(expect=b"\x20")           # CONNACK
        log("已连接 MQTT", "{}:{}".format(host, port))

    def subscribe(self, topic):
        self.pid = (self.pid + 1) % 65535 or 1
        body = struct.pack("!H", self.pid) + _utf8(topic) + bytes([0])
        self._send(b"\x82" + _remaining_length(len(body)) + body)
        self._read_packet(expect=b"\x90")           # SUBACK
        log("已订阅", topic)

    def _send(self, data):
        if not self.sock:
            return
        self.sock.sendall(data)
        self.last_send = time.time()

    def ping(self):
        self._send(b"\xc0\x00")

    def _read_exact(self, size):
        while len(self.buf) < size:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise IOError("连接被关闭")
            self.buf += chunk
        data, self.buf = self.buf[:size], self.buf[size:]
        return data

    def _read_packet(self, expect=None):
        head = self._read_exact(1)[0]
        multiplier = 1
        length = 0
        while True:
            byte = self._read_exact(1)[0]
            length += (byte & 0x7F) * multiplier
            if not byte & 0x80:
                break
            multiplier *= 128
        body = self._read_exact(length) if length else b""
        kind = bytes([head & 0xF0])
        if expect is not None and kind != expect:
            raise IOError("收到意外报文 " + kind.hex())
        return head, body

    def pump(self, timeout=1.0):
        """读一个报文；返回 (topic, 原始字节) 或 None（超时 / 非 PUBLISH）。"""
        if not self.sock:
            return None
        self.sock.settimeout(timeout)
        try:
            head, body = self._read_packet()
        except socket.timeout:
            return None
        if head & 0xF0 != 0x30:                     # 只关心 PUBLISH
            return None
        topic_len = struct.unpack("!H", body[:2])[0]
        topic = body[2:2 + topic_len].decode("utf-8", "replace")
        rest = body[2 + topic_len:]
        if (head & 0x06) >> 1:                      # QoS > 0 带 packet id
            rest = rest[2:]
        return topic, rest

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
        self.sock = None
        self.buf = b""


def collect(cfg):
    """读一轮状态：返回 {device: payload} ；所有 broker 都失败时返回 None。"""
    deadline = time.time() + float(cfg["collect_seconds"])
    client_id = "tvcheck-" + "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789")
                                     for _ in range(6))
    for entry in cfg["brokers"]:
        host, port = entry[0], int(entry[1])
        client = Mqtt()
        try:
            client.connect(str(host), port, client_id)
            client.subscribe(str(cfg["topic_root"]) + "/+/state")
            states = {}
            while time.time() < deadline:
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                item = client.pump(min(0.5, max(0.05, remaining)))
                if not item:
                    continue
                topic, raw = item
                device = topic.split("/")[-2]
                try:
                    payload = json.loads(raw.decode("utf-8", "replace"))
                except Exception:
                    continue
                if not isinstance(payload, dict):
                    continue
                states[device] = payload
            client.close()
            return states
        except Exception as err:
            log("连接 {}:{} 失败：{}".format(host, port, err))
            client.close()
    return None


def device_names(cfg):
    """后台配置里的设备名；拿不到就返回空字典（调用方会退化成用状态里的已知设备）。"""
    url = str(cfg["manifest_url"])
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url + "?ts=" + str(int(time.time())), timeout=15) as resp:
                manifest = json.loads(resp.read().decode("utf-8", "replace"))
            names = {}
            for device_id, item in (manifest.get("devices") or {}).items():
                names[device_id] = (item or {}).get("name") or device_id
            if names:
                return names
            last = "清单里没有设备"
        except Exception as err:
            last = err
            time.sleep(2 + attempt * 2)
    log("读取设备名失败（只影响显示名）：", last)
    return {}


# ---------------------------------------------------------------- 判定

def snapshot(states, known, names, cfg, now):
    """把 retained payload 变成「此刻每台电视是否掉线」；known 为空时不过滤。"""
    result = {}
    for device_id, payload in sorted(states.items()):
        if known and device_id not in known:
            continue                                # 后台已删除 / 遗留设备
        stamp_ms = payload.get("ts")
        try:
            stamp_ms = float(stamp_ms)
        except (TypeError, ValueError):
            stamp_ms = 0
        age = None
        if stamp_ms > 0:
            age = max(0.0, now - stamp_ms / 1000.0)
        result[device_id] = {
            "name": names.get(device_id) or payload.get("name") or device_id,
            "ts": int(stamp_ms) if stamp_ms else 0,
            "age": age,
            "online_flag": payload.get("online") is not False,
            "offline": age is None or age >= float(cfg["stale_offline"]),
        }
    return result


def alert_footer(cfg):
    minutes = int(float(cfg.get("stale_offline") or 300) // 60) or 5
    return ("\n\n由云端每 5 分钟检查一次，静默超过 {} 分钟判定掉线；"
            "阈值见仓库 config.json 与 README。").format(minutes)


def build_alert(title, offline, recovered, cfg, now):
    """返回 {"subject": ..., "body": ...}；没有内容时返回 None。"""
    lines = []
    for item in offline:
        if item["age"] is None:
            lines.append("🔴 {} 没有心跳记录".format(item["name"]))
        else:
            lines.append("🔴 {} {} 最后心跳，已静默 {}".format(
                item["name"], clock(item["ts"] / 1000.0), span(item["age"] / 60.0)))
    for item, minutes in recovered:
        lines.append("🟢 {} {} 恢复（中断 {}）".format(item["name"], clock(item["ts"] / 1000.0),
                                                  span(minutes)))
    if not lines:
        return None
    stamp = clock(now)
    if offline and not recovered:
        what = offline[0]["name"] if len(offline) == 1 else "{} 台电视".format(len(offline))
        subject = "【{}】🔴 {} 掉线 {}".format(title, what, stamp)
    elif recovered and not offline:
        what = recovered[0][0]["name"] if len(recovered) == 1 else "{} 台电视".format(len(recovered))
        subject = "【{}】🟢 {} 恢复 {}".format(title, what, stamp)
    else:
        subject = "【{}】{} 台电视状态变化 {}".format(title, len(offline) + len(recovered), stamp)
    return {"subject": subject[:120], "body": "\n".join(lines) + alert_footer(cfg)}


def build_digest(title, snap, state, cfg, now):
    online = [v for v in snap.values() if not v["offline"]]
    offline = [v for v in snap.values() if v["offline"]]
    lines = []
    lines.append("在线 {}/{}".format(len(online), len(snap)) if snap else "在线 0/0（没有读到状态）")
    if offline:
        lines.append("当前掉线：" + "、".join(v["name"] for v in offline))
    since = now - 24 * 3600
    recent = [e for e in state.get("events") or [] if float(e.get("at") or 0) >= since]
    if recent:
        downs = [e for e in recent if e.get("kind") == "offline"]
        lines.append("近 24 小时：{} 次掉线，{} 次恢复".format(
            len(downs), len([e for e in recent if e.get("kind") == "online"])))
        for event in downs[-3:]:
            lines.append("· {} {} 掉线{}".format(
                event.get("name") or event.get("device"),
                clock(float(event.get("at") or 0)),
                "（{}）".format(span(event["minutes"])) if event.get("minutes") else ""))
    else:
        lines.append("近 24 小时：无异常")
    subject = "【{}】每日汇总 {}".format(title, time.strftime("%Y-%m-%d", local_time(now)))
    return {"subject": subject, "body": "\n".join(lines) + alert_footer(cfg)}


# ---------------------------------------------------------------- 发送

def mail_config(cfg):
    block = cfg.get("mail") or {}
    names = cfg.get("mail_env") or {}

    def env(key):
        name = names.get(key) or ""
        return (os.environ.get(name) or "").strip() if name else ""

    user = env("user")
    return {
        "host": env("host") or block.get("host") or "smtp.qq.com",
        "port": int(env("port") or block.get("port") or 465),
        "ssl": bool(block.get("ssl", True)),
        "starttls": bool(block.get("starttls", False)),
        "from_name": block.get("from_name") or "看板提醒",
        "user": user,
        "password": env("pass"),
        "to": env("to") or user,
    }


def send_mail(subject, body, cfg):
    """发一封纯文本邮件；返回是否成功。失败会在同一轮里重试两次。"""
    settings = mail_config(cfg)
    if not settings["user"] or not settings["password"]:
        log("没有配置邮箱凭据（SMTP_USER / SMTP_PASS），本轮不发信")
        return False
    message = EmailMessage()
    message["From"] = formataddr((str(Header(settings["from_name"], "utf-8")), settings["user"]))
    message["To"] = settings["to"]
    message["Subject"] = str(Header(subject, "utf-8"))
    message["Date"] = formatdate(localtime=True)
    message.set_content(body)
    last = None
    for attempt, wait in enumerate((0, 3, 6)):
        if wait:
            time.sleep(wait)
        server = None
        try:
            if settings["ssl"]:
                server = smtplib.SMTP_SSL(settings["host"], settings["port"], timeout=25)
            else:
                server = smtplib.SMTP(settings["host"], settings["port"], timeout=25)
            server.ehlo()
            if settings["starttls"]:
                server.starttls()
                server.ehlo()
            if server.has_extn("auth"):
                server.login(settings["user"], settings["password"])
            else:
                log("邮件服务器不支持 AUTH，跳过登录（仅本机测试场景）")
            server.send_message(message)
            log("已发邮件：", subject, "→", settings["to"])
            return True
        except Exception as err:
            last = err
            log("发信失败（第 {} 次）：{}".format(attempt + 1, err))
        finally:
            if server is not None:
                try:
                    server.quit()
                except Exception:
                    pass
    log("邮件放弃：", last)
    return False


def notify_github(subject, body, cfg):
    """在一个固定的 GitHub issue 里 @仓库主人，由 GitHub 发邮件通知。

    只用 Actions 自带的 GITHUB_TOKEN，不需要把发信凭据交给项目。返回是否成功。
    """
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    if not token or not repo:
        log("没有配置 GitHub 通知（GITHUB_TOKEN / GITHUB_REPOSITORY）")
        return False
    title = "【{}】掉线 / 恢复提醒".format(cfg.get("title") or "看板")
    api = "https://api.github.com/repos/" + repo
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "tv-monitor",
    }

    def call(method, url, payload=None):
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                return response.status, json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as err:
            try:
                detail = err.read().decode("utf-8", "replace")[:200]
            except Exception:
                detail = ""
            log("GitHub 通知失败：", method, url.split("?")[0], err.code, detail)
        except Exception as err:
            log("GitHub 通知失败：", method, err)
        return 0, None

    status, issues = call("GET", api + "/issues?state=all&per_page=100")
    if status != 200 or not isinstance(issues, list):
        return False
    issue = None
    for candidate in issues:
        if (candidate.get("title") == title
                and "pull_request" not in candidate
                and (candidate.get("user") or {}).get("login") == "github-actions[bot]"):
            issue = candidate
            break

    owner = repo.split("/", 1)[0]
    text = ("@{}\n\n**{}**\n\n{}\n\n— 由 GitHub Actions 自动发送，无需回复。"
            .format(owner, subject, body))
    if issue is None:
        status, created = call("POST", api + "/issues", {"title": title, "body": text})
        if status == 201 and created:
            log("已创建 GitHub 提醒 issue #{}：{}".format(created.get("number"), subject))
            return True
        return False

    number = issue.get("number")
    if issue.get("state") != "open":
        status, _ = call("PATCH", "{}/issues/{}".format(api, number), {"state": "open"})
        if status != 200:
            return False
    status, _ = call("POST", "{}/issues/{}/comments".format(api, number), {"body": text})
    if status == 201:
        log("已发 GitHub 提醒：{} → issue #{}".format(subject, number))
        return True
    return False


def send_github_test(cfg):
    minutes = int(float(cfg.get("stale_offline") or 300) // 60) or 5
    subject = "【{}】GitHub 通知通道测试".format(cfg.get("title") or "看板")
    body = ("收到这条通知，说明电视看板掉线提醒可以通过 GitHub 发到你的邮箱了。\n"
            "以后电视掉线 / 恢复都会在这个 issue 下通知，静默超过 {} 分钟算掉线。").format(minutes)
    return notify_github(subject, body, cfg)


# ---------------------------------------------------------------- 状态

def state_path(cfg):
    path = str(cfg["state_file"])
    return path if os.path.isabs(path) else os.path.join(HERE, path)


def load_state(cfg):
    try:
        with open(state_path(cfg), "r", encoding="utf-8") as handle:
            state = json.load(handle)
        if isinstance(state, dict):
            state.setdefault("version", 1)
            state.setdefault("devices", {})
            state.setdefault("events", [])
            state.setdefault("digestDate", "")
            return state
    except FileNotFoundError:
        pass
    except Exception as err:
        log("状态文件读取失败，按空状态处理：", err)
    return {"version": 1, "devices": {}, "events": [], "digestDate": ""}


def save_state(state, cfg):
    path = state_path(cfg)
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


def in_quiet(cfg, now):
    window = cfg.get("quiet_hours")
    if not window:
        return False
    start, end = int(window[0]), int(window[1])
    hour = local_time(now).tm_hour
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


# ---------------------------------------------------------------- 主流程

def run(mode):
    cfg = load_config()
    now = time.time()
    state = load_state(cfg)
    names = device_names(cfg)
    previous = state.get("devices") or {}
    known = set(names) | set(previous)
    if not known:
        log("拿不到设备清单、也没有历史状态，本轮跳过（免得把陌生设备当电视报警）")
        return 0
    states = collect(cfg)
    if states is None:
        log("两个 broker 都连不上，本轮跳过（不改状态、不提醒）")
        return 0
    if not states:
        log("一条状态都没收到（broker 可能异常），本轮跳过")
        return 0

    snap = snapshot(states, known, names, cfg, now)
    quiet = in_quiet(cfg, now)

    offline_items, recovered_items, queued = [], [], []
    for device_id, item in snap.items():
        old = previous.get(device_id) or {}
        alerted = bool(old.get("alertedOfflineAt"))
        if item["offline"] and not alerted:
            offline_items.append(item)
            queued.append({"at": iso(now), "kind": "offline", "device": device_id,
                           "name": item["name"]})
        elif not item["offline"] and alerted:
            # 中断时长从「最后一次心跳」算，而不是从「我们发提醒」算
            base = float(old.get("lastTs") or 0) / 1000.0
            if base <= 0:
                base = float(old.get("alertedOfflineAt") or now)
            minutes = max(0, int((now - base) // 60))
            recovered_items.append((item, minutes))
            queued.append({"at": iso(now), "kind": "online", "device": device_id,
                           "name": item["name"], "minutes": minutes})

    if mode == "once":
        print("设备              状态      最后心跳         静默")
        for device_id, item in snap.items():
            age = "—" if item["age"] is None else "{} 秒".format(int(item["age"]))
            print("{:<16} {:<8} {:<24} {}".format(
                device_id, "离线" if item["offline"] else "在线",
                clock(item["ts"] / 1000.0) if item["ts"] else "无记录", age))
        print("阈值 {} 秒；本轮会发 {} 条提醒".format(cfg["stale_offline"],
                                                1 if (offline_items or recovered_items) else 0))
        return 0

    messages = []                      # [{"subject": ..., "body": ...}]
    if offline_items or recovered_items:
        alert = build_alert(str(cfg["title"]), offline_items, recovered_items, cfg, now)
        if quiet:
            log("静默时段（quiet_hours={}），本轮提醒推迟到时段结束".format(cfg["quiet_hours"]))
            queued = []
            alert = None
        if alert:
            messages.append(alert)

    # 先把本轮事件记进口径，再生成每日汇总（否则汇总会少算这一轮）
    for event in queued:
        state["events"].append(event)
    state["events"] = (state.get("events") or [])[-200:]

    digest_sent = False
    if str(cfg.get("digest_at") or "") not in ("", "None", "null"):
        today = time.strftime("%Y-%m-%d", local_time(now))
        hour, minute = [int(x) for x in str(cfg["digest_at"]).split(":")[:2]]
        due = (local_time(now).tm_hour, local_time(now).tm_min) >= (hour, minute)
        if due and state.get("digestDate") != today and not quiet:
            messages.append(build_digest(str(cfg["title"]), snap, state, cfg, now))
            digest_sent = True

    if mode == "dry-run":
        for item in messages:
            print("---- 会发送 ----\n主题: {}\n{}".format(item["subject"], item["body"]))
        if not messages:
            print("本轮没有要发的消息")
        return 0

    if mode == "test":
        minutes = int(float(cfg.get("stale_offline") or 300) // 60) or 5
        subject = "【{}】邮件通道测试".format(cfg["title"])
        body = ("收到这封邮件说明云端提醒已经通了。\n"
                "以后电视掉线 / 恢复都会发到这个邮箱，静默超过 {} 分钟算掉线。").format(minutes)
        return 0 if send_mail(subject, body, cfg) else 1

    sent_all = True
    for item in messages:
        if not send_mail(item["subject"], item["body"], cfg):
            sent_all = False

    if not sent_all:
        log("有消息没发出去，本轮不记状态，下一轮重试")
        return 1

    # 只有确认发出去，才把「已提醒」写进状态
    for event in queued:
        device_id = event["device"]
        record = dict(previous.get(device_id) or {})
        record["name"] = event["name"]
        item = snap.get(device_id)
        if item:
            record["lastTs"] = item["ts"]
        if event["kind"] == "offline":
            record["alertedOfflineAt"] = iso(now)
        else:
            record["alertedOfflineAt"] = None
            record["recoveredAt"] = iso(now)
            record["lastDowntimeMinutes"] = event.get("minutes", 0)
        previous[device_id] = record
    # 新出现的设备只记名字，不写随时间变化的字段，避免每轮都产生提交
    for device_id, item in snap.items():
        if device_id not in previous:
            previous[device_id] = {"name": item["name"], "alertedOfflineAt": None}
    state["devices"] = previous
    state["checkedAt"] = iso(now)
    if digest_sent:
        state["digestDate"] = time.strftime("%Y-%m-%d", local_time(now))

    before = json.dumps({k: v for k, v in load_state(cfg).items() if k != "checkedAt"},
                        sort_keys=True, ensure_ascii=False)
    after = json.dumps({k: v for k, v in state.items() if k != "checkedAt"},
                       sort_keys=True, ensure_ascii=False)
    save_state(state, cfg)
    log("状态已更新" + ("" if before != after else "（无变化）"))
    return 0


def main(argv):
    modes = [a for a in argv if a.startswith("--")]
    mode = "run"
    for flag in modes:
        name = flag.lstrip("-")
        if name in ("once", "dry-run", "test", "test-github", "reset"):
            mode = name
    if mode == "reset":
        save_state({"version": 1, "devices": {}, "events": [], "digestDate": ""}, load_config())
        log("状态已清空")
        return 0
    if mode == "test-github":
        return 0 if send_github_test(load_config()) else 1
    return run(mode)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
