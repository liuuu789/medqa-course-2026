"""独立备份调度器：python -m backup.scheduler 常驻，每 10 分钟检查一次。"""
from __future__ import annotations

from apscheduler.schedulers.blocking import BlockingScheduler

from backup.backup import run_backup
from backup.healthcheck import pulse
from config import BACKUP_CRON_HOUR

if __name__ == "__main__":
    sched = BlockingScheduler(timezone="Asia/Shanghai")
    sched.add_job(lambda: run_backup("scheduler"), "cron", hour=BACKUP_CRON_HOUR, minute=0)
    print(f"[backup] scheduler started, daily {BACKUP_CRON_HOUR}:00", flush=True)
    pulse()
    sched.add_job(pulse, "interval", seconds=30, max_instances=1, coalesce=True)
    sched.start()
