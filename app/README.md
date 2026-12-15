# 데스크톱 앱 (Electron + React)

화면만 맡는다. DB · LLM 키를 갖지 않고, 읽기는 HTTP(`/api/*`), 명령은 WebSocket(`/ws`)으로 서버에 시킨다 (2번 문서 7장). 화면 설계는 노션 8번 문서.

| 화면 | 내용 | 요구사항 |
| --- | --- | --- |
| 보드 | 단계별 공고 수 · 공고 카드(통과 · 애매 · 지원 완료 · 제외) · 승인 요청 승인/거절 · 지금 돌리기(수집 · 판정 · 지원 · 메일 · 전부) | F-30 |
| 지원 내역 | 지원별 상태 · 이력서와 고른 이유 · 올린 파일 · 제출 직전/직후 캡처 | F-30 |
| 실행 기록 | 실행별 도구 호출 타임라인 · 통제 반응(침묵 · 보류 · 승인 · 자동 · 멈춤) · 작업별 토큰 | F-31 |
| 설정 | 자동 지원 켜기/끄기 · 수집 · 지원 간격 · 지원 조건 편집(새 버전) · 사람인 로그인 · Google 다시 연결 · 서류와 포트폴리오 묶음(보기만) | F-01 · F-03 |

## 실행

Node 22가 필요하다 (`mise.toml`). 레포 루트에 `.venv`와 `config.yaml`(없으면 `config.demo.yaml`)이 있어야 한다.

```bash
cd app
npm install
npm start          # 화면 빌드 후 Electron 창. 서버(127.0.0.1:8765)가 없으면 앱이 띄우고, 앱을 닫으면 같이 끈다
npm run dev        # 개발: Vite(5173) + Electron, 고치면 바로 반영
```

- 서버 토큰은 `secrets/server_token`(또는 `AGENT_SERVER_TOKEN`)을 Electron 메인이 읽어 화면에 넘긴다
- 다른 설정 파일로 띄우려면 `AGENT_CONFIG=config.demo.yaml npm start`
- 브라우저로 화면만 볼 때: 서버를 따로 띄우고 `npx vite` 후 http://localhost:5173 (개발 서버가 토큰을 건넨다)
- 앱이 서버를 못 띄우면 연결 실패 화면에 서버 로그 끝부분이 나온다. 레포 루트에서 `python -m server.cli serve`로 직접 띄워도 된다
