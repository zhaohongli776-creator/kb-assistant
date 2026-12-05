r"""一键自检：从任何目录都能跑对的那条命令。

为什么需要它：`python -m pytest -q` 的 rootdir 取**当前目录**。在 `D:\` 里跑，
pytest 会把整个盘的项目都收进来，撞上别人的脚本就抛 INTERNALERROR——和本项目
一点关系都没有，但看起来像本项目坏了。这个脚本只做两件事：切到仓库根、报告
数据库状态，然后在那里跑全量测试。

    python scripts/check.py
    python scripts/check.py -k chunks      # 其余参数原样转给 pytest
"""
from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PG_PORT = 5432


def pg_reachable(host: str = "127.0.0.1", port: int = PG_PORT, timeout: float = 1.0) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def main(argv: list[str]) -> int:
    # 行缓冲：pytest 直接把结果写进继承的 stdout，本文件的 print 若还攒在缓冲区里，
    # 屏幕上的顺序就会反过来（先把测试结果刷出来，标题才跟着出现）。
    sys.stdout.reconfigure(line_buffering=True)

    print(f"仓库     {ROOT}")
    print(f"解释器   {sys.executable}")
    if pg_reachable():
        print(f"数据库   127.0.0.1:{PG_PORT} 可连")
    else:
        print(
            f"数据库   127.0.0.1:{PG_PORT} 不通 —— 先跑 scripts\\pg.ps1 start；"
            "否则 17 条真库测试会 skip，skip 不算通过"
        )

    cmd = [sys.executable, "-m", "pytest", "-q", *argv]
    print(f"测试     {' '.join(cmd[1:])}\n")
    return subprocess.call(cmd, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
