"""어댑터 고르기 (3번 문서 4장): 설정의 sources · mail · calendar 값으로 구현체를 만든다."""
from __future__ import annotations

from server.adapters.job_source import JobSource


def get_job_source(source_id: str, settings, *, headless: bool = True) -> JobSource:
    if source_id == "test_site":
        from server.adapters.test_site import TestSiteSource

        return TestSiteSource(settings.test_site_url, settings.browser_profile_dir, headless=headless)
    if source_id == "saramin":
        raise NotImplementedError("SaraminSource는 이슈 #11 (실제 연결)")
    raise ValueError(f"알 수 없는 출처: {source_id}")
