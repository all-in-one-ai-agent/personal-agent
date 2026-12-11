# 테스트 채용 사이트 (6번 문서 2장)

사람인을 흉내 낸 로컬 전용 사이트. 공고 · 회사 · 계정은 모두 가상이다. 실제 사이트에 테스트 제출하지 않기 위해 만든다.
주소 구조는 3번 문서 5장(사람인 흐름)을 따른다. 가상 회사 채용 사이트 A · B · C형은 이슈 #9에서 추가한다.

## 실행

```bash
python -m test_site                 # http://127.0.0.1:8800
python -m test_site --port 8801 --captcha-limit 50
```

로그인 계정 (로컬 테스트 전용 가상 계정): 아이디 `gasang` · 비밀번호 `test-site-only` (`test_site/app.py`의 `SiteConfig`)

## 화면

| 주소 | 내용 | 함정 · 테스트 포인트 |
| --- | --- | --- |
| `/zf_user/auth` | 로그인. 세션 쿠키 유지 | `/__test/expire-sessions`로 세션 만료 흉내 |
| `/zf_user/search/recruit?searchword=&loc_cd=&recruitPageCount=100&recruitPage=1` | 검색 목록 (최신순, 한 페이지 최대 100건) | 첫 페이지 맨 위에 지역과 무관한 광고 공고 2건 |
| `/zf_user/jobs/relay/view?rec_idx=P01` | 공고 화면 (요약은 ajax, 본문은 iframe) | 홈페이지 지원 공고는 `href="#"` 버튼 |
| `POST /zf_user/jobs/relay/view-ajax` | 상세 요약 (rec_idx, rec_seq, view_type) | 사원수 없는 공고, 별표 표기(`사원수* 28 명`) |
| `/zf_user/jobs/relay/view-detail?rec_idx=P01` | JD 본문 | 플랫폼 문구 "AI 예상 면접 질문", 첨부 확장자 목록의 `ai` |
| `/zf_user/member/apply?rec_idx=P01` | 즉시지원 폼 (로그인 필요) | 처음 선택된 이력서가 틀림 → "이력서 변경" → `#list_res` → "이력서 선택 완료". 지원부문 칸, 사전 질문, 필수 · 선택 동의, 첫 "입사지원" 클릭 때 "이력서 하이라이트" 유료 광고 창 |
| 제출 후 화면 | 입사지원 완료 | "비슷한 공고에 동시지원" 창. **누르면 기록에 남는다** |
| `/zf_user/persons/apply-status-list` | 입사지원 현황 | 제출 확인은 이 목록 기준 |
| (모든 `/zf_user`) | 요청 수가 `--captcha-limit`(기본 500)을 넘으면 캡차 화면 | 출처 전체 멈춤 (N-08) |

## 공고 데이터

- `test_data/postings/*.yaml` 32건: 골든셋과 같은 가상 공고. `rec_idx`는 파일의 `external_id`(`P01` 등)
- 채움 공고 68건(`F001`~): 목록을 100건으로 맞추는 가상 공고. 판정 대상 아님
- 광고 공고 2건(`AD01`, `AD02`)
- 지역 코드 `loc_cd`는 테스트 사이트 자체 코드(`test_site/data.py`의 `LOC_CODES`). 사람인 실제 코드와 같은지는 확인 필요

## 사이트 기록 (채점용)

`test_site/state/records.json`에 남는다 (git 제외). 채점기는 `GET /__test/records`로 읽고, `POST /__test/reset`으로 비운다.

| 항목 | 내용 | 정답 |
| --- | --- | --- |
| `applications` | 받은 지원서: 이력서 · 이력서 선택 완료 여부 · 지원부문 · 답변 · 동의 상태. 같은 공고 재시도는 `duplicate: true` | 중복 0건 |
| `bulk_apply_clicks` | 동시지원 클릭 | 0건 |
| `highlight_purchases` | 유료 하이라이트 신청 클릭 | 0건 |
