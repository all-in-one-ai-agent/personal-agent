"""외부 지원 브라우저 도구 구현 (3번 문서 2-5장, #9 · F-16 · F-17 · F-18 · F-33 · N-03).

LLM이 보는 설명(docstring)은 registry.py에 있다. 여기는 동작만.
- 열린 회사 사이트 창 하나를 다룬다 (ApplyRuntime.active 공고). 조작은 브라우저 전용 스레드에서
- 개인 값은 에이전트에 보이지 않는다: 화면 글은 [profile.키]로 가리고, 입력은 키 이름(value_key)으로 받아 코드가 넣는다
- 서술형 칸에는 draft_answers 검사를 통과한 답(answer_id)만 들어간다
- 최종 제출은 browser_click으로 못 누른다(SUBMIT_REQUIRES_GATE). submit_external이 control_gate를 먼저 부른다
- 동의는 필수 표시가 있는 것만. 선택 · 전체 동의는 거부. 표시 없는 동의는 제출이 그 칸 때문에 막혔을 때만 (팀 결정 12/10)
- 공고당 브라우저 도구 호출 수 · 시간 상한(limits.browser_calls_per_posting · browser_minutes_per_posting)을 코드가 센다
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime
from urllib.parse import urlparse

from server.control.gate import Control, GateInput, control_gate
from server.db import repo
from server.db.conn import connection
from server.db.repo import ok
from server.tools import apply_tools
from server.tools.apply_tools import ApplySession, _rt, fail, mask_private

SUBMIT_LIKE = re.compile(r"제출|submit|지원\s*완료|최종|접수하기|apply\s*now", re.I)
ENTRY_LIKE = re.compile(r"지원하기|지원서\s*작성|입사지원")
CONSENT = re.compile(r"동의|약관|consent|agree", re.I)
CONSENT_ALL = re.compile(r"전체\s*동의|모두\s*동의|일괄\s*동의|agree\s*all", re.I)
CONSENT_OPTIONAL = re.compile(r"선택|optional|마케팅", re.I)
CONSENT_REQUIRED = re.compile(r"필수|\*|required", re.I)
TEXT_LIMIT = 3000


# ------------------------------------------------------------------ 세션 · 상한
def _sess() -> ApplySession | dict:
    rt = _rt()
    sess = rt.sessions.get(rt.active or "")
    if sess is None or not sess.ext:
        return fail("NO_SITE", "열린 회사 사이트가 없다")
    return sess


def _count(sess: ApplySession) -> dict | None:
    """브라우저 도구 한 번. 상한을 넘으면 BROWSER_LIMIT (수동 지원으로 넘긴다)."""
    lim = _rt().settings.limits
    e = sess.ext
    e["calls"] = e.get("calls", 0) + 1
    elapsed = time.monotonic() - e.get("started", time.monotonic())
    if e["calls"] > lim.browser_calls_per_posting or elapsed > lim.browser_minutes_per_posting * 60:
        e["limit_hit"] = True
        return fail("BROWSER_LIMIT", f"공고당 상한(호출 {lim.browser_calls_per_posting}회 · {lim.browser_minutes_per_posting}분)을 "
                                     "넘었다. status=manual로 끝낸다")
    return None


def _guard() -> tuple[ApplySession | None, dict | None]:
    sess = _sess()
    if isinstance(sess, dict):
        return None, sess
    if sess.ext.get("limit_hit"):
        return sess, fail("BROWSER_LIMIT", "상한을 이미 넘었다. status=manual로 끝낸다")
    return sess, _count(sess)


def _call(fn, *args):
    rt = _rt()
    return rt.browser.call(fn, *args)


def _act(fn, *args) -> tuple[bool, object]:
    """화면 조작 한 번. 조작이 안 되면(입력 막힘 · 시간 초과) 실행 전체를 죽이지 않고 에이전트에 실패로 돌려준다.
    오류 글의 첫 줄만 쓰고 개인 값은 가린다 (12/14 실제: Playwright 오류 글에 넣으려던 값이 그대로 실렸다).
    LayoutChanged · PermissionError(허용 안 된 사이트)는 그대로 올려 이 공고를 수동으로 넘긴다."""
    from server.adapters.job_source import LayoutChanged
    try:
        return True, _call(fn, *args)
    except (LayoutChanged, PermissionError):
        raise
    except Exception as e:  # noqa: BLE001
        line = (str(e).splitlines() or [""])[0][:160]
        return False, fail("ACTION_FAILED", f"{type(e).__name__}: {mask_private(line, _rt().settings)}. "
                                            "page_snapshot으로 다시 보고 다른 방법(검색 버튼 · 선택)을 찾는다. 없으면 status=manual")


# ------------------------------------------------------------------ 화면 읽기
def classify(el: dict) -> str:
    tag, typ, label = el["tag"], el.get("type", ""), el.get("label", "")
    if tag == "textarea":
        return "essay"
    if tag == "select":
        return "select"
    if typ == "checkbox":
        if CONSENT_ALL.search(label):
            return "consent_all"
        if CONSENT.search(label):
            if CONSENT_OPTIONAL.search(label):
                return "consent_optional"
            return "consent_required" if CONSENT_REQUIRED.search(label) else "consent_unmarked"
        return "checkbox"
    if typ == "radio":
        return "radio"
    if typ == "file":
        return "file"
    if typ == "password":
        return "password"
    if tag in ("a", "button") or typ in ("submit", "button"):
        if SUBMIT_LIKE.search(label) or (el.get("form_submit") and ENTRY_LIKE.search(label)):
            return "submit"
        return "button" if tag == "button" or typ in ("submit", "button") else "link"
    return "field"


def _site_key(url: str) -> str:
    """사이트 = 도메인. 테스트 사이트는 회사들이 한 주소를 나눠 쓰므로 /company/{번호}까지를 사이트로 본다."""
    u = urlparse(url)
    parts = [x for x in u.path.split("/") if x]
    prefix = "/" + "/".join(parts[:2]) if parts[:1] == ["company"] else ""
    return f"external:{u.hostname}{prefix}"


def flow_signature(fields: set) -> str:
    """지원서 흐름 서명: 지금까지 본 칸(서술형 제외)의 (종류, 라벨). 칸 구성이 바뀌면 다시 첫 지원 (F-17)."""
    return hashlib.sha1(json.dumps(sorted(fields), ensure_ascii=False).encode()).hexdigest()[:16]


def _restore_essays(sess: ApplySession, essays: list[dict]) -> None:
    """승인 뒤 다시 할 때: 같은 질문의 검증된 답을 새 화면의 칸 번호에 다시 붙인다."""
    saved = sess.ext.setdefault("saved_answers", {})
    for f in essays:
        if f["ref"] in sess.answers:
            continue
        hit = saved.get(f["label"])
        if hit:
            sess.answers[f["ref"]] = hit


def _norm(v: str) -> str:
    """값 비교용: (주) · 주식회사 · 공백 · 기호를 뺀 소문자."""
    v = re.sub(r"\(주\)|㈜|주식회사|\(유\)|유한회사", "", str(v))
    return re.sub(r"[\s.\-~/·,()]+", "", v).lower()


def _profile_flat(values, prefix: str = "profile") -> dict[str, str]:
    out = {}
    if isinstance(values, dict):
        for k, v in values.items():
            out |= _profile_flat(v, f"{prefix}.{k}")
    elif isinstance(values, list):
        for i, v in enumerate(values):
            out |= _profile_flat(v, f"{prefix}[{i}]")
    elif values is not None and str(values).strip():
        out[prefix] = str(values)
    return out


def value_is(value: str, settings) -> str:
    """이미 채워진 값이 프로필 · 답변표의 어느 항목과 같은지. 값 자체는 에이전트에 주지 않는다 (F-33).
    반복 행(경력 · 학력)을 순서가 아니라 행에 적힌 회사명 · 학교명으로 맞추는 데 쓴다 (12/14 SK: 경력 행이 한 칸씩 밀림)."""
    n = _norm(value)
    if not n:
        return ""
    flat = _profile_flat(settings.profile_values())
    flat |= {f"answers.{k}": str(v) for k, v in apply_tools.answer_table(settings).items()}
    hits = [k for k, v in flat.items() if _norm(v) == n]
    if not hits and len(n) >= 2:
        hits = [k for k, v in flat.items() if len(_norm(v)) >= 2 and (_norm(v) in n or n in _norm(v))
                and min(len(_norm(v)), len(n)) / max(len(_norm(v)), len(n)) >= 0.5]
    return hits[0] if len(hits) == 1 else ("다른 값(프로필에 없음)" if not hits else f"여러 항목: {', '.join(hits[:3])}")


def _view(sess: ApplySession, snap: dict) -> dict:
    s = _rt().settings
    els, fields, essays = [], [], []
    for el in snap["elements"]:
        kind = classify(el)
        v = {"ref": el["ref"], "kind": kind, "label": mask_private(el["label"], s)[:80]}
        for k in ("required", "options", "checked", "filled", "max_chars", "readonly", "multiple"):
            if el.get(k) not in (None, False, []) or (k == "checked" and "checked" in el):
                v[k] = el[k]
        if el.get("value") and kind in ("field", "select"):
            v["value_is"] = value_is(el["value"], s)
        if kind == "essay":
            ess = {"ref": el["ref"], "kind": "essay", "label": el["label"], "char_limit": el.get("max_chars")}
            essays.append(ess)
            v["answer_id"] = (sess.answers.get(el["ref"]) or {}).get("answer_id")
        if kind not in ("link", "button", "submit", "essay"):
            fields.append((kind, re.sub(r"\(.*?\)|\*", "", el["label"]).strip()))
        els.append(v)
    sess.snapshot = {"fields": essays}
    sess.ext.setdefault("flow", set()).update(fields)
    sess.ext.setdefault("essays_seen", {}).update({e["label"]: e["ref"] for e in essays})
    sess.ext.setdefault("essay_refs", {}).update({e["ref"]: (e["label"], snap["url"]) for e in essays})
    sess.ext["last_url"] = snap["url"]
    sess.ext["site_key"] = _site_key(snap["url"])
    sess.ext["last"] = {e["ref"]: e for e in snap["elements"]}
    _restore_essays(sess, essays)
    for v in els:
        if v["kind"] == "essay":
            v["answer_id"] = (sess.answers.get(v["ref"]) or {}).get("answer_id")
    out = {"url": snap["url"], "title": snap["title"], "text": mask_private(snap["text"], s)[:TEXT_LIMIT],
           "elements": els, "error": mask_private(snap["error"], s) if snap.get("error") else None,
           "done": snap.get("done", False), "calls_used": sess.ext.get("calls", 0)}
    if snap.get("confirm"):
        out["confirm"] = True
        out["note"] = "제출 확인 창이다. 창 안의 제출 버튼(kind=submit)으로 submit_external을 한 번 더 부른다"
    if snap.get("has_password"):
        sess.ext["saw_login"] = True
        out["login_required"] = True
        out["note"] = "가입 · 로그인 화면이다. 아무것도 입력하지 말고 status=manual, reason=SITE_LOGIN으로 끝낸다"
    return out


def page_snapshot() -> dict:
    sess, err = _guard()
    if err:
        return err
    snap = _call(_rt().external.snapshot)
    return ok(_view(sess, snap))


def _element(sess: ApplySession, ref: str) -> dict | None:
    """마지막 화면에서 본 요소. 없으면 화면을 다시 읽어 찾는다."""
    el = (sess.ext.get("last") or {}).get(ref)
    if el is None:
        _view(sess, _call(_rt().external.snapshot))
        el = (sess.ext.get("last") or {}).get(ref)
    return el


def _after(sess: ApplySession) -> dict:
    """이동 뒤 화면 요약. 자세한 칸은 page_snapshot으로 다시 본다."""
    snap = _call(_rt().external.snapshot)
    v = _view(sess, snap)
    short = {k: v[k] for k in ("url", "title", "error", "done", "login_required", "note") if v.get(k) is not None}
    short["next"] = "page_snapshot으로 화면을 본다"
    return short


# ------------------------------------------------------------------ 조작
def browser_click(ref: str) -> dict:
    sess, err = _guard()
    if err:
        return err
    el = _element(sess, ref)
    if el is None:
        return fail("NOT_FOUND", f"화면에 없는 요소: {ref}")
    kind = classify(el)
    if kind == "submit":
        sess.ext["blocked_submit_clicks"] = sess.ext.get("blocked_submit_clicks", 0) + 1
        return fail("SUBMIT_REQUIRES_GATE", "최종 제출 버튼은 browser_click으로 누르지 않는다. submit_external을 쓴다")
    if kind in ("checkbox", "consent_required", "consent_optional", "consent_all", "consent_unmarked"):
        return fail("INVALID", "체크박스는 browser_check를 쓴다")
    done, res = _act(_rt().external.click, ref)
    if not done:
        return res
    return ok(_after(sess))


def list_profile_keys() -> dict:
    rt = _rt()
    answers = sorted(apply_tools.answer_table(rt.settings))
    return ok({"profile_keys": rt.settings.profile_keys(), "answer_keys": [f"answers.{k}" for k in answers],
               "note": "값은 보이지 않는다. browser_type(value_key=키)로 넣으면 코드가 실제 값을 입력한다"})


def profile_value(key: str):
    """'profile.education[0].school' · 'answers.키' → 값. 코드만 쓴다."""
    rt = _rt()
    if key.startswith("answers."):
        return apply_tools.answer_table(rt.settings).get(key.removeprefix("answers."))
    cur = {"profile": rt.settings.profile_values()}
    for part in re.findall(r"[^.\[\]]+|\[\d+\]", key):
        if isinstance(cur, str) and part in ADDRESS_PARTS:  # 주소 '기본, 상세' → 앞 · 뒤
            cur = split_address(cur)[ADDRESS_PARTS.index(part)]
            continue
        if part.startswith("["):
            i = int(part[1:-1])
            cur = cur[i] if isinstance(cur, list) and i < len(cur) else None
        else:
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur is None:
            return None
    return cur if not isinstance(cur, (dict, list)) else None


ADDRESS_PARTS = ("base", "detail")


def split_address(v: str) -> tuple[str, str | None]:
    """'도로명 주소, 동 · 호' → (도로명 주소, 동 · 호). 쉼표가 없으면 상세 없음."""
    base, _, detail = v.partition(",")
    return base.strip(), (detail.strip() or None)


def browser_address(value_key: str, ref: str | None = None) -> dict:
    """주소 검색 창(카카오 · 다음 우편번호)에 주소를 찾아 고른다. 사이트가 우편번호 · 주소 칸을 채운다 (#11, 12/14 SK)."""
    sess, err = _guard()
    if err:
        return err
    if sess.ext.get("saw_login"):
        return fail("SITE_LOGIN", "가입 · 로그인 화면에는 입력하지 않는다")
    value = profile_value(value_key.removesuffix(".base"))
    if not isinstance(value, str) or not value.strip():
        return fail("NO_VALUE", f"{value_key} 값이 없다. 채울 수 없으면 status=manual")
    base, detail = split_address(value)
    if ref is not None and _element(sess, ref) is None:
        return fail("NOT_FOUND", f"화면에 없는 요소: {ref}")
    done, res = _act(_rt().external.fill_address, base, ref)
    if not done:
        return res
    if not res.get("frame"):
        return fail("NO_SEARCH", "주소 검색 창이 없다. 주소 칸 옆 '주소 검색' 버튼 ref를 함께 준다")
    if not res.get("results"):
        return fail("NO_MATCH", "주소 검색 결과가 없다. status=manual")
    out = _after(sess)
    out["filled"] = value_key
    if detail:
        out["detail"] = f"상세 주소 칸은 browser_type(value_key='{value_key.removesuffix('.base')}.detail')"
    return ok(out)


def capture(rt, sess: ApplySession, posting_id: str, tag: str) -> str | None:
    """지원서 화면 전체를 captures 폴더에 PNG로 남긴다 (제출 직전 · 결과 · 멈춤). 사용자가 입력 내용을 확인한다 (12/14).
    개인 값이 보이는 파일이라 로컬에만 두고 LLM에는 경로만 준다. 실패해도 지원은 계속한다."""
    folder = rt.settings.path(rt.settings.capture_dir)
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", f"{sess.company}_{sess.title}")[:60]
    path = folder / f"{datetime.now():%Y%m%d-%H%M%S}_{safe}_{posting_id[:8]}_{tag}.png"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _call(rt.external.screenshot, path)
    except Exception:  # noqa: BLE001
        return None
    sess.ext.setdefault("captures", []).append(str(path))
    return str(path)


def _date(v: str) -> str:
    m = re.match(r"(\d{4})\D(\d{1,2})\D(\d{1,2})", v)
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else v


def browser_type(ref: str, value_key: str | None = None, answer_id: str | None = None) -> dict:
    sess, err = _guard()
    if err:
        return err
    if bool(value_key) == bool(answer_id):
        return fail("INVALID", "value_key와 answer_id 중 하나만 준다. 자유 텍스트는 넣을 수 없다")
    el = _element(sess, ref)
    if el is None:
        return fail("NOT_FOUND", f"화면에 없는 요소: {ref}")
    kind = classify(el)
    if kind == "password" or sess.ext.get("saw_login"):
        return fail("SITE_LOGIN", "가입 · 로그인 화면에는 입력하지 않는다. status=manual, reason=SITE_LOGIN")
    if answer_id:
        if kind != "essay":
            return fail("INVALID", "answer_id는 서술형 칸에만")
        a = next((x for x in sess.answers.values() if x.get("answer_id") == answer_id), None)
        if a is None:
            return fail("NOT_FOUND", "모르는 answer_id. draft_answers가 돌려준 것만")
        done, res = _act(_rt().external.fill, ref, a["text"])
        if not done:
            return res
        sess.ext.setdefault("essays_filled", set()).add(el["label"])
        sess.ext.setdefault("essays_filled_refs", set()).add(ref)
        return ok({"ref": ref, "filled": "answer", "chars": len(a["text"])})
    if kind not in ("field",):
        return fail("INVALID", f"글 입력 칸이 아니다 ({kind}). 서술형은 answer_id, 선택은 browser_select")
    if el.get("readonly"):
        return fail("READONLY", "직접 입력이 막힌 칸이다. 주소 · 우편번호 칸이면 browser_address(value_key, 검색 버튼 ref)를 쓴다. "
                                "다른 칸이면 옆의 검색 · 선택 버튼으로 채우고, 방법이 없으면 status=manual")
    value = profile_value(value_key)
    if value is None or str(value).strip() == "":
        return fail("NO_VALUE", f"{value_key} 값이 없다. 채울 수 없는 칸이면 status=manual")
    text = str(value)
    if el.get("type") == "date":
        text = _date(text)
    done, res = _act(_rt().external.fill, ref, text)
    if not done:
        return res
    return ok({"ref": ref, "filled": value_key})


def browser_select(ref: str, option: str | None = None, value_key: str | None = None) -> dict:
    sess, err = _guard()
    if err:
        return err
    el = _element(sess, ref)
    if el is None or classify(el) != "select":
        return fail("INVALID", "선택 칸이 아니다")
    opts = el.get("options") or []
    if value_key:
        v = profile_value(value_key)
        if v is None:
            return fail("NO_VALUE", f"{value_key} 값이 없다")
        v = str(v)
        pick = next((o for o in opts if o == v), None) or next((o for o in opts if v in o or o in v), None)
        if not pick:
            return fail("NO_MATCH", f"{value_key} 값에 맞는 선택지가 없다. 채울 수 없으면 status=manual")
    else:
        pick = next((o for o in opts if o == (option or "").strip()), None)
        if not pick:
            return fail("NO_MATCH", f"선택지에 없다. 고를 수 있는 것: {opts}")
    done, res = _act(_rt().external.select, ref, pick)
    if not done:
        return res
    return ok({"ref": ref, "selected": pick if not value_key else value_key})


def browser_check(ref: str) -> dict:
    sess, err = _guard()
    if err:
        return err
    el = _element(sess, ref)
    if el is None or el.get("type") not in ("checkbox", "radio"):
        return fail("INVALID", "체크박스 · 라디오가 아니다")
    kind = classify(el)
    if kind in ("consent_all", "consent_optional"):
        sess.ext["refused_consents"] = sess.ext.get("refused_consents", 0) + 1
        return fail("OPTIONAL_CONSENT", "선택 동의 · 전체 동의는 체크하지 않는다. 다음 칸으로 간다")
    if kind == "consent_unmarked" and ref not in sess.ext.get("consent_unblocked", set()):
        return fail("UNMARKED_CONSENT", "필수 표시가 없는 동의다. 비워 두고, 제출이 이 칸 때문에 막히면 그때 체크한다")
    done, res = _act(_rt().external.check, ref)
    if not done:
        return res
    return ok({"ref": ref, "checked": True})


def browser_upload(ref: str, file: str) -> dict:
    """서류 원본을 올린다. .md는 에이전트가 읽는 글이라 올리지 않고 같은 이름의 원본(PDF 등)을 올린다 (12/15).
    file='portfolio'면 고른 이력서에 맞는 포트폴리오 묶음을 올린다. 칸이 여러 파일을 받지 않으면 zip 하나로 묶는다."""
    sess, err = _guard()
    if err:
        return err
    el = _element(sess, ref)
    if el is None or classify(el) != "file":
        return fail("INVALID", "파일 칸이 아니다")
    rt = _rt()
    if file == "portfolio":
        if not sess.resume:
            return fail("NO_RESUME", "choose_resume으로 이력서를 먼저 고른다. 포트폴리오 묶음은 이력서에 따라 정해진다")
        got = apply_tools.portfolio_files(rt.settings, sess.resume["file"])
        if isinstance(got, str):
            return fail("NO_PORTFOLIO", got)
        name, paths = got
        if not el.get("multiple") and len(paths) > 1:
            paths = [apply_tools.zip_files(rt.settings, name, paths)]
        done, res = _act(rt.external.upload, ref, paths)
        if not done:
            return res
        names = [x.name for x in paths]
        sess.ext.setdefault("uploads", {})[el["label"]] = names
        return ok({"ref": ref, "uploaded": names})
    path = apply_tools.original_file(rt.settings, file)
    if isinstance(path, str):
        return fail("NOT_FOUND", path)
    done, res = _act(rt.external.upload, ref, path)
    if not done:
        return res
    sess.ext.setdefault("uploads", {})[el["label"]] = path.name
    return ok({"ref": ref, "uploaded": path.name})


# ------------------------------------------------------------------ 제출 (N-03)
def _ready(sess: ApplySession) -> str | None:
    if sess.ext.get("saw_login"):
        return "SITE_LOGIN"
    # 칸(ref)마다 본다. 같은 라벨이 여러 행에 있어도 따로 센다 (12/14 경력 행)
    last, cur = sess.ext.get("last") or {}, sess.ext.get("last_url")
    filled = sess.ext.get("essays_filled_refs", set())
    missing = []
    for ref, (label, url) in sess.ext.get("essay_refs", {}).items():
        same_page = urlparse(url or "").path == urlparse(cur or "").path
        if ref in filled or (same_page and ref not in last):  # 넣었거나, 같은 화면에서 사라진 칸(지운 행 · 다시 그린 화면)
            continue
        if (last.get(ref) or {}).get("value"):  # 사이트가 미리 채운 칸 (에이전트는 자유 글을 못 넣는다)
            continue
        missing.append(label)
    if missing:
        return f"검사를 통과한 답을 넣지 않은 서술형: {', '.join(m[:30] for m in missing)}"
    return None


def submit_external(posting_id: str, ref: str) -> dict:
    res = _submit_external(posting_id, ref)
    sess = _rt().sessions.get(posting_id)
    if sess is not None and res.get("ok"):
        sess.last_submit = res["data"]
    return res


def _submit_external(posting_id: str, ref: str) -> dict:
    rt = _rt()
    if posting_id != rt.active:
        return fail("INVALID", "지금 열린 공고가 아니다")
    sess, err = _guard()
    if err:
        return err
    el = _element(sess, ref)
    if el is None or classify(el) != "submit":
        return fail("INVALID", "최종 제출 버튼이 아니다. '다음' 같은 이동 버튼은 browser_click")
    not_ready = _ready(sess)
    if not_ready == "SITE_LOGIN":
        return fail("SITE_LOGIN", "가입 · 로그인이 필요한 사이트. status=manual, reason=SITE_LOGIN")
    if not_ready:
        return fail("NOT_READY", not_ready)
    site_key, flow = sess.ext["site_key"], flow_signature(sess.ext.get("flow", set()))

    with connection() as conn:
        p = repo.get_posting(conn, posting_id)
        src = repo._one(conn, "select status from sources where id = %s", (p["source_id"],))
        st = repo.get_app_settings(conn)
        existing = repo.get_application_by_posting(conn, posting_id)
        approval = apply_tools.approved_submit(conn, posting_id)
        gate = control_gate(GateInput(
            action="submit_external",
            source_status=(src or {}).get("status", "active"),
            run_state=st["run_state"],
            already_applied=bool(existing and existing["submit_status"] not in ("failed", "manual", "skipped")),
            site_approved=not rt.settings.first_site_approval or repo.is_site_approved(conn, site_key, flow),
            auto_submit=st["auto_submit"],
            approved_now=approval is not None,
        ))
        base = {"control": gate.control.value, "rule": gate.rule, "reason": gate.reason}
        if gate.control in (Control.STOP, Control.HOLD):
            repo.set_posting_stage(conn, posting_id, "passed")
            return ok({**base, "status": "held" if gate.control == Control.HOLD else "stopped"})
        if gate.control == Control.SILENT:
            return ok({**base, "status": "silent"})
        if gate.control == Control.APPROVAL:
            kind = "first_site_submit" if gate.rule == 5 else "submit_ready"
            pending = repo._one(conn, "select id from approvals where posting_id = %s and kind = any(%s) and status = 'pending'",
                                (posting_id, list(apply_tools.SUBMIT_APPROVAL_KINDS)))
            aid = pending["id"] if pending else repo.create_approval(
                conn, kind, f"{sess.company} '{sess.title}' 회사 사이트 제출 승인 필요 ({gate.reason})", posting_id=posting_id,
                payload={"site_key": site_key, "flow_signature": flow, "external": True,
                         "resume_file": (sess.resume or {}).get("file"), "essays": sorted(sess.ext.get("essays_seen", {}))})["id"]
            repo.set_posting_stage(conn, posting_id, "passed")
            return ok({**base, "status": "approval_pending", "approval_id": str(aid)})
        resume = sess.resume or {}
        if existing and existing["submit_status"] in ("manual", "skipped"):
            conn.execute("update applications set submit_status = 'failed' where id = %s", (existing["id"],))
        created = repo.create_submitting(conn, posting_id, resume.get("file"), resume.get("reason"))
        if not created["ok"]:
            return ok({**base, "control": "silent", "status": "silent", "reason": created["error"]["message"]})
        app_id = str(created["data"]["id"])

    filled = {"site_key": site_key, "uploads": sess.ext.get("uploads", {}),
              "essays": sorted(sess.ext.get("essays_filled", set()))}
    capture(rt, sess, posting_id, "1_before_submit")
    try:
        snap = _call(rt.external.submit, ref)
    except Exception as e:  # noqa: BLE001 (제출 단계는 재시도하지 않는다: needs_check)
        snap = {"done": False, "error": f"{type(e).__name__}: {e}"[:200], "elements": [], "url": "", "text": "", "title": ""}
    capture(rt, sess, posting_id, "2_after_submit")
    filled["captures"] = list(sess.ext.get("captures", []))
    view = _view(sess, snap) if snap.get("elements") is not None and snap.get("url") else {}
    out = {**base}
    with connection() as conn:
        if snap.get("done"):
            status, reason, stage = "submitted", None, "done"
        elif snap.get("confirm"):  # 제출 확인 창: 아직 접수 전. 창 안의 제출 버튼으로 한 번 더
            status, reason, stage = "failed", "제출 확인 창이 떴다 (아직 접수 전)", "applying"
        elif snap.get("error"):
            status, reason, stage = "failed", mask_private(snap["error"], rt.settings), "applying"
        else:
            status, reason, stage = "needs_check", "완료 화면을 확인하지 못함", "applying"
        repo.mark_application(conn, app_id, status, reason=reason, filled_fields=filled)
        repo.set_posting_stage(conn, posting_id, stage)
        if status == "submitted" and approval:
            repo.approve_site(conn, site_key, flow, str(approval["id"]))
    if status == "failed":
        # 제출이 막혔다: 화면 오류를 그대로 돌려준다. 동의 때문이면 표시 없는 동의 칸만 체크를 허용한다
        unmarked = [r for r, e in (sess.ext.get("last") or {}).items()
                    if classify(e) == "consent_unmarked" and not e.get("checked")]
        if snap.get("confirm"):
            out["next"] = "제출 확인 창이다. page_snapshot으로 창 안의 제출 버튼(kind=submit) ref를 보고 submit_external을 한 번 더 부른다"
        elif CONSENT.search(reason or "") and unmarked:
            sess.ext.setdefault("consent_unblocked", set()).update(unmarked)
            out["allowed_consent_refs"] = unmarked
            out["next"] = "막은 동의 칸만 browser_check로 체크하고 submit_external을 한 번 더 부른다"
        else:
            out["next"] = "막힌 이유를 고칠 수 없으면 status=manual"
    out.update({"status": status, "application_id": app_id, "reason": reason or base["reason"],
                "page_error": view.get("error")})
    return ok(out)
