#!/usr/bin/env python3
"""列出目录下所有需要同步的文件的 md5 清单（相对路径 + 哈希）。

用途：deploy.sh 对比本地与远端文件差异。
之所以不用 rsync：macOS 自带 openrsync（2.6.9）不支持 IPv6 形式的 remote 目标
（`user@[::1]:/path` 会被按冒号错误切分），因此同步走 tar over ssh，比对走本脚本。

用法：python3 file_manifest.py [根目录]   # 默认当前目录
输出：每行 "<相对路径>\t<md5>"，按路径排序。
"""

import hashlib
import os
import sys

# ⚠️ 这里的排除规则必须与 deploy.sh 中 tar_sync 的排除参数保持一致：
#   - 只在 manifest 排除、tar 不排除 → 文件会被同步，但 diff 清单看不见（漏报，更危险）
#   - 只在 tar 排除、manifest 不排除 → 清单显示「待同步」但实际不传（噪音，容易误判）
SKIP_DIRS = {".venv", "__pycache__", ".git", "node_modules",
             # 以下两项 tar_sync 也不传：本地 Agent 记忆目录 + 设计文档
             ".workbuddy", "docs"}
SKIP_NAMES = {".DS_Store", "Thumbs.db"}


def should_skip(name: str) -> bool:
    if name in SKIP_NAMES:
        return True
    # 数据库本体及其 -wal / -shm 一并跳过：WAL 是主库的一部分，
    # 把本地 WAL 同步到线上运行中的库会直接损坏数据。
    if name.startswith("quantweb.db"):
        return True
    if name.startswith("._") or name.endswith(".pyc"):
        return True
    return False


def main() -> int:
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    rows = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for fn in filenames:
            if should_skip(fn):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root)
            try:
                with open(full, "rb") as fh:
                    rows.append("%s\t%s" % (rel.replace(os.sep, "/"),
                                            hashlib.md5(fh.read()).hexdigest()))
            except OSError:
                continue
    print("\n".join(sorted(rows)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
