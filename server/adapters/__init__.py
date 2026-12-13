"""어댑터 고르기 (3번 문서 4장): 설정의 sources · mail · calendar 값으로 구현체를 만든다."""
from __future__ import annotations

from server.adapters.job_source import JobSource


def get_job_source(source_id: str, settings, *, headless: bool = True) -> JobSource:
    if source_id == "test_site":
        from server.adapters.test_site import TestSiteSource

        return TestSiteSource(settings.test_site_url, settings.browser_profile_dir, headless=headless)
    if source_id == "saramin":
        from server.adapters.saramin import SaraminSource

        return SaraminSource(settings.path(settings.saramin_profile_dir), channel=settings.saramin_browser_channel or None,
                             min_interval_sec=settings.limits.source_request_sec)
    raise ValueError(f"알 수 없는 출처: {source_id}")
