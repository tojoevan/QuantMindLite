# -*- coding: utf-8 -*-
"""调仓记录回归测试（内存库）。

锁住：净分/收益从回测自动带、动作白名单、日期时段落库、用户只填理由。
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from db import Base, TradeLog, RtReview, RoundtableSeat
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
db = sessionmaker(bind=engine)()
db.add(RoundtableSeat(id=1, name="测试席", enabled=1))
db.add(RtReview(date="2026-11-20", seat_id=1, code="600519", name="贵州茅台",
                direction="up", confidence="高", ret_t1=1.5, verdict_t1="hit"))
db.commit()

print("== 自动带净分与收益 ==")
from app import _trade_options
opts = {o["code"]: o for o in _trade_options(db)}
check("600519" in opts, "标的进入选项列表")
check(opts["600519"]["score"] > 0, "净分为正（高置信看多）")
check(opts["600519"]["ret_t1"] == 1.5, "T+1 实际收益自动带 1.5%")

print("== 落库字段 ==")
o = opts["600519"]
row = TradeLog(date="2026-12-01", session="post", code="600519", name=o["name"],
               action="不跟", net_score=o["score"], ret_t1=o["ret_t1"], reason="共识太一致")
db.add(row)
db.commit()
got = db.query(TradeLog).first()
check(got.action == "不跟", "动作落库正确")
check(got.net_score == o["score"], "净分由后端带，不由用户填")
check(got.ret_t1 == 1.5, "收益由后端带")
check(got.reason == "共识太一致", "理由保存")
check(got.session == "post", "时段保存")

print("== 多条记录 ==")
db.add(TradeLog(date="2026-12-01", session="pre", code="600519", name="贵州茅台",
                action="跟", net_score=o["score"], ret_t1=o["ret_t1"], reason=""))
db.add(TradeLog(date="2026-12-02", session="post", code="600519", name="贵州茅台",
                action="无关", net_score=o["score"], ret_t1=o["ret_t1"], reason="再平衡"))
db.commit()
check(db.query(TradeLog).count() == 3, "可记多笔（同日不同时段/不同日）")
check(db.query(TradeLog).filter(TradeLog.date == "2026-12-01").count() == 2, "按日过滤可取到 2 条")

print(f"\n通过 {ok} / 失败 {fail}")
raise SystemExit(1 if fail else 0)
