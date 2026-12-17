#!/usr/bin/env bash
# -*- coding: utf-8 -*-
# quant.study3d.com 统一测试入口
#
# 用法：
#   ./run_tests.sh              # 跑全部（real 版缺生产库副本时自动跳过）
#   ./run_tests.sh --fail-fast  # 首个失败即停
#
# 退出码：0 全通过 / 1 有失败（可直接用于部署门禁）
#
# 约定：
#   每个测试文件是独立的可执行脚本，内部用 check() 逐项断言，
#   失败时 raise SystemExit(1)。本脚本只负责收集结果，不改写测试。
#   exit 2 视为「跳过（skip）」——用于依赖外部数据（如生产库副本）的测试，
#   这类测试在缺少前置数据时必须自己报错退出，不能静默跑出一片红。
set -uo pipefail
cd "$(dirname "$0")" || exit 1

FAIL_FAST=0
for a in "$@"; do
  case "$a" in
    --fail-fast) FAIL_FAST=1 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "未知参数：$a" >&2; exit 1 ;;
  esac
done

PY=".venv/bin/python"
if [ ! -x "$PY" ]; then
  PY="python3"
  echo "[warn] 未找到 .venv，改用系统 python3（依赖可能不全）" >&2
fi

# 必跑项：内存库自包含，任何环境下都应通过
REQUIRED=(
  test_consensus.py       # 圆桌标的共识：四态判定与 code 归一化
  test_chief_forum.py     # 主事结果同步论坛的幂等性
  test_chief_guard.py     # 会话归属校验(IDOR) + 上一期取值
  test_heartbeat.py       # 任务心跳：写入契约、原子性、判定合并
  test_quickround_adopt.py      # 合并版采纳：结构化判断落库 + 资讯溯源 + 幂等
  test_quickround_adopt_api.py  # 一键采纳接口：观点/复盘/论坛三表联动 + 幂等
  test_consensus_backtest.py    # 净方向分加权 + 回测偏差/方向一致率
  test_consensus_read.py        # 回测解读程序生成 + 按日存储唯一性
  test_daily_read_guard.py      # 每日解读约束：非交易日/幂等/无观点/底盘不足/盘前盘后去重
  test_trade_log.py             # 调仓记录：净分/收益自动带 + 落库
  test_oidc_login.py            # Study3D ID 登录桥接：PKCE/state/nonce/换码/交接/关联策略
)
# 可选项：依赖生产库副本 /tmp/prod-quantweb.db，缺失时测试自己 exit 2
OPTIONAL=(
  test_consensus_real.py  # 用真实数据复核共识聚合
)

PASSED=(); FAILED=(); SKIPPED=()

run_one() {
  local f="$1"
  if [ ! -f "$f" ]; then
    echo "[FAIL] 缺少测试文件：$f" >&2
    FAILED+=("$f")
    return 1
  fi
  echo ""
  echo "──────────── $f ────────────"
  "$PY" "$f"
  local rc=$?
  case "$rc" in
    0) PASSED+=("$f") ;;
    2) SKIPPED+=("$f") ;;
    *) FAILED+=("$f") ;;
  esac
  return 0
}

for f in "${REQUIRED[@]}"; do
  run_one "$f"
  if [ "$FAIL_FAST" = "1" ] && [ "${#FAILED[@]}" -gt 0 ]; then break; fi
done

if [ "$FAIL_FAST" = "0" ] || [ "${#FAILED[@]}" -eq 0 ]; then
  for f in "${OPTIONAL[@]}"; do
    run_one "$f"
    if [ "$FAIL_FAST" = "1" ] && [ "${#FAILED[@]}" -gt 0 ]; then break; fi
  done
fi

echo ""
echo "════════════════════ 汇总 ════════════════════"
printf "  通过 %d   失败 %d   跳过 %d\n" "${#PASSED[@]}" "${#FAILED[@]}" "${#SKIPPED[@]}"
for f in "${PASSED[@]:-}";  do [ -n "$f" ] && printf "  ✓ %s\n" "$f"; done
for f in "${SKIPPED[@]:-}"; do [ -n "$f" ] && printf "  - %s（依赖数据缺失，跳过）\n" "$f"; done
for f in "${FAILED[@]:-}";  do [ -n "$f" ] && printf "  ✗ %s\n" "$f"; done

if [ "${#FAILED[@]}" -gt 0 ]; then
  echo ""
  echo "测试未通过，不要部署。" >&2
  exit 1
fi
echo ""
echo "全部通过。"
exit 0
