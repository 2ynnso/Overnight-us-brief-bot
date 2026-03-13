# Overnight US Brief

미국 장 마감 이후 주요 RSS 기사를 수집하고, LLM으로 한국어 요약을 생성한 뒤 Telegram으로 전송하는 자동화 프로젝트입니다.

## Features

- Nasdaq RSS 기반 오버나잇 뉴스 수집
- 키워드 필터링과 중복 제거
- Claude 기반 한국어 브리핑 생성
- Telegram 자동 발송
- `launchd`용 실행 스크립트와 plist 포함

## Stack

- Python
- Requests / Feedparser
- Anthropic API
- Telegram Bot API
- APScheduler

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

프로젝트 폴더에 `.env` 파일을 만들고 아래 값을 채웁니다.

```env
ANTHROPIC_API_KEY=your_api_key
CLAUDE_MODEL=your_model_name
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id
SEND_HOUR=7
SEND_MINUTE=30
```

## Run

한 번만 실행:

```bash
python main.py --once
```

스케줄러 실행:

```bash
python main.py
```

Telegram 연결 테스트:

```bash
python test_telegram.py
```

## Automation

- `run_daily.sh`: 일일 실행용 쉘 스크립트
- `com.2ys.overnight-us-brief.plist`: macOS `launchd` 등록 파일

## Repo Name

- `overnight-us-brief`
