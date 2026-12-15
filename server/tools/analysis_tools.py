"""서류 분석 도구 (#33, F-01 · F-02 · F-33): read_documents · record_document_analysis, 그리고 제안 적용.

LLM이 보는 설명(docstring)은 registry.py에 있다. 여기는 동작만.
- 서류 글은 개인 값을 [profile.키]로 가려서 준다 (read_document와 같은 mask_private)
- 제안마다 근거 문장(서류 원문 그대로)을 받고, 코드가 가린 서류 글과 대조해 없으면 그 항목을 뺀다
- 제안은 서류 폴더의 agent_suggestions.json에만 쓴다. 실제 설정(태그 · 묶음 · 조건)은 사용자가 앱에서 고른 것만 바뀐다
- 자동 지원(app_settings.auto_submit)은 어떤 경우에도 건드리지 않는다 (12/15 사용자 결정)
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from server.config import Settings
from server.db.repo import err, ok
from server.documents import ORIGINAL_EXTS, doc_folder, ensure_index, load_index, save_index
from server.tools.apply_tools import _read_doc, _rt, mask_private

SUGGEST_NAME = "agent_suggestions.json"
CRITERIA_KEYS = ["keywords", "regions", "max_experience_years", "employment_types", "min_salary_manwon"]
EMPLOYMENT_TYPES = ["정규직", "계약직", "인턴", "파견직", "프리랜서", "아르바이트"]
SIDO = {"서울": "서울", "부산": "부산", "대구": "대구", "인천": "인천", "광주": "광주", "대전": "대전", "울산": "울산",
        "세종": "세종", "경기": "경기", "강원": "강원", "충청북": "충북", "충북": "충북", "충청남": "충남", "충남": "충남",
        "전라북": "전북", "전북": "전북", "전라남": "전남", "전남": "전남", "경상북": "경북", "경북": "경북",
        "경상남": "경남", "경남": "경남", "제주": "제주"}
MAX_TAGS, MAX_TAG_CHARS, MIN_QUOTE_CHARS = 5, 20, 4


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _squash(t: str) -> str:
    return re.sub(r"\s+", "", t or "")


# ------------------------------------------------------------------ 제안 파일
def suggestion_path(settings: Settings) -> Path:
    return doc_folder(settings) / SUGGEST_NAME


def load_suggestions(settings: Settings) -> dict | None:
    p = suggestion_path(settings)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def save_suggestions(settings: Settings, data: dict) -> None:
    p = suggestion_path(settings)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")


def empty_suggestions() -> dict:
    return {"status": "running", "started_at": _now(), "finished_at": None, "error": None,
            "resumes": [], "portfolio_sets": [], "criteria": [], "rejected": [], "applied": {}}


# ------------------------------------------------------------------ 서류 읽기
def _original_of(folder: Path, md_name: str) -> str | None:
    stem = Path(md_name).stem
    return next((stem + e for e in ORIGINAL_EXTS if (folder / (stem + e)).is_file()), None)


def masked_text(settings: Settings, file: str) -> str | None:
    text = _read_doc(settings, file)
    if text is None:
        return None
    return mask_private("\n".join(line for line in text.splitlines() if not line.startswith("<!--")), settings)


def read_documents(files: list[str]) -> dict:
    s = _rt().settings
    per, total = s.limits.analysis_doc_chars, s.limits.analysis_total_chars
    texts = {f: masked_text(s, f) for f in dict.fromkeys(files)}
    # 합계 상한을 서류 수로 나눠 모두 조금씩 읽는다. 짧은 서류가 남긴 몫은 긴 서류에 돌린다 (#35)
    room, left = {}, total
    found = sorted((f for f, t in texts.items() if t is not None), key=lambda f: len(texts[f]))
    for i, f in enumerate(found):
        room[f] = min(len(texts[f]), per, left // (len(found) - i))
        left -= room[f]
    out = []
    for f, text in texts.items():
        if text is None:
            out.append({"file": f, "error": "NOT_FOUND"})
        else:
            out.append({"file": f, "text": text[:room[f]], "truncated": len(text) > room[f]})
    return ok({"documents": out, "note": "글은 쪽마다 '## n쪽'으로 나뉜다. 이름 · 연락처는 [profile.키]로 가려져 있다"})


# ------------------------------------------------------------------ 기록
def _clean_tags(raw: Any) -> list[str]:
    tags = [str(t).strip() for t in (raw or []) if str(t).strip()]
    return list(dict.fromkeys(t for t in tags if len(t) <= MAX_TAG_CHARS))[:MAX_TAGS]


def _criteria_value(field: str, value: Any) -> Any:
    """값 모양 검사. 틀리면 ValueError."""
    if field in ("keywords", "regions"):
        vals = _clean_tags(value if isinstance(value, list) else [value])
        if not vals:
            raise ValueError("빈 목록")
        if field == "regions":
            vals = [v for v in vals if v.split(" ")[0] in SIDO.values()]
            if not vals:
                names = ", ".join(sorted(set(SIDO.values())))
                raise ValueError(f"지역은 시 · 도 이름으로 시작해야 함 (예: 서울, 경기 성남시). 쓸 수 있는 시 · 도: {names}")
        return vals
    if field == "employment_types":
        vals = [v for v in _clean_tags(value if isinstance(value, list) else [value]) if v in EMPLOYMENT_TYPES]
        if not vals:
            raise ValueError(f"고용 형태는 {', '.join(EMPLOYMENT_TYPES)} 중에서")
        return vals
    n = int(value)
    if field == "max_experience_years" and not 0 <= n <= 40:
        raise ValueError("0~40 사이")
    if field == "min_salary_manwon" and not 1000 <= n <= 30000:
        raise ValueError("만원 단위 1000~30000 사이")
    return n


def record_document_analysis(resumes: list[dict] | None = None, portfolio_sets: list[dict] | None = None,
                             criteria: list[dict] | None = None) -> dict:
    s = _rt().settings
    folder = doc_folder(s)
    data = load_suggestions(s) or empty_suggestions()
    texts: dict[str, str | None] = {}
    rejected: list[dict] = []

    def evidence_ok(file: str | None, quote: str | None) -> str | None:
        """근거가 맞으면 None, 아니면 이유."""
        if not file or not quote:
            return "근거(file · quote) 없음"
        if file not in texts:
            texts[file] = masked_text(s, file)
        if texts[file] is None:
            return f"서류가 없다: {file}"
        q = _squash(quote)
        if len(q) < MIN_QUOTE_CHARS or q not in _squash(texts[file]):
            return "근거 문장이 그 서류에 글자 그대로 없음"
        return None

    def upsert(kind: str, key: str, item: dict) -> None:
        data[kind] = [x for x in data[kind] if x.get("key") != key] + [{"key": key, **item}]

    for r in resumes or []:
        file, why = r.get("file"), None
        tags = _clean_tags(r.get("tags"))
        if not tags:
            why = "직무 태그 없음"
        why = why or evidence_ok(file, r.get("quote"))
        if why:
            rejected.append({"kind": "resume", "file": file, "reason": why})
            continue
        upsert("resumes", file, {"file": file, "tags": tags, "reason": str(r.get("reason") or "")[:200],
                                 "evidence": {"file": file, "quote": r["quote"]}})

    resume_files = {x["file"] for x in data["resumes"]} | set(load_index(s)["tags"])
    for p in portfolio_sets or []:
        name = str(p.get("name") or "").strip()[:30]
        res = [f for f in p.get("resumes") or [] if f in resume_files]
        files, bad = [], []
        for f in p.get("files") or []:
            orig = f if (folder / f).is_file() and Path(f).suffix.lower() in ORIGINAL_EXTS else _original_of(folder, f)
            (files if orig else bad).append(orig or f)
        why = None if name else "묶음 이름 없음"
        why = why or (None if res else "묶음에 이력서가 없음 (이력서로 제안했거나 이미 태그가 있는 파일만)")
        why = why or (None if files else "올릴 원본 파일(PDF 등)이 없음")
        if why:
            rejected.append({"kind": "portfolio_set", "name": name, "reason": why})
            continue
        upsert("portfolio_sets", name, {"name": name, "resumes": res, "files": list(dict.fromkeys(files)),
                                        "skipped_files": bad, "reason": str(p.get("reason") or "")[:200]})

    for c in criteria or []:
        field = c.get("field")
        if field not in CRITERIA_KEYS:
            rejected.append({"kind": "criteria", "field": field, "reason": f"field는 {', '.join(CRITERIA_KEYS)} 중 하나"})
            continue
        try:
            value = _criteria_value(field, c.get("value"))
        except (TypeError, ValueError) as e:
            rejected.append({"kind": "criteria", "field": field, "reason": f"값 오류: {e}"})
            continue
        why = evidence_ok(c.get("file"), c.get("quote"))
        if why:
            rejected.append({"kind": "criteria", "field": field, "reason": why})
            continue
        upsert("criteria", field, {"field": field, "value": value, "reason": str(c.get("reason") or "")[:200],
                                   "evidence": {"file": c["file"], "quote": c["quote"]}})

    data["rejected"] = rejected
    save_suggestions(s, data)
    out = {"saved": {"resumes": len(data["resumes"]), "portfolio_sets": len(data["portfolio_sets"]),
                     "criteria": len(data["criteria"])}, "rejected": rejected}
    # 저장을 세 번으로 나누면 마지막(criteria)을 빠뜨리는 일이 있었다 (#37). 아직 빈 부분을 알려 준다
    empty = [k for k in ("resumes", "portfolio_sets", "criteria") if not data[k]]
    if empty:
        out["not_saved_yet"] = empty
        out["next"] = f"아직 저장 안 한 부분: {', '.join(empty)}. 서류에 근거가 있으면 이어서 저장한다"
    if rejected:
        msg = "막힌 항목만 고쳐 한 번 더 부를 수 있다. 근거가 없으면 빼라"
        return {"ok": True, "data": out, "error": {"code": "PARTIAL", "message": msg}}
    return ok(out)


# ------------------------------------------------------------------ 코드가 덧붙이는 제안 · 적용
def region_from_profile(settings: Settings) -> str | None:
    """프로필 주소의 시 · 도 (LLM을 거치지 않는다)."""
    v = settings.profile_values()
    addr = str(v.get("home_address") or v.get("address") or "").strip()
    head = addr.split(" ")[0] if addr else ""
    return next((name for key, name in SIDO.items() if head.startswith(key)), None)


def add_profile_region(settings: Settings, data: dict, current_regions: list[str] | None = None) -> None:
    """서류에도 지금 조건에도 지역이 없을 때만 (이미 정한 지역을 좁히지 않는다)."""
    if current_regions or any(c["field"] == "regions" for c in data["criteria"]):
        return
    sido = region_from_profile(settings)
    if sido:
        data["criteria"].append({"key": "regions", "field": "regions", "value": [sido],
                                 "reason": "서류에 희망 근무지가 없어 프로필 주소의 시 · 도를 넣음", "evidence": None, "source": "profile"})


def add_keywords_from_resumes(data: dict, limit: int = 6) -> None:
    """에이전트가 키워드 제안을 빠뜨렸을 때 (#37) 이미 근거를 대조한 이력서 태그로 채운다. LLM을 거치지 않는다."""
    if any(c["field"] == "keywords" for c in data["criteria"]) or not data["resumes"]:
        return
    kws = list(dict.fromkeys(t for r in data["resumes"] for t in r["tags"]))[:limit]
    first = data["resumes"][0]
    data["criteria"].append({"key": "keywords", "field": "keywords", "value": kws,
                             "reason": "이력서 직무 태그를 모아 넣음", "evidence": first.get("evidence"), "source": "resume_tags"})


def apply_suggestions(settings: Settings, pick: dict) -> dict:
    """앱에서 고른 제안만 실제 설정에 넣는다. pick: {resumes: [파일], portfolio_sets: [이름], criteria: [칸]}."""
    from server.db import repo
    from server.db.conn import connection
    from server.tools.judge_tools import CRITERIA_FIELDS

    data = load_suggestions(settings)
    if not data or data.get("status") != "done":
        return err("NOT_READY", "적용할 분석 결과가 없다")
    want_r, want_p, want_c = set(pick.get("resumes") or []), set(pick.get("portfolio_sets") or []), set(pick.get("criteria") or [])
    done: dict[str, Any] = {"resumes": [], "portfolio_sets": [], "criteria": []}
    if want_r or want_p:
        idx = ensure_index(settings)
        for r in data["resumes"]:
            if r["file"] in want_r:
                idx["tags"][r["file"]] = r["tags"]
                done["resumes"].append(r["file"])
        for p in data["portfolio_sets"]:
            if p["name"] in want_p:
                old = idx["portfolio_sets"].get(p["name"]) or {}
                idx["portfolio_sets"][p["name"]] = {**old, "resumes": p["resumes"], "files": p["files"]}
                done["portfolio_sets"].append(p["name"])
        save_index(settings, idx)
    chosen = {c["field"]: c["value"] for c in data["criteria"] if c["field"] in want_c}
    if chosen:
        with connection() as c:
            cur = repo.get_active_criteria(c) or {}
            fields = {k: cur.get(k) for k in CRITERIA_FIELDS}
            for k in ("keywords", "regions", "employment_types", "exclude_companies"):
                fields[k] = fields[k] or []
            fields.update(chosen)
            row = repo.save_criteria(c, **fields)
        done["criteria"] = sorted(chosen)
        done["criteria_version"] = row["version"]
    data["applied"] = {**(data.get("applied") or {}), "at": _now(),
                       "resumes": sorted(set((data.get("applied") or {}).get("resumes", [])) | set(done["resumes"])),
                       "portfolio_sets": sorted(set((data.get("applied") or {}).get("portfolio_sets", [])) | set(done["portfolio_sets"])),
                       "criteria": sorted(set((data.get("applied") or {}).get("criteria", [])) | set(done["criteria"]))}
    save_suggestions(settings, data)
    return ok(done)
