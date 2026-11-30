"""圆桌观点复盘（G3，2026-10-17）——「建议 → 结果」的最后一环。

平台核心理念是「建议 → 反馈 → 再预测」的闭环：策略信号侧由 Feedback 回放完成，
资讯侧此前缺一环——席位每天引用资讯给出的判断，事后对不对无从回看。本模块补上：

    RoundtablePost（每日观点）──LLM 抽取──▶ RtReview（结构化判断记录）
                                                │ 机械比对（MarketPrice 真实行情）
                                                ▼
                                     席位命中率 / 趋势 / 引用资讯的信息量

设计纪律（不可妥协）：
- **LLM 只负责「文本 → 结构化」抽取，判定全部机械**（方向 × T+N 实际收益）。
  让模型事后自己判「对错」等于让它再编一个故事，违背「可解释、人在回路」。
- 基准日 = 观点日期起首个有行情的日子（观点收盘后发布，基于当日收盘）；
  T+N = 基准后第 N 个交易日。基金净值当晚/次日晚才入库（QDII 更慢），
  未到期或净值缺失一律 pending，由每日任务渐进补算，不做一次性判定。
- hold / observe 方向无法用收益判对错（「不动作」没有对错），一律 flat，
  与「无效波动」（|收益| < FLAT_BAND）一样不计入命中率分母。
"""

import json
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func

from db import (MarketPrice, NewsInjectLog, NewsItem, Project, RtReview,
                RoundtablePost, RoundtableSeat)
from newsai import norm_code

# ---------------- 常量 ----------------
FLAT_BAND = 0.5            # |收益| 小于此值判「无效波动」，不计命中率分母
HORIZON = 5                # 主判定窗（与策略外推 5 个交易日同尺度）
MIN_SAMPLE = 3             # 席位命中徽标的最小有效样本（防小样本误导）
REVIEW_DAYS = 20           # 统计窗口（交易日观点的近 N 天）
BACKFILL_DAYS = 14         # 首跑补批回溯天数
DIRECTIONS = ("up", "down", "hold", "observe")

# ---------------- 统计主口径 ----------------
# 原设计为 T+5（与策略外推 5 交易日同尺度，语义最严谨），但实测长期零有效样本：
#   T+5 需约 7 个自然日成熟；叠加观点日稀疏 + hold/observe 占比高（机械判定下
#   恒 flat 不计入分母），面板会长时间显示「样本不足」。
# 故面板主口径改 **T+1**（次日即有结果）；T+5 照常计算并保留，在样本明细里作为
# 「中期、待成熟」口径并列展示。要切回只需改这一个常量。
ACTIVE = "t1"


def _v(row, tag: str = ACTIVE):
    """取某行在指定口径下的判定值（verdict_t1 / verdict_t5）。"""
    return getattr(row, f"verdict_{tag}", None)


def _pending(v) -> bool:
    """该判定是否「未最终化」。

    ⚠️ 不能写成 `not v` —— 判定值是字符串 "pending"，它是 truthy。
    原 `sum(1 for r in rs if not r.verdict_t5)` 会把待定全部漏计，
    导致面板「待定」列恒为 0，掩盖了「一条都没判出来」的真实情况。
    """
    return v is None or v == "" or v == "pending"

EXTRACT_SYSTEM = ("你是严谨的数据整理员，只做结构化抽取，不做任何市场判断，"
                  "不补充观点里没有的信息。")

_EXTRACT_SPEC = """# 任务
把上面观点中「明确标的 + 明确方向」的判断抽取为 JSON 数组，每项格式：
{"code": "代码表中的代码", "name": "标的名称", "direction": "up|down|hold|observe",
 "basis_news_ids": [该判断依据的资讯条目编号，没有则空数组],
 "confidence": "高|中|低或空字符串"}

规则：
- direction 语义：up=看多（建议买入/加仓/持有偏多）；down=看空（建议减仓/回避）；
  hold=维持现状；observe=提及但未给方向
- 只抽取能在代码表中找到标的的判断；泛谈大盘/宏观、无具体标的的一律不抽取
- 观点里「依据资讯 7」「（资讯7）」这类表述，数字就是条目编号；逐条判断都要
  检查该标的相关段落里有没有这类引用，有就填进 basis_news_ids
- 没有任何可抽取判断时输出 []
- 只输出 JSON 数组本身，不要解释、不要围栏"""


# ---------------- 工具 ----------------
def _cn_today() -> str:
    """北京日期（与 RoundtablePost.date 同口径）。"""
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


def _days_ago(days: int) -> str:
    return (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=days)).strftime("%Y-%m-%d")


def _window_start(db, days: int = REVIEW_DAYS) -> str:
    """统计窗口起点 = min(今天 - N 天, 最新记录日)。

    为什么不能只用「今天 - N 天」（2026-11-30 实测事故）：
        圆桌 11-05 后停更，20 天窗口的起点一路滑到 11-10，把仅有的 97 条
        记录整批甩到窗口外 —— 面板「席位命中率/趋势/样本」全空，显示
        「暂无复盘记录」，管理员于是反复点「生成复盘」，每次都真烧 8 次
        LLM 却毫无变化（数据本就是幂等重写）。
    退到最新记录日，宁可显示一批旧数据，也不能让面板空着骗人；
    「数据有多旧」由前端按 meta.latest_date 显式标注。
    """
    start = _days_ago(days)
    latest = db.query(func.max(RtReview.date)).scalar()
    return min(start, latest) if latest else start


def latest_review_date(db) -> str:
    """全表最新的观点日（不受统计窗口限制），供面板标注「数据有多旧」。"""
    return db.query(func.max(RtReview.date)).scalar() or ""


def _extract_array(text: str):
    """从模型输出抠出 JSON 数组（容忍 ```json 围栏 / 前后废话 / 包在对象里）。"""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S).strip()
    for cand in (t,):
        try:
            v = json.loads(cand)
            if isinstance(v, list):
                return v
            if isinstance(v, dict):
                for k in ("calls", "items", "results", "data"):
                    if isinstance(v.get(k), list):
                        return v[k]
        except Exception:
            pass
    i, j = t.find("["), t.rfind("]")
    if i >= 0 and j > i:
        try:
            v = json.loads(t[i:j + 1])
            if isinstance(v, list):
                return v
        except Exception:
            return None
    return None


def verdict_of(direction: str, ret) -> str:
    """方向 × 收益 → 判定。ret=None（未到期/净值缺失）→ pending。"""
    if ret is None:
        return "pending"
    if abs(ret) < FLAT_BAND:
        return "flat"
    if direction == "up":
        return "hit" if ret > 0 else "miss"
    if direction == "down":
        return "hit" if ret < 0 else "miss"
    return "flat"          # hold / observe 无法用收益判对错


def _injected_news(db, date_s: str) -> dict:
    """当日注入提示词的资讯：{pos: NewsItem}。pos = 提示词里「资讯 N」的 N。

    只对 auto 帖有意义（manual 帖是用户从外部 AI 复制的，「资讯 N」属于
    另一套编号体系，强行关联会张冠李戴）。
    """
    rows = (db.query(NewsInjectLog).filter(NewsInjectLog.date == date_s)
            .order_by(NewsInjectLog.pos, NewsInjectLog.item_id).all())
    out = {}
    for i, r in enumerate(rows, 1):
        it = db.get(NewsItem, r.item_id)
        if it:
            out[r.pos or i] = it
    return out


def _project_by_code(db, code: str):
    """归一化代码 → Project（同代码多项目取 id 最小，防御重复建档）。"""
    c = norm_code(code)
    if not c:
        return None
    for p in db.query(Project).order_by(Project.id).all():
        if norm_code(p.code) == c:
            return p
    return None


def _price_series(db, project_id: int, from_date: str) -> list:
    """该标的 from_date 起（含）的 [(date, close)]，按日期升序。"""
    rows = (db.query(MarketPrice)
            .filter(MarketPrice.project_id == project_id,
                    MarketPrice.date >= from_date)
            .order_by(MarketPrice.date).all())
    return [(r.date, r.close) for r in rows if r.close]


def compute_returns(db, code: str, date_s: str):
    """(ret_t1, ret_t5)：基准 = date_s 起首个有行情日；T+N = 基准后第 N 个交易日。

    行情不足（未到期）或该标的无项目档案 → (None, None)（调用方记 pending）。
    """
    p = _project_by_code(db, code)
    if not p:
        return None, None
    series = _price_series(db, p.id, date_s)
    if not series:
        return None, None
    base_date, base = series[0]
    out = []
    for n in (1, HORIZON):
        if len(series) > n:
            out.append(round((series[n][1] / base - 1) * 100, 2))
        else:
            out.append(None)              # 未到期
    return out[0], out[1]


# ---------------- 1) LLM 抽取 ----------------
def extract_calls(db, conf: dict, date_s: str, log=print) -> dict:
    """把某日全部观点抽取成结构化判断并 upsert 进 RtReview。

    返回 {posts, calls, skipped}。已存在的 (date, seat, code) 只更新
    方向/依据/置信度，**不清收益与判定**（那是 review_date 的职责）。
    """
    posts = (db.query(RoundtablePost).filter(RoundtablePost.date == date_s)
             .order_by(RoundtablePost.seat_id).all())
    if not posts:
        return {"posts": 0, "calls": 0, "skipped": []}
    code_lines = [f"- {p.name} → {p.code}" for p in db.query(Project).order_by(Project.id).all()]
    if not code_lines:
        log("无项目档案，无法做名称→代码映射，跳过抽取")
        return {"posts": len(posts), "calls": 0, "skipped": ["no-projects"]}

    from llm import chat_complete
    # 当日注入的资讯（pos→条目）：只有 auto 帖需要——manual 帖是用户从外部
    # AI 复制的，「资讯 N」属于另一套编号体系，强行关联会张冠李戴，恒不溯源。
    news_map = _injected_news(db, date_s)
    n_calls, skipped = 0, []
    for post in posts:
        seat = db.get(RoundtableSeat, post.seat_id)
        seat_name = (seat.name if seat else "") or f"席位{post.seat_id}"
        prompt = (f"# {seat_name} 的每日观点（{date_s}）\n{post.content or ''}\n\n"
                  f"# 可识别的标的（名称 → 代码）\n" + "\n".join(code_lines)
                  + f"\n\n{_EXTRACT_SPEC}")
        try:
            text = chat_complete(
                conf["base_url"], conf["api_key"], conf["model"],
                [{"role": "system", "content": EXTRACT_SYSTEM},
                 {"role": "user", "content": prompt}],
                timeout=120, max_tokens=1500, temperature=0.1,
                via_relay=conf.get("via_relay") or "",
                relay_key=conf.get("relay_key") or "",
                disable_thinking=bool(conf.get("disable_thinking")))
        except Exception as e:
            log(f"  抽取失败（{seat_name}）：{type(e).__name__}: {e}")
            skipped.append(seat_name)
            continue
        calls = _extract_array(text) or []
        # basis 溯源（仅 auto 帖）：观点全文的「资讯 N」是提示词序号，经 pos 映射
        # 成真实条目 id。逐判断粒度太细（观点级引用常常支撑的是整体判断而非某个
        # 标的），故 LLM 给了判断级依据就映射着用，没给就挂本帖观点级引用集合；
        # manual 帖的编号体系不同，一律不溯源（如实：依据不可追溯）。
        post_refs = []
        if post.source == "auto" and news_map:
            seen = set()
            for n in re.findall(r"资讯\s*#?\s*(\d+)", post.content or ""):
                it = news_map.get(int(n))
                if it and it.id not in seen:
                    seen.add(it.id)
                    post_refs.append(it.id)
        for c in calls:
            if not isinstance(c, dict):
                continue
            code = norm_code(str(c.get("code") or ""))
            if not code:
                continue
            direction = str(c.get("direction") or "").strip().lower()
            if direction not in DIRECTIONS:
                direction = "observe"
            basis = c.get("basis_news_ids") or []
            if not isinstance(basis, list):
                basis = [basis]
            basis_ids = ""
            if post.source == "auto" and news_map:
                llm_ids = []
                seen = set()
                for x in basis:
                    if not str(x).strip().isdigit():
                        continue
                    it = news_map.get(int(x))
                    if it and it.id not in seen:
                        seen.add(it.id)
                        llm_ids.append(it.id)
                basis_ids = ",".join(str(x) for x in (llm_ids or post_refs))
            name = str(c.get("name") or "")[:64]
            conf_s = str(c.get("confidence") or "").strip()[:16]
            row = (db.query(RtReview)
                   .filter(RtReview.date == date_s, RtReview.seat_id == post.seat_id,
                           RtReview.code == code).first())
            if row:
                row.direction, row.name = direction, name or row.name
                row.basis_news_ids, row.confidence = basis_ids, conf_s
            else:
                db.add(RtReview(date=date_s, seat_id=post.seat_id, code=code,
                                name=name, direction=direction,
                                basis_news_ids=basis_ids, confidence=conf_s))
            n_calls += 1
        db.commit()
        log(f"  {seat_name}: 抽取 {len(calls)} 条判断")
    return {"posts": len(posts), "calls": n_calls, "skipped": skipped}


def adopt_structured(db, date_s: str, seats: list, log=None) -> dict:
    """合并版圆桌「一键采纳」：把一次调用产出的结构化 judgments 直接写进 RtReview。

    与 `review_day` 的本质差别：
    - review_day 是「文本 → LLM 抽取 → 结构化」，8 席位各调一次 LLM；
    - 这里 judgments 已经是结构化（code/direction/basis/confidence），零 LLM 调用。
    资讯溯源口径与 auto 帖一致：basis 里的「资讯 N」按当日 NewsInjectLog 的 pos 映射成条目 id。
    写入按 (date, seat_id, code) upsert；随后机械判定由 `review_date` 完成（本函数不碰判定）。
    """
    news_map = _injected_news(db, date_s)
    n, skipped = 0, []
    for s in seats:
        if not isinstance(s, dict):
            continue
        try:
            seat_id = int(s.get("seat_id"))
        except (TypeError, ValueError):
            skipped.append(str(s.get("name") or "?"))
            continue
        for j in (s.get("judgments") or []):
            if not isinstance(j, dict):
                continue
            code = norm_code(str(j.get("code") or ""))
            if not code:
                continue
            direction = str(j.get("direction") or "").strip().lower()
            if direction not in DIRECTIONS:
                direction = "observe"
            # basis 可能是「资讯 2」或「纯技术面判断」，只取数字编号做溯源
            ids, seen = [], set()
            for num in re.findall(r"资讯\s*#?\s*(\d+)", str(j.get("basis") or "")):
                it = news_map.get(int(num))
                if it and it.id not in seen:
                    seen.add(it.id)
                    ids.append(it.id)
            basis_ids = ",".join(str(x) for x in ids)
            name = str(j.get("name") or "")[:64]
            conf_s = str(j.get("confidence") or "").strip()[:16]
            row = (db.query(RtReview)
                   .filter(RtReview.date == date_s, RtReview.seat_id == seat_id,
                           RtReview.code == code).first())
            if row:
                row.direction, row.name = direction, name or row.name
                row.basis_news_ids, row.confidence = basis_ids, conf_s
            else:
                db.add(RtReview(date=date_s, seat_id=seat_id, code=code,
                                name=name, direction=direction,
                                basis_news_ids=basis_ids, confidence=conf_s))
            n += 1
    db.commit()
    if log:
        log(f"  {date_s}: 结构化采纳 {n} 条判断，跳过 {len(skipped)} 席")
    return {"judgments": n, "skipped": skipped}


# ---------------- 2) 机械判定 ----------------
def review_date(db, date_s: str, log=None) -> int:
    """对某观点日的全部记录重算收益与判定（幂等，可反复跑）。返回记录数。"""
    rows = db.query(RtReview).filter(RtReview.date == date_s).all()
    for r in rows:
        r.ret_t1, r.ret_t5 = compute_returns(db, r.code, date_s)
        r.verdict_t1 = verdict_of(r.direction, r.ret_t1)
        r.verdict_t5 = verdict_of(r.direction, r.ret_t5)
    if rows:
        db.commit()
    if log and rows:
        eff = [r for r in rows if r.verdict_t5 in ("hit", "miss")]
        log(f"  {date_s}: {len(rows)} 条判断，有效样本 {len(eff)}"
            f"（兑现 {sum(1 for r in eff if r.verdict_t5 == 'hit')}）")
    return len(rows)


def run_review(db, conf: dict, date_s: str, log=print) -> dict:
    """抽一天 + 判一天。"""
    ex = extract_calls(db, conf, date_s, log=log)
    n = review_date(db, date_s, log=log)
    return {"date": date_s, "posts": ex["posts"], "calls": ex["calls"],
            "records": n, "skipped": ex["skipped"]}


def backfill(db, conf: dict, days: int = BACKFILL_DAYS, log=print) -> dict:
    """补批：逐日抽取代观点（缺哪抽哪），再对近 HORIZON 日未满窗记录补算。

    已抽过的日期重跑会再送一次 LLM（upsert 幂等）——补批是一次性动作，
    日常 cron 只跑昨天 + 近窗补算，不重抽历史。
    """
    today = _cn_today()
    dates = []
    for i in range(days, 0, -1):
        d = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=i)).strftime("%Y-%m-%d")
        dates.append(d)
    total = {"dates": 0, "posts": 0, "calls": 0}
    for d in dates:
        has = db.query(RtReview).filter(RtReview.date == d).count()
        posts = db.query(RoundtablePost).filter(RoundtablePost.date == d).count()
        if posts and not has:
            r = run_review(db, conf, d, log=log)
            total["dates"] += 1
            total["posts"] += r["posts"]
            total["calls"] += r["calls"]
    # 未最终化记录的补算（T+5 到期后判定才最终化，渐进式）
    review_pending(db, log=log)
    return total


def review_pending(db, days: int = 0, log=None) -> int:
    """重算所有「未最终化」的记录（不调 LLM，纯机械，幂等）。返回重算记录数。

    为什么要有这个函数（修复 pending 死锁）：
        旧逻辑只补算「近 HORIZON+1 个自然日」，而 T+5 判定需要基准日后第 5 个
        **交易日** ≈ 7 个自然日。6 < 7 ⇒ 记录会在数据刚够之前就滑出补算窗口，
        此后再也不会被补算，永久停在 pending。实测全表 has_ret5=0 即由此而来。
        这里反过来做：以「记录本身仍未最终化」为准去重算，而不是猜日期窗口。

    days=0 表示不限窗口（默认，幂等且代价很小：只是按日期逐个 review_date）。
    """
    q = db.query(RtReview)
    if days and days > 0:
        q = q.filter(RtReview.date >= _days_ago(days))
    # ⚠️ 两个口径都必须扫：只扫主口径（T+1）会漏掉「T+1 已定、T+5 仍 pending」
    #    的记录，导致中期口径永远停在 pending。
    tags = ("t1", "t5")
    dates = sorted({r.date for r in q.all()
                    if any(_pending(_v(r, t)) for t in tags)})
    n = 0
    for d in dates:
        n += review_date(db, d, log=log)
    if log and dates:
        log(f"  补算未最终化记录：{len(dates)} 个日期 / {n} 条"
            f"（{'、'.join(dates)}）")
    return n


def daily(db, conf: dict, log=print) -> dict:
    """每日 cron 入口：复盘昨日观点 + 补算所有未最终化记录。"""
    yesterday = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=1)).strftime("%Y-%m-%d")
    r = run_review(db, conf, yesterday, log=log)
    # ⚠️ 不能只补算「近 HORIZON+1 个自然日」——那比 T+5 成熟所需的时间还短，
    #    记录会永久停在 pending。改为按「是否仍未最终化」补算。
    fixed = review_pending(db, log=log)
    return {"reviewed": r, "refreshed": fixed}


# ---------------- 3) 统计（消费方：面板 / 徽标） ----------------
# 置信度 → 权重：模型自述的把握程度，用于对方向票加权（避免「高确信看多」被当成「随口一提」）
_CONF_WEIGHT = {"高": 1.0, "中": 0.6, "低": 0.3}


def _conf_w(conf) -> float:
    return _CONF_WEIGHT.get(str(conf or "").strip(), 0.6)   # 空/未知按中等


def _seat_rate_weights(db) -> dict:
    """席位命中率 → 权重系数 {seat_id: rate/100}；样本不足(<MIN_SAMPLE)或无命中率一律 1.0。

    口径与 seat_stats 一致（主口径 ACTIVE、近 REVIEW_DAYS 天、有效样本=hit+miss）。
    """
    out = {}
    for s in seat_stats(db):
        out[s["seat_id"]] = (s["rate"] / 100.0) if (s["min_ok"] and s["rate"] is not None) else 1.0
    return out


def _net_score(rs, rate_w: dict) -> dict:
    """把一组同标的判断汇总成净方向分（-100~+100）。

    score = Σ(看多权重) − Σ(看空权重)，权重 = 置信度 × 席位命中率；观望不计入分子，
    但计入分母（总权重），于是「只有低置信看多」得小分，「全员高确信看多」接近满分。
    """
    up_w = down_w = total_w = 0.0
    for r in rs:
        w = _conf_w(getattr(r, "confidence", None)) * rate_w.get(r.seat_id, 1.0)
        total_w += w
        if r.direction == "up":
            up_w += w
        elif r.direction == "down":
            down_w += w
    score = round((up_w - down_w) / total_w * 100) if total_w > 0 else 0
    return {"score": score, "up_w": round(up_w, 2), "down_w": round(down_w, 2)}


def consensus_by_code(db) -> dict:
    """按标的聚合各席位的方向共识（主事提示词与圆桌持仓总览**共用同一份数**）。

    返回 {归一化code: {date, name, up, down, hold, total, verdict, divs}}。

    ⚠️ 只统计「最近一个有数据的观点日」，**不是多日累计**——单日口径才对应
    「各席位当下怎么看」；跨日叠加会把陈旧观点混进当前共识。

    ⚠️ key 是 `newsai.norm_code()` 归一化后的代码，调用方（持仓表 / 提示词）
    **必须同样过 norm_code 再查**。实测线上 13 个标的里就有 1 个格式不一致：
    持仓表 `600221.SH` vs 复盘表 `600221`，不过归一化会让该标的静默丢失。

    direction 语义：up=看多 / down=看空 / hold=维持 / observe=提及未给方向。
    面板口径把 hold 与 observe 合并展示为「观望」（两者都不构成方向性动作）。
    """
    rows = db.query(RtReview).order_by(RtReview.date.desc()).all()
    if not rows:
        return {}
    latest = rows[0].date
    day = [r for r in rows if r.date == latest]
    seats = {s.id: (s.name or "") for s in db.query(RoundtableSeat).all()}
    rate_w = _seat_rate_weights(db)
    by_code = {}
    for r in day:
        by_code.setdefault(r.code, []).append(r)
    out = {}
    for code, rs in by_code.items():
        net = _net_score(rs, rate_w)
        ups = sum(1 for r in rs if r.direction == "up")
        downs = sum(1 for r in rs if r.direction == "down")
        holds = sum(1 for r in rs if r.direction in ("hold", "observe"))
        if ups > downs:
            verdict = "看多"
        elif downs > ups:
            verdict = "看空"
        elif ups or downs:
            verdict = "分歧"
        else:
            verdict = "全观望"
        # 分歧方席位名（原实现取 r.name，那是**标的**名不是席位名，
        # 拼出来的「分歧：XX 持相反看法」是同一只票名重复，语义错）。
        opposite = "down" if ups >= downs else "up"
        divs = [seats.get(r.seat_id, "") for r in rs
                if r.direction == opposite and seats.get(r.seat_id, "")]
        out[norm_code(code)] = {
            "date": latest, "name": rs[0].name or code,
            "up": ups, "down": downs, "hold": holds,
            "total": len(rs), "verdict": verdict, "divs": divs[:3],
            "score": net["score"], "up_w": net["up_w"], "down_w": net["down_w"],
        }
    return out


def seat_stats(db, days: int = REVIEW_DAYS) -> list:
    """各席位命中率（主口径 ACTIVE，有效样本 = hit+miss）。"""
    start = _window_start(db, days)
    seats = {s.id: (s.name or "") for s in db.query(RoundtableSeat).all()}
    rows = db.query(RtReview).filter(RtReview.date >= start).all()
    out = []
    for sid, name in seats.items():
        rs = [r for r in rows if r.seat_id == sid]
        eff = [r for r in rs if _v(r) in ("hit", "miss")]
        hit = sum(1 for r in eff if _v(r) == "hit")
        out.append({
            "seat_id": sid, "name": name,
            "hit": hit, "miss": len(eff) - hit,
            "rate": round(hit / len(eff) * 100) if eff else None,
            "pending": sum(1 for r in rs if _pending(_v(r))),
            "flat": sum(1 for r in rs if _v(r) == "flat"),
            "total": len(rs), "min_ok": len(eff) >= MIN_SAMPLE,
        })
    return sorted(out, key=lambda x: (x["rate"] is None, -(x["rate"] or 0)))


def trend_stats(db, days: int = REVIEW_DAYS) -> list:
    """按观点日期的整体命中率趋势：[{date, hit, miss, rate, n}]。"""
    start = _window_start(db, days)
    rows = db.query(RtReview).filter(RtReview.date >= start).all()
    by = {}
    for r in rows:
        v = _v(r)
        if v not in ("hit", "miss"):
            continue
        a = by.setdefault(r.date, {"date": r.date, "hit": 0, "miss": 0})
        a["hit" if v == "hit" else "miss"] += 1
    out = []
    for d in sorted(by):
        a = by[d]
        n = a["hit"] + a["miss"]
        out.append({"date": d, "hit": a["hit"], "miss": a["miss"],
                    "n": n, "rate": round(a["hit"] / n * 100)})
    return out


def news_hit_stats(db, days: int = REVIEW_DAYS) -> list:
    """引用资讯的信息量：按 basis_news_ids 聚合各条目被引用后的判断兑现情况。"""
    start = _window_start(db, days)
    rows = db.query(RtReview).filter(RtReview.date >= start).all()
    agg = {}
    for r in rows:
        v = _v(r)
        for iid in [x for x in (r.basis_news_ids or "").split(",") if x.strip().isdigit()]:
            a = agg.setdefault(int(iid), {"cited": 0, "hit": 0, "miss": 0})
            a["cited"] += 1
            if v == "hit":
                a["hit"] += 1
            elif v == "miss":
                a["miss"] += 1
    titles = {}
    if agg:
        for it in db.query(NewsItem).filter(NewsItem.id.in_(list(agg))).all():
            titles[it.id] = (it.title or "")[:60]
    out = []
    for iid, a in agg.items():
        eff = a["hit"] + a["miss"]
        out.append({"item_id": iid, "title": titles.get(iid, f"条目 {iid}"),
                    "cited": a["cited"], "hit": a["hit"], "miss": a["miss"],
                    "rate": round(a["hit"] / eff * 100) if eff else None})
    return sorted(out, key=lambda x: (-x["cited"], x["item_id"]))


def samples(db, days: int = REVIEW_DAYS, limit: int = 30) -> list:
    """样本明细（面板表格用）：含席位名与依据资讯标题。"""
    start = _window_start(db, days)
    rows = (db.query(RtReview).filter(RtReview.date >= start)
            .order_by(RtReview.date.desc(), RtReview.id.desc()).all())
    # 未最终化的排后面，否则最新一批（当天/昨天，行情未到齐）会占满前 limit 条，
    # 明细满屏「—」看着像没内容。已判定的内部：双口径齐全（T+5 也已回填）的最优先。
    rows.sort(key=lambda r: (not _pending(_v(r, "t5")), not _pending(_v(r, "t1")),
                             r.date, r.id), reverse=True)
    rows = rows[:limit]
    seats = {s.id: (s.name or "") for s in db.query(RoundtableSeat).all()}
    news_ids = {int(x) for r in rows for x in (r.basis_news_ids or "").split(",")
                if x.strip().isdigit()}
    titles = {}
    if news_ids:
        for it in db.query(NewsItem).filter(NewsItem.id.in_(list(news_ids))).all():
            titles[it.id] = (it.title or "")[:50]
    out = []
    for r in rows:
        basis = [titles.get(int(x), f"#{x}") for x in (r.basis_news_ids or "").split(",")
                 if x.strip().isdigit()]
        out.append({
            "id": r.id, "date": r.date, "seat": seats.get(r.seat_id, ""),
            "code": r.code, "name": r.name, "direction": r.direction,
            "confidence": r.confidence, "basis": basis,
            "ret_t1": r.ret_t1, "ret_t5": r.ret_t5,
            "verdict_t1": r.verdict_t1, "verdict_t5": r.verdict_t5,
            "active_verdict": _v(r),
        })
    return out


# ---------------- 4) 共识回测：净方向分 vs 实际市场收益 ----------------
def consensus_backtest(db, days: int = 0, horizon: str = "t1") -> dict:
    """把历史「净方向分」与「实际收益」对账，量化共识的系统性偏差。

    与 verdict（方向对不对）的差别：verdict 只看符号，这里看**幅度**——
    共识认为「强烈看多(+90)」却只涨 0.3%，和「轻微看多(+20)」涨 0.3%，
    verdict 都算 hit，但前者是高估、后者是准确。偏差值要抓的就是这种差别。

    口径：
    - 净方向分：每个 (观点日, 标的) 用当日全部席位判断按置信×命中率加权聚合，
      同 `consensus_by_code` 的 _net_score（-100~+100）。
    - 满幅锚点 ANCHOR = 窗口内 |ret| 的 P90（数据驱动，不用拍脑袋的固定百分比）：
      score=+100 → 预期收益 = +ANCHOR%；这样「满分共识」对应市场典型的大涨大跌。
    - 偏差 = 实际收益 − 预期收益。正=市场比共识更强（共识偏保守/踏空），
      负=共识过于乐观（追高风险）。
    - 方向一致：score>0 且 ret>FLAT_BAND，或 score<0 且 ret<-FLAT_BAND；观望/falt 不计入分母。
    - 系统性偏向 = 全部样本净分均值（长期 >0 说明这套共识结构性偏多）。

    返回 {anchor, n, summary, by_code:[{code,name,n,avg_score,avg_expected,avg_actual,
          avg_dev,hit_rate},...]}。按标的聚合，便于逐只查看偏差。
    """
    tag = horizon if horizon in ("t1", "t5") else "t1"
    ret_field = f"ret_{tag}"
    # ⚠️ 窗口必须锚定「有成熟收益的最新日」，不能用全表最新日：
    # 12-01 的 24 条判断还是 pending，若锚定它，20 天窗口起点滑到 11-11，
    # 会把 10-17~11-05 的成熟样本整批挡在窗外 → 回测全空（与复盘面板同款坑）。
    latest_mature = (db.query(func.max(RtReview.date))
                     .filter(getattr(RtReview, ret_field).isnot(None)).scalar())
    # days<=0 = 全量成熟样本（回测是历史校准，默认看全部，不套复盘面板的 20 天窗口）。
    # 成熟观点日往往稀疏且跨度大（线上 7 个成熟日跨 10-14~11-05），套 20 天会只剩 1 天。
    if days and days > 0:
        start = min(_days_ago(days), latest_mature) if latest_mature else _days_ago(days)
        rows = (db.query(RtReview)
                .filter(RtReview.date >= start)
                .filter(getattr(RtReview, ret_field).isnot(None)).all())
    else:
        rows = (db.query(RtReview)
                .filter(getattr(RtReview, ret_field).isnot(None)).all())
    if not rows:
        return {"anchor": None, "n": 0, "horizon": tag, "dates": 0,
                "summary": {}, "by_code": [], "latest": latest_mature}

    rets = sorted(abs(float(getattr(r, ret_field))) for r in rows)
    p90 = rets[min(len(rets) - 1, int(len(rets) * 0.9))]
    anchor = p90 if p90 > 0 else 1.0

    rate_w = _seat_rate_weights(db)
    groups = {}
    for r in rows:
        groups.setdefault((r.date, r.code), []).append(r)

    samples = []
    for (date, code), rs in groups.items():
        net = _net_score(rs, rate_w)
        score = net["score"]
        actual = float(getattr(rs[0], ret_field))
        expected = score / 100.0 * anchor
        dev = actual - expected
        # 方向一致性：只看有明确方向的（|score|>=10 且 |actual|>=FLAT_BAND）
        directional = None
        if abs(score) >= 10 and abs(actual) >= FLAT_BAND:
            directional = (score > 0 and actual > 0) or (score < 0 and actual < 0)
        samples.append({"date": date, "code": code, "name": rs[0].name or "",
                        "score": score, "expected": round(expected, 2),
                        "actual": round(actual, 2), "dev": round(dev, 2),
                        "directional": directional})

    by_code = {}
    for s in samples:
        b = by_code.setdefault(s["code"], {"code": s["code"], "name": s["name"],
                                           "n": 0, "score": 0.0, "expected": 0.0,
                                           "actual": 0.0, "dev": 0.0, "dir_n": 0, "dir_hit": 0})
        b["n"] += 1
        b["score"] += s["score"]
        b["expected"] += s["expected"]
        b["actual"] += s["actual"]
        b["dev"] += s["dev"]
        if s["directional"] is not None:
            b["dir_n"] += 1
            b["dir_hit"] += 1 if s["directional"] else 0

    out_codes = []
    for b in by_code.values():
        n = b["n"]
        out_codes.append({
            "code": b["code"], "name": b["name"], "n": n,
            "avg_score": round(b["score"] / n, 1),
            "avg_expected": round(b["expected"] / n, 2),
            "avg_actual": round(b["actual"] / n, 2),
            "avg_dev": round(b["dev"] / n, 2),
            "hit_rate": round(b["dir_hit"] / b["dir_n"] * 100) if b["dir_n"] else None,
            "dir_n": b["dir_n"],
        })
    out_codes.sort(key=lambda x: (x["avg_dev"]))   # 偏差最负（最乐观）的排前

    devs = [s["dev"] for s in samples]
    scores = [s["score"] for s in samples]
    dirs = [s["directional"] for s in samples if s["directional"] is not None]
    summary = {
        "n": len(samples),
        "codes": len(by_code),
        "anchor": round(anchor, 2),
        "avg_score": round(sum(scores) / len(scores), 1),
        "avg_dev": round(sum(devs) / len(devs), 2),
        "mae_dev": round(sum(abs(x) for x in devs) / len(devs), 2),
        "dir_hit_rate": round(sum(1 for x in dirs if x) / len(dirs) * 100) if dirs else None,
        "dir_n": len(dirs),
    }
    return {"anchor": round(anchor, 2), "n": len(samples), "horizon": tag,
            "summary": summary, "by_code": out_codes,
            "latest": latest_mature, "dates": len(set(s["date"] for s in samples))}


# ---------------- 5) 回测解读：纯程序生成（零 LLM） ----------------
def interpret_backtest(bt: dict) -> str:
    """把 consensus_backtest 的结果写成中文 Markdown 解读。

    全部结论由数据算出来，不调用 LLM —— 可重复生成、零 token 成本。
    输出结构：数据底盘 → 三点结论 → 极值标的 → 局限。
    """
    s = bt.get("summary") or {}
    codes = bt.get("by_code") or []
    n = bt.get("n") or 0
    anchor = bt.get("anchor")
    if not n:
        return ("## 共识回测解读\n\n"
                "暂无成熟样本（需要已到期的观点日与真实行情），无法生成解读。\n")

    horizon = bt.get("horizon", "t1")
    hname = "T+1" if horizon == "t1" else "T+5"
    sign = lambda v: ("+" if v > 0 else "") + str(v)
    lines = [
        "## 共识回测解读",
        "",
        f"**数据底盘**：{n} 个「标的×日」样本，{len(codes)} 只标的，"
        f"{bt.get('dates', '—')} 个观点日；数据截至 {bt.get('latest') or '—'}。"
        f"满幅锚点 {anchor}%（历史 |{hname} 收益| 的 P90，净分 +100 对应预期涨一个锚点）。",
        "",
        "### 核心结论",
        "",
    ]

    # ① 方向判断有没有 alpha
    hit = s.get("dir_hit_rate")
    dn = s.get("dir_n") or 0
    if hit is None or dn < 10:
        j1 = f"明确方向样本仅 {dn} 条，不足以判断方向能力，暂不下结论。"
    elif hit >= 60:
        j1 = f"方向一致率 **{hit}%**（{dn} 条明确方向样本）——高于抛硬币，这套共识的方向判断有优势。"
    elif hit >= 45:
        j1 = f"方向一致率 **{hit}%**（{dn} 条明确方向样本）——基本抛硬币水平，方向判断本身没有 alpha。"
    else:
        j1 = f"方向一致率 **{hit}%**（{dn} 条明确方向样本）——低于抛硬币，方向判断呈系统性反向。"
    lines += [f"1. **方向**：{j1}", ""]

    # ② 幅度校准
    dev = s.get("avg_dev") or 0
    mae = s.get("mae_dev")
    if dev < -0.3:
        j2 = (f"平均偏差 **{sign(dev)}%**、MAE {mae}%——共识系统性偏乐观："
              "即便看空也跌得不够狠，追高风险更大。")
    elif dev > 0.3:
        j2 = (f"平均偏差 **{sign(dev)}%**、MAE {mae}%——共识系统性偏保守："
              "市场实际强于预期，存在踏空。")
    else:
        j2 = f"平均偏差 **{sign(dev)}%**、MAE {mae}%——幅度校准尚可，没有明显系统性偏向。"
    lines += [f"2. **幅度**：{j2}", ""]

    # ③ 净分与偏差的相关性（横截面）
    r = rho = None
    m = len(codes)
    if m >= 5:
        xs = [c["avg_score"] for c in codes]
        ys = [c["avg_dev"] for c in codes]
        mx, my = sum(xs) / m, sum(ys) / m
        cov = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
        vx = sum((a - mx) ** 2 for a in xs) ** 0.5
        vy = sum((b - my) ** 2 for b in ys) ** 0.5
        if vx > 0 and vy > 0:
            r = cov / (vx * vy)
        rx = sorted(range(m), key=lambda i: xs[i])
        ry = sorted(range(m), key=lambda i: ys[i])
        rk = [0] * m
        rk2 = [0] * m
        for rank, idx in enumerate(rx):
            rk[idx] = rank
        for rank, idx in enumerate(ry):
            rk2[idx] = rank
        d2 = sum((a - b) ** 2 for a, b in zip(rk, rk2))
        rho = 1 - 6 * d2 / (m * (m * m - 1)) if m > 1 else None
    if r is None:
        j3 = f"标的数仅 {m} 只，样本不足，不计算相关性。"
    elif r <= -0.5:
        j3 = (f"净方向分与实际偏差呈**显著负相关**（Pearson **r = {r:.3f}**，"
              f"Spearman ρ = {rho:.3f}，n={m}）——共识越极端越容易过头，"
              f"{hname} 尺度上表现出均值回归特征：看多的跑输预期，看空的反而超预期。")
    elif r >= 0.5:
        j3 = (f"净方向分与偏差呈正相关（Pearson **r = {r:.3f}**，"
              f"Spearman ρ = {rho:.3f}，n={m}）——极端判断有一定延续性。")
    else:
        j3 = (f"净方向分与偏差相关性弱（Pearson **r = {r:.3f}**，"
              f"Spearman ρ = {rho:.3f}，n={m}）——没有稳定的线性关系。")
    lines += [f"3. **极端判断**：{j3}", ""]

    # 极值标的
    lines += ["### 典型标的", "",
              "| 标的 | 净分 | 预期 | 实际 | 偏差 | 方向命中 |",
              "|---|---:|---:|---:|---:|---:|"]
    top = sorted(codes, key=lambda x: x["avg_score"], reverse=True)[:3]
    bottom = sorted(codes, key=lambda x: x["avg_score"])[:3]
    for c in top + bottom:
        hr = "—" if c.get("hit_rate") is None else f"{c['hit_rate']}%"
        lines.append(
            f"| {c['name'] or c['code']} | {sign(c['avg_score'])} | "
            f"{sign(c['avg_expected'])}% | {sign(c['avg_actual'])}% | "
            f"**{sign(c['avg_dev'])}%** | {hr} |")
    lines += [
        "",
        "> 偏差为负 = 共识偏乐观（实际低于预期）；为正 = 共识偏保守。"
        "方向命中只统计明确方向样本（|净分|≥10 且 |收益|≥0.5%）。",
        "",
        "### 局限",
        "",
        f"- 相关性是 {m} 只标的的横截面统计，不是时间序列策略回测，样本量偏小。",
        f"- 仅 {dn} 条明确方向样本、{bt.get('dates', '—')} 个观点日，结论需持续跟踪验证。",
        "- 尚未结算的观点日不纳入；后续到期后重新生成即可看到更新后的结论。",
    ]
    return "\n".join(lines)


def interpret_daily(db, session: str) -> tuple:
    """生成一份「每日解读」：盘前/盘后各一份，正文同时含 T+1 与 T+5 两段结论。

    返回 (markdown正文, snapshot_dict)。snapshot 里两个窗口的摘要都留着，便于追溯。
    """
    label = "盘前" if session == "pre" else "盘后"
    parts, snap = [], {}
    tags = (("t1", "T+1"), ("t5", "T+5"))
    for i, (tag, hname) in enumerate(tags):
        bt = consensus_backtest(db, days=0, horizon=tag)
        snap[tag] = {"summary": bt.get("summary") or {}, "anchor": bt.get("anchor"),
                     "n": bt.get("n"), "dates": bt.get("dates"), "latest": bt.get("latest")}
        txt = interpret_backtest(bt)
        body = txt.split("\n\n", 1)[1] if txt.startswith("## ") else txt
        if i < len(tags) - 1:          # 局限段只在最后保留一次，避免重复
            idx = body.find("\n\n### 局限")
            if idx >= 0:
                body = body[:idx]
        parts.append(f"### {hname} 窗口\n\n{body}")
    return ("## 共识回测解读 · " + label + "\n\n" + "\n\n---\n\n".join(parts), snap)
