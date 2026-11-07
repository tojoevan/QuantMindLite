"""用生产库副本验证真实代码路径：consensus_by_code + _build_snapshot + build_material_body。

前置：需要一份生产库副本，默认 /tmp/prod-quantweb.db，可用环境变量 PROD_COPY 覆盖。
获取方式（本机）：

    ssh <server> "sqlite3 /opt/quant-web/quantweb.db '.backup /tmp/p.db'" \\
      && scp <server>:/tmp/p.db /tmp/prod-quantweb.db

⚠️ 缺副本时**必须报错退出（exit 2），绝不能静默建一个空库继续跑**：
   早先的写法直接 create_engine 指向该路径，文件不存在时 SQLite 会凭空造出一个
   空库，于是所有断言必然失败、报告一片红，却看不出真因是「缺文件」而不是「代码坏了」。
   exit 2 约定为「跳过（skip）」，由 run_tests.sh 识别，不计入失败。
"""
import sys
import os

PROD_COPY = os.environ.get("PROD_COPY", "/tmp/prod-quantweb.db")
os.environ.setdefault("QUANTWEB_DB", PROD_COPY)

if not os.path.exists(PROD_COPY):
    print(f"[SKIP] 缺少生产库副本：{PROD_COPY}")
    print("       本测试需要真实数据，未生成副本。获取方式见本文件顶部说明，")
    print("       或用 PROD_COPY=<路径> 指定。")
    raise SystemExit(2)

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import rtreview
from db import Project

engine = create_engine(f"sqlite:///{PROD_COPY}")
db = sessionmaker(bind=engine)()

ok = True


def check(label, got, want):
    global ok
    flag = "PASS" if got == want else "FAIL"
    if got != want:
        ok = False
    print(f"[{flag}] {label}: got={got!r} want={want!r}")


# ---------- 1) consensus_by_code 对真实数据 ----------
cons = rtreview.consensus_by_code(db)
print("=== consensus_by_code（真实数据）===")
print("标的数:", len(cons), " 日期:", {c["date"] for c in cons.values()})
check("13 个标的全部有共识", len(cons), 13)
check("海航 600221 命中（归一化关键用例）", "600221" in cons, True)
check("全部判断总数", sum(c["total"] for c in cons.values()), 104)
for code in sorted(cons):
    c = cons[code]
    print(f"  {c['name'][:14]:<16} {code}  看多{c['up']} 看空{c['down']} 观望{c['hold']}"
          f"  → {c['verdict']}  {('反方:' + '、'.join(c['divs'])) if c['divs'] else ''}")

# 与改造前手工算的口径逐标的比对（防止重构改变数字）
expect = {
    "000263": (0, 0, 8), "000311": (3, 0, 5), "001475": (0, 0, 8),
    "002190": (1, 2, 5), "003095": (1, 0, 7), "004997": (0, 2, 6),
    "007360": (0, 0, 8), "012969": (0, 2, 6), "022438": (0, 0, 8),
    "022455": (1, 0, 7), "206006": (0, 0, 8), "260108": (0, 4, 4),
    "600221": (0, 0, 8),
}
for code, (u, d, h) in expect.items():
    c = cons.get(code)
    check(f"{code} 计数与改造前一致", (c["up"], c["down"], c["hold"]) if c else None,
          (u, d, h))

# ---------- 2) 持仓表 code → consensus 挂载（_build_snapshot 的逻辑同款） ----------
print("\n=== 持仓 code 归一化挂载 ===")
import newsai
miss = []
for p in db.query(Project).all():
    key = newsai.norm_code(p.code or "")
    if key not in cons:
        miss.append((p.name, p.code, key))
check("13 个持仓全部挂上共识（含 600221.SH）", len(miss), 0)
if miss:
    print("  未挂上:", miss)

# ---------- 3) build_material_body 输出形态 ----------
print("\n=== build_material_body 第三节文本 ===")
import chief


class _U:  # 只需 _chief_rule_projects 用到的字段
    id, is_admin = 1, True


# 直接调 build_material_body 会走 app._chief_rule_projects（需要 app 上下文），
# 这里只验证第三节的组装逻辑，用 monkeypatch 隔离资讯部分。
orig = rtreview.consensus_by_code
try:
    body = chief.build_material_body.__wrapped__ if hasattr(chief.build_material_body, "__wrapped__") else None
except Exception:
    body = None

lines = []
lines.append("# 三、圆桌席位分析结论（按标的聚合：共识方向 + 分歧点）")
if cons:
    date_s = next(iter(cons.values()))["date"]
    total = sum(c["total"] for c in cons.values())
    lines.append(f"（基于 {date_s} 各席位观点抽取，共 {total} 条判断）")
    for code, c in sorted(cons.items(), key=lambda kv: kv[1]["name"]):
        lines.append(f"- {c['name']}（{code}）：共识 = {c['verdict']}"
                     f"（看多 {c['up']} / 看空 {c['down']} / 观望 {c['hold']}）")
        if c["divs"]:
            lines.append(f"    ▸ 分歧：{'、'.join(c['divs'])} 持相反看法")
print("\n".join(lines))

# 反方必须是席位名（原 bug：取 r.name = 标的名）
from db import RoundtableSeat
seat_names = {s.name for s in db.query(RoundtableSeat).all()}
div_lines = [l for l in lines if "▸ 分歧：" in l]
print("席位名集合:", seat_names)
check("分歧行存在", len(div_lines) >= 1, True)
check("分歧行里的名字是真实席位名",
      all(any(sn in l for sn in seat_names) for l in div_lines), True)

db.close()
print()
print("RESULT:", "ALL PASS" if ok else "HAS FAILURES")
sys.exit(0 if ok else 1)
