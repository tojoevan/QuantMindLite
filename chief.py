# chief.py —— v2 主事工作台（半人工决策闭环）后端装配层
#
# 职责（设计见 docs/v2-主事工作台设计方案.md §4 / §13）：
#   1. 提示词装配：上下文头（持仓全景 + 目标配置 A1/A2/A3 + 最近会话执行结果）
#                    + 素材体（近期资讯 + 圆桌席位结论按标的聚合）
#                    + 指令尾（三轮各一套：初稿 / 审查 / 终稿）
#   2. 会话 / 三轮原文 / 动作行 的 CRUD（chief_sessions / chief_turns / chief_actions）
#
# 设计纪律（§13.2）：本文件是**全新文件**，只对 app.py 做「import + register_chief(app)」两处追加，
# 现有端点 / 现有表结构零改动。所有对 app 内 helper 的依赖都在 register_chief 内局部 import，
# 避免顶层循环依赖（app 在底部 import 本模块时，其内部符号已定义完毕）。
#
# 平台定位（§0）：**不做决策、不自动下单**——只负责「归集 → 出提示词 → 回收原文 → 跟踪」，
# 决策权永远在用户。第 ① 步两张卡并行（Gemini 审仓位 / ChatGPT 审纪律→产出「目标·计划·规则·纪律」
# 四件套），之后 Gemini 初稿 → ChatGPT 反向 → Gemini 终稿，全程人工桥接复制粘贴。

import json
import logging
from datetime import datetime

from fastapi import HTTPException, Depends
from sqlalchemy.orm import Session
from sqlalchemy import or_, func

import newsai
from db import (
    ChiefGoal, ChiefSession, ChiefTurn, ChiefAction, ChiefForumLink,
    Project, RoundtablePost, RoundtableSeat, User,
    ForumThread, ForumPost,
)
import rtreview

logger = logging.getLogger("quant-web")

# 轮次 → 中文名（与前端 09-chief.js 的 CHIEF_ROUND_CN 保持一致；
# 论坛帖标题用它，改一侧必须同步另一侧）
_CHIEF_ROLE_CN = {"inspect": "① 审视仓位", "ruleinspect": "① 纪律审视",
                  "draft": "② 初稿", "review": "③ 审查", "final": "④ 终稿"}


# ---------------------------------------------------------------- 目标配置读取

def _goals_for(u, db):
    """把 chief_goals 拆成 weight / preference 两份。

    weight: {project_id: 百分比}；preference: {note, allow_rebalance}。
    可见性口径与全站一致：自己配的 + 无主配置（owner_id is null）。

    ⚠️ 原 kind=rule（平台侧结构化纪律规则）已于 2026-10-23 **下线**：
    结构化阈值 + 实时违反判定那一套被移除，纪律改由第 ① 步「纪律审视
    （→ChatGPT）」产出的四件套（目标 / 计划 / 规则 / 纪律）承载。
    不要再在此处恢复 rule 分支。
    """
    rows = (db.query(ChiefGoal)
            .filter(or_(ChiefGoal.owner_id == u.id, ChiefGoal.owner_id.is_(None)))
            .all())
    weight, pref = {}, {"note": "", "allow_rebalance": False}
    for g in rows:
        if g.kind == "weight":
            pid = int(str(g.key).replace("p:", "")) if str(g.key).startswith("p:") else None
            if pid:
                try:
                    weight[pid] = float(g.value or 0)
                except (TypeError, ValueError):
                    pass
        elif g.kind == "preference":
            if g.key == "note":
                pref["note"] = g.value or ""
            elif g.key == "allow_rebalance":
                pref["allow_rebalance"] = (g.value or "0") == "1"
    return weight, pref


# 注：原 `_scope_label`（结构化规则的作用范围文案）已随 kind=rule 一并下线。


# ---------------------------------------------------------------- 上下文头（三端一致）

def _latest_reply(u, db, role: str, sid=None) -> str:
    """取某一轮（role）最近一次的主事答复原文。

    优先当前会话；当前会话没做时退回该用户最近一期做过的——
    审视类结论（inspect / ruleinspect）表达的是相对态度与上位纲领，
    跨期仍具参考价值，比「没有」强。
    """
    # 基础查询：任意非空的该轮答复
    q = db.query(ChiefTurn).filter(ChiefTurn.role == role,
                                   ChiefTurn.reply_text.isnot(None),
                                   ChiefTurn.reply_text != "")
    if sid:
        # 纵深防御：带上归属过滤，防止 sid 传别人的会话时把对方答复原文内嵌进提示词
        t = (q.join(ChiefSession, ChiefSession.id == ChiefTurn.session_id)
              .filter(ChiefTurn.session_id == sid,
                      or_(ChiefSession.owner_id == u.id,
                          ChiefSession.owner_id.is_(None)))
              .first())
        if t:
            return t.reply_text
        # 当前会话没做：顺延到用户最近一期（排除当前会话本身）
        rows = (q.join(ChiefSession, ChiefSession.id == ChiefTurn.session_id)
                 .filter(or_(ChiefSession.owner_id == u.id,
                             ChiefSession.owner_id.is_(None)))
                 .filter(ChiefTurn.session_id != sid)
                 .order_by(ChiefSession.created_at.desc()).all())
        return rows[0].reply_text if rows else ""
    rows = (q.join(ChiefSession, ChiefSession.id == ChiefTurn.session_id)
             .filter(or_(ChiefSession.owner_id == u.id,
                         ChiefSession.owner_id.is_(None)))
             .order_by(ChiefSession.created_at.desc()).all())
    return rows[0].reply_text if rows else ""


def _latest_inspect_reply(u, db, sid=None) -> str:
    """取第 ① 步「仓位审视」的 Gemini 结论原文。"""
    return _latest_reply(u, db, "inspect", sid)


def _latest_policy_reply(u, db, sid=None) -> str:
    """取第 ① 步「纪律审视」的 ChatGPT 产出：投资目标 / 计划 / 规则 / 纪律 四件套。"""
    return _latest_reply(u, db, "ruleinspect", sid)


def build_context_header(u, db, sid=None) -> str:
    """上下文头：持仓全景 + 目标配置 + 最近一次会话执行结果。

    持仓/占比全部读实时数据（_build_overview），
    因此每次生成提示词都是「当下真实状态」，不依赖任何缓存快照。
    sid：当前会话 id，用于取该期第 ① 步的 Gemini 审视结论（取不到就退回最近一期）。
    """
    from app import _build_overview, _chief_rule_projects, _cn_today

    projects = _chief_rule_projects(u, db)
    ov = _build_overview(projects, db)
    totals = ov["totals"] or {}
    positions = ov["positions"] or []
    total_mv = sum(float(x.get("market_value") or 0) for x in positions) or 1.0
    positions_sorted = sorted(positions, key=lambda x: -(float(x.get("market_value") or 0)))

    L = [f"# 一、我的持仓全景（截至 {_cn_today()}）", "## 账户"]
    L.append(f"- 总市值 {float(totals.get('market_value') or 0):,.2f} 元"
             f" · 浮动盈亏 {float(totals.get('unrealized') or 0):+,.2f}"
             f" · 累计已实现 {float(totals.get('realized') or 0):+,.2f}")

    L.append("## 持仓明细（按市值降序，占比 = 占总市值 %）")
    if not positions_sorted:
        L.append("- 当前无持仓（本轮只点评大盘即可）")
    else:
        top = positions_sorted[:15]
        cats = {}
        for x in positions_sorted[15:]:
            c = (x.get("category") or "").strip()
            if c:
                cats[c] = cats.get(c, 0.0) + (float(x.get("market_value") or 0))
        for x in top:
            mv = float(x.get("market_value") or 0)
            pct = mv / total_mv * 100
            pctv = x.get("pct")
            seg = (f"- {x['name']}（{x.get('code') or x.get('market')}）："
                   f"占比 {pct:.1f}% · 市值 {mv:,.2f} 元"
                   f" · 收益率 {(pctv if pctv is not None else '—')}")
            if x.get("category"):
                seg += f" · 领域 {x['category']}"
            L.append(seg)
        if cats:
            cat_lines = "、".join(f"{c} {v/total_mv*100:.1f}%" for c, v in cats.items())
            L.append(f"- （其余 {len(positions_sorted)-15} 只按行业聚合：{cat_lines}）")

    # 目标配置（A1→审视 / A2 / A3）
    # 注：A1「逐标的精确目标权重」已废止（多标的场景下过于僵化且从未被配置过），
    # 改用第 0 轮 inspect 的 Gemini 审视结论承载「相对态度 + 大致区间」。
    _, pref = _goals_for(u, db)
    L.append("## 本期持仓审视结论（第 ① 步，由 Gemini 给出、用户已采纳）")
    ins = _latest_inspect_reply(u, db, sid)
    if ins:
        L.append(ins)
    else:
        L.append("- 尚未做仓位审视（跳过 ① 直接调仓时，主事请自行判断仓位合理性）")
    top3 = positions_sorted[:3]
    if top3:
        s3 = sum(float(x.get("market_value") or 0) for x in top3) / total_mv * 100
        L.append(f"- Top3 集中度 {s3:.1f}%（市值前三：{'、'.join(x['name'] for x in top3)}）")

    # ⚠️ 原「纪律规则（结构化条目）」段已随 kind=rule 下线：纪律约束现由下方
    # 「本期投资纲领」的四件套承载，不再有平台侧结构化阈值。
    L.append("## 风险偏好 / 约束（自由文本，承载无法结构化的约束）")
    L.append(f"- 约束说明：{pref['note'] or '（无特别约束）'}")
    L.append(f"- 允许主事建议换仓：{'是' if pref['allow_rebalance'] else '否'}")

    # 第 ① 步第二张卡：由 ChatGPT 审视纪律后产出的四件套，是本期的最上位纲领。
    # ②③④ 的提示词都会带上它，使其实际约束到调仓与规则变更，而非只存档。
    L.append("## 本期投资纲领（第 ① 步「纪律审视」，由 ChatGPT 给出、用户已采纳）")
    pol = _latest_policy_reply(u, db, sid)
    if pol:
        L.append(pol)
    else:
        L.append("- 尚未做纪律审视（未产出投资目标 / 计划 / 规则 / 纪律四件套；"
                 "请以上述「风险偏好」为当前执行依据，不要自行编造纲领）")

    # 组合纪律规则 R1–R8（2026-12-03 正式发布）：位于四件套之上的硬性约束，
    # 约束主事所有调仓建议。文本单一来源 portfolio_rules.py（正式文档论坛 thread 178）。
    from portfolio_rules import RULES_PROMPT_BLOCK
    L.append(RULES_PROMPT_BLOCK)

    L.append("## 最近一次主事会话与执行结果")
    last = (db.query(ChiefSession)
            .filter(or_(ChiefSession.owner_id == u.id, ChiefSession.owner_id.is_(None)))
            .order_by(ChiefSession.created_at.desc()).first())
    if last:
        actions = db.query(ChiefAction).filter(ChiefAction.session_id == last.id).all()
        rb = [a for a in actions if a.kind == "rebalance"]
        rl = [a for a in actions if a.kind == "rule"]
        L.append(f"- 期号 {last.title or last.id} · 状态 {last.status}"
                 f" · 调仓 {len(rb)} 条（已完成 {sum(1 for a in rb if a.status == 'done')}）"
                 f" · 规则变更 {len(rl)} 条（已采纳 {sum(1 for a in rl if a.status == 'adopted')}）")
    else:
        L.append("- 暂无历史会话（本期为首次）")
    return "\n".join(L)


# ---------------------------------------------------------------- 素材体（三端一致）

def build_material_body(u, db) -> str:
    """素材体：近期资讯（已评分去重）+ 圆桌席位结论按标的聚合。

    圆桌未跑过时只带资讯、不阻塞（§4.3 商议点）。
    共识数字与圆桌页「持仓总览」共用 `rtreview.consensus_by_code`——同一份数，
    避免提示词与 UI 两处实现漂移后对不上。
    """
    from app import _chief_rule_projects, _cn_today

    L = ["# 二、近期资讯（已评分去重，★ = 与我的持仓直接相关）"]
    try:
        codes = [p.code for p in _chief_rule_projects(u, db) if p.code]
        items = newsai.select_news_for_prompt(db, codes, today=_cn_today())
    except Exception as e:
        items = []
        L.append(f"（资讯选条失败：{e}）")
    L.append(newsai.news_prompt_block(items or []))

    L.append("# 三、圆桌席位分析结论（按标的聚合：共识方向 + 分歧点）")
    cons = rtreview.consensus_by_code(db)
    if not cons:
        L.append("- 暂无圆桌观点数据（可先跑圆桌；本模块不影响主事调仓主线）")
        return "\n".join(L)
    date_s = next(iter(cons.values()))["date"]
    total = sum(c["total"] for c in cons.values())
    L.append(f"（基于 {date_s} 各席位观点抽取，共 {total} 条判断）")
    for code, c in sorted(cons.items(), key=lambda kv: kv[1]["name"]):
        score = c.get("score")
        score_txt = f"，净方向分 {score:+d}（-100~+100，置信×命中率加权）" if isinstance(score, int) else ""
        L.append(f"- {c['name']}（{code}）：共识 = {c['verdict']}"
                 f"（看多 {c['up']} / 看空 {c['down']} / 观望 {c['hold']}{score_txt}）")
        if c["divs"]:
            L.append(f"    ▸ 分歧：{'、'.join(c['divs'])} 持相反看法")
    return "\n".join(L)


# ---------------------------------------------------------------- 指令尾（各轮不同）

# 第 0 轮：仓位审视。刻意不要求 Gemini 输出精确目标百分比——
# 多标的场景下让用户逐填精确权重过于僵化（17 只标的 = 17 个必须自洽的数字，
# 且市场一动就天天偏离）。改由主事给出「相对态度 + 大致区间」，用户据此终裁。
INSPECT_TAIL = (
    "你是「主事」，现在只做**第一步：审视当前持仓仓位**，先不要给完整调仓指令。\n"
    "请针对上面的持仓全景逐项指出：\n"
    "1. **仓位观感**：哪些标的明显偏重 / 偏轻？集中度、行业分布是否合理？\n"
    "2. **相对态度**：对每只标的给出**定性判断**（核心持有 / 维持 / 逐步减持 / 择机加仓 / 考虑替换），"
    "并说明依据（估值、景气度、资讯、圆桌结论，引用上方编号）。\n"
    "3. **建议区间**：如需给出配置比例，请给**大致区间**（如「10–15%」）而非精确单点值；"
    "用户会自行终裁，不必凑合计数到 100%。\n"
    "4. **存疑项**：哪些标的信息不足、你判断不了？明确列出，不要硬编理由。\n"
    "输出用自然语言分点。**不要输出买卖指令**，那是后续轮次的事。"
)

# 第 ① 步第二张卡：纪律审视（→ ChatGPT）。与上面的仓位审视并列，但不是同一件事——
# 仓位审视问「现在摆得对不对」，纪律审视问「我据以决策的那套规矩本身还成不成立」，
# 并把它落成「投资目标 / 投资计划 / 规则 / 纪律」四件套，作为本期最上位纲领。
# 刻意要求**四个固定标题**：一是便于用户整段复制留档，二是防止模型漏写某一项。
RULEINSPECT_TAIL = (
    "你是我的「投资纪律顾问」，现在只做**第一步：审视我的投资纪律**，"
    "并在此基础上产出我整套投资纲领。先不要给任何买卖指令。\n"
    "输入里有我的持仓全景、Top3 集中度、风险偏好与约束、上一版纲领（若有）。"
    "请据此判断：**这套纪律在当前市场与我的持仓结构下还成不成立**，"
    "再按下面**四个固定标题**输出一份修订后可直接执行的纲领：\n\n"
    "## 一、投资目标\n"
    "我要的是什么：投资期限、收益预期、可接受的最大回撤、资金性质约束。"
    "给**区间而非单点**，并说明它与我「风险偏好 / 约束」是否自洽；不自洽要指出来。\n\n"
    "## 二、投资计划\n"
    "为达成上述目标的执行路径：总仓位与现金的经营范围、分批建仓 / 加减仓的节奏、"
    "资金如何在标的间分配、以及**什么情况下不做任何操作**。每条写清触发条件。\n\n"
    "## 三、交易规则\n"
    "可量化、可被平台机械校验的规则：单一标的 / 单一行业占比上限、单笔金额上限、止损止盈线等。"
    "每条按「**规则名 → 适用范围 → 阈值 → 理由**」四要素给，"
    "**阈值必须是一个数字**（百分比或金额，不要写「视情况而定」），便于我原样录入平台。\n\n"
    "## 四、交易纪律\n"
    "规则之外的行为红线：什么情况下**必须**动手、什么情况下**禁止**动手、"
    "面对亏损 / 踏空 / 噪音信息时的自我约束。用祈使句列点，短而硬。\n\n"
    "硬性约束：\n"
    "- 四个标题**一个都不能少，顺序、措辞照抄**，便于我整段复制留档；\n"
    "- 有上一版纲领时，针对它做**增补与修订**（说明改了哪一条、为什么），不要另起炉灶；"
    "没有上一版时按当前持仓与风险偏好从头拟定；现有条款合理就明说「建议保留」；\n"
    "- 判断不了 / 信息不足的项，直接写「建议保留现状，暂不调整」，不要硬编理由；\n"
    "- **不要输出买卖指令**，那是后续轮次的事。"
)

DRAFT_TAIL = (
    "你是「主事」，负责给出**组合级**的调控方案。请基于以上信息，分**两条并列主线**输出，"
    "均由你给建议、由用户终裁：\n"
    "1. **调仓主线**：当前组合是否需要调仓？逐标的给出调整指南——减 / 加 / 换 + 目标比例区间"
    " + 理由 + 触发条件；请尊重上方「持仓审视结论」中的相对态度，并说明每条建议所依据的"
    "纪律规则 / 资讯 / 圆桌结论（引用上方编号）。\n"
    "2. **规则主线**：评估近期市场 / 政策变化是否要求调整纪律规则（如单一标的/行业上限）。"
    "若需调整，给出**规则变更建议**：改哪条、改成什么、理由；不改也明确说「无需调整」及原因。\n"
    "输出用自然语言 + 分点，不强制表格；调仓与规则变更**并列呈现**，同等重要。"
)

REVIEW_TAIL = (
    "你是「反向审查者」，只对上面的主事初稿做审查、**不另起方案**。逐条指出：\n"
    "1. **调仓主线审查**：初稿中每条调仓建议的问题 / 风险 / 修正建议；有无违反用户纪律规则或风险偏好之处。\n"
    "2. **规则主线审查**：初稿的规则变更建议是否过度反应 / 是否遗漏重要政策或市场影响 / 阈值是否合理。\n"
    "输出为「审查意见」清单，明确指出同意 / 反对 / 补充的点，供主事终稿吸收。"
)

FINAL_TAIL = (
    "你是「主事（终裁）」，请综合吸收上面的审查意见，给出**最终方案**，仍分两条主线：\n"
    "1. **调仓终稿**：修订后的最终调仓方案（含目标权重、理由、触发条件）。\n"
    "2. **规则变更终稿**：最终规则变更建议（改哪条 / 改成什么 / 理由）。\n"
    "必须**显式说明采纳 / 未采纳哪些审查意见及原因**（可追溯）。这是执行依据。"
)

ROUND_TAIL = {"inspect": INSPECT_TAIL, "ruleinspect": RULEINSPECT_TAIL,
              "draft": DRAFT_TAIL, "review": REVIEW_TAIL, "final": FINAL_TAIL}
# 工作流主顺序：ruleinspect 不单独占一步——它与 inspect 同属第 ① 步的两张卡，
# 两者平行（可以先审仓位也可以先审纪律），谁也不依赖谁。
ROUND_ORDER = ("inspect", "draft", "review", "final")


def build_prompt(round_name: str, header: str, body: str, embed: str = "") -> str:
    """组装完整提示词：上下文头 + 素材体 + 任务尾。

    round_name ∈ {inspect, draft, review, final}。
    review 内嵌初稿原文、final 内嵌审查原文、draft 内嵌仓位审视结论（embed）。
    """
    L = [header, "", body, "", "# 四、你的任务"]
    tail = ROUND_TAIL.get(round_name, DRAFT_TAIL)
    if round_name == "review":
        L += ["以下是主事初稿：", "-----", embed or "（无初稿原文）", "-----", "", tail]
    elif round_name == "final":
        L += ["以下是审查意见：", "-----", embed or "（无审查意见）", "-----", "", tail]
    elif round_name == "draft" and embed:
        # ① 审视结论作为 draft 的软约束：提供相对态度，但不要求照抄具体数字
        L += ["以下是你（或上一轮）对仓位的审视结论：", "-----", embed, "-----", "", tail]
    else:
        L += [tail]
    return "\n".join(L)


# ---------------------------------------------------------------- 序列化

def _holdings_fingerprint(u, db) -> str:
    """当前持仓指纹：{code: shares} 排序 JSON（只含有持仓的标的）。

    只取「代码 + 股数」：市值/成本价会随行情天天变，若计入会把正常波动误判成调仓。
    加仓 / 减仓 / 清仓 / 新建仓 都会改变股数或标的集合 → 指纹必变。
    """
    from app import _chief_rule_projects      # 延迟导入，避免与 app 循环依赖
    try:
        ps = _chief_rule_projects(u, db) or []
    except Exception:
        return ""
    fp = {}
    for p in ps:
        sh = float(getattr(p, "position_shares", 0) or 0)
        if sh > 0 and getattr(p, "code", ""):
            fp[p.code] = round(fp.get(p.code, 0.0) + sh, 4)
    return json.dumps(fp, sort_keys=True, ensure_ascii=False)


def _prev_session(s: ChiefSession, db: Session):
    """同一用户的上一期 = **比本期更早**的那一期（id 更小的最近一条），没有则 None。

    必须限定 id < s.id：若只写 id != s.id，倒序第一条会取到「最新的那一期」，
    于是最早那期的「上一期」变成最新期，判定完全颠倒（#1 的上一期成了 #10）。
    """
    return (db.query(ChiefSession)
            .filter(ChiefSession.id < s.id,
                    or_(ChiefSession.owner_id == s.owner_id,
                        ChiefSession.owner_id.is_(None)))
            .order_by(ChiefSession.id.desc()).first())


def _positions_unchanged(s: ChiefSession, db: Session) -> bool:
    """上期到本期持仓**确无**变动（两期指纹都在且相等）。

    只在能正面确认「没变」时才返回 True；任一指纹缺失（存量老期）一律 False——
    无法验证就不沿用旧审视，宁可让用户重新看一眼。
    """
    cur = (s.holdings_json or "").strip()
    if not cur:
        return False
    prev = _prev_session(s, db)
    if not prev:
        return False
    pv = (prev.holdings_json or "").strip()
    return bool(pv) and pv == cur


def _trades_since(prev: ChiefSession, db: Session, allow_date_fallback: bool = True) -> bool:
    """上一期建期**之后**是否发生过真实买卖（BUY/SELL，HOLD 不算调仓）。

    为什么需要这条判据：纯指纹比对要求两期都存了持仓指纹，可存量老期（#1–#9）
    建期时还没这个功能，指纹全空 → 指纹这条路判不出来。买卖记录是既有的事实，
    不依赖后来才加的指纹，能补上这个盲区。

    时间基准优先用 created_at（真实提交时间）；存量记录没有 created_at 时
    回退用 date（用户回填的操作日）做字符串比较兜底——兜底只到「天」，同一天内分不出
    先后，故由 allow_date_fallback 控制是否启用（默认启用）。
    """
    if not prev or not prev.created_at:
        return False
    from db import Feedback, Project
    base_day = prev.created_at.strftime("%Y-%m-%d")
    rows = (db.query(Feedback)
            .join(Project, Feedback.project_id == Project.id)
            .filter(Feedback.action.in_(("BUY", "SELL")),
                    or_(Project.owner_id == prev.owner_id,
                        Project.owner_id.is_(None)))
            .all())
    for f in rows:
        ts = getattr(f, "created_at", None)
        if ts:
            if ts > prev.created_at:
                return True
        elif allow_date_fallback:
            d = (f.date or "").strip()
            # 存量无提交时间：只能按操作日近似（会漏判「补录过去日期」的情况）
            if d and d >= base_day:
                return True
    return False


def _need_reinspect(s: ChiefSession, db: Session) -> bool:
    """上期到本期有调仓 → 第①步（审视仓位与纪律）需要重做。

    两条判据取「或」，任一命中即需重做：
      A. 两期指纹都在且不同（精确，但要求两期都有指纹）；
      B. 上一期建期之后有新的买卖反馈（不依赖指纹，覆盖存量期缺指纹的情况）。
    两条都判不出时才视为「无法确认」——此时不强标需重做，① 也不沿用，由用户自己决定。
    """
    prev = _prev_session(s, db)
    if not prev:
        return False
    cur = (s.holdings_json or "").strip()
    pv = (prev.holdings_json or "").strip()
    if cur and pv and cur != pv:
        return True
    # 判据 B 的「日期兜底」只对全新会话（本期一条 turn 都没有）启用。
    # 已开工过的老期若也用「同一天内分不出先后」的日期去判，会把用户已认可的
    # 「#7 只做②③④、①跨期沿用算完成」翻成「需重做」——宁可不动既有行为。
    # 有真实提交时间（created_at）的记录不受此限，任何期都精确生效。
    turn_n = db.query(ChiefTurn).filter(ChiefTurn.session_id == s.id).count()
    return _trades_since(prev, db, allow_date_fallback=(turn_n == 0))


def _session_or_403(sid, u, db: Session) -> ChiefSession:
    """按 id 取会话并**校验归属**：不是自己的一律 403。

    主事会话是全站最敏感的数据（提示词原文、AI 答复、调仓决策、投资纲领），
    早先这些端点只判「会话存在」不判「归属」，任何注册用户遍历 id 就能读到别人的
    整期记录。owner_id 为 None 的是迁移前的公共历史期，列表接口本就对所有人可见，
    这里保持一致，不额外拦。
    """
    if sid in (None, "", 0, "0"):
        raise HTTPException(400, "缺少 session_id")
    s = db.get(ChiefSession, sid)
    if not s:
        raise HTTPException(404, "会话不存在")
    if s.owner_id is not None and s.owner_id != u.id:
        raise HTTPException(403, "无权访问该会话")
    return s


def _session_out(s: ChiefSession, db: Session) -> dict:
    actions = db.query(ChiefAction).filter(ChiefAction.session_id == s.id).all()
    rb = sum(1 for a in actions if a.kind == "rebalance")
    rl = sum(1 for a in actions if a.kind == "rule")
    turn_count = db.query(ChiefTurn).filter(ChiefTurn.session_id == s.id).count()
    # ① 的产出是否在本期回填过（供前端做跨期继承：审视是跨会话复用的资产，
    # 不应因为换了一期新会话就把「做过」重置成「待做」）
    p1_roles = {t.role for t in db.query(ChiefTurn.role).filter(
        ChiefTurn.session_id == s.id,
        ChiefTurn.role.in_(("inspect", "ruleinspect")),
        func.length(ChiefTurn.reply_text) > 0,
    )}
    has_inspect = "inspect" in p1_roles
    has_ruleinspect = "ruleinspect" in p1_roles
    return {
        "id": s.id, "title": s.title or "", "status": s.status or "inspect",
        "created_at": s.created_at.isoformat() if s.created_at else "",
        "rebalance_count": rb, "rule_count": rl, "turn_count": turn_count,
        "has_inspect": has_inspect, "has_ruleinspect": has_ruleinspect,
        "need_reinspect": _need_reinspect(s, db),   # 上期到本期有调仓 → ① 需重做
    }


def _action_out(a: ChiefAction) -> dict:
    return {
        "id": a.id, "kind": a.kind or "rebalance", "action": a.action or "",
        "target": a.target or "", "target_weight": a.target_weight,
        "new_value": a.new_value or "", "reason": a.reason or "",
        "trigger": a.trigger or "", "source_quote": a.source_quote or "",
        "status": a.status or "planned",
    }


def _session_detail(s: ChiefSession, db: Session) -> dict:
    turns = db.query(ChiefTurn).filter(ChiefTurn.session_id == s.id).all()
    actions = db.query(ChiefAction).filter(ChiefAction.session_id == s.id).all()
    tmap = {t.role: {"prompt": t.prompt_text or "", "reply": t.reply_text or ""}
            for t in turns}
    # ① 跨期继承：审视（inspect / ruleinspect）是跨会话复用的资产——目标配置与
    # 四件套本就跨期持久，② 的提示词也读取它们。当期没回填过 reply 的①卡，
    # 把同用户最近一期做过该轮的内容作为 inherited 带回，刷新后仍看得到之前编辑
    # 保存的原文（实证：用户①存在 #5，最新会话 #7 只做②③④，刷新后两张卡全空）。
    # 保存走 upsert 写当期，历史期数据不动；from_session 供前端标注来源。
    inherited = {}
    # 沿用①的两个合法场景：
    #   ① 本期已开工过（有自己的 turn）——这期做过②③④却没做①，把跨期审视资产带回来
    #      （实证：#7 只做②③④，① 在 #5，不继承的话两张卡全空像丢了）。
    #   ② 全新会话但「上期到本期持仓确无变动」——仓位没变，重审没有新信息，沿用即可。
    # 除此之外（全新 + 有调仓，或全新 + 无法确认）一律不沿用：调了仓还拿旧审视当答案
    # 比留空更危险；无法确认时宁可让用户重新看一眼。
    # need 前置计算：需重做时绝不沿用，否则会出现「提示要重做、卡片却给着旧答案」的矛盾。
    need = _need_reinspect(s, db)
    if turns or (not need and _positions_unchanged(s, db)):
        for role in ("inspect", "ruleinspect"):
            if tmap.get(role, {}).get("reply"):
                continue
            prev = (db.query(ChiefTurn)
                    .join(ChiefSession, ChiefTurn.session_id == ChiefSession.id)
                    .filter(ChiefTurn.role == role,
                            func.length(ChiefTurn.reply_text) > 0,
                            or_(ChiefSession.owner_id == s.owner_id,
                                ChiefSession.owner_id.is_(None)))
                    .order_by(ChiefSession.id.desc(), ChiefTurn.id.desc()).first())
            if prev:
                inherited[role] = {
                    "prompt": prev.prompt_text or "",
                    "reply": prev.reply_text or "",
                    "from_session": prev.session_id,
                }
    return {
        "id": s.id, "title": s.title or "", "status": s.status or "inspect",
        "created_at": s.created_at.isoformat() if s.created_at else "",
        "turns": tmap,
        "inherited": inherited,
        "need_reinspect": need,                     # 上期到本期有调仓 → ① 需重做
        "forum_links": _forum_links_for(s.id, db),
        "actions": [_action_out(a) for a in actions],
    }


def _forum_links_for(session_id: int, db: Session) -> dict:
    """该期各轮已同步的论坛主题帖 {role: thread_id}（供前端恢复「论坛帖子」按钮）。

    锚点行存在但 thread_id 为空（同步失败过）→ 不给该 role，前端不显示按钮。
    """
    rows = (db.query(ChiefForumLink)
            .filter(ChiefForumLink.session_id == session_id).all())
    return {r.role: r.thread_id for r in rows if r.thread_id}


def _chief_forum_title(s: ChiefSession, role: str) -> str:
    cn = _CHIEF_ROLE_CN.get(role, role)
    title = f"【主事】{s.title or ''} 第{s.id}期 · {cn}"
    return title[:200]


def _sync_chief_forum(db: Session, s: ChiefSession, role: str,
                      content: str, user_id: int):
    """把某轮保存的反馈同步进论坛，返回 (thread_id, 是否新增了一层)。

    调用方负责 commit / 异常回滚——本函数只改 session 不提交，这样「反馈已
    落库」与「论坛存档」可以分开对待：存档失败只记日志，不弄丢已保存的反馈
    （与圆桌 `_sync_roundtable_forum` 同一套语义）。

    一期一轮一个主题帖（锚点表 ChiefForumLink 保证）：
      - 首次 → 建主题帖 + 首帖；
      - 已有帖但被用户删掉 → 视为首次，重建并改写 thread_id；
      - 内容与帖内最后一层完全一致 → 不写，避免反复点「保存」把论坛刷满；
      - 内容有变 → 追加一层跟帖（带「第 N 次更新」标注，保留修订过程）。
    """
    content = content or ""
    link = (db.query(ChiefForumLink)
            .filter(ChiefForumLink.session_id == s.id,
                    ChiefForumLink.role == role).first())
    if link is None:
        link = ChiefForumLink(session_id=s.id, role=role)
        db.add(link)
        db.flush()                      # 先拿锚点 id，下面 upsert 逻辑统一走它
    t = db.get(ForumThread, link.thread_id) if link.thread_id else None
    if t is None:
        title = _chief_forum_title(s, role)
        t = ForumThread(title=title, author_type="user", author_id=user_id)
        db.add(t)
        db.flush()                      # 先拿主题 id，再写首帖
        db.add(ForumPost(thread_id=t.id, author_type="user",
                         author_id=user_id, content=content))
        link.thread_id = t.id
        link.updates = 1
        return t.id, True
    title = _chief_forum_title(s, role)
    if (t.title or "") != title:
        t.title = title
    last = (db.query(ForumPost).filter(ForumPost.thread_id == t.id)
            .order_by(ForumPost.id.desc()).first())
    if last and (last.content or "").strip() == content.strip():
        return t.id, False
    n = db.query(func.count(ForumPost.id)).filter(ForumPost.thread_id == t.id).scalar() or 0
    stamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M")
    db.add(ForumPost(thread_id=t.id, author_type="user", author_id=user_id,
                     content=f"（第 {n + 1} 次更新 · {stamp}）\n{content}"))
    link.updates = (link.updates or 0) + 1
    return t.id, True


# ---------------------------------------------------------------- 规则采纳写回

# 状态推进：每存一轮原文，会话状态推进到该轮对应状态；只进不退（重新保存同轮不回退）。
_STATUS_ORDER = ["inspect", "draft", "review", "final", "executing", "done"]

# role → 会话状态。ruleinspect 与 inspect 同属第 ① 步，映射到同一个状态。
_ROLE_STATUS = {"inspect": "inspect", "ruleinspect": "inspect",
                "draft": "draft", "review": "review", "final": "final"}


# ⚠️ 原 `_apply_rule_action`（规则主线动作行标 adopted → 写回 chief_goals kind=rule）
# 已随结构化纪律规则一并下线：平台不再持有结构化阈值，规则改动由第 ① 步四件套承载。
# kind=rule 的**动作行本身仍然保留**（终稿的规则变更建议仍要能被记录/标注是否采纳），
# 只是「标采纳」不再产生任何写库副作用。


# ---------------------------------------------------------------- 路由注册

def register_chief(app):
    """在 app.py 挂载静态文件之前调用：注册全部 chief 端点。

    所有对 app 内 helper 的依赖都在本函数内局部 import，避免顶层循环依赖。
    """
    from app import get_db, get_current_user, _cn_today  # noqa: F401

    @app.get("/api/chief/news")
    def chief_news(u: User = Depends(get_current_user), db: Session = Depends(get_db)):
        """A5 区块：近期政策/市场变化（复用资讯选条逻辑，★ 标相关）。"""
        from app import _chief_rule_projects
        codes = [p.code for p in _chief_rule_projects(u, db) if p.code]
        try:
            items = newsai.select_news_for_prompt(db, codes, today=_cn_today())
        except Exception as e:
            return {"items": [], "error": str(e)}
        return {"items": items or []}

    @app.post("/api/chief/sessions")
    def chief_create_session(body: dict, u: User = Depends(get_current_user),
                             db: Session = Depends(get_db)):
        """新建一期调控会话（状态 inspect）。title 缺省用今日日期。

        建期即记录当期持仓指纹：与上一期指纹一比，就能判断「这两期之间有没有调仓」，
        进而决定第①步是沿用上期的审视结论还是必须重做（见 _need_reinspect）。
        """
        title = (body.get("title") or "").strip() or _cn_today()
        s = ChiefSession(owner_id=u.id, title=title, status="inspect")
        try:
            s.holdings_json = _holdings_fingerprint(u, db)
        except Exception as e:
            logger.warning("建期持仓指纹记录失败（不影响新建）：%s", e)
            s.holdings_json = ""
        db.add(s); db.commit(); db.refresh(s)
        return _session_out(s, db)

    @app.get("/api/chief/sessions")
    def chief_list_sessions(u: User = Depends(get_current_user), db: Session = Depends(get_db)):
        rows = (db.query(ChiefSession)
                .filter(or_(ChiefSession.owner_id == u.id, ChiefSession.owner_id.is_(None)))
                .order_by(ChiefSession.created_at.desc()).all())
        return {"items": [_session_out(s, db) for s in rows]}

    @app.get("/api/chief/sessions/{sid}")
    def chief_get_session(sid: int, u: User = Depends(get_current_user),
                          db: Session = Depends(get_db)):
        s = _session_or_403(sid, u, db)
        return _session_detail(s, db)

    @app.post("/api/chief/prompt")
    def chief_build_prompt(body: dict, u: User = Depends(get_current_user),
                           db: Session = Depends(get_db)):
        """装配某一轮的完整提示词（不落库）。

        body: {session_id, round: inspect|ruleinspect|draft|review|final}
        review 内嵌初稿原文、final 内嵌审查原文、draft 内嵌仓位审视结论
        （均取自已保存的 chief_turns）。ruleinspect 不内嵌任何前序原文——
        它审视的是纪律规则本身（已由上下文头带上）。
        """
        sid = body.get("session_id")
        rnd = body.get("round") or "draft"
        if rnd not in ROUND_TAIL:
            raise HTTPException(400, "round 必须为 inspect / ruleinspect / draft / review / final")
        if sid:                                  # 装配提示词会内嵌该期已保存答复，先验归属
            _session_or_403(sid, u, db)
        header = build_context_header(u, db, sid=sid)
        body_text = build_material_body(u, db)
        embed = ""
        if rnd == "review":
            need_role = "draft"
        elif rnd == "draft":
            need_role = "inspect"
        elif rnd == "final":
            need_role = "review"
        else:
            need_role = ""
        if need_role:
            t = (db.query(ChiefTurn)
                 .filter(ChiefTurn.session_id == sid, ChiefTurn.role == need_role).first()
                 if sid else None)
            embed = t.reply_text if t else ""
        prompt = build_prompt(rnd, header, body_text, embed)
        return {"prompt": prompt, "round": rnd}

    @app.post("/api/chief/turns")
    def chief_save_turn(body: dict, u: User = Depends(get_current_user),
                        db: Session = Depends(get_db)):
        """保存某一轮的提示词 + 主事答复原文（upsert by session_id+role），并推进会话状态。

        role ∈ {inspect, ruleinspect, draft, review, final}。
        """
        sid = body.get("session_id")
        role = body.get("role") or "draft"
        if role not in ROUND_TAIL:
            raise HTTPException(400, "role 必须为 inspect / ruleinspect / draft / review / final")
        s = _session_or_403(sid, u, db)
        t = (db.query(ChiefTurn)
             .filter(ChiefTurn.session_id == sid, ChiefTurn.role == role).first())
        if not t:
            t = ChiefTurn(session_id=sid, role=role)
            db.add(t)
        t.prompt_text = body.get("prompt_text") or ""
        t.reply_text = body.get("reply_text") or ""
        t.snapshot_json = json.dumps({"saved_at": datetime.utcnow().isoformat()})
        # 状态推进：只进不退。ruleinspect 映射到 inspect（第 ① 步），
        # 故会话已走到第 ④ 步时补存它不会被拉回开头。
        if s.status not in _STATUS_ORDER:
            s.status = "inspect"
        cur = _STATUS_ORDER.index(s.status)
        tgt = _ROLE_STATUS.get(role)
        nxt = _STATUS_ORDER.index(tgt) if tgt in _STATUS_ORDER else cur
        if nxt > cur:
            s.status = tgt
        db.commit(); db.refresh(t)
        # 同步论坛存档（反馈已独立落库；存档失败只记日志、不回滚反馈）——
        # 一期一轮一个主题帖，内容有变追加一层跟帖，没变不写（详见 _sync_chief_forum）。
        # 反馈为空（只存了提示词）不值得发帖，跳过。
        thread_id, forum_error = None, None
        if (t.reply_text or "").strip():
            try:
                thread_id, _added = _sync_chief_forum(db, s, role, t.reply_text, u.id)
                db.commit()
            except Exception as e:              # 存档失败不影响已保存的反馈
                db.rollback()
                logger.warning("主事反馈同步论坛失败（session=%s role=%s）：%s",
                               sid, role, e)
                thread_id, forum_error = None, str(e)
        return {"ok": True, "role": role,
                "turn": {"prompt": t.prompt_text, "reply": t.reply_text},
                "status": s.status,
                "forum_thread_id": thread_id, "forum_error": forum_error}

    @app.post("/api/chief/sessions/{sid}/actions")
    def chief_save_actions(sid: int, body: dict, u: User = Depends(get_current_user),
                           db: Session = Depends(get_db)):
        """从终稿提取的动作行候选，整体覆盖保存为该期动作行（C1 落库）。

        同一期多次提取 = 整体替换（用户会反复调整候选）。
        """
        s = _session_or_403(sid, u, db)
        db.query(ChiefAction).filter(ChiefAction.session_id == sid).delete(
            synchronize_session=False)
        for it in (body.get("items") or []):
            db.add(ChiefAction(
                session_id=sid,
                kind=(it.get("kind") or "rebalance"),
                action=(it.get("action") or ""),
                target=(it.get("target") or ""),
                target_weight=(it.get("target_weight") if it.get("target_weight") not in (None, "")
                              else None),
                new_value=(it.get("new_value") or ""),
                reason=(it.get("reason") or ""),
                trigger=(it.get("trigger") or ""),
                source_quote=(it.get("source_quote") or ""),
                status=(it.get("status") or "planned"),
            ))
        s.status = "executing" if s.status == "final" else s.status
        db.commit()
        return {"ok": True}

    @app.patch("/api/chief/actions/{aid}")
    def chief_update_action(aid: int, body: dict, u: User = Depends(get_current_user),
                            db: Session = Depends(get_db)):
        """更新单条动作行（标注状态 / 权重 / 新值 / 理由）。

        规则主线（kind=rule）被标为 adopted → 立即写回 chief_goals 留痕（§12.3）。
        """
        a = db.get(ChiefAction, aid)
        if not a:
            raise HTTPException(404, "动作行不存在")
        _session_or_403(a.session_id, u, db)     # 动作行归属跟随其会话，防跨租户改写
        for f in ("action", "target", "new_value", "reason", "trigger", "source_quote"):
            if f in body and body[f] is not None:
                setattr(a, f, body[f])
        if "target_weight" in body and body["target_weight"] not in (None, ""):
            try:
                a.target_weight = float(body["target_weight"])
            except (TypeError, ValueError):
                pass
        if "status" in body and body["status"] is not None:
            # 规则动作行标 adopted 现在是纯标注：平台侧已无结构化阈值可写回。
            a.status = body["status"]
        db.commit()
        return {"ok": True, "action": _action_out(a)}
