# -*- coding: utf-8 -*-
"""定时任务心跳的回归测试（临时目录 + 内存库，不碰线上数据）。

存在理由：心跳是「健康度显示为正常」的又一重依据，写错了比没有更危险——
任务明明挂了、心跳却还新鲜，页面就一直绿着。所以这里锁住三件事：

  1. 写入/读回的基本契约：beat → read 能原样取回；损坏或缺失返回 None，
     让调用方回落到产出检查（而不是抛异常把巡检整个搞挂）。
  2. 原子写：不留 .tmp 残留（残留会污染目录，也说明 os.replace 没走通）。
  3. 判定合并：`_apply_heartbeat` 的三条分支必须各归各位——
       心跳新鲜 + 上次成功 → ok（没产出只是「无事可做」）
       心跳新鲜 + 上次失败 → error（当轮就红，不等阈值）
       心跳超期            → warn / error（任务没在跑）
     以及**没有心跳时必须原样返回**，否则尚未接入心跳的任务会被误判。
"""
import json
import os
import tempfile
import time

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import heartbeat
import ops
from db import Base, RtReview

ok = fail = 0


def check(name, got, exp):
    global ok, fail
    if got == exp:
        ok += 1
        print(f"  ok   {name}")
    else:
        fail += 1
        print(f"  FAIL {name}\n       期望 {exp!r}\n       实际 {got!r}")


# 隔离心跳目录：绝不能写到 /var/lib/quant-web，那是生产用的
_hbdir = tempfile.mkdtemp(prefix="hb-test-")
heartbeat.HB_DIR = _hbdir


def _path(task):
    return os.path.join(_hbdir, f"{task}.json")


def _write_raw(task, payload):
    """绕过 beat 直接落盘，用来伪造「很久以前」的心跳。"""
    with open(_path(task), "w", encoding="utf-8") as f:
        json.dump(payload, f)


print("\n== 1. 写入与读回 ==")
heartbeat.beat("demo_task", "ok", "新增 41 条")
h = heartbeat.read("demo_task")
check("task 字段", h.get("task"), "demo_task")
check("status 字段", h.get("status"), "ok")
check("detail 字段", h.get("detail"), "新增 41 条")
check("age_hours 约等于 0", round(heartbeat.age_hours(h) or 99), 0)

heartbeat.beat("fail_task", "fail", "LLM 超时")
check("失败状态被保留", heartbeat.read("fail_task").get("status"), "fail")

check("不存在的任务返回 None", heartbeat.read("never_ran"), None)
check("缺失心跳的 age 为 None", heartbeat.age_hours(None), None)

print("\n== 2. 原子写 ==")
leftovers = [n for n in os.listdir(_hbdir) if n.endswith(".tmp")]
check("无 .tmp 残留", leftovers, [])

# 详情超长要截断，避免把整段日志塞进页面和推送
heartbeat.beat("long_task", "ok", "x" * 500)
check("detail 截断到 200 字", len(heartbeat.read("long_task")["detail"]), 200)

# 损坏的 JSON 不能让巡检崩，只能回落
with open(_path("broken"), "w", encoding="utf-8") as f:
    f.write("{not json")
check("损坏文件返回 None", heartbeat.read("broken"), None)

print("\n== 3. 判定合并 ==")
engine = create_engine("sqlite:///:memory:")
Base.metadata.create_all(engine)
db = sessionmaker(bind=engine)()

# 造一条 10 天前的复盘记录：单看产出早已超期
db.add(RtReview(date="2026-10-29", seat_id="s1", code="600000", name="测试",
                direction="up", verdict_t1="pending", verdict_t5="pending"))
db.commit()

base = {"key": "x", "label": "X", "schedule": "每日 22:10", "latest": "2026-10-29",
        "age_hours": 240.0, "age_text": "10.0 天前", "max_hours": 96,
        "status": "error", "note": ""}

check("没有心跳时原样返回", ops._apply_heartbeat(dict(base), "no_such_task", 30)["status"], "error")

heartbeat.beat("hb_ok", "ok", "昨日 0 条观点 → 无事可做")
item = ops._apply_heartbeat(dict(base), "hb_ok", 30)
check("心跳新鲜 + 成功 → ok", item["status"], "ok")
check("心跳新鲜时年龄按心跳算", item["age_text"], "0 分钟前")
check("备注说明跑过什么", item["note"], "昨日 0 条观点 → 无事可做")
check("产出日期仍然展示", item["latest"], "2026-10-29")

heartbeat.beat("hb_fail", "fail", "TimeoutError: 连接超时")
item = ops._apply_heartbeat(dict(base), "hb_fail", 30)
check("心跳新鲜 + 失败 → error", item["status"], "error")
check("失败原因写进备注", "TimeoutError" in item["note"], True)

_write_raw("hb_40h", {"task": "hb_40h", "ts": int(time.time() - 40 * 3600),
                      "status": "ok", "detail": ""})
item = ops._apply_heartbeat(dict(base), "hb_40h", 30)
check("心跳 40h（超过 30h）→ warn", item["status"], "warn")
check("40h 的展示口径", item["age_text"], "40 小时前")

_write_raw("hb_80h", {"task": "hb_80h", "ts": int(time.time() - 80 * 3600),
                      "status": "ok", "detail": ""})
check("心跳 80h（超过 2 倍）→ error",
      ops._apply_heartbeat(dict(base), "hb_80h", 30)["status"], "error")

print("\n== 4. 接到真实检查项上 ==")
# 产出停在 10 天前，但心跳是刚跑的且成功 → 整体应为 ok（核心价值）
heartbeat.beat("rt_review", "ok", "昨日 0 条观点 → 无事可做")
item = ops._check_rt_review(db)
check("产出超期但任务在跑 → ok", item["status"], "ok")
check("该项标明数据来自心跳", item.get("source"), "heartbeat")

# 心跳说失败 → 即使产出「看起来还行」也必须 error
heartbeat.beat("rt_review", "fail", "RuntimeError: 行情缺失")
check("复盘失败 + 心跳新鲜 → error", ops._check_rt_review(db)["status"], "error")

db.close()

print(f"\n{'=' * 46}\n通过 {ok} 项，失败 {fail} 项\n")
if fail:
    raise SystemExit(1)
raise SystemExit(0)
