# -*- coding: utf-8 -*-
"""回测解读生成 + 按日存储回归测试（内存库，不碰线上）。

锁住四件事：
  1. 空数据不崩，给出明确提示；
  2. 解读全部由数据算出（方向/幅度/相关性三段结论 + 典型标的 + 局限）；
  3. 相关性为负时给出「反向/均值回归」判词，且 Pearson/Spearman 都算对；
  4. consensus_reads 按 (生成日, horizon) 唯一，重复插入被约束挡住。
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import IntegrityError

from db import Base, ConsensusRead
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


print("== 空数据 ==")
empty = {"n": 0, "summary": {}, "by_code": [], "horizon": "t1"}
txt = rtreview.interpret_backtest(empty)
check("暂无成熟样本" in txt, "空样本给出提示而非崩溃")


def make_bt(scores, devs, hit=50, dn=24, dev=-0.4):
    codes = [{"code": f"C{i}", "name": f"标的{i}", "n": 6,
              "avg_score": sc, "avg_expected": round(sc * 0.024, 2),
              "avg_actual": round(sc * 0.024 + dv, 2), "avg_dev": dv,
              "hit_rate": hit, "dir_n": 4} for i, (sc, dv) in enumerate(zip(scores, devs))]
    return {"n": 76, "horizon": "t1", "anchor": 2.42, "dates": 7,
            "latest": "2026-11-05",
            "summary": {"n": 76, "codes": len(codes), "anchor": 2.42,
                        "avg_score": -2.3, "avg_dev": dev, "mae_dev": 1.24,
                        "dir_hit_rate": hit, "dir_n": dn},
            "by_code": codes}


print("== 负相关解读 ==")
# 净分越高、偏差越负 —— 与线上真实的 -0.784 同向
bt = make_bt([35, 11, 7, 6, 3, -2, -5, -7, -20, -26, -30, -1, 0],
             [-1.46, -0.67, -0.56, -0.2, -0.08, -0.97, -0.81, -0.2, 0.24, 0.25, 0.61, -0.01, -0.1])
txt = rtreview.interpret_backtest(bt)
check("共识回测解读" in txt, "含标题")
check("没有 alpha" in txt, "50% 命中判为无 alpha")
check("偏乐观" in txt and "-0.4%" in txt, "平均偏差 -0.4 判为偏乐观")
check("显著负相关" in txt, "负相关给出反向/均值回归判词")
check("Pearson" in txt and "Spearman" in txt, "同时给出两种相关系数")
check("典型标的" in txt and "局限" in txt, "含典型标的与局限段")
check("| 标的 | 净分 |" in txt, "含 Markdown 表格")
# 手算校验 Pearson（这组数据应显著为负）
import re
m = re.search(r"Pearson \*\*r = (-?[\d.]+)", txt)
r_val = float(m.group(1)) if m else 0
check(r_val < -0.5, f"Pearson r={r_val} 确为显著负相关")

print("== 正相关解读 ==")
bt2 = make_bt([30, 20, 10, 0, -10, -20], [2.0, 1.5, 0.8, 0.0, -0.8, -1.5], hit=70, dn=30, dev=0.5)
txt2 = rtreview.interpret_backtest(bt2)
check("有优势" in txt2, "70% 命中判为方向有优势")
check("偏保守" in txt2, "偏差 +0.5 判为偏保守")
check("正相关" in txt2 and "延续性" in txt2, "正相关给出延续性判词")

print("== 样本不足保护 ==")
bt3 = make_bt([10, -10], [0.5, -0.5], hit=50, dn=3)
txt3 = rtreview.interpret_backtest(bt3)
check("不足以判断方向能力" in txt3, "方向样本 <10 不下结论")
check("样本不足，不计算相关性" in txt3, "标的 <5 不算相关性")

print("== 按日存储唯一性 ==")
engine = create_engine("sqlite:///:memory:")
Base.metadata.create_all(engine)
s = sessionmaker(bind=engine)()
s.add(ConsensusRead(date="2026-12-01", horizon="t1", content="A"))
s.commit()
s.add(ConsensusRead(date="2026-12-01", horizon="t1", content="B"))
try:
    s.commit()
    check(False, "(date,horizon) 重复应被唯一约束挡住")
except IntegrityError:
    s.rollback()
    check(True, "(date,horizon) 唯一约束生效")
s.add(ConsensusRead(date="2026-12-01", horizon="t5", content="C"))
s.commit()
check(s.query(ConsensusRead).count() == 2, "同日不同 horizon 可共存（t1/t5 各一份）")

print(f"\n通过 {ok} / 失败 {fail}")
raise SystemExit(1 if fail else 0)
