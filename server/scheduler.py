"""스케줄러 (4번 문서 6장, #10). 프로세스 하나 안에서 돌고, 같은 작업은 동시에 하나만 돈다.

| 작업 | 주기 |
| 수집 → 공고 처리 | app_settings.collect_interval_min (기본 90분) |
| 메일 → 면접 준비 | limits.mail_poll_minutes (기본 10분) |
| 애매 묶음 알림 | 매일 app_settings.review_batch_time (KST) |
| 멈춤 기한 확인 | 10분 |
| 상세 원문 정리 | 매일 04:00 KST |
"""
from __future__ import annotations

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from server.core import Core
from server.db import repo
from server.db.conn import connection

TZ = "Asia/Seoul"


def build_scheduler(core: Core) -> BackgroundScheduler:
    with connection() as conn:
        st = repo.get_app_settings(conn)
    review = st["review_batch_time"]
    sch = BackgroundScheduler(timezone=TZ, job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300})

    def mail_then_prep():
        core.mail("schedule")
        core.prep("schedule")

    sch.add_job(lambda: core.collect("schedule"), IntervalTrigger(minutes=st["collect_interval_min"]), id="collect")
    sch.add_job(mail_then_prep, IntervalTrigger(minutes=core.settings.limits.mail_poll_minutes), id="mail")
    sch.add_job(lambda: core.review_batch("schedule"), CronTrigger(hour=review.hour, minute=review.minute, timezone=TZ),
                id="review_batch")
    sch.add_job(lambda: core.check_pause("schedule"), IntervalTrigger(minutes=10), id="check_pause")
    sch.add_job(lambda: core.cleanup_details("schedule"), CronTrigger(hour=4, minute=0, timezone=TZ), id="cleanup")
    return sch


def reschedule(sch: BackgroundScheduler, changed: dict) -> list[str]:
    """앱에서 바꾼 수집 간격 · 애매 묶음 시각을 돌고 있는 스케줄러에 반영한다. 바꾼 작업 id를 돌려준다."""
    done = []
    if changed.get("collect_interval_min"):
        sch.reschedule_job("collect", trigger=IntervalTrigger(minutes=int(changed["collect_interval_min"])))
        done.append("collect")
    if changed.get("review_batch_time"):
        t = changed["review_batch_time"]
        hour, minute = (t.hour, t.minute) if hasattr(t, "hour") else map(int, str(t).split(":")[:2])
        sch.reschedule_job("review_batch", trigger=CronTrigger(hour=hour, minute=minute, timezone=TZ))
        done.append("review_batch")
    return done


def job_times(sch: BackgroundScheduler | None) -> dict[str, str | None]:
    """작업 id → 다음 실행 시각(ISO). 스케줄러가 없으면 빈 사전."""
    if sch is None:
        return {}
    return {j.id: j.next_run_time.isoformat() if j.next_run_time else None for j in sch.get_jobs()}
