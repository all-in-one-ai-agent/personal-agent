"""Google 연결: GmailSource · GoogleCalendarSink (3번 문서 6장, #11).

- 인증: 데스크톱 앱 OAuth. 클라이언트 파일 secrets/google_client.json(사용자가 Google Cloud에서 만듦),
  토큰 secrets/google_token.json. 둘 다 git 제외. 값은 화면 · 로그에 찍지 않는다
- 권한: gmail.readonly(메일 읽기) · calendar.events(일정 읽기 · 쓰기). 메일 발송 권한은 없다
- OAuth 앱이 테스트 상태면 동의가 7일 뒤 만료된다. 갱신이 실패하면 GoogleAuthRequired → 앱이 '다시 연결'을 띄운다
- 메일 본문은 메모리에만 둔다 (N-07)
"""
from __future__ import annotations

import base64
import logging
import re
from datetime import UTC, datetime
from email.utils import parseaddr
from html import unescape
from typing import Any
from zoneinfo import ZoneInfo

from server.adapters.calendar import CalendarSink
from server.adapters.job_source import SourceError
from server.adapters.mail_source import Email, MailSource

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/calendar.events"]
KST = ZoneInfo("Asia/Seoul")
APP_TAG = "personal-agent"     # 우리가 만든 일정 표시 (extendedProperties.private.source)
MAX_POLL = 100                 # 한 번에 읽는 메일 ID 상한


class GoogleAuthRequired(SourceError):
    """토큰 없음 · 만료 · 권한 취소. 사용자가 다시 연결해야 한다."""
    code = "LOGIN_REQUIRED"


# ------------------------------------------------------------------ 인증
def _paths(settings) -> tuple[Any, Any]:
    return settings.path(settings.google_client_file), settings.path(settings.google_token_file)


def load_credentials(settings):
    """저장된 토큰을 읽고 필요하면 갱신한다. 브라우저를 열지 않는다 (서버 · 스케줄러용)."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    _, token = _paths(settings)
    if not token.exists():
        raise GoogleAuthRequired("Google 연결 전: python -m server.cli google-login")
    creds = Credentials.from_authorized_user_file(str(token), SCOPES)
    if creds.valid:
        return creds
    if not creds.refresh_token:
        raise GoogleAuthRequired("Google 토큰에 갱신 정보가 없음. 다시 연결 필요")
    try:
        creds.refresh(Request())
    except RefreshError as e:   # 테스트 앱 7일 만료 · 권한 취소
        raise GoogleAuthRequired(f"Google 다시 연결 필요 ({type(e).__name__})") from None
    token.write_text(creds.to_json(), encoding="utf-8")
    return creds


def login(settings) -> dict:
    """브라우저로 동의를 받아 토큰을 저장한다 ('Google 다시 연결'). 사용자가 직접 동의한다."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    client, token = _paths(settings)
    if not client.exists():
        return {"ok": False,
                "error": f"OAuth 클라이언트 파일이 없음: {settings.google_client_file} (Google Cloud에서 데스크톱 앱용으로 만들어 저장)"}
    flow = InstalledAppFlow.from_client_secrets_file(str(client), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", open_browser=True)
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text(creds.to_json(), encoding="utf-8")
    return {"ok": True, "scopes": sorted(creds.scopes or SCOPES)}


def _service(name: str, version: str, settings):
    from googleapiclient.discovery import build

    return build(name, version, credentials=load_credentials(settings), cache_discovery=False)


def _wrap_http(e: Exception) -> Exception:
    """401 · 403(권한)은 다시 연결, 나머지는 그대로."""
    status = getattr(getattr(e, "resp", None), "status", None)
    if status in (401,):
        return GoogleAuthRequired("Google 인증 만료. 다시 연결 필요")
    return e


# ------------------------------------------------------------------ Gmail
def _b64(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def html_to_text(html: str) -> str:
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", t)
    t = re.sub(r"<[^>]+>", " ", t)
    t = unescape(t)
    t = re.sub(r"[ \t ]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t).strip()


def message_body(payload: dict) -> str:
    """text/plain을 먼저, 없으면 text/html을 글로 바꾼다. 첨부는 읽지 않는다."""
    plain: list[str] = []
    html: list[str] = []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        data = (part.get("body") or {}).get("data")
        if part.get("filename"):
            return
        if data and mime == "text/plain":
            plain.append(_b64(data))
        elif data and mime == "text/html":
            html.append(_b64(data))
        for p in part.get("parts") or []:
            walk(p)

    walk(payload)
    if plain:
        return "\n".join(plain).strip()
    return html_to_text("\n".join(html)) if html else ""


def to_email(msg: dict) -> Email:
    headers = {h["name"].lower(): h["value"] for h in (msg.get("payload") or {}).get("headers") or []}
    received = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, tz=UTC).astimezone(KST)
    return Email(message_id=msg["id"], received_at=received, sender=parseaddr(headers.get("from", ""))[1],
                 subject=headers.get("subject", ""), body=message_body(msg.get("payload") or {}))


class GmailSource(MailSource):
    """받은편지함 메일만 읽는다 (gmail.readonly)."""

    def __init__(self, settings=None, service=None, query: str = "in:inbox"):
        self._svc = service or _service("gmail", "v1", settings)
        self.query = query

    def poll(self, since: datetime | None, until: datetime | None = None) -> list[str]:
        q = [self.query]
        if since:
            q.append(f"after:{int(since.timestamp())}")
        if until:
            q.append(f"before:{int(until.timestamp())}")
        ids: list[str] = []
        token = None
        try:
            while len(ids) < MAX_POLL:
                res = self._svc.users().messages().list(userId="me", q=" ".join(q), pageToken=token,
                                                        maxResults=min(100, MAX_POLL - len(ids))).execute()
                ids += [m["id"] for m in res.get("messages") or []]
                token = res.get("nextPageToken")
                if not token:
                    break
            # 받은 시각 순서 (목록은 최신순). after:는 초 단위라 경계 메일을 한 번 더 거른다
            dated = []
            for mid in ids:
                m = self._svc.users().messages().get(userId="me", id=mid, format="minimal").execute()
                at = datetime.fromtimestamp(int(m["internalDate"]) / 1000, tz=UTC)
                if (since is None or at > since) and (until is None or at <= until):
                    dated.append((at, mid))
        except Exception as e:  # noqa: BLE001
            raise _wrap_http(e) from None
        return [mid for _, mid in sorted(dated)]

    def get(self, message_id: str) -> Email | None:
        try:
            msg = self._svc.users().messages().get(userId="me", id=message_id, format="full").execute()
        except Exception as e:  # noqa: BLE001
            if getattr(getattr(e, "resp", None), "status", None) == 404:
                return None
            raise _wrap_http(e) from None
        return to_email(msg)


# ------------------------------------------------------------------ Calendar
def _event_time(ev: dict, key: str) -> datetime | None:
    v = ev.get(key) or {}
    if "dateTime" not in v:
        return None     # 종일 일정(공휴일 등)은 면접 겹침으로 보지 않는다
    return datetime.fromisoformat(v["dateTime"].replace("Z", "+00:00"))


class GoogleCalendarSink(CalendarSink):
    """우리가 만든 면접 일정은 extendedProperties.private에 application_id · interview_id를 달아 찾는다."""

    def __init__(self, settings=None, service=None, calendar_id: str = "primary"):
        self._svc = service or _service("calendar", "v3", settings)
        self.calendar_id = calendar_id

    def _events(self) -> Any:
        return self._svc.events()

    def find_conflicts(self, start, end, *, exclude_application=None):
        try:
            res = self._events().list(calendarId=self.calendar_id, timeMin=start.isoformat(), timeMax=end.isoformat(),
                                      singleEvents=True, orderBy="startTime", maxResults=50).execute()
        except Exception as e:  # noqa: BLE001
            raise _wrap_http(e) from None
        out = []
        for ev in res.get("items") or []:
            s, t = _event_time(ev, "start"), _event_time(ev, "end")
            if s is None or t is None or ev.get("status") == "cancelled" or ev.get("transparency") == "transparent":
                continue
            if not (s < end and t > start):
                continue
            priv = (ev.get("extendedProperties") or {}).get("private") or {}
            if exclude_application and priv.get("application_id") == str(exclude_application):
                continue
            kind = "interview" if priv.get("source") == APP_TAG else "personal"
            out.append({"id": ev["id"], "title": ev.get("summary") or "(제목 없음)", "starts_at": s, "ends_at": t, "kind": kind})
        return out

    def _find_own(self, key: str, value: str) -> dict | None:
        res = self._events().list(calendarId=self.calendar_id, privateExtendedProperty=f"{key}={value}",
                                  singleEvents=True, maxResults=5).execute()
        items = [e for e in res.get("items") or [] if e.get("status") != "cancelled"]
        return items[0] if items else None

    def upsert_interview_event(self, application_id, interview_id, title, start, end):
        body = {
            "summary": title,
            "start": {"dateTime": start.isoformat(), "timeZone": "Asia/Seoul"},
            "end": {"dateTime": end.isoformat(), "timeZone": "Asia/Seoul"},
            "extendedProperties": {"private": {"source": APP_TAG, "interview_id": str(interview_id),
                                               **({"application_id": str(application_id)} if application_id else {})}},
        }
        try:
            cur = (self._find_own("application_id", str(application_id)) if application_id
                   else self._find_own("interview_id", str(interview_id)))
            if cur:
                if _event_time(cur, "start") == start and _event_time(cur, "end") == end:
                    return {"event_id": cur["id"], "action": "unchanged"}
                self._events().patch(calendarId=self.calendar_id, eventId=cur["id"], body=body).execute()
                return {"event_id": cur["id"], "action": "moved"}
            ev = self._events().insert(calendarId=self.calendar_id, body=body).execute()
        except Exception as e:  # noqa: BLE001
            raise _wrap_http(e) from None
        return {"event_id": ev["id"], "action": "created"}
