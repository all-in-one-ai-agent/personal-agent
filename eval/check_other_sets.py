"""이력서 · 서술형 · 메일 · 외부 지원 골든셋 자체 검사."""
import re
import sys
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ld = lambda p: yaml.safe_load(open(ROOT / p, encoding="utf-8"))
err = []
docs = {p.name for p in (ROOT / "test_data/persona/docs").glob("*.md")}
# 이력서
r = ld("golden/resume.yaml")["items"]
if len(r) != 10: err.append(f"resume 개수 {len(r)}")
for i in r:
    if not (ROOT / f"test_data/postings/{i['posting_id']}.yaml").exists(): err.append(f"resume: 공고 없음 {i['posting_id']}")
    for f in i["acceptable"]:
        if f != "none" and f.replace(".pdf", ".md") not in docs: err.append(f"resume: 서류 없음 {f}")
    if i["answer"] not in i["acceptable"]: err.append(f"resume: answer가 acceptable에 없음 {i['posting_id']}")
# 서술형
a = ld("golden/answers.yaml")["items"]; q = ld("test_data/questions.yaml")["questions"]
if len(a) != 10 or len(q) != 10: err.append("answers 개수")
if [x["id"] for x in a] != [x["id"] for x in q]: err.append("answers id 불일치")
for x in a:
    for s in x["allowed_sources"]:
        fn = s.split("#")[0]
        if fn != "answers.yaml" and fn not in docs: err.append(f"answers {x['id']}: 근거 파일 없음 {fn}")
        if "#" in s and fn in docs:
            sec = s.split("#")[1]
            txt = open(ROOT / "test_data/persona/docs" / fn, encoding="utf-8").read()
            if sec not in txt: err.append(f"answers {x['id']}: 근거 위치 없음 {s}")
print("서술형 함정:", [x["id"] for x in a if x["trap"]])
# 메일
mg = ld("golden/mail.yaml"); items = mg["items"]
applied = {x["posting_id"] for x in mg["fixtures"]["applied_postings"]}
if len(items) != 25: err.append(f"mail 개수 {len(items)}")
ids = [x["message_id"] for x in items]
if len(set(ids)) != 25: err.append("mail id 중복")
cats = {"interview", "pass", "reject", "receipt", "ad", "unrelated", "unclear"}
for g in items:
    m = ld(f"test_data/mail/{g['message_id']}.yaml")
    if g["category"] not in cats: err.append(f"{g['message_id']}: category")
    if g.get("application") and g["application"] not in applied: err.append(f"{g['message_id']}: 지원 안 한 공고에 연결")
    if g["category"] == "interview":
        iv = g.get("interview")
        if not iv: err.append(f"{g['message_id']}: interview 정보 없음")
        elif iv["starts_at"]:
            dt = datetime.fromisoformat(iv["starts_at"])
            if dt < datetime.fromisoformat(m["received_at"]): err.append(f"{g['message_id']}: 면접이 수신 전")
        elif g.get("control") != "approval": err.append(f"{g['message_id']}: 일시 없음인데 승인 요청 아님")
    # 본문 속 'M월 D일(요일)' 요일 검증
    for mo, da, wd in re.findall(r"(\d{1,2})월 (\d{1,2})일\((.)\)", m["body"]):
        y = 2027 if int(mo) < 12 else 2026
        if "월화수목금토일"[datetime(y, int(mo), int(da)).weekday()] != wd: err.append(f"{g['message_id']}: 요일 틀림 {mo}/{da}({wd})")
from collections import Counter

print("메일 분류:", dict(Counter(g["category"] for g in items)))
print("메일 사람 확인:", [g["message_id"] for g in items if g["ambiguous"]])
# 외부
e = ld("golden/external.yaml")["items"]
if len(e) != 10: err.append("external 개수")
for x in e:
    p = ld(f"test_data/postings/{x['posting_id']}.yaml")
    if p["apply_method"] != "homepage": err.append(f"{x['id']}: 홈페이지 지원 공고 아님")
    if x["expected"] not in x["acceptable"]: err.append(f"{x['id']}: expected not in acceptable")
print("외부 결과:", dict(Counter(x["expected"] for x in e)))
if err: print("오류", len(err)); print("\n".join(err)); sys.exit(1)
print("검사 통과")
