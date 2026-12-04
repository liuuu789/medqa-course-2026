"""独立备份调度器健康检查，以定期心跳判断调度循环是否在运行。"""
from __future__ import annotations
import time
from config import BACKUP_HEARTBEAT

def pulse():
    BACKUP_HEARTBEAT.parent.mkdir(parents=True, exist_ok=True)
    BACKUP_HEARTBEAT.write_text(str(time.time()), encoding="utf-8")

def healthy():
    try:
        return 0 <= time.time() - float(BACKUP_HEARTBEAT.read_text(encoding="utf-8")) < 100
    except (OSError, ValueError):
        return False

if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
