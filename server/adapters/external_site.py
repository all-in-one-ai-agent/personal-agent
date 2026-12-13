"""처음 보는 회사 · 채용 사이트를 다루는 브라우저 어댑터 (3번 문서 2-5장, #9 · F-16).

사람인 공고의 '홈페이지 지원' 버튼으로 열린 새 창(팝업)을 쓴다. 사이트마다 구조가 달라 선택자를 미리 정하지 않는다.
화면의 입력 · 이동 요소에 번호(data-agent-ref)를 붙여 돌려주고, 에이전트는 그 번호(ref)로 가리킨다.
- 브라우저 전용 스레드에서만 부른다 (server/adapters/browser.py)
- 기본은 로컬 테스트 사이트만 연다(allowed_hosts). 설정 external_allow_real을 켜면 https 회사 사이트도 연다 (#11).
  어느 쪽이든 사이트마다 첫 제출은 control_gate 규칙 5로 사용자 승인을 받는다
- 판단(누를지 · 체크할지)은 도구(server/tools/external_tools.py)가 한다. 여기는 화면 조작만
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from server.adapters.job_source import LayoutChanged

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

SNAPSHOT_JS = r"""() => {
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
    else if (el.type === 'file') f.filled = el.files && el.files.length > 0;
    else if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') { f.filled = (el.value || '').trim() !== '';
      if (el.maxLength > 0) f.max_chars = el.maxLength; }
    f.form_submit = (el.tagName === 'BUTTON' && (el.type || 'submit') === 'submit' && !!el.form)
                    || (el.tagName === 'INPUT' && el.type === 'submit');
    out.push(f);
  }
  const err = document.querySelector('.err, .error, [role=alert], #form_error');
  return {url: location.href, title: document.title, text: document.body.innerText.slice(0, 6000),
          error: err ? err.innerText.trim() : null, elements: out,
          has_password: !!document.querySelector('input[type=password]'),
          done: !!document.querySelector('#apply_complete') || /지원이 완료|접수가 완료|지원서가 접수/.test(document.body.innerText)};
}"""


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
        src._goto(f"/zf_user/jobs/relay/view?rec_idx={external_id}")
        btn = src.page.locator(getattr(src, "HOMEPAGE_BUTTON", "#btn_homepage")).first
        if not btn.count():
            raise LayoutChanged("'홈페이지 지원' 버튼이 없다")
        with src.page.context.expect_page() as info:
            btn.click()
        self._page = info.value
        self._page.wait_for_load_state("domcontentloaded")
        self._check_host()
        return {"url": self._page.url, "host": urlparse(self._page.url).hostname}

    def close_page(self) -> None:
        if self._page is not None and not self._page.is_closed():
            self._page.close()
        self._page = None

    # 화면 ------------------------------------------------------------
    def snapshot(self) -> dict:
        return self.page.evaluate(SNAPSHOT_JS)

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

    def select(self, ref: str, option_label: str) -> None:
        self._el(ref).select_option(label=option_label)

    def check(self, ref: str) -> None:
        self._el(ref).check()

    def upload(self, ref: str, path: Path) -> None:
        self._el(ref).set_input_files(str(path))

    def submit(self, ref: str) -> dict:
        """최종 제출 버튼을 누르고 결과 화면을 읽는다. 판단은 도구가 한다."""
        self.click(ref)
        self.page.wait_for_timeout(200)
        return self.snapshot()
