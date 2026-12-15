"""서류 폴더 관리 (#31, F-02). 앱에서 올린 서류를 로컬 폴더에 저장하고, 폴더를 직접 훑어 상태를 만든다.

- 서류는 PC 밖으로 나가지 않는다. 앱 → 로컬 서버(127.0.0.1) → 서류 폴더
- PDF · docx는 에이전트가 읽는 `.md`를 같은 이름으로 만든다(맨 윗줄에 자동 생성 표시). 원본은 지원서에 그대로 올린다
- 직무 태그 · 포트폴리오 묶음은 서류 폴더의 `agent_documents.yaml`에 둔다. 서버가 쓸 때마다 읽으므로 재시작이 필요 없다.
  파일이 없으면 `config.yaml`의 documents.tags · portfolio_sets를 쓴다(처음 한 번 옮겨 온다)
- 지우기는 폴더 안 `_trash/`로 옮긴다
- 글이 거의 없는 PDF 쪽은 PC 안 Windows OCR로 채운다 (#33, server/ocr.py). 그래도 못 읽으면 원본을 올려 달라고 한다
"""
from __future__ import annotations

import logging
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

import yaml

from server.config import ROOT, Settings

log = logging.getLogger(__name__)

INDEX_NAME = "agent_documents.yaml"
TRASH = "_trash"
GENERATED = "<!-- 자동 생성:"            # 자동으로 만든 .md 맨 윗줄
UPLOAD_EXTS = {".pdf", ".docx", ".doc", ".hwp", ".hwpx", ".pptx", ".zip", ".md", ".txt"}
ORIGINAL_EXTS = (".pdf", ".docx", ".doc", ".hwp", ".hwpx", ".pptx", ".zip")
TEXT_EXTS = {".pdf", ".docx"}             # 글을 뽑을 수 있는 원본
MAX_BYTES = 50 * 1024 * 1024
LOW_TEXT_PER_PAGE = 50                    # 쪽마다 이보다 적으면 이미지 PDF로 본다
LOW_TEXT_NOTE = "글을 거의 못 읽음: 글자를 고를 수 있는 원본 파일(PDF · docx)을 올려 주세요"


def doc_folder(settings: Settings) -> Path:
    raw = settings.documents.get("folder") or "docs_private"     # 기본은 레포 안 git 제외 폴더
    p = Path(raw)
    return p if p.is_absolute() else ROOT / p


# ------------------------------------------------------------------ 직무 태그 · 포트폴리오 묶음
def _empty() -> dict:
    return {"tags": {}, "portfolio_sets": {}}


def load_index(settings: Settings) -> dict:
    """{"tags": {이력서.md: [태그]}, "portfolio_sets": {이름: {resumes, files, zip}}, "source": file|config}."""
    path = doc_folder(settings) / INDEX_NAME
    if path.is_file():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return {"tags": dict(data.get("tags") or {}), "portfolio_sets": dict(data.get("portfolio_sets") or {}), "source": "file"}
    return {"tags": dict(settings.documents.get("tags") or {}),
            "portfolio_sets": dict(settings.documents.get("portfolio_sets") or {}), "source": "config"}


def save_index(settings: Settings, data: dict) -> Path:
    folder = doc_folder(settings)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / INDEX_NAME
    body = {"tags": data.get("tags") or {}, "portfolio_sets": data.get("portfolio_sets") or {}}
    head = "# 취업 비서 서류 설정 (앱 · 에이전트가 고친다). tags = 이력서별 직무 태그, portfolio_sets = 이력서와 함께 올릴 파일 묶음\n"
    path.write_text(head + yaml.safe_dump(body, allow_unicode=True, sort_keys=False), encoding="utf-8", newline="\n")
    return path


def ensure_index(settings: Settings) -> dict:
    """설정 파일이 없으면 config.yaml 값으로 만든다 (처음 한 번)."""
    idx = load_index(settings)
    if idx["source"] == "config":
        save_index(settings, idx)
        idx["source"] = "file"
    return idx


# ------------------------------------------------------------------ 글 뽑기
def extract_text(path: Path) -> tuple[str, int]:
    """원본 → (마크다운 글, 쪽 수). 쪽(PDF) 또는 제목(docx)마다 '## ' 제목을 붙여 read_document가 나눠 읽게 한다."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        import pypdf

        reader = pypdf.PdfReader(str(path))
        texts = [(page.extract_text() or "").strip() for page in reader.pages]
        return _pages_md(texts), len(texts)
    if ext == ".docx":
        import docx

        out, has_head = [], False
        for para in docx.Document(str(path)).paragraphs:
            text = para.text.strip()
            if not text:
                continue
            style = (para.style.name or "").lower() if para.style is not None else ""
            if style.startswith("heading") or style.startswith("title") or "제목" in style:
                out.append(f"\n## {text}\n")
                has_head = True
            else:
                out.append(text)
        body = "\n".join(out).strip()
        return (body if has_head else f"## 본문\n\n{body}"), 1
    raise ValueError(f"글을 뽑을 수 없는 형식: {ext}")


def _pages_md(texts: list[str]) -> str:
    return "\n\n".join(f"## {i}쪽\n\n{t}" for i, t in enumerate(texts, 1))


def _ocr_fill(path: Path, text: str) -> tuple[str, int]:
    """글이 거의 없는 쪽만 PC 안 OCR로 채운다 (#33). 돌려주는 값: (글, OCR로 채운 쪽 수)."""
    from server import ocr

    pages = re.split(r"^## \d+쪽$", text, flags=re.M)[1:]
    texts = [t.strip() for t in pages]
    weak = [i for i, t in enumerate(texts) if len(re.sub(r"\s", "", t)) < LOW_TEXT_PER_PAGE]
    if not weak or not ocr.available():
        return text, 0
    read = ocr.ocr_pdf(path, weak) or {}
    used = 0
    for i in weak:
        if i in read and len(re.sub(r"\s", "", read[i])) > len(re.sub(r"\s", "", texts[i])):
            texts[i] = read[i]
            used += 1
    return _pages_md(texts), used


def _text_chars(md: str) -> int:
    return len(re.sub(r"^##.*$|\s", "", md, flags=re.M))


def write_md(path: Path) -> dict:
    """원본 옆에 같은 이름 .md를 만든다. 직접 쓴 .md가 있으면 _trash로 옮기고 새로 만든다."""
    md_path = path.with_suffix(".md")
    try:
        text, pages = extract_text(path)
    except Exception as e:  # noqa: BLE001 (깨진 파일 · 암호 PDF)
        return {"md": None, "text_ok": False, "note": f"글을 뽑지 못함: {type(e).__name__}"}
    ocr_pages = 0
    if path.suffix.lower() == ".pdf":
        try:
            text, ocr_pages = _ocr_fill(path, text)
        except Exception as e:  # noqa: BLE001 (OCR이 안 돼도 뽑은 글은 저장)
            log.warning("OCR 실패 %s: %s", path.name, type(e).__name__)
    chars = _text_chars(text)
    if md_path.exists():
        _to_trash(md_path)
    stamp = datetime.now(UTC).astimezone().strftime("%Y-%m-%d %H:%M")
    mark = f", OCR {ocr_pages}쪽" if ocr_pages else ""
    md_path.write_text(f"{GENERATED} 원본 {path.name}, {stamp}{mark} -->\n# {path.stem}\n\n{text}\n", encoding="utf-8", newline="\n")
    low = chars < LOW_TEXT_PER_PAGE * max(pages, 1) if path.suffix.lower() == ".pdf" else chars == 0
    return {"md": md_path.name, "text_ok": not low, "chars": chars, "pages": pages, "ocr_pages": ocr_pages,
            "note": LOW_TEXT_NOTE if low else None}


# ------------------------------------------------------------------ 저장 · 지우기
def safe_name(name: str) -> str:
    n = Path(name.replace("\\", "/")).name.strip()
    n = re.sub(r'[<>:"|?*\x00-\x1f]', "_", n)
    if not n or n in {".", ".."} or n == INDEX_NAME:
        raise ValueError("파일 이름이 올바르지 않음")
    return n


def save_upload(settings: Settings, name: str, data: bytes) -> dict:
    """앱에서 올린 파일 한 개를 서류 폴더에 저장한다. 같은 이름이 있으면 옛 파일은 _trash로."""
    name = safe_name(name)
    ext = Path(name).suffix.lower()
    if ext not in UPLOAD_EXTS:
        return {"file": name, "ok": False, "error": f"받지 않는 형식: {ext or '확장자 없음'}"}
    if len(data) > MAX_BYTES:
        return {"file": name, "ok": False, "error": f"파일이 너무 큼 ({len(data) // (1024 * 1024)}MB, 최대 {MAX_BYTES // (1024 * 1024)}MB)"}
    folder = doc_folder(settings)
    folder.mkdir(parents=True, exist_ok=True)
    ensure_index(settings)
    path = folder / name
    replaced = path.exists()
    if replaced:
        _to_trash(path)
    path.write_bytes(data)
    out = {"file": name, "ok": True, "replaced": replaced}
    if ext in TEXT_EXTS:
        out.update(write_md(path))
    return out


def _to_trash(path: Path) -> Path:
    trash = path.parent / TRASH
    trash.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = trash / f"{stamp}_{path.name}"
    shutil.move(str(path), dest)
    return dest


def trash_file(settings: Settings, name: str) -> dict:
    """서류 하나를 _trash로 옮긴다. 원본이면 자동 생성 .md도 같이."""
    name = safe_name(name)
    folder = doc_folder(settings)
    path = folder / name
    if not path.is_file():
        return {"ok": False, "error": f"서류 폴더에 없는 파일: {name}"}
    moved = [_to_trash(path).name]
    md = path.with_suffix(".md")
    if path.suffix.lower() != ".md" and md.is_file() and _is_generated(md):
        moved.append(_to_trash(md).name)
    return {"ok": True, "moved": moved}


def reextract(settings: Settings, name: str) -> dict:
    """원본에서 .md를 다시 만든다 (원본이 글보다 새로울 때)."""
    path = doc_folder(settings) / safe_name(name)
    if not path.is_file() or path.suffix.lower() not in TEXT_EXTS:
        return {"ok": False, "error": f"글을 뽑을 수 있는 원본이 아님: {name}"}
    return {"ok": True, "file": path.name, **write_md(path)}


def _is_generated(md: Path) -> bool:
    try:
        with md.open(encoding="utf-8") as f:
            return f.readline().startswith(GENERATED)
    except OSError:
        return False


def _ocr_pages(md: Path) -> int:
    """자동 생성 표시에 적힌 OCR 쪽 수 (#33)."""
    try:
        with md.open(encoding="utf-8") as f:
            m = re.search(r", OCR (\d+)쪽 -->", f.readline())
    except OSError:
        return 0
    return int(m.group(1)) if m else 0


def _low_text(md: Path) -> bool:
    """자동 생성 .md(PDF에서 뽑은 글)가 쪽 수에 비해 글이 거의 없는지."""
    text = md.read_text(encoding="utf-8")
    pages = len(re.findall(r"^## \d+쪽$", text, flags=re.M))
    body = text.split("\n", 2)[-1]                     # 자동 생성 표시 · 제목 줄 빼고
    return _text_chars(body) < LOW_TEXT_PER_PAGE * max(pages, 1)


# ------------------------------------------------------------------ 폴더 상태
def scan(settings: Settings) -> dict:
    """서류 폴더를 직접 훑은 상태. 앱 설정 > 서류가 매번 부른다."""
    folder = doc_folder(settings)
    idx = load_index(settings)
    tags, sets = idx["tags"], idx["portfolio_sets"]
    in_sets = {f: name for name, spec in sets.items() for f in spec.get("files") or []}
    set_of_resume = {r: name for name, spec in sets.items() for r in spec.get("resumes") or []}
    private_name = (settings.profile_values().get("name") or "").strip()
    files = sorted(p for p in folder.iterdir() if p.is_file() and p.name != INDEX_NAME) if folder.is_dir() else []
    names = {p.name for p in files}

    def mtime(p: Path) -> str:
        return datetime.fromtimestamp(p.stat().st_mtime, UTC).isoformat()

    docs = []
    for p in files:
        ext = p.suffix.lower()
        if ext not in UPLOAD_EXTS:
            continue
        stem_md = p.with_suffix(".md")
        original = next((p.with_suffix(e) for e in ORIGINAL_EXTS if p.with_suffix(e).is_file()), None) if ext == ".md" else None
        if ext == ".md" and original is not None:
            continue                          # 원본이 있는 .md는 원본 줄에 붙여 보인다
        kind = "resume" if (stem_md.name in tags or p.name in tags) else "portfolio" if p.name in in_sets else "other"
        warn = []
        has_md = ext == ".md" or stem_md.is_file()
        if ext == ".md" and kind == "resume":
            warn.append("원본 PDF가 없어 지원서에 올릴 수 없음")
        if ext in TEXT_EXTS and not stem_md.is_file():
            warn.append("에이전트가 읽을 글(.md)이 없음")
        if ext in ORIGINAL_EXTS and stem_md.is_file() and p.stat().st_mtime > stem_md.stat().st_mtime + 1:
            warn.append("원본이 글(.md)보다 새로움: 내용이 다를 수 있음")
        if ext == ".pdf" and stem_md.is_file() and _is_generated(stem_md) and _low_text(stem_md):
            warn.append(LOW_TEXT_NOTE)
        if private_name and private_name in p.name:
            warn.append("파일 이름에 이름이 있음 (회사에 그대로 보임)")
        if kind == "other" and ext in (".md", *ORIGINAL_EXTS) and ext != ".zip":
            warn.append("태그 · 묶음이 없어 지원에 안 씀")
        key = stem_md.name if (ext != ".md" and stem_md.name in tags) else p.name
        docs.append({
            "file": p.name, "ext": ext, "size": p.stat().st_size, "modified": mtime(p),
            "kind": kind, "tags": tags.get(key, []), "set": set_of_resume.get(key) or in_sets.get(p.name),
            "md": stem_md.name if has_md and ext != ".md" else None,
            "md_generated": _is_generated(stem_md) if stem_md.is_file() else False,
            "ocr": _ocr_pages(stem_md) if ext == ".pdf" and stem_md.is_file() else 0,
            "warnings": warn,
        })
    missing = [{"file": f, "where": "직무 태그"} for f in tags if f not in names]
    for name, spec in sets.items():
        missing += [{"file": f, "where": f"포트폴리오 묶음 '{name}'"} for f in (spec.get("files") or []) if f not in names]
    return {"folder": str(folder), "exists": folder.is_dir(), "index_source": idx["source"], "documents": docs,
            "missing": missing, "portfolio_sets": sets}
