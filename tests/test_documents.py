"""서류 폴더 관리 (#31): 앱에서 올린 서류 저장 · 글 뽑기 · 폴더 상태 · 태그 파일."""
import os
import shutil
import time
from pathlib import Path

import docx
import yaml

from server import documents
from server.config import ROOT, Settings
from server.tools import apply_tools


def make_settings(tmp_path: Path, **docs) -> Settings:
    return Settings(documents={"folder": str(tmp_path / "docs"), **docs}, profile={"name": "홍길동"})


def make_docx(path: Path) -> bytes:
    d = docx.Document()
    d.add_heading("경력", level=1)
    d.add_paragraph("데이터 분석 3년, 파이썬 · SQL")
    d.add_heading("프로젝트", level=1)
    d.add_paragraph("추천 모델 개발")
    d.save(str(path))
    return path.read_bytes()


def test_index_moves_from_config_and_is_read_every_time(tmp_path):
    s = make_settings(tmp_path, tags={"resume_a.md": ["데이터"]},
                      portfolio_sets={"기본": {"resumes": ["resume_a.md"], "files": ["pf.pdf"]}})
    assert documents.load_index(s)["source"] == "config"
    idx = documents.ensure_index(s)                      # 처음 한 번 파일로 옮긴다
    assert idx["source"] == "file" and (tmp_path / "docs" / documents.INDEX_NAME).is_file()
    idx["tags"]["resume_b.md"] = ["기획"]
    documents.save_index(s, idx)
    assert apply_tools.resume_files(s) == {"resume_a.md": ["데이터"], "resume_b.md": ["기획"]}   # 재시작 없이 바로
    assert "기본" in documents.load_index(s)["portfolio_sets"]


def test_upload_docx_makes_md_and_scan_shows_state(tmp_path):
    s = make_settings(tmp_path, tags={"resume_a.md": ["데이터"]})
    data = make_docx(tmp_path / "src.docx")
    r = documents.save_upload(s, "resume_a.docx", data)
    assert r["ok"] and r["md"] == "resume_a.md" and r["text_ok"] is True
    md = (tmp_path / "docs" / "resume_a.md").read_text(encoding="utf-8")
    assert md.startswith(documents.GENERATED) and "## 경력" in md and "## 프로젝트" in md
    assert apply_tools.find_section(md, "경력") is not None           # read_document가 나눠 읽을 수 있다
    st = documents.scan(s)
    row = next(d for d in st["documents"] if d["file"] == "resume_a.docx")
    assert row["kind"] == "resume" and row["tags"] == ["데이터"] and row["md"] == "resume_a.md" and row["md_generated"]
    assert not any(d["file"] == "resume_a.md" for d in st["documents"])  # 원본이 있는 .md는 원본 줄에 붙는다
    assert apply_tools.original_file(s, "resume_a.md") == tmp_path / "docs" / "resume_a.docx"


def test_upload_pdf_and_replace_goes_to_trash(tmp_path):
    s = make_settings(tmp_path)
    pdf = (ROOT / "test_data/persona/docs/resume_data.pdf").read_bytes()
    r1 = documents.save_upload(s, "cv.pdf", pdf)
    assert r1["ok"] and r1["md"] == "cv.md" and r1["pages"] == 1
    assert r1["text_ok"] is False                                         # 테스트 PDF는 글이 거의 없다
    row = next(d for d in documents.scan(s)["documents"] if d["file"] == "cv.pdf")
    assert documents.LOW_TEXT_NOTE in row["warnings"]                    # 다시 열어도 경고가 남는다
    r2 = documents.save_upload(s, "cv.pdf", pdf)
    assert r2["replaced"] is True
    trash = list((tmp_path / "docs" / documents.TRASH).iterdir())
    assert any(p.name.endswith("_cv.pdf") for p in trash) and any(p.name.endswith("_cv.md") for p in trash)


def test_image_pdf_pages_filled_by_local_ocr(tmp_path, monkeypatch):
    """#33: 글이 거의 없는 쪽만 PC 안 OCR로 채운다. OCR 엔진은 가짜로 바꿔 돌린다."""
    from server import ocr

    asked = []
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "ocr_pdf", lambda path, pages: asked.append(pages) or {i: "이미지에서 읽은 글 " * 10 for i in pages})
    s = make_settings(tmp_path)
    r = documents.save_upload(s, "pf.pdf", (ROOT / "test_data/persona/docs/resume_data.pdf").read_bytes())
    assert asked == [[0]] and r["ocr_pages"] == 1 and r["text_ok"] is True and r["note"] is None
    md = (tmp_path / "docs" / "pf.md").read_text(encoding="utf-8")
    assert ", OCR 1쪽 -->" in md.splitlines()[0] and "이미지에서 읽은 글" in md
    row = next(d for d in documents.scan(s)["documents"] if d["file"] == "pf.pdf")
    assert row["ocr"] == 1 and documents.LOW_TEXT_NOTE not in row["warnings"]


def test_ocr_unavailable_keeps_text_and_asks_for_original(tmp_path, monkeypatch):
    from server import ocr

    monkeypatch.setattr(ocr, "available", lambda: False)
    s = make_settings(tmp_path)
    r = documents.save_upload(s, "pf.pdf", (ROOT / "test_data/persona/docs/resume_data.pdf").read_bytes())
    assert r["ocr_pages"] == 0 and r["note"] == documents.LOW_TEXT_NOTE


def test_upload_rejects_bad_names_and_types(tmp_path):
    s = make_settings(tmp_path)
    assert documents.save_upload(s, "run.exe", b"x")["ok"] is False
    r = documents.save_upload(s, "..\\..\\evil.pdf", b"%PDF-broken")    # 폴더 밖으로 못 나간다
    assert r["ok"] and (tmp_path / "docs" / "evil.pdf").is_file() and r["text_ok"] is False
    for bad in ("", "..", documents.INDEX_NAME):
        try:
            documents.save_upload(s, bad, b"x")
            raise AssertionError(bad)
        except ValueError:
            pass


def test_scan_warnings(tmp_path):
    s = make_settings(tmp_path, tags={"resume_a.md": ["데이터"], "gone.md": ["기획"]},
                      portfolio_sets={"기본": {"resumes": ["resume_a.md"], "files": ["pf_missing.pdf"]}})
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "resume_a.md").write_text("# 이력서\n## 경력\n", encoding="utf-8")      # 원본 PDF 없음
    (folder / "홍길동_자소서.md").write_text("# 자소서\n", encoding="utf-8")            # 태그 없음 + 이름 들어감
    shutil.copy(ROOT / "test_data/persona/docs/resume_data.pdf", folder / "old.pdf")
    (folder / "old.md").write_text("# old\n", encoding="utf-8")
    t = time.time()
    os.utime(folder / "old.md", (t - 100, t - 100))                                    # 원본이 글보다 새로움
    st = documents.scan(s)
    by = {d["file"]: d for d in st["documents"]}
    assert "원본 PDF가 없어 지원서에 올릴 수 없음" in by["resume_a.md"]["warnings"]
    assert by["resume_a.md"]["set"] == "기본"
    assert any("이름" in w for w in by["홍길동_자소서.md"]["warnings"])
    assert any("태그" in w for w in by["홍길동_자소서.md"]["warnings"])
    assert any("새로움" in w for w in by["old.pdf"]["warnings"])
    assert {m["file"] for m in st["missing"]} == {"gone.md", "pf_missing.pdf"}
    assert documents.reextract(s, "old.pdf")["ok"]
    assert not any("새로움" in w for w in next(d for d in documents.scan(s)["documents"] if d["file"] == "old.pdf")["warnings"])


def test_trash_moves_generated_md_too(tmp_path):
    s = make_settings(tmp_path)
    documents.save_upload(s, "a.docx", make_docx(tmp_path / "src.docx"))
    r = documents.trash_file(s, "a.docx")
    assert r["ok"] and len(r["moved"]) == 2
    assert not (tmp_path / "docs" / "a.docx").exists() and not (tmp_path / "docs" / "a.md").exists()
    assert yaml.safe_load((tmp_path / "docs" / documents.INDEX_NAME).read_text(encoding="utf-8")) == {"tags": {}, "portfolio_sets": {}}
