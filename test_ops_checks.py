# -*- coding: utf-8 -*-
"""巡检项回归测试（临时库，不碰线上 quantweb.db）。

存在理由（2026-11-18）：圆桌观点是**纯手动**产出，cron 里没有生成任务，
但巡检按 96h 阈值判它 ERROR，于是每 6 小时推一次警报到手机——规则假设了
一个不存在的调度，属于噪音而非故障。此文件锁住「它被移除」这件事，
防止将来重构时又被顺手加回去（真要加回来，必须连同心跳一起接）。
"""
import os
import sys
import tempfile

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import ops
from db import Base

ok = fail = 0


def check(name, got, exp):
    global ok, fail
    if got == exp:
        ok += 1
        print(f"  ok   {name}")
    else:
        fail += 1
        print(f"  FAIL {name}\n       期望 {exp!r}\n       实际 {got!r}")


path = os.path.join(tempfile.mkdtemp(prefix="ops-test-"), "t.db")
engine = create_engine(f"sqlite:///{path}")
Base.metadata.create_all(engine)
db = sessionmaker(bind=engine, autoflush=False)()

st = ops.status(db)
keys = [c["key"] for c in st["checks"]]

print("\n[圆桌观点不再巡检]")
check("checks 里没有 roundtable", "roundtable" in keys, False)
check("issues 里不出现圆桌观点", any("圆桌观点" in i for i in st["issues"]), False)

print("\n[其余巡检项未被误伤]")
check("观点复盘仍在", "rt_review" in keys, True)
check("资讯抓取仍在", "news_fetch" in keys, True)
check("备份仍在", "db_backup" in keys, True)
check("检查项数量合理", len(keys) >= 5, True)

print(f"\n{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
