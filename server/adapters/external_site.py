"""처음 보는 회사 · 채용 사이트를 다루는 브라우저 어댑터 (3번 문서 2-5장, #9 · F-16).

사람인 공고의 '홈페이지 지원' 버튼으로 열린 새 창(팝업)을 쓴다. 사이트마다 구조가 달라 선택자를 미리 정하지 않는다.
화면의 입력 · 이동 요소에 번호(data-agent-ref)를 붙여 돌려주고, 에이전트는 그 번호(ref)로 가리킨다.
- 브라우저 전용 스레드에서만 부른다 (server/adapters/browser.py)
- 기본은 로컬 테스트 사이트만 연다(allowed_hosts). 설정 external_allow_real을 켜면 https 회사 사이트도 연다 (#11).
  어느 쪽이든 사이트마다 첫 제출은 control_gate 규칙 5로 사용자 승인을 받는다
- 판단(누를지 · 체크할지)은 도구(server/tools/external_tools.py)가 한다. 여기는 화면 조작만
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

from server.adapters.job_source import LayoutChanged

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

SNAPSHOT_JS = r"""() => {
  const DONE_RE = /__DONE__/;
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
                      return (r.width > 0 || r.height > 0 || el.type === 'file') && s.visibility !== 'hidden' && s.display !== 'none'; };
  window.__agentRef = window.__agentRef || 0;
  const labelOf = el => {
    let t = '';
    if (el.id) { const l = document.querySelector(`label[for="${el.id}"]`); if (l) t = l.innerText; }
    if (!t && el.closest('label')) t = el.closest('label').innerText;
    if (!t) t = el.getAttribute('aria-label') || el.placeholder || '';
    if (!t && (el.tagName === 'A' || el.tagName === 'BUTTON')) t = el.innerText;
    if (!t && el.tagName === 'INPUT' && (el.type === 'submit' || el.type === 'button')) t = el.value;
    return (t || el.name || '').replace(/\s+/g, ' ').trim();
  };
  const out = [];
  for (const el of document.querySelectorAll('a[href], button, input, select, textarea')) {
    if (el.type === 'hidden' || !vis(el)) continue;
    if (!el.dataset.agentRef) el.dataset.agentRef = 'e' + (++window.__agentRef);
    const label = labelOf(el);
    const f = {ref: el.dataset.agentRef, tag: el.tagName.toLowerCase(), type: (el.type || '').toLowerCase(), label,
               required: !!el.required || /\*|필수/.test(label)};
    if (el.tagName === 'SELECT') { f.options = [...el.options].filter(o => o.value).map(o => o.text.trim()); f.filled = el.value !== ''; }
    else if (el.type === 'checkbox' || el.type === 'radio') f.checked = el.checked;
    else if (el.type === 'file') { f.filled = el.files && el.files.length > 0; f.multiple = !!el.multiple; }
    else if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') { f.filled = (el.value || '').trim() !== '';
      if (el.maxLength > 0) f.max_chars = el.maxLength; if (el.readOnly) f.readonly = true; }
    // 이미 채워진 값 (사이트가 계정 정보로 미리 채운 경력 행 등). 도구가 프로필 항목 이름으로만 바꿔 에이전트에 준다
    if (el.tagName === 'SELECT') f.value = el.selectedIndex >= 0 && el.value ? el.options[el.selectedIndex].text.trim() : '';
    else if ((el.tagName === 'INPUT' && !['checkbox', 'radio', 'file', 'password', 'submit', 'button'].includes(el.type))
             || el.tagName === 'TEXTAREA') f.value = (el.value || '').slice(0, 200);
    f.form_submit = (el.tagName === 'BUTTON' && (el.type || 'submit') === 'submit' && !!el.form)
                    || (el.tagName === 'INPUT' && el.type === 'submit');
    out.push(f);
  }
  const err = document.querySelector('.err, .error, [role=alert], #form_error');
  let errText = err ? err.innerText.trim() : null;
  // 화면 위에 뜬 팝업(모달)의 안내 글도 오류로 본다 (12/14 SK: '공인 외국어 시험을 등록해 주세요' 팝업을 못 읽음)
  const fixed = el => { for (let c = el; c && c !== document.body; c = c.parentElement)
                          if (getComputedStyle(c).position === 'fixed') return true; return false; };
  if (!errText) for (const m of document.querySelectorAll('[role=dialog], [role=alertdialog], [aria-modal=true], .modal, .popup, '
                                                      + '[class*="modal"], [class*="popup"], [class*="layer"], [class*="alert"]')) {
    if (!vis(m) || !fixed(m)) continue;
    const t = (m.innerText || '').replace(/\s+/g, ' ').trim();
    if (t && t.length <= 300) { errText = t; break; }
  }
  // 제출 확인 창: 화면 위 창에 '제출' 버튼이 있다 (12/15 애자일소다 '제출 정보 확인' 창)
  let confirm = false;
  for (const m of document.querySelectorAll('[role=dialog], [aria-modal=true], .modal, [class*="modal"], [class*="Modal"]')) {
    if (!vis(m) || !fixed(m)) continue;
    const btns = [...m.querySelectorAll('button, input[type=submit]')];
    if (btns.some(b => vis(b) && /제출|지원/.test(b.innerText || b.value || ''))) { confirm = true; break; }
  }
  return {url: location.href, title: document.title, text: document.body.innerText.slice(0, 6000),
          error: confirm ? null : errText, elements: out, confirm,
          has_password: !!document.querySelector('input[type=password]'),
          done: !!document.querySelector('#apply_complete') || DONE_RE.test(document.body.innerText)};
}"""


# 완료 화면 문구 (12/15 애자일소다 '지원서를 성공적으로 제출했습니다'를 못 읽어 needs_check로 남음)
DONE_PATTERN = (r"지원이 (정상적으로 )?완료|접수가 완료|지원서가 접수|성공적으로 (제출|접수)"
                r"|지원서(를|가) 제출(되었|했)|제출이 완료|지원(을|이) 완료")
SNAPSHOT_JS = SNAPSHOT_JS.replace("__DONE__", DONE_PATTERN)


# 주소 검색 창 (카카오 · 다음 우편번호 서비스, 국내 지원서 대부분). 검색 칸 · 결과 버튼 이름은 서비스 화면 기준 (#11, 12/14)
POSTCODE_URL = re.compile(r"postcode", re.I)
POSTCODE_INPUT = "#region_name"
POSTCODE_RESULT = ".link_post"

# 간편 로그인 버튼 (#11, 12/14). 글자 · 대체 글 · 클래스 · 주소 중 하나에 공급자 이름이 있으면 그 버튼으로 본다
SOCIAL_PATTERNS = {"kakao": r"kakao|카카오", "naver": r"naver|네이버", "google": r"google|구글"}

SOCIAL_JS = r"""(patterns) => {
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
                      return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const textOf = el => [el.innerText, el.getAttribute('title'), el.getAttribute('aria-label'), el.className + '', el.id,
                        el.getAttribute('href'), el.getAttribute('onclick'),
                        ...[...el.querySelectorAll('img')].map(i => (i.alt || '') + ' ' + (i.src || ''))].join(' ');
  for (const [name, pat] of patterns) {
    const re = new RegExp(pat, 'i');
    for (const el of document.querySelectorAll('a, button, [role=button], input[type=button], input[type=image]')) {
      if (!vis(el)) continue;
      const t = textOf(el);
      if (re.test(t) && !/회원\s*가입|join|signup|sign-up/i.test(el.innerText || '')) {
        el.dataset.agentSocial = name;
        return name;
      }
    }
  }
  return null;
}"""


def base_domain(host: str | None) -> str:
    """www.skcareers.com → skcareers.com. 로그인이 같은 회사의 다른 하위 도메인에 있어도 같은 사이트로 본다."""
    host = host or ""
    if host in LOCAL_HOSTS or host.replace(".", "").isdigit():
        return host
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "or", "go", "ac", "ne", "re") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


class ExternalSite:
    def __init__(self, source, allowed_hosts: set[str] | None = None, *, allow_real: bool = False):
        self.source = source            # 사람인 쪽 브라우저 창 (TestSiteSource · SaraminSource)
        self.allowed_hosts = allowed_hosts or LOCAL_HOSTS
        self.allow_real = allow_real    # True면 https 주소는 호스트와 상관없이 연다
        self._page = None

    @property
    def page(self):
        if self._page is None or self._page.is_closed():
            raise LayoutChanged("열린 회사 사이트 창이 없다")
        return self._page

    def _check_host(self) -> None:
        u = urlparse(self.page.url)
        if u.hostname not in self.allowed_hosts and not (self.allow_real and u.scheme == "https"):
            url = self.page.url
            self.close_page()
            raise PermissionError(f"허용하지 않은 사이트: {url}")

    # 코드 전용 ------------------------------------------------------------
    def open_from_posting(self, external_id: str) -> dict:
        """사람인 공고 화면에서 '홈페이지 지원'을 눌러 회사 사이트 창을 연다 (링크가 #라 실제로 눌러야 한다)."""
        self.close_page()
        src = self.source
        # 사람인은 로그아웃 상태면 '홈페이지 지원'이 로그인 창만 띄운다 (12/14 실제 확인). 즉시지원처럼 먼저 로그인한다
        if hasattr(src, "ensure_login"):
            src.ensure_login()
        src._goto(f"/zf_user/jobs/relay/view?rec_idx={external_id}")
        btn = src.page.locator(getattr(src, "HOMEPAGE_BUTTON", "#btn_homepage")).first
        # 사람인은 버튼을 스크립트로 늦게 그린다. 문서 로드 직후 개수만 보면 '없음'이 된다 (12/14 실제 확인)
        try:
            btn.wait_for(state="visible", timeout=10000)
        except Exception as e:  # noqa: BLE001 (시간 초과)
            raise LayoutChanged("'홈페이지 지원' 버튼이 없다") from e
        # 버튼 동작(Saramin.btnJob)은 페이지 스크립트가 다 뜬 뒤에만 된다. 그 전에 누르면 조용히 아무 일도 없다 (12/14)
        try:
            src.page.wait_for_load_state("load", timeout=15000)
        except Exception:  # noqa: BLE001 (광고 등으로 load가 늦어도 누르기는 해 본다)
            pass
        with src.page.context.expect_page() as info:
            btn.click()
        self._page = info.value
        self._page.on("dialog", self._on_dialog)
        self._page.wait_for_load_state("domcontentloaded")
        self._check_host()
        return {"url": self._page.url, "host": urlparse(self._page.url).hostname}

    def _on_dialog(self, dialog) -> None:
        """브라우저 알림창(alert · confirm). 글은 다음 화면 읽기의 오류로 넘기고 확인을 누른다.
        Playwright 기본은 '취소'라 사이트가 보낸 안내를 못 보고 지나갔다 (12/14)."""
        self.last_dialog = (dialog.message or "").strip()[:300]
        try:
            dialog.accept()
        except Exception:  # noqa: BLE001
            pass

    # 로그인 (#11, 12/14) --------------------------------------------------
    def login_state(self) -> dict:
        """회사 사이트 창의 로그인 상태. 창이 닫혔거나 다른 곳(간편 로그인 공급자)에 가 있으면 logged_in=False."""
        if self._page is None or self._page.is_closed():
            return {"open": False, "logged_in": False}
        p = self._page
        try:
            has_password = p.locator("input[type=password]").count() > 0
        except Exception:  # noqa: BLE001 (이동 중)
            return {"open": True, "logged_in": False, "url": p.url}
        popups = [x for x in p.context.pages if x is not p and not x.is_closed() and x is not self.source.page]
        return {"open": True, "url": p.url, "host": urlparse(p.url).hostname, "has_password": has_password,
                "popups": len(popups)}

    def click_social_login(self, providers: list[str]) -> str | None:
        """허용한 간편 로그인 버튼 하나를 누른다. 아이디 · 비밀번호는 입력하지 않는다. 누른 공급자 이름 또는 None."""
        pats = [[n, SOCIAL_PATTERNS[n]] for n in providers if n in SOCIAL_PATTERNS]
        if not pats:
            return None
        name = self.page.evaluate(SOCIAL_JS, pats)
        if not name:
            return None
        el = self.page.locator(f'[data-agent-social="{name}"]').first
        try:
            with self.page.expect_navigation(timeout=5000):
                el.click()
        except Exception:  # noqa: BLE001 (팝업으로 열리거나 화면 안에서만 바뀜)
            pass
        return name

    def bring_to_front(self) -> None:
        """사용자가 로그인할 창을 앞으로 가져온다."""
        if self._page is not None and not self._page.is_closed():
            self._page.bring_to_front()

    def close_page(self) -> None:
        if self._page is not None and not self._page.is_closed():
            self._page.close()
        self._page = None

    # 화면 ------------------------------------------------------------
    def snapshot(self) -> dict:
        snap = self.page.evaluate(SNAPSHOT_JS)
        msg, self.last_dialog = getattr(self, "last_dialog", None), None
        if msg:
            snap["error"] = msg if not snap.get("error") else f"{msg} / {snap['error']}"
        return snap

    def _el(self, ref: str):
        loc = self.page.locator(f'[data-agent-ref="{ref}"]')
        if not loc.count():
            raise LayoutChanged(f"화면에 없는 요소: {ref}. page_snapshot을 다시 본다")
        return loc.first

    def _settle(self, before: str) -> None:
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:  # noqa: BLE001
            pass
        if self.page.url != before:
            self._check_host()

    def click(self, ref: str) -> None:
        before = self.page.url
        el = self._el(ref)
        try:
            with self.page.expect_navigation(timeout=3000):
                el.click()
        except Exception:  # noqa: BLE001 (화면 안에서만 바뀌는 버튼)
            pass
        self._settle(before)

    def fill(self, ref: str, value: str) -> None:
        self._el(ref).fill(value)

    def _postcode_frame(self):
        """주소 검색 창(카카오 · 다음 우편번호)의 검색 칸이 있는 프레임. 레이어(iframe) · 새 창 둘 다 찾는다."""
        pages = [self.page, *[p for p in self.page.context.pages if p is not self.page and not p.is_closed()]]
        for pg in pages:
            for fr in pg.frames:
                if not POSTCODE_URL.search(fr.url or ""):
                    continue
                try:
                    if fr.locator(POSTCODE_INPUT).count():
                        return fr
                except Exception:  # noqa: BLE001 (닫히는 중인 프레임)
                    continue
        return None

    def fill_address(self, query: str, open_ref: str | None = None) -> dict:
        """주소 검색 창에서 query로 찾아 첫 결과를 고른다. 창이 없으면 open_ref(검색 버튼)를 눌러 연다.
        고르면 사이트 스크립트가 우편번호 · 주소 칸을 채운다. 돌려주는 값: 창을 찾았는지, 결과 수."""
        fr = self._postcode_frame()
        if fr is None and open_ref:
            self._el(open_ref).click()
            for _ in range(40):
                self.page.wait_for_timeout(250)
                fr = self._postcode_frame()
                if fr is not None:
                    break
        if fr is None:
            return {"frame": False, "results": 0}
        box = fr.locator(POSTCODE_INPUT).first
        box.wait_for(state="visible", timeout=10000)
        box.fill(query)
        box.press("Enter")
        items = fr.locator(POSTCODE_RESULT)
        try:
            items.first.wait_for(state="visible", timeout=8000)
        except Exception:  # noqa: BLE001 (결과 없음)
            return {"frame": True, "results": 0}
        n = items.count()
        items.first.click()
        self.page.wait_for_timeout(800)
        return {"frame": True, "results": n}

    def screenshot(self, path: Path) -> None:
        """지원서 화면 전체 캡처 (사용자가 입력 내용을 확인하는 용도)."""
        self.page.screenshot(path=str(path), full_page=True)

    def select(self, ref: str, option_label: str) -> None:
        self._el(ref).select_option(label=option_label)

    def check(self, ref: str) -> None:
        self._el(ref).check()

    def upload(self, ref: str, path: Path | list[Path]) -> None:
        paths = path if isinstance(path, list) else [path]
        self._el(ref).set_input_files([str(x) for x in paths])

    def submit(self, ref: str) -> dict:
        """최종 제출 버튼을 누르고 결과 화면을 읽는다. 판단은 도구가 한다."""
        self.click(ref)
        # 완료 화면 · 오류 · 확인 창이 뜰 때까지 기다린다 (최대 약 6초)
        snap = None
        for _ in range(20):
            self.page.wait_for_timeout(300)
            try:
                snap = self.snapshot()
            except Exception:  # noqa: BLE001 (화면 이동 중)
                continue
            if snap.get("done") or snap.get("error") or snap.get("confirm"):
                break
        return snap or self.snapshot()
