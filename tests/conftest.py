"""공용 픽스처: 임시 DB 스키마, 테스트 사이트 서버."""
from __future__ import annotations

import os

import pytest

from server.config import load_settings

load_settings()
DB_URL = os.environ.get("DATABASE_URL", "").strip()
needs_db = pytest.mark.skipif(not DB_URL, reason="DATABASE_URL 없음")


@pytest.fixture(scope="module")
def schema():
    """공유 Supabase DB를 더럽히지 않게 임시 스키마(test_xxxx)에 마이그레이션을 적용하고 끝나면 지운다."""
    if not DB_URL:
        pytest.skip("DATABASE_URL 없음")
    from server.db.testing import temp_schema

    with temp_schema(url=DB_URL) as name:
        yield name


from test_site.runner import free_port, run_site  # noqa: E402,F401 (테스트 · 채점이 여기서 가져다 쓴다)
