# -*- coding: utf-8 -*-
"""一键采纳接口函数体的端到端验证（临时库，不碰线上）。

用 dependency_overrides 之外的方式——直接调函数本体传入管理员 User 与测试 Session，
覆盖：观点正文落库、论坛存档、结构化判断、机械判定、重复采纳幂等。
"""
import os
import tempfile

_TMP = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TMP.close()
os.environ["QUANTWEB_DB"] = _TMP.name

from datetime import datetime
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import db as dbmod
from db import (Base, User, RoundtableSeat, RoundtablePost, ForumThread,
                ForumPost, RtReview, QuickRoundRun, NewsInjectLog, NewsItem)
import app
import rtreview

ok = fail = 0


def check(cond, msg):
    global ok, fail
    if cond:
        ok += 1
        print("  [ok]", msg)
    else:
        fail += 1
        print("  [FAIL]", msg)


# 用临时库重建 schema（db.py 导入时已按 QUANTWEB_DB 建好，这里拿同一个 engine）
engine = dbmod.engine
S = sessionmaker(bind=engine)
d = S()
DATE = "2026-11-30"

admin = User(email="admin_t@test.com", password_hash="x", is_admin=1)
d.add(admin)
d.add(RoundtableSeat(id=1, name="稳健配置", enabled=1))
d.add(NewsItem(id=77, feed_id=1, guid="g", title="测试", source_name="test"))
d.add(NewsInjectLog(date=DATE, item_id=77, pos=3))

seats = [{
    "seat_id": 1, "name": "稳健配置", "view": "大盘偏强，维持高仓位。",
    "judgments": [
        {"code": "600519", "name": "贵州茅台", "direction": "up",
         "basis": "依据资讯 3", "confidence": "高"},
    ],
}]
import json
d.add(QuickRoundRun(date=DATE, provider="deepseek", model="deepseek-chat",
                    seats_json=json.dumps(seats, ensure_ascii=False)))
d.commit()

print("== 采纳接口函数体 ==")
r = app.quickround_adopt({"date": DATE}, admin, d)
check(r["ok"] and r["posts"] == 1, "采纳成功，写入 1 位席位观点")
check(r["judgments"] == 1, "结构化判断 1 条")
check(r["reviewed"] == 1, "机械判定覆盖 1 条")

post = d.query(RoundtablePost).filter(RoundtablePost.date == DATE, RoundtablePost.seat_id == 1).first()
check(post is not None and post.source == "merged", "观点落库 source=merged")
check(post is not None and "大盘偏强" in post.content and "结构化判断" in post.content,
      "观点正文含短评 + 判断明细")
check(post is not None and post.thread_id is not None, "论坛存档 thread_id 已回写")
th = d.get(ForumThread, post.thread_id)
check(th is not None, "论坛主题帖存在")
fp = d.query(ForumPost).filter(ForumPost.thread_id == post.thread_id).count()
check(fp == 1, "论坛首帖 1 层")

rev = d.query(RtReview).filter(RtReview.date == DATE).count()
check(rev == 1, "RtReview 1 条")
run = d.query(QuickRoundRun).filter(QuickRoundRun.date == DATE).first()
check(run.adopted_at is not None and run.adopted_judgments == 1, "采纳状态已持久化")

print("== 重复采纳幂等 ==")
r2 = app.quickround_adopt({"date": DATE}, admin, d)
check(d.query(RoundtablePost).filter(RoundtablePost.date == DATE).count() == 1,
      "观点表仍 1 行（未重复）")
check(d.query(RtReview).filter(RtReview.date == DATE).count() == 1,
      "复盘表仍 1 行（未重复）")
fp2 = d.query(ForumPost).filter(ForumPost.thread_id == post.thread_id).count()
check(fp2 == 1, "论坛内容未变 → 不刷屏（仍 1 层）")

print("== 无结果拒绝 ==")
try:
    app.quickround_adopt({"date": "2020-01-01"}, admin, d)
    check(False, "空日期应 404")
except Exception as e:
    check("404" in str(e), "空结果正确拒绝")

d.close()
os.unlink(_TMP.name)
print("\n通过 %s / 失败 %s" % (ok, fail))
raise SystemExit(1 if fail else 0)
