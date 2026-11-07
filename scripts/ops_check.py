#!/usr/bin/env python3
"""运行状态巡检 + 推送（crontab 用）。

做什么：
    调 ops.status() 算出与「关于」页完全一致的运行状态；有异常就推一条到 ntfy。
    页面看得到的东西，这里推的也是同一份，不会出现「页面正常、推送说异常」。

为什么需要它：
    9 个定时任务全在 crontab，退出码没人读、日志没人看。2026-10-22 起
    rt_review 的 cron 被删，判定停摆 17 天，是人工翻日志才发现的。
    本脚本每小时跑一次，把「某任务没产出新东西」变成一条手机通知。

推送路径（重要）：
    本机只有 IPv6 出站，ntfy.oahubs.com 只有 A 记录，**直连必挂**
    （同 pywork 备机同步失败的根因）。因此走 Cloudflare 中继：
        POST {relay_url}/post?url={ntfy_url}/     带 x-relay-key
    ntfy 支持「JSON 发布」——向根路径 POST {"topic","title","message"} 即可。

配置（优先级：环境变量 > /etc/quant-web-ops.json > settings 表）：
    {
      "ntfy_url":   "https://ntfy.oahubs.com",
      "ntfy_topic": "quant-web",
      "ntfy_token": "tk_xxx",              // ntfy 开启了发布鉴权，必需
      "relay_url":  "https://relay.kapibala.icu",
      "relay_key":  "xxx"
    }
    没有 ntfy_topic 时只记日志不推送（页面照常可用）。

节流：
    状态文件记录上次推送的「指纹」。指纹不变时不重复推（默认 6 小时一次提醒），
    指纹变化（出现新的异常项）立刻推。避免每小时刷你一次。

用法：
    ops_check.py            # 正常巡检，有异常且满足节流条件才推
    ops_check.py --dry-run  # 只打印，不推送
    ops_check.py --force    # 忽略节流强制推（验证通道用）
    ops_check.py --json     # 打印原始状态 JSON

退出码：0 = 状态正常或仅有 warn；1 = 有 error 级异常；2 = 环境错误。
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP_DIR = os.path.dirname(_HERE)
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

DEFAULT_DB = "/opt/quant-web/quantweb.db"
CONF_FILE = "/etc/quant-web-ops.json"
STATE_FILE = "/var/lib/quant-web/ops_state.json"
THROTTLE_SECONDS = 6 * 3600


def log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def load_conf(db) -> dict:
    """环境变量 > 配置文件 > settings 表。"""
    conf = {
        "ntfy_url": os.environ.get("OPS_NTFY_URL", ""),
        "ntfy_topic": os.environ.get("OPS_NTFY_TOPIC", ""),
        "ntfy_token": os.environ.get("OPS_NTFY_TOKEN", ""),
        "relay_url": os.environ.get("OPS_RELAY_URL", ""),
        "relay_key": os.environ.get("OPS_RELAY_KEY", ""),
    }
    if os.path.exists(CONF_FILE):
        try:
            with open(CONF_FILE, "r", encoding="utf-8") as f:
                file_conf = json.load(f)
            for k, v in file_conf.items():
                if not conf.get(k):
                    conf[k] = v
        except (OSError, ValueError) as e:
            log(f"WARN 读取 {CONF_FILE} 失败：{e}")

    # 中继地址与密钥本来就在 settings 里（资讯/LLM 共用），没单独配就复用
    try:
        from db import Setting
        for key, dst in (("news.relay_url", "relay_url"), ("news.relay_key", "relay_key")):
            if not conf.get(dst):
                row = db.get(Setting, key)
                if row and row.value:
                    conf[dst] = row.value
    except Exception as e:  # noqa: BLE001 - 配置缺失不该让巡检整体失败
        log(f"WARN 读取 settings 失败：{e}")

    conf["ntfy_url"] = (conf.get("ntfy_url") or "https://ntfy.oahubs.com").rstrip("/")
    return conf


def _state_get() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _state_set(st: dict) -> None:
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(st, f)
    except OSError as e:
        log(f"WARN 状态文件写入失败：{e}")


def fingerprint(st: dict) -> str:
    """异常指纹：只由「哪些项不正常」构成，不看时间，这样同一批异常不会反复推。"""
    bad = sorted(f'{c["key"]}:{c["status"]}' for c in st["checks"] if c["status"] != "ok")
    return "|".join(bad) or "ok"


def push(conf: dict, st: dict, text: str, *, title: str | None = None,
         priority: int | None = None, tags: list | None = None,
         click: str | None = None) -> bool:
    """经 Cloudflare 中继向 ntfy 发布。返回是否成功。

    默认标题/优先级/tags 由 st["overall"] 推导（巡检告警用）。非巡检类通知
    （通道自检、后续「工作流未完成」等）传参覆盖，否则手机上会被标成
    「有任务超期」，与事实不符。
    """
    topic = conf.get("ntfy_topic")
    if not topic:
        log("SKIP 未配置 ops.ntfy_topic，只记日志不推送（页面照常可见）")
        return False
    relay = (conf.get("relay_url") or "").rstrip("/")
    if not relay:
        log("SKIP 未配置中继地址，本机无 IPv4 出站，直连 ntfy 必挂")
        return False

    url = f'{relay}/post?url={conf["ntfy_url"]}/'
    is_err = st["overall"] == "error"
    payload = {
        "topic": topic,
        # 标题是手机上唯一看得清的一行，写结论而不是英文状态码
        "title": title or ("慢量化 · " + ("有任务异常" if is_err else "有任务超期")),
        "message": text,
        "priority": priority if priority is not None else (4 if is_err else 3),
        "tags": tags if tags is not None else (["rotating_light"] if is_err else ["warning"]),
        # 点通知直接落到「关于 → 运行状态」，省得再去翻页面
        "click": click or conf.get("click_url") or "https://quant.study3d.com/#/about",
    }
    headers = {"x-relay-key": conf.get("relay_key") or "",
               "Content-Type": "application/json"}
    if conf.get("ntfy_token"):
        headers["Authorization"] = f'Bearer {conf["ntfy_token"]}'

    try:
        import requests
        r = requests.post(url, json=payload, headers=headers, timeout=15)
    except Exception as e:  # noqa: BLE001 - 推送失败不能影响巡检结论
        log(f"FAIL 推送失败：{type(e).__name__}: {e}")
        return False

    if r.status_code // 100 == 2:
        log(f"OK   已推送（ntfy {r.status_code}）")
        return True
    log(f"FAIL 推送被拒：{r.status_code} {r.text[:200]}")
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description="运行状态巡检 + ntfy 推送")
    ap.add_argument("--db", default=os.environ.get("QUANTWEB_DB") or DEFAULT_DB)
    ap.add_argument("--dry-run", action="store_true", help="只打印，不推送、不写状态")
    ap.add_argument("--force", action="store_true", help="忽略节流强制推送")
    ap.add_argument("--json", action="store_true", help="打印原始状态 JSON")
    ap.add_argument("--test", action="store_true",
                    help="只发一条通道自检消息（不巡检、不写节流状态）")
    args = ap.parse_args()

    if not os.path.exists(args.db):
        log(f"ERROR 数据库不存在：{args.db}")
        return 2
    os.environ["QUANTWEB_DB"] = os.path.abspath(args.db)

    import ops
    from db import SessionLocal

    db = SessionLocal()
    try:
        if args.test:
            conf = load_conf(db)
            st = {"overall": "ok", "now": ops.cn_now().strftime("%Y-%m-%d %H:%M"),
                  "checks": [], "metrics": {}}
            text = ("【通道自检】能看到这条，说明 quant 告警通道正常。\n\n"
                    "平时只有任务超期 / 异常时才推，没有消息就是一切正常。")
            ok = push(conf, st, text, title="慢量化 · 通道自检",
                      priority=2, tags=["white_check_mark"])
            log("OK   自检消息已发出，去 ntfy 的 quant topic 看一眼" if ok
                else "FAIL 自检消息没发出去，检查 ntfy_topic / token / 中继配置")
            return 0 if ok else 1

        st = ops.status(db)
        if args.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
            return 0 if st["overall"] != "error" else 1

        for c in st["checks"]:
            mark = {"ok": "·", "warn": "!", "error": "×"}[c["status"]]
            log(f'{mark} {c["label"]:<10} {c["age_text"]:<12} 最近 {c["latest"]:<12} '
                f'(排期 {c["schedule"]})')

        m = st["metrics"]
        log(f'库 {m["db_mb"]}MB / WAL {m["wal_mb"]}MB · 今日资讯 {m["news_today"]} · '
            f'待判复盘 {m["rt_pending"]} · overall={st["overall"]}')

        if st["overall"] == "ok":
            log("OK   全部任务产出正常，无需推送")
            return 0

        text = ops.summary_text(st)
        fp = fingerprint(st)

        if args.dry_run:
            log("DRY-RUN 以下内容将被推送：\n" + text)
            return 0 if st["overall"] != "error" else 1

        conf = load_conf(db)
        state = _state_get()
        now = int(datetime.now(timezone.utc).timestamp())
        last_ts = int(state.get("last_push_ts") or 0)
        same = state.get("last_fingerprint") == fp

        if not args.force and same and (now - last_ts) < THROTTLE_SECONDS:
            log(f"SKIP 同一批异常已在 {int((now - last_ts) / 60)} 分钟前推送过，节流中")
            return 0 if st["overall"] != "error" else 1

        if push(conf, st, text):
            _state_set({"last_push_ts": now, "last_fingerprint": fp,
                        "last_overall": st["overall"]})
        else:
            # 没配通道也要记住指纹，避免每次巡检都刷一条 SKIP 日志
            _state_set({"last_push_ts": last_ts, "last_fingerprint": fp,
                        "last_overall": st["overall"]})

        return 0 if st["overall"] != "error" else 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
