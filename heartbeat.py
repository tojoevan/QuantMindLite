"""定时任务心跳（运维可观测性部件）。

存在理由：
    ops.py 的检查项原先一律看「业务产出时间」，于是分不清两件事：
        a) 上游没有新东西 → 任务跑了，但无事可做（正常）
        b) 任务本身挂了   → 没产出（异常）
    两者在页面上长得一模一样。2026-11-08 排查「观点复盘 3 天没记录」时
    才发现这个盲区：真实原因是 11-06 起圆桌没有新帖，复盘无事可做。

设计纪律：
    - **一个任务一个文件**（默认 /var/lib/quant-web/hb/<task>.json）。
      定时任务之间可能并发，共用一个 JSON 要额外加锁，不值得。
    - **原子写**：写临时文件再 os.replace，巡检侧永远读到完整内容，
      不会读到写了一半的 JSON。
    - **失败也要留痕**：调用方应在 finally 里 beat，并显式传 status="fail"，
      否则崩溃的任务会「没有心跳」，和「从没部署过」无法区分。
    - 心跳只证明「跑过」，不证明「跑成功」。所以 ops.py 仍保留产出检查，
      心跳的用途是补上「没跑 vs 跑了没事做」这一维。
"""
from __future__ import annotations

import json
import os
import time

HB_DIR = os.environ.get("QUANTWEB_HB_DIR", "/var/lib/quant-web/hb")

# 心跳里 detail 的长度上限：这是给页面和推送看的一句话，不是日志
_MAX_DETAIL = 200


def beat(task: str, status: str = "ok", detail: str = "") -> None:
    """记录一次任务执行。任何异常都吞掉——心跳坏了不能拖垮业务任务。"""
    if not task:
        return
    payload = {
        "task": task,
        "ts": int(time.time()),
        "status": "fail" if status == "fail" else "ok",
        "detail": (detail or "")[:_MAX_DETAIL],
    }
    try:
        os.makedirs(HB_DIR, exist_ok=True)
        path = os.path.join(HB_DIR, f"{task}.json")
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, path)          # 原子替换
    except OSError as e:  # noqa: BLE001 - 心跳失败不影响业务
        print(f"[heartbeat] WARN 写入失败 {task}: {e}", flush=True)


def read(task: str) -> dict | None:
    """读某任务的心跳；不存在或损坏返回 None（调用方回落到产出检查）。"""
    try:
        with open(os.path.join(HB_DIR, f"{task}.json"), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or not d.get("ts"):
        return None
    return d


def age_hours(hb: dict | None) -> float | None:
    """心跳距今多少小时。None 表示没有心跳。"""
    if not hb:
        return None
    try:
        return (time.time() - float(hb["ts"])) / 3600.0
    except (KeyError, TypeError, ValueError):
        return None
