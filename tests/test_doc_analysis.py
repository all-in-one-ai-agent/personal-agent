"""#33 서류 분석: 기록 도구의 근거 대조 · 제안 적용 · 작업 흐름 (API를 부르지 않는 테스트만)."""
from __future__ import annotations

import shutil

import pytest
import yaml
from conftest import needs_db

from server import documents
from server.config import ROOT, Settings
from server.jobs import doc_analysis
from server.jobs.doc_analysis import analyze_documents
from server.tools import analysis_tools, apply_tools
from server.tools.apply_tools import ApplyRuntime, mask_private

PERSONA = ROOT / "test_data/persona/docs"


def make_settings(tmp_path, **docs) -> Settings:
    folder = tmp_path / "docs"
    folder.mkdir()
    for name in ("resume_data.md", "resume_data.pdf", "portfolio.md", "portfolio.pdf", "self_intro.md"):
        shutil.copy(PERSONA / name, folder / name)
    profile = yaml.safe_load((ROOT / "test_data/persona/profile.yaml").read_text(encoding="utf-8"))["profile"]
    return Settings(documents={"folder": str(folder), **docs}, profile=profile)


@pytest.fixture
def rt(tmp_path):
    s = make_settings(tmp_path)
    r = ApplyRuntime(settings=s, source=None, browser=None, answers_dir=tmp_path / "answers")
    token = apply_tools.current_apply.set(r)
    yield r
    apply_tools.current_apply.reset(token)


def test_read_documents_masks_and_caps(rt):
    rt.settings.limits.analysis_doc_chars = 200
    r = analysis_tools.read_documents(["resume_data.md", "nope.md"])
    first, missing = r["data"]["documents"]
    assert "가상구직자" not in first["text"] and "010-0000-0000" not in first["text"] and "[profile.name]" in first["text"]
    assert len(first["text"]) == 200 and first["truncated"] is True and missing["error"] == "NOT_FOUND"


def test_read_documents_shares_total_cap(rt):
    """#35: 합계 상한에 걸려도 뒤쪽 서류가 0자가 되지 않는다. 짧은 서류가 남긴 몫은 긴 서류가 쓴다."""
    rt.settings.limits.analysis_doc_chars = 10_000
    rt.settings.limits.analysis_total_chars = 900
    files = ["resume_data.md", "portfolio.md", "self_intro.md"]
    docs = analysis_tools.read_documents(files)["data"]["documents"]
    sizes = [len(d["text"]) for d in docs]
    assert [d["file"] for d in docs] == files and all(n > 0 for n in sizes) and sum(sizes) <= 900
    full = {f: len(analysis_tools.masked_text(rt.settings, f)) for f in files}
    assert all(n == full[d["file"]] or n >= 900 // 3 for n, d in zip(sizes, docs, strict=True))


def test_mask_name_with_ocr_spacing(rt):
    assert mask_private("성명 가 상 구\n직자 입니다", rt.settings) == "성명 [profile.name] 입니다"


def test_record_checks_evidence_and_values(rt):
    r = analysis_tools.record_document_analysis(
        resumes=[{"file": "resume_data.md", "tags": ["데이터 분석"], "reason": "희망 직무", "quote": "희망 직무: 데이터 분석"},
                 {"file": "self_intro.md", "tags": ["기획"], "quote": "서류에 없는 문장입니다"}],
        portfolio_sets=[{"name": "데이터", "resumes": ["resume_data.md"], "files": ["portfolio.md"]},
                        {"name": "빈 묶음", "resumes": ["없는.md"], "files": ["portfolio.md"]}],
        criteria=[{"field": "keywords", "value": ["데이터 분석"], "file": "resume_data.md", "quote": "희망 직무:  데이터 분석"},
                  {"field": "max_experience_years", "value": 4, "file": "resume_data.md", "quote": "2021.03 ~ 2023.02 (2년)"},
                  {"field": "regions", "value": ["판교"], "file": "resume_data.md", "quote": "희망 직무: 데이터 분석"},
                  {"field": "auto_submit", "value": True, "file": "resume_data.md", "quote": "희망 직무: 데이터 분석"}])
    assert r["ok"] and r["error"]["code"] == "PARTIAL"
    assert r["data"]["saved"] == {"resumes": 1, "portfolio_sets": 1, "criteria": 2}
    reasons = {(x["kind"], x.get("file") or x.get("name") or x.get("field")): x["reason"] for x in r["data"]["rejected"]}
    assert "글자 그대로 없음" in reasons[("resume", "self_intro.md")]
    assert "이력서가 없음" in reasons[("portfolio_set", "빈 묶음")]
    assert "시 · 도" in reasons[("criteria", "regions")] and ("criteria", "auto_submit") in reasons
    data = analysis_tools.load_suggestions(rt.settings)
    assert data["portfolio_sets"][0]["files"] == ["portfolio.pdf"]          # .md를 고르면 원본으로 바꾼다
    # 두 번째 호출은 같은 항목을 바꾼다(쌓지 않는다)
    analysis_tools.record_document_analysis(criteria=[{"field": "keywords", "value": ["데이터 분석", "게임 기획"],
                                                       "file": "resume_data.md", "quote": "희망 직무: 데이터 분석"}])
    data = analysis_tools.load_suggestions(rt.settings)
    assert [c["value"] for c in data["criteria"] if c["field"] == "keywords"] == [["데이터 분석", "게임 기획"]]


def test_analyze_job_records_and_adds_profile_region(tmp_path, monkeypatch):
    s = make_settings(tmp_path)
    monkeypatch.setattr(documents, "write_md", lambda p: {"md": p.with_suffix(".md").name, "ocr_pages": 0, "text_ok": True})
    monkeypatch.setattr(doc_analysis, "_current_regions", lambda: None)   # 지금 조건에 지역이 없는 사용자
    (tmp_path / "docs" / "new.docx").write_bytes(b"x")     # 글이 없는 원본은 먼저 글을 뽑는다
    seen = []

    def fake_agent(msg):
        seen.append(apply_tools.current_apply.get() is not None)
        analysis_tools.record_document_analysis(resumes=[{"file": "resume_data.md", "tags": ["데이터 분석"],
                                                          "quote": "희망 직무: 데이터 분석"}])
        return {"messages": []}

    r = analyze_documents(s, invoke=fake_agent)
    assert r["status"] == "done" and seen == [True] and [p["file"] for p in r["prepared"]] == ["new.docx"]
    data = analysis_tools.load_suggestions(s)
    region = next(c for c in data["criteria"] if c["field"] == "regions")
    assert region["value"] == ["서울"] and region["source"] == "profile" and data["status"] == "done"
    data["criteria"] = []
    analysis_tools.add_profile_region(s, data, ["경기 성남시"])          # 이미 정한 지역은 좁히지 않는다
    assert data["criteria"] == []


def test_analyze_job_fails_when_nothing_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(doc_analysis, "_current_regions", lambda: None)
    s = make_settings(tmp_path)
    r = analyze_documents(s, invoke=lambda msg: {"messages": []})
    assert r["status"] == "failed" and analysis_tools.load_suggestions(s)["status"] == "failed"


def test_apply_tags_and_sets_only_what_was_picked(rt):
    s = rt.settings
    analysis_tools.record_document_analysis(
        resumes=[{"file": "resume_data.md", "tags": ["데이터 분석"], "quote": "희망 직무: 데이터 분석"}],
        portfolio_sets=[{"name": "데이터", "resumes": ["resume_data.md"], "files": ["portfolio.pdf"]}])
    assert analysis_tools.apply_suggestions(s, {"resumes": ["resume_data.md"]})["ok"] is False   # 분석이 끝나기 전
    data = analysis_tools.load_suggestions(s)
    data["status"] = "done"
    analysis_tools.save_suggestions(s, data)
    r = analysis_tools.apply_suggestions(s, {"resumes": ["resume_data.md"]})
    idx = documents.load_index(s)
    assert r["ok"] and idx["tags"] == {"resume_data.md": ["데이터 분석"]} and idx["portfolio_sets"] == {}
    analysis_tools.apply_suggestions(s, {"portfolio_sets": ["데이터"]})
    assert documents.load_index(s)["portfolio_sets"]["데이터"] == {"resumes": ["resume_data.md"], "files": ["portfolio.pdf"]}
    assert analysis_tools.load_suggestions(s)["applied"]["resumes"] == ["resume_data.md"]


@needs_db
def test_apply_criteria_keeps_other_fields(rt, schema):
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.seed import load_criteria_file, seed_criteria

    with connection() as conn:
        seed_criteria(conn, load_criteria_file("test_data/persona/criteria.yaml"))
        auto_before = repo.get_app_settings(conn)["auto_submit"]
    analysis_tools.record_document_analysis(criteria=[{"field": "keywords", "value": ["데이터 분석"],
                                                       "file": "resume_data.md", "quote": "희망 직무: 데이터 분석"}])
    data = analysis_tools.load_suggestions(rt.settings)
    data["status"] = "done"
    analysis_tools.save_suggestions(rt.settings, data)
    r = analysis_tools.apply_suggestions(rt.settings, {"criteria": ["keywords"]})
    with connection() as conn:
        c = repo.get_active_criteria(conn)
        assert repo.get_app_settings(conn)["auto_submit"] == auto_before      # 자동 지원은 안 건드린다
    assert r["ok"] and c["keywords"] == ["데이터 분석"] and c["regions"] == ["서울", "경기 성남시"]
    assert c["min_salary_manwon"] == 3200 and c["exclude_companies"] == ["우주대행"]


def test_record_tells_what_is_not_saved_yet(rt):
    """#37: 저장을 나눠 부를 때 빠뜨린 부분(특히 criteria)을 도구 결과로 알려 준다."""
    r = analysis_tools.record_document_analysis(
        resumes=[{"file": "resume_data.md", "tags": ["데이터 분석"], "quote": "희망 직무: 데이터 분석"}])
    assert r["data"]["not_saved_yet"] == ["portfolio_sets", "criteria"] and "criteria" in r["data"]["next"]
    r = analysis_tools.record_document_analysis(
        portfolio_sets=[{"name": "데이터", "resumes": ["resume_data.md"], "files": ["portfolio.md"]}],
        criteria=[{"field": "keywords", "value": ["데이터 분석"], "file": "resume_data.md", "quote": "희망 직무: 데이터 분석"}])
    assert "not_saved_yet" not in r["data"]


def test_keywords_filled_from_resume_tags_when_missing():
    """#37: 에이전트가 키워드 제안을 빠뜨리면 근거가 대조된 이력서 태그로 채운다. 이미 있으면 그대로."""
    ev = {"file": "a.md", "quote": "희망 직무: 데이터 분석"}
    data = {"resumes": [{"file": "a.md", "tags": ["데이터 분석"], "evidence": ev},
                        {"file": "b.md", "tags": ["게임 기획", "데이터 분석"], "evidence": None}], "criteria": []}
    analysis_tools.add_keywords_from_resumes(data)
    kw = data["criteria"][0]
    assert kw["value"] == ["데이터 분석", "게임 기획"] and kw["source"] == "resume_tags" and kw["evidence"] == ev
    analysis_tools.add_keywords_from_resumes(data)
    assert len(data["criteria"]) == 1
