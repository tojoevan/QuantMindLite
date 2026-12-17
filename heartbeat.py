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
        _append_history(task, status, payload["detail"])
    except OSError as e:  # noqa: BLE001 - 心跳失败不影响业务
        print(f"[heartbeat] WARN 写入失败 {task}: {e}", flush=True)


# ---------------- 运行历史（热力图数据源，2026-12-02） ----------------
# 心跳 JSON 只存「最新一次」，热力图要「近 N 天每天各任务状态」，所以
# beat 顺带追加一行到 history.log。格式：日期\t任务\t原始status\tdetail。
# 原始 status 保留 skip 等中间态（JSON 心跳里已归一成 ok/fail）；
# 同日多次执行以**最差状态**为准（fail > skip > ok），由读取侧聚合。
# 只追加、无锁：并发写最多交错行，行本身完整（单次 write + O_APPEND）。
_HISTORY = "history.log"


def _append_history(task: str, status: str, detail: str) -> None:
    try:
        day = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600))
        line = f"{day}\t{task}\t{status}\t{(detail or '')[:_MAX_DETAIL]}\n"
        with open(os.path.join(HB_DIR, _HISTORY), "a", encoding="utf-8") as f:
            f.write(line)
    except OSError as e:  # noqa: BLE001
        print(f"[heartbeat] WARN 历史追加失败 {task}: {e}", flush=True)


def read_history(days: int = 30) -> list:
    """读近 N 天运行历史，返回 [{date, task, status(最差), detail, runs}]。

    最差状态排序：fail > skip > ok（fail 覆盖同日 skip/ok，宁可报忧）。
    """
    rank = {"fail": 3, "skip": 2, "ok": 1}
    best = {}
    try:
        with open(os.path.join(HB_DIR, _HISTORY), encoding="utf-8") as f:
            for line in f:
                parts = (line.rstrip("\n") or "").split("\t")
                if len(parts) < 3:
                    continue
                day, task, status = parts[0], parts[1], parts[2]
                detail = parts[3] if len(parts) > 3 else ""
                if status not in rank:
                    status = "fail" if status == "fail" else "ok"
                key = (task, day)
                cur = best.get(key)
                if cur is None:
                    best[key] = {"date": day, "task": task, "status": status,
                                 "detail": detail, "runs": 1}
                else:
                    cur["runs"] += 1
                    if rank[status] > rank[cur["status"]]:
                        cur["status"] = status
                        cur["detail"] = detail
    except OSError:
        return []
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600 - days * 86400))
    return sorted((r for r in best.values() if r["date"] >= cutoff),
                  key=lambda r: (r["date"], r["task"]))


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
