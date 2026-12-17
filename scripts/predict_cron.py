#!/usr/bin/env python3
"""每日自动预测（crontab 用）——为全部持仓项目刷新「系统建议」信号。

线上调度（服务器时区 UTC，北京时间 = UTC+8）：
    40 6 * * 1-5   北京 14:40（rt_review 14:10 行情落库、基金净值 13:30 之后）

背景：预测此前只能页面手动触发，最后一批停在 2026-10-23，导致圆桌页
「系统建议」列显示一个月前的旧信号，与 AI 席位共识（每日自动）错位。

做法：对每个持仓项目用其 MarketPrice 序列跑 run_strategy（纯本地计算，
不调外部接口、零 LLM 成本），落当日 Prediction。约束：
  1. 幂等——当日已有同项目预测则跳过；
  2. 行情停更保护——最新行情日期早于当日（非交易日/抓取失败）则跳过，
     严禁用旧行情出信号（海航控股 11-13 起停更就是反例）；
  3. 单项目失败不中断整体，逐项记日志。

用法：predict_cron.py [--db /path/to.db]
退出码：0 全部成功或有正常跳过 / 1 全体异常 / 2 参数或环境错误。
"""
import os
import sys
import argparse
from datetime import datetime, timedelta, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP_DIR = os.path.dirname(_HERE)
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

import heartbeat  # noqa: E402

DEFAULT_DB = "/opt/quant-web/quantweb.db"


def log(msg: str) -> None:
    ts = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts} 北京] {msg}", flush=True)


def _second_last_trading_day(today_s: str) -> str:
    """最近第二个交易日（含今天，用 rtreview 的 A 股交易日历）。

    例：今天 12-03（交易日）→ 返回 12-02；QDII 净值停在 12-02 也能通过。
    """
    from rtreview import is_cn_trading_day
    d = datetime.strptime(today_s, "%Y-%m-%d").date()
    hits = []
    for _ in range(30):  # 最多回看 30 天（覆盖春节长假），找不到返回空串=全跳过
        if is_cn_trading_day(d.strftime("%Y-%m-%d")):
            hits.append(d.strftime("%Y-%m-%d"))
            if len(hits) == 2:
                return hits[1]
        d -= timedelta(days=1)
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description="每日自动预测：刷新持仓项目系统建议信号")
    ap.add_argument("--db", default=os.environ.get("QUANTWEB_DB") or DEFAULT_DB,
                    help=f"库文件路径（默认 {DEFAULT_DB}）")
    args = ap.parse_args()
    if not os.path.exists(args.db):
        log(f"ERROR 数据库不存在: {args.db}")
        return 2
    os.environ["QUANTWEB_DB"] = os.path.abspath(args.db)

    from db import SessionLocal, Project, Prediction, MarketPrice, User
    from predictor import run_strategy

    db = SessionLocal()
    created, skipped_dup, skipped_stale, failed = 0, 0, 0, 0
    details = []
    try:
        u = db.query(User).filter(User.is_admin == 1).first()
        today = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")
        projects = (db.query(Project)
                    .filter(Project.owner_id == u.id, Project.position_shares > 0)
                    .order_by(Project.id).all())
        if not projects:
            log(f"跳过 {today}：无持仓项目")
            heartbeat.beat("predict_cron", "skip", "无持仓项目")
            return 0
        for p in projects:
            try:
                dup = (db.query(Prediction)
                       .filter(Prediction.project_id == p.id, Prediction.date == today)
                       .first())
                if dup:
                    skipped_dup += 1
                    continue
                prices = (db.query(MarketPrice)
                          .filter(MarketPrice.project_id == p.id)
                          .order_by(MarketPrice.date).all())
                recent = [(m.date, m.close) for m in prices if m.close]
                if not recent:
                    skipped_stale += 1
                    details.append(f"{p.name}:无行情")
                    continue
                # 行情新鲜度下限 = 最近第二个交易日（QDII 净值天然滞后一个交易日，
                # 收 13:30 的 cron 当天只能拿到昨日净值，用「昨日交易日」作底线；
                # 个股源失效（海航控股停在 11-13）会被这条挡住，严禁旧数据出信号。
                if recent[-1][0] < _second_last_trading_day(today):
                    skipped_stale += 1
                    details.append(f"{p.name}:行情停在{recent[-1][0]}")
                    continue
                # 有新数据才生成：最后预测日 ≥ 最新行情日说明没有新 K 线/净值进来，
                # 不重复出信号（QDII 因此隔日刷新一次，属正常节奏）。
                last_pred = (db.query(Prediction.date)
                             .filter(Prediction.project_id == p.id)
                             .order_by(Prediction.date.desc(), Prediction.id.desc())
                             .first())
                if last_pred and last_pred[0] >= recent[-1][0]:
                    skipped_stale += 1
                    details.append(f"{p.name}:无新数据(行情{recent[-1][0]})")
                    continue
                pred = run_strategy(p.strategy_type, p.strategy_config, recent)
                pr = Prediction(
                    project_id=p.id, date=today, signal=pred.get("signal", "HOLD"),
                    predicted_price=pred.get("predicted_price"),
                    predicted_low=pred.get("predicted_low"),
                    predicted_high=pred.get("predicted_high"),
                    confidence=pred.get("confidence", 0.5),
                    model=pred.get("model", p.strategy_type or "baseline"),
                    note=pred.get("note", "cron 自动生成"),
                )
                db.add(pr)
                db.commit()
                created += 1
                details.append(f"{p.name}:{pred.get('signal')}")
            except Exception as e:  # noqa: BLE001 单项目失败不拖垮整体
                db.rollback()
                failed += 1
                details.append(f"{p.name}:FAIL {type(e).__name__}")
        log(f"{today} 预测完成：新建 {created} / 当日已有 {skipped_dup} / "
            f"行情停更跳过 {skipped_stale} / 失败 {failed}｜{'；'.join(details)}")
        if created:
            heartbeat.beat("predict_cron", "ok", f"{today} 新建 {created} 条")
        elif failed == 0:
            heartbeat.beat("predict_cron", "skip",
                           f"{today} 无新建（已有 {skipped_dup} / 停更 {skipped_stale}）")
        else:
            heartbeat.beat("predict_cron", "fail", f"{today} 失败 {failed} 项")
        return 0 if failed == 0 else 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
