#!/usr/bin/env python3
"""盘前自动共识（crontab 用）——每天开盘前自动跑一次合并版圆桌。

线上调度（服务器时区 UTC，北京时间 = UTC+8，写 crontab 前务必换算）：
    50 0 * * 1-5    北京 08:50（9:00 盘前解读之前）

为什么放盘前只跑一次：
    - quickround_runs 按 date 唯一、重跑覆盖；盘后再跑是覆盖不是第二轮；
    - 共识数据当天存在，是为了让 9:00 的盘前解读通过「当日无观点」约束；
    - 资讯注入用近 72h 窗口，8:50 时库里最新为昨晚抓取批次，符合盘前决策语义。

幂等：当日已有**成功**结果（seats_json 非空且无 error）→ 跳过生成，不覆盖不重复烧钱；
失败过的（error 非空）→ 允许重跑修复。手动在页面重跑仍可覆盖（人工优先）。
生成成功或「已生成但未采纳」时自动**一键采纳**（写 roundtable_posts / rt_reviews /
论坛三表，幂等）——否则 9:00 盘前解读会被「当日无观点」约束拦住，链路断在中间。

退出码：0 成功或正常跳过 / 1 失败（LLM 或写库）/ 2 参数或环境错误。
"""
import os
import sys
import json
import argparse
from datetime import datetime, timedelta, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP_DIR = os.path.dirname(_HERE)
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

import heartbeat  # noqa: E402

DEFAULT_DB = "/opt/quant-web/quantweb.db"
TASK = "quickround_cron"


def log(msg: str) -> None:
    ts = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts} 北京] {msg}", flush=True)


def _cn_today() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")


def _auto_adopt(db, date_s: str) -> str:
    """自动采纳当日合并版结果到正式链路（与页面「一键采纳」同一函数，幂等）。

    返回结果描述；采纳失败只记日志不中断——观点已落 quickround_runs，
    用户可在页面手动采纳，明天还会再试。
    """
    from fastapi import HTTPException
    import app as appmod
    from db import User
    u = db.query(User).filter(User.is_admin == 1).first()
    try:
        r = appmod.quickround_adopt(body={"date": date_s}, u=u, db=db)
        return "已自动采纳（观点/判断/论坛三表已落库）"
    except HTTPException as e:
        return f"自动采纳被拒：{e.detail}"
    except Exception as e:
        return f"自动采纳失败：{type(e).__name__}: {e}"


def main() -> int:
    ap = argparse.ArgumentParser(description="盘前自动共识：合并版圆桌一次 LLM 调用")
    ap.add_argument("--db", default=os.environ.get("QUANTWEB_DB") or DEFAULT_DB,
                    help=f"库文件路径（默认 {DEFAULT_DB}）")
    ap.add_argument("--date", default="", help="北京日期 YYYY-MM-DD，缺省为当日")
    ap.add_argument("--dry-run", action="store_true",
                    help="只组简报不调 LLM（验证上下文注入是否正常）")
    args = ap.parse_args()

    if not os.path.exists(args.db):
        log(f"ERROR 数据库不存在: {args.db}")
        return 2
    date_s = args.date or _cn_today()
    os.environ["QUANTWEB_DB"] = os.path.abspath(args.db)

    # 延迟导入：db.py 建引擎时读 QUANTWEB_DB；app 导入链重，放参数解析之后
    from db import SessionLocal, QuickRoundRun, User
    import rtreview
    import app as appmod

    db = SessionLocal()
    try:
        # 约束 0：非交易日不跑（周末/节假日共识没有意义）
        if not args.dry_run and not rtreview.is_cn_trading_day(date_s):
            log(f"跳过 {date_s}：非 A 股交易日")
            heartbeat.beat(TASK, "skip", f"{date_s} 非交易日")
            return 0
        # 约束 1：当日已有成功结果 → 跳过生成（cron 不覆盖；失败过的允许重跑修复）
        run = db.query(QuickRoundRun).filter(QuickRoundRun.date == date_s).first()
        if run and run.seats_json and not run.error and not args.dry_run:
            if run.adopted_at:
                log(f"跳过 {date_s}：当日共识已生成且已采纳，不覆盖")
                heartbeat.beat(TASK, "skip", f"{date_s} 已生成已采纳，跳过")
                return 0
            # 已生成但未采纳（多半是用户页面上跑完没点采纳）→ 补采纳，保证链路闭环
            msg = _auto_adopt(db, date_s)
            log(f"当日共识已存在（{run.model}），跳过生成；{msg}")
            heartbeat.beat(TASK, "ok" if msg.startswith("已自动") else "fail", msg)
            return 0

        # 管理员视角组简报（持仓/资讯都按管理员账户取）
        u = db.query(User).filter(User.is_admin == 1).first()
        if not u:
            log("ERROR 没有管理员用户，无法组简报")
            heartbeat.beat(TASK, "fail", "无管理员用户")
            return 1
        brief, seats, items = appmod._quickround_brief(u, db, date_s)
        log(f"简报就绪：{len(seats)} 席位 / 注入资讯 {len(items or [])} 条 / 简报 {len(brief)} 字")

        if args.dry_run:
            print("---- 简报前 40 行（dry-run 预览）----")
            print("\n".join(brief.splitlines()[:40]))
            log(f"dry-run 结束，未调 LLM")
            return 0

        if not seats:
            log("ERROR 没有启用的席位")
            heartbeat.beat(TASK, "fail", "无启用席位")
            return 1

        provider = (seats[0].provider or "deepseek").strip()
        conf = appmod._get_llm_conf(db, provider)
        conf.update(appmod._llm_route(db, conf["base_url"]))
        if not conf.get("model"):
            conf["model"] = (appmod.PROVIDER_DEFAULTS.get(provider) or {}).get("model", "")
        if not conf.get("api_key"):
            log(f"ERROR 服务商「{provider}」未配置 API Key")
            heartbeat.beat(TASK, "fail", "LLM 未配置 Key")
            return 1

        stats, raw, error = {}, "", ""
        try:
            raw = appmod.chat_complete(
                conf["base_url"], conf["api_key"], conf["model"],
                [{"role": "system", "content": "你是投资圆桌的主持人，严格按用户给的 JSON 规格输出，不要多余文字。"},
                 {"role": "user", "content": brief + "\n\n" + appmod._QUICKROUND_SPEC}],
                timeout=180, max_tokens=7000, temperature=0.4, stats=stats,
                via_relay=conf.get("via_relay") or "", relay_key=conf.get("relay_key") or "",
                disable_thinking=bool(conf.get("disable_thinking")))
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
        rows = appmod._quickround_parse(raw) if not error else None
        if not rows and not error:
            error = "模型输出无法解析为席位 JSON（原文已保存）"

        if run is None:
            run = QuickRoundRun(date=date_s)
            db.add(run)
        run.provider = provider
        run.model = conf["model"]
        run.raw = raw[:20000]
        run.seats_json = json.dumps(rows, ensure_ascii=False) if rows else ""
        run.error = error[:1000]
        run.prompt_tokens = int(stats.get("prompt_tokens") or 0)
        run.completion_tokens = int(stats.get("completion_tokens") or 0)
        run.duration_ms = int(stats.get("duration_ms") or 0)
        run.via_relay = int(bool(conf.get("via_relay")))
        db.commit()
        db.refresh(run)

        if error:
            log(f"ERROR {date_s} 共识生成失败：{error}")
            heartbeat.beat(TASK, "fail", error)
            return 1
        adopt_msg = _auto_adopt(db, date_s)
        log(f"已生成 {date_s} 盘前共识：{len(rows)} 席位 / "
            f"tokens {run.prompt_tokens}+{run.completion_tokens} / {run.duration_ms}ms / "
            f"经中继 {bool(run.via_relay)}；{adopt_msg}")
        heartbeat.beat(TASK, "ok" if adopt_msg.startswith("已自动") else "fail",
                       f"{date_s} 共识已生成（{len(rows)} 席位）；{adopt_msg}")
        return 0
    except Exception as e:
        db.rollback()
        log(f"ERROR 异常：{type(e).__name__}: {e}")
        heartbeat.beat(TASK, "fail", str(e))
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
