"""consensus_by_code 单测：内存库造数，覆盖归一化边界与判定四态。"""
import sys

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from db import Base, RtReview, RoundtableSeat, Project
import rtreview

engine = create_engine("sqlite:///:memory:")
Base.metadata.create_all(engine)
db = sessionmaker(bind=engine)()

for i, nm in enumerate(["价值派", "成长派", "宏观派", "技术派", "量化派"], start=1):
    db.add(RoundtableSeat(id=i, name=nm))
for pid, code, nm in [
    (1, "600221.SH", "海航控股"),          # 带后缀：归一化后必须能与复盘侧对上
    (2, "000311", "景顺长城沪深300指数增强A"),
    (3, "000263", "工银信息产业混合"),
    (4, "260108", "景顺长城新兴成长混合A"),
    (5, "004997", "广发高端制造股票A"),
]:
    db.add(Project(id=pid, name=nm, code=code, market="A"))
db.flush()

# 每个元素 = (date, seat_id, code, direction)
DATA = [
    # ---- 2026-10-21（更早日，必须被排除在「最新日」口径之外）----
    ("2026-10-21", 1, "000311", "down"), ("2026-10-21", 2, "000311", "down"),
    # ---- 2026-10-22（最新日）----
    # 看多：3 up > 2 hold
    ("2026-10-22", 1, "000311", "up"), ("2026-10-22", 2, "000311", "up"),
    ("2026-10-22", 3, "000311", "up"), ("2026-10-22", 4, "000311", "hold"),
    ("2026-10-22", 5, "000311", "hold"),
    # 看空：0 up < 4 down
    ("2026-10-22", 1, "260108", "down"), ("2026-10-22", 2, "260108", "down"),
    ("2026-10-22", 3, "260108", "down"), ("2026-10-22", 4, "260108", "down"),
    # 分歧：1 up vs 1 down（外加 1 hold）
    ("2026-10-22", 1, "004997", "up"), ("2026-10-22", 2, "004997", "down"),
    ("2026-10-22", 3, "004997", "hold"),
    # 全观望：hold + observe
    ("2026-10-22", 1, "000263", "hold"), ("2026-10-22", 2, "000263", "hold"),
    ("2026-10-22", 3, "000263", "observe"),
    # 海航控股：持仓侧 600221.SH，复盘侧纯数字
    ("2026-10-22", 1, "600221", "hold"), ("2026-10-22", 2, "600221", "hold"),
    ("2026-10-22", 3, "600221", "hold"), ("2026-10-22", 4, "600221", "hold"),
]
for n, (d, seat, code, direction) in enumerate(DATA, start=1):
    db.add(RtReview(id=n, date=d, seat_id=seat, code=code,
                    name=code, direction=direction))
db.commit()

cons = rtreview.consensus_by_code(db)
print("keys:", sorted(cons.keys()))
print()

ok = True


def check(label, got, want):
    global ok
    flag = "PASS" if got == want else "FAIL"
    if got != want:
        ok = False
    print(f"[{flag}] {label}: got={got!r} want={want!r}")


check("标的数", len(cons), 5)
check("只取最新日", {c["date"] for c in cons.values()}, {"2026-10-22"})
check("海航归一化命中(持仓600221.SH)", "600221" in cons, True)

h = cons["600221"]
check("海航 观望数", h["hold"], 4)
check("海航 总条数", h["total"], 4)
check("海航 verdict", h["verdict"], "全观望")

m = cons["000311"]
check("沪深300 看多", m["up"], 3)
check("沪深300 看空(前一日2条down不混入)", m["down"], 0)
check("沪深300 观望", m["hold"], 2)
check("沪深300 verdict", m["verdict"], "看多")

g = cons["260108"]
check("新兴成长 verdict", g["verdict"], "看空")
check("新兴成长 down", g["down"], 4)
check("新兴成长 divs(一致看空无反方)", g["divs"], [])

f = cons["004997"]
check("高端制造 verdict", f["verdict"], "分歧")
check("高端制造 divs 是席位名非标的名", f["divs"], ["成长派"])

i = cons["000263"]
check("工银 verdict", i["verdict"], "全观望")
check("工银 hold 含 observe", i["hold"], 3)

# 空库
db.query(RtReview).delete()
db.commit()
check("空库返回空 dict", rtreview.consensus_by_code(db), {})

print()
print("RESULT:", "ALL PASS" if ok else "HAS FAILURES")
sys.exit(0 if ok else 1)
