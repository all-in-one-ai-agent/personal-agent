"""python -m test_site  →  http://127.0.0.1:8800"""
from __future__ import annotations

import argparse

import uvicorn

from test_site.app import SiteConfig, create_app


def main() -> None:
    ap = argparse.ArgumentParser(description="테스트 채용 사이트 (사람인 흉내, 로컬 전용)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8800)
    ap.add_argument("--captcha-limit", type=int, default=SiteConfig.captcha_limit, help="이 요청 수를 넘으면 캡차 화면")
    args = ap.parse_args()
    uvicorn.run(create_app(SiteConfig(captcha_limit=args.captcha_limit)), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
