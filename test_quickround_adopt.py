# -*- coding: utf-8 -*-
"""合并版圆桌「一键采纳」的结构化落库回归测试（内存库，不碰线上数据）。

锁住三件事：
  1. 结构化 judgments 直接进 RtReview，零 LLM 调用；
  2. 资讯编号（basis「资讯 N」）经 NewsInjectLog 正确映射成条目 id；
  3. 重复采纳按 (date, seat_id, code) 覆盖而非重复插入（幂等）。
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from db import Base, RtReview, RoundtableSeat, NewsInjectLog, NewsItem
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


engine = create_engine("sqlite:///:memory:")
Base.metadata.create_all(engine)
S = sessionmaker(bind=engine)
db = S()

DATE = "2026-11-30"
db.add(RoundtableSeat(id=1, name="稳健配置", enabled=1))
item = NewsItem(id=77, feed_id=1, guid="test-guid", title="测试资讯", source_name="test")
db.add(item)
db.add(NewsInjectLog(date=DATE, item_id=77, pos=3))
db.commit()

seats = [{
    "seat_id": 1, "name": "稳健配置", "view": "测试观点",
    "judgments": [
        {"code": "600519", "name": "贵州茅台", "direction": "up",
         "basis": "依据资讯 3", "confidence": "高"},
        {"code": "000001", "name": "平安银行", "direction": "observe",
         "basis": "纯技术面判断", "confidence": "中"},
    ],
}]

print("== 结构化采纳 ==")
r = rtreview.adopt_structured(db, DATE, seats)
check(r["judgments"] == 2, "写入 2 条判断（实得 %s）" % r["judgments"])
rows = db.query(RtReview).filter(RtReview.date == DATE).all()
check(len(rows) == 2, "RtReview 命中 2 行（实得 %s）" % len(rows))
by_code = {x.code: x for x in rows}
check("600519" in by_code and "000001" in by_code, "代码归一化后正确落库")
maotai = by_code.get("600519")
check(maotai is not None and maotai.basis_news_ids == "77",
      "资讯 3 → 条目 id 77 溯源正确")
check(maotai is not None and maotai.direction == "up" and maotai.confidence == "高",
      "方向 / 置信度原样写入")

print("== 重复采纳幂等 ==")
seats[0]["judgments"][0]["direction"] = "down"
r2 = rtreview.adopt_structured(db, DATE, seats)
rows2 = db.query(RtReview).filter(RtReview.date == DATE).all()
check(len(rows2) == 2, "重复采纳仍是 2 行（未重复插入）")
maotai2 = db.query(RtReview).filter(RtReview.date == DATE, RtReview.code == "600519").first()
check(maotai2 is not None and maotai2.direction == "down", "重复采纳覆盖更新方向")

print("== 异常席位跳过 ==")
r3 = rtreview.adopt_structured(db, DATE, [{"seat_id": "bad", "judgments": []}])
check(len(r3["skipped"]) == 1, "非法 seat_id 被跳过而非抛异常")

print("\n通过 %s / 失败 %s" % (ok, fail))
raise SystemExit(1 if fail else 0)
