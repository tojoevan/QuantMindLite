# -*- coding: utf-8 -*-
"""每日解读生成约束回归测试（内存库，不碰线上）。

锁住的约束（手动接口与 cron 共用同一 guard）：
  1. 非交易日（周末 / 节假日）不生成；
  2. 同日同段幂等，不重复生成；
  3. 当日无圆桌共识观点不生成；
  4. 盘前：回测底盘不足（T+1 成熟样本 < MIN_BACKTEST_SAMPLES）不生成；
  5. 盘后：改为「当日实际涨跌 vs 共识方向」独立核对（2026-12-05）——
     可判定标的不足（< VERIFY_MIN_CODES）不生成；行情可用时正常生成，
     与盘前快照不再比对（成熟样本回测只留盘前一份）。
"""
import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import rtreview as rt
from db import (Base, ConsensusRead, Project, RtReview, RoundtablePost, RoundtableSeat)

ok = fail = 0


def check(cond, msg):
    global ok, fail
    if cond:
        ok += 1
        print("  [ok]", msg)
    else:
        fail += 1
        print("  [FAIL]", msg)


print("== 交易日历判定 ==")
check(rt.is_cn_trading_day("2026-12-01") is True, "2026-12-01 周二是交易日")
check(rt.is_cn_trading_day("2026-12-05") is False, "2026-12-05 周六休市")
check(rt.is_cn_trading_day("2026-12-06") is False, "2026-12-06 周日休市")
check(rt.is_cn_trading_day("2026-10-01") is False, "2026-10-01 国庆休市")
check(rt.is_cn_trading_day("2026-10-08") is True, "2026-10-08 国庆后开市")
check(rt.is_cn_trading_day("2026-02-16") is False, "2026-02-16 春节休市")
check(rt.is_cn_trading_day("bad-date") is False, "非法日期按休市处理（保守跳过）")


def fresh_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def seed(db, date_s, n_samples=rt.MIN_BACKTEST_SAMPLES):
    """造当日观点 + 足量成熟样本，让 guard 能通过前 4 条约束。"""
    db.add(RoundtableSeat(id=1, name="测试席位", enabled=1))
    db.add(RoundtablePost(date=date_s, seat_id=1, content="观点", source="manual"))
    for i in range(n_samples):
        db.add(RtReview(date="2026-11-20", seat_id=1, code=f"C{i}", name=f"标的{i}",
                        direction="up", confidence="中", ret_t1=1.0, ret_t5=2.0,
                        verdict_t1="hit", verdict_t5="hit"))
    db.commit()


def seed_verify(db, date_s):
    """盘后核对用：4 个可判标的 + 1 个基金（净值未出）+ 1 个观望。"""
    calls = [
        ("600519", "贵州茅台", "up",      "A",   (100.0, 102.0)),   # +2%   看多 → hit
        ("000001", "平安银行", "up",      "A",   (20.0, 19.5)),     # -2.5% 看多 → miss
        ("300750", "宁德时代", "down",    "A",   (50.0, 49.5)),     # -1%   看空 → hit
        ("510300", "沪深ETF",  "up",      "etf", (4.0, 4.05)),      # +1.25% 看多 → hit
        ("110022", "消费基金", "up",      "fund", None),            # 净值未出 → pending
        ("600036", "招商银行", "observe", "A",   (30.0, 30.6)),     # 观望 → flat
    ]
    for i, (code, name, direction, market, closes) in enumerate(calls):
        db.add(RtReview(date=date_s, seat_id=1, code=code, name=name,
                        direction=direction, confidence="中"))
        if market != "fund":
            db.add(Project(name=name, code=code, market=market))
    db.commit()
    return calls


def mock_fetch_hist(calls):
    """按 seed_verify 的行情表造假 fetch_hist / fetch_fund_nav_recent；
    fund 只回前收（净值未出）。"""
    table = {c[0]: c[4] for c in calls}

    def _fake(code, market="A", days=250):
        closes = table.get(code)
        if closes is None:
            raise RuntimeError(f"no mock rows for {code}")
        rows = [("2026-11-30", closes[0])]
        if closes[1] is not None:               # fund：当日净值未出
            rows.append(("2026-12-01", closes[1]))
        return (rows, "腾讯行情(测试桩)")

    def _fake_nav(code, days=30):
        return _fake(code, "fund")[0], "东财基金净值(测试桩)"
    return _fake, _fake_nav


D = "2026-12-01"          # 固定用交易日做「今日」，避免真实日历（周末）让用例不稳定

print("== 约束 1/3：非交易日、当日无观点 ==")
s = fresh_db()
seed(s, D)
ok_flag, reason, _, _ = rt.daily_read_guard(s, "pre", "2026-12-05")
check(not ok_flag and "休市" in reason, "周末被拒：" + reason)
ok_flag, reason, _, _ = rt.daily_read_guard(s, "pre", "2026-11-30")
check(not ok_flag and "无当日" in reason, "当日无观点被拒：" + reason)

print("== 约束 2.5：盘前时段（北京 9:15 后不可生成今日盘前）==")
import datetime as _dt
_real_now = rt._now_cn
rt._now_cn = lambda: _dt.datetime.strptime(D + " 10:00", "%Y-%m-%d %H:%M")
ok_flag, reason, _, _ = rt.daily_read_guard(s, "pre", D)
check(not ok_flag and "盘前时段" in reason, "9:15 后今日盘前被拒：" + reason)
# 补录历史日期不受限（非今日）
s3 = fresh_db()
seed(s3, "2026-11-20")
rt._now_cn = _real_now
ok_flag, reason, content3, _ = rt.daily_read_guard(s3, "pre", "2026-11-20")
check(ok_flag and content3, "历史日期补录不受时段限制")
rt._now_cn = lambda: _dt.datetime.strptime(D + " 10:00", "%Y-%m-%d %H:%M")

print("== 约束 2.6：盘后时段（当日 0:00–15:00 不可生成当日盘后）==")
s4 = fresh_db()
seed(s4, D, n_samples=3)   # 盘后不看回测底盘，样本数无所谓
ok_flag, reason, _, _ = rt.daily_read_guard(s4, "post", D)
check(not ok_flag and "盘后时段" in reason, "0 点后当日盘后被拒：" + reason)

print("== 盘后核对：可判定标的不足 → 拒绝 ==")
rt._now_cn = lambda: _dt.datetime.strptime(D + " 16:00", "%Y-%m-%d %H:%M")
s6 = fresh_db()
seed(s6, D, n_samples=3)
# 有观点但无项目档案 / 全是观望 → 无法核对
s6.add(RtReview(date=D, seat_id=1, code="600519", name="贵州茅台", direction="observe"))
s6.commit()
ok_flag, reason, _, _ = rt.daily_read_guard(s6, "post", D)
check(not ok_flag and "可判定标的不足" in reason, "无可判标的盘后被拒：" + reason)

print("== 盘后核对：正常生成（不再与盘前快照比对）==")
calls = seed_verify(s4, D)
rt.fetch_hist, rt.fetch_fund_nav_recent = mock_fetch_hist(calls)
ok_flag, reason, content4, snap4 = rt.daily_read_guard(s4, "post", D)
check(ok_flag and "盘后核对" in content4, "16:00 当日盘后核对可生成：" + reason)
check(snap4.get("kind") == "verify", "快照为新 verify 结构")
check(snap4.get("hits") == 3 and snap4.get("misses") == 1 and snap4.get("scoreable") == 4,
      "命中 3 / 落空 1 / 可判 4")
check(snap4.get("hit_rate") == 75.0, f"命中率 75%（实际 {snap4.get('hit_rate')}）")
check(snap4.get("pending") == 1 and snap4.get("flat") == 1, "基金待定 1 / 观望不计 1")
check("待定" in content4 and "逐标的核对" in content4, "正文含逐标的表与待定说明")
# 同日同段幂等对盘后同样生效
s4.add(ConsensusRead(date=D, session="post", horizon="both", content=content4,
                     snapshot_json=json.dumps(snap4, ensure_ascii=False)))
s4.commit()
ok_flag, reason, _, _ = rt.daily_read_guard(s4, "post", D)
check(not ok_flag and "已生成" in reason, "同日盘后重复被拒：" + reason)
rt._now_cn = _real_now

print("== 约束 4：盘前回测底盘不足 ==")
s = fresh_db()
seed(s, D, n_samples=3)
ok_flag, reason, _, _ = rt.daily_read_guard(s, "pre", D)
check(not ok_flag and "底盘不足" in reason, "底盘不足被拒：" + reason)

print("== 正常生成（盘前）+ 约束 2：同段幂等 ==")
s = fresh_db()
seed(s, D)
ok_flag, reason, content, snap = rt.daily_read_guard(s, "pre", D)
check(ok_flag and content and "盘前" in content, "盘前通过约束并产出正文")
s.add(ConsensusRead(date=D, session="pre", horizon="both", content=content,
                    snapshot_json=json.dumps(snap, ensure_ascii=False)))
s.commit()
ok_flag2, reason2, _, _ = rt.daily_read_guard(s, "pre", D)
check(not ok_flag2 and "已生成" in reason2, "同日盘前重复被拒：" + reason2)

print("== 盘后与盘前解耦：有盘前在库也允许盘后核对 ==")
s7 = fresh_db()
seed(s7, D)
_, _, _, snap7 = rt.daily_read_guard(s7, "pre", D)
s7.add(ConsensusRead(date=D, session="pre", horizon="both", content="pre",
                     snapshot_json=json.dumps(snap7, ensure_ascii=False)))
calls7 = seed_verify(s7, D)
s7.commit()
rt._now_cn = lambda: _dt.datetime.strptime(D + " 16:00", "%Y-%m-%d %H:%M")
rt.fetch_hist, rt.fetch_fund_nav_recent = mock_fetch_hist(calls7)
ok_flag, reason, content7, _ = rt.daily_read_guard(s7, "post", D)
check(ok_flag and "盘后核对" in content7, "同日已有盘前仍可生成盘后核对：" + reason)
rt._now_cn = _real_now

print(f"\n通过 {ok} / 失败 {fail}")
raise SystemExit(1 if fail else 0)
