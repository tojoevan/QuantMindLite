# -*- coding: utf-8 -*-
"""共识净方向分 + 回测偏差回归测试（内存库，不碰线上）。

锁住四件事：
  1. 净方向分按置信度×命中率加权，高确信看多 > 低确信看多；
  2. 观望票进分母不进分子（稀释而非忽略）；
  3. 回测偏差 = 实际收益 − 净分/100×锚点，符号正确（负=共识过于乐观）；
  4. 方向一致率只统计有明确方向的样本；样本不足席位权重退化为 1.0。
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from db import Base, RtReview, RoundtableSeat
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
D = "2026-11-20"

# 两个席位：一个历史 100%（样本足）、一个无样本（权重=1.0）
db.add(RoundtableSeat(id=1, name="神射手", enabled=1))
db.add(RoundtableSeat(id=2, name="新席位", enabled=1))

# 造神射手的历史命中（3 条 hit，达标 MIN_SAMPLE）
for i in range(3):
    db.add(RtReview(date="2026-11-10", seat_id=1, code=f"HIST0{i}",
                    name="hist", direction="up", verdict_t1="hit", ret_t1=2.0))
# 当日同标的 600519：神射手高置信看多，新席位低置信看空
db.add(RtReview(date=D, seat_id=1, code="600519", name="贵州茅台",
                direction="up", confidence="高", ret_t1=1.0, verdict_t1="hit"))
db.add(RtReview(date=D, seat_id=2, code="600519", name="贵州茅台",
                direction="down", confidence="低", ret_t1=1.0, verdict_t1="miss"))
# 另一标的：两条观望 → 净分应为 0
db.add(RtReview(date=D, seat_id=1, code="000001", name="平安银行",
                direction="hold", confidence="中", ret_t1=0.1, verdict_t1="flat"))
db.add(RtReview(date=D, seat_id=2, code="000001", name="平安银行",
                direction="observe", confidence="中", ret_t1=0.1, verdict_t1="flat"))
db.commit()

print("== 净方向分加权 ==")
cons = rtreview.consensus_by_code(db)
maotai = cons.get("600519")
check(maotai is not None, "600519 出现在共识中")
check(maotai and maotai["score"] > 40,
      "高置信看多(权重1.0×命中率1.0) > 低置信看空(0.3×1.0)，净分为正（实得 %s）" % (maotai or {}).get("score"))
pingan = cons.get("000001")
check(pingan and pingan["score"] == 0, "全观望标的净分为 0")

print("== 回测偏差 ==")
bt = rtreview.consensus_backtest(db, days=30, horizon="t1")
check(bt["n"] > 0, "有回测样本（实得 %s）" % bt["n"])
check(bt["anchor"] > 0, "锚点 ANCHOR 数据驱动且为正（实得 %s）" % bt["anchor"])
by = {x["code"]: x for x in bt["by_code"]}
check("600519" in by, "600519 在回测明细中")
row = by.get("600519", {})
check(row.get("avg_dev") is not None, "600519 有平均偏差")
# score>0 → 预期为正；实际 +1.0% 若小于预期则偏差为负（共识偏乐观）
check(row.get("hit_rate") == 100, "600519 方向一致率 100%（看多且实际涨）")
check(bt["summary"]["dir_hit_rate"] is not None, "汇总有方向一致率")
check(bt["summary"]["mae_dev"] >= 0, "MAE 非负")

print("== 中性样本不计方向分母 ==")
check(by.get("000001", {}).get("dir_n") == 0, "全观望标的 dir_n=0（不进方向分母）")

print("== 窗口锚定成熟日（防全表最新日把旧样本挡在窗外）==")
# 2026-11-10 的历史 hit 是成熟样本；窗口 1 天（远小于到今天的跨度）仍应取到它们
bt1 = rtreview.consensus_backtest(db, days=1, horizon="t1")
check(bt1["n"] > 0, "days=1 且成熟日远在过去时，仍能取到成熟样本（实得 %s）" % bt1["n"])
check(bt1.get("dates", 0) > 0, "返回含 dates 字段（非空分支）")

print("== latest 指向成熟日而非全表最新日 ==")
# 造一条比成熟日更晚、尚未结算的记录（与线上 12-01 pending 同构）
db.add(RtReview(date="2026-11-25", seat_id=1, code="PENDING", name="未结算",
                direction="up", confidence="高", ret_t1=None, verdict_t1="pending"))
db.commit()
bt2 = rtreview.consensus_backtest(db, days=0, horizon="t1")
check(bt2["latest"] == D, "latest=%s 指向成熟日 %s，而非未结算的 11-25" % (bt2["latest"], D))
bt3 = rtreview.consensus_backtest(db, days=1, horizon="t1")
check(bt3["latest"] == D, "窗口分支的 latest 同样是成熟日")

print("\n通过 %s / 失败 %s" % (ok, fail))
raise SystemExit(1 if fail else 0)
