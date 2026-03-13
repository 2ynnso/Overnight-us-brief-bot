import argparse
import hashlib
import html
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import feedparser
import requests
from apscheduler.schedulers.blocking import BlockingScheduler
from anthropic import Anthropic
from dateutil import parser as dtparser
from dotenv import load_dotenv

load_dotenv()

KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "").strip()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

SEND_HOUR = int(os.getenv("SEND_HOUR", "7"))
SEND_MINUTE = int(os.getenv("SEND_MINUTE", "30"))
MAX_ARTICLES = int(os.getenv("MAX_ARTICLES", "15"))
CACHE_FILE = Path(os.getenv("CACHE_FILE", "sent_cache.json"))
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "20"))
CLAUDE_TIMEOUT = int(os.getenv("CLAUDE_TIMEOUT", "60"))

DEFAULT_FEEDS = [
    "https://www.nasdaq.com/feed/rssoutbound?category=Markets",
    "https://www.nasdaq.com/feed/rssoutbound?category=Stocks",
    "https://www.nasdaq.com/feed/nasdaq-original/rss.xml",
]
RSS_FEEDS = [
    feed.strip()
    for feed in os.getenv("RSS_FEEDS", ",".join(DEFAULT_FEEDS)).split(",")
    if feed.strip()
]

INCLUDE_KEYWORDS = [
    "fed",
    "federal reserve",
    "treasury",
    "yield",
    "inflation",
    "cpi",
    "ppi",
    "payroll",
    "jobs",
    "labor",
    "recession",
    "rate cut",
    "interest rate",
    "tariff",
    "oil",
    "crude",
    "dollar",
    "usd",
    "bond",
    "stocks",
    "market",
    "nasdaq",
    "s&p 500",
    "dow",
    "geopolitical",
    "consumer",
    "retail sales",
]
EXCLUDE_KEYWORDS = [
    "sports",
    "lifestyle",
    "travel",
    "weather",
    "celebrity",
    "entertainment",
]

SYSTEM_PROMPT = """
너는 한국 투자자를 위한 미국 오버나잇 브리핑 에디터다.
주어진 기사만 근거로 한국어 브리핑을 작성한다.
추측하지 말고, 기사에 없는 사실을 만들지 말고, 과장하지 마라.
중복 기사는 묶고 시장 영향이 큰 이슈를 우선한다.
""".strip()

client = Anthropic(api_key=ANTHROPIC_API_KEY, timeout=CLAUDE_TIMEOUT) if ANTHROPIC_API_KEY else None


def require_env() -> None:
    missing = []
    if not ANTHROPIC_API_KEY:
        missing.append("ANTHROPIC_API_KEY")
    if not CLAUDE_MODEL:
        missing.append("CLAUDE_MODEL")
    if not TELEGRAM_BOT_TOKEN:
        missing.append("TELEGRAM_BOT_TOKEN")
    if not TELEGRAM_CHAT_ID:
        missing.append("TELEGRAM_CHAT_ID")
    if not RSS_FEEDS:
        missing.append("RSS_FEEDS")
    if missing:
        raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")


def normalize_text(text: str) -> str:
    return " ".join(html.unescape(text or "").split()).strip()


def article_fingerprint(title: str, link: str) -> str:
    raw = f"{title}|{link}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def is_relevant(text: str) -> bool:
    lowered = text.lower()
    if any(keyword in lowered for keyword in EXCLUDE_KEYWORDS):
        return False
    return any(keyword in lowered for keyword in INCLUDE_KEYWORDS)


def get_overnight_window(reference_kst: Optional[datetime] = None) -> tuple[datetime, datetime, datetime, datetime]:
    now_kst = reference_kst or datetime.now(KST)
    now_et = now_kst.astimezone(ET)
    previous_day = now_et.date() - timedelta(days=1)

    if now_et.weekday() == 0:
        previous_day -= timedelta(days=2)
    elif now_et.weekday() == 6:
        previous_day -= timedelta(days=1)

    market_close_et = datetime(
        year=previous_day.year,
        month=previous_day.month,
        day=previous_day.day,
        hour=16,
        minute=0,
        tzinfo=ET,
    )
    return market_close_et.astimezone(UTC), now_kst.astimezone(UTC), market_close_et, now_kst


def parse_entry_datetime(entry: Any) -> Optional[datetime]:
    for field in ("published", "updated", "created"):
        raw_value = entry.get(field)
        if not raw_value:
            continue
        try:
            parsed = dtparser.parse(raw_value)
        except Exception:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    return None


def load_cache() -> dict[str, Any]:
    if not CACHE_FILE.exists():
        return {}
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_cache(cache: dict[str, Any]) -> None:
    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch_feed(feed_url: str) -> feedparser.FeedParserDict:
    response = requests.get(
        feed_url,
        headers={"User-Agent": "overnight-us-brief/1.0"},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    return feedparser.parse(response.content)


def fetch_articles(reference_kst: Optional[datetime] = None) -> tuple[list[dict[str, Any]], datetime, datetime]:
    window_start_utc, window_end_utc, market_close_et, now_kst = get_overnight_window(reference_kst)
    articles: list[dict[str, Any]] = []
    seen = set()

    for feed_url in RSS_FEEDS:
        try:
            parsed_feed = fetch_feed(feed_url)
            print(f"Fetched feed: {feed_url}")
        except requests.Timeout:
            print(f"Timed out while fetching feed: {feed_url}")
            continue
        except requests.RequestException as exc:
            print(f"Failed to fetch feed: {feed_url} ({exc})")
            continue
        except Exception as exc:
            print(f"Unexpected feed error: {feed_url} ({exc})")
            continue

        for entry in parsed_feed.entries:
            title = normalize_text(entry.get("title", ""))
            summary = normalize_text(entry.get("summary", "") or entry.get("description", ""))
            link = normalize_text(entry.get("link", ""))
            published_utc = parse_entry_datetime(entry)

            if not title or not link or published_utc is None:
                continue
            if not window_start_utc <= published_utc <= window_end_utc:
                continue

            combined_text = f"{title} {summary}"
            if not is_relevant(combined_text):
                continue

            fingerprint = article_fingerprint(title, link)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)

            source = normalize_text(getattr(parsed_feed.feed, "title", "") or entry.get("source", {}).get("title", ""))
            articles.append(
                {
                    "title": title,
                    "summary": summary,
                    "link": link,
                    "source": source or "Unknown",
                    "published_utc": published_utc,
                    "published_kst": published_utc.astimezone(KST),
                    "published_et": published_utc.astimezone(ET),
                }
            )

    articles.sort(key=lambda item: item["published_utc"], reverse=True)
    return articles[:MAX_ARTICLES], market_close_et, now_kst


def build_prompt(articles: list[dict[str, Any]], market_close_et: datetime, now_kst: datetime) -> str:
    lines = []
    for idx, article in enumerate(articles, start=1):
        lines.append(
            f"[{idx}] {article['title']}\n"
            f"Source: {article['source']}\n"
            f"Published(ET): {article['published_et'].strftime('%Y-%m-%d %H:%M')}\n"
            f"Published(KST): {article['published_kst'].strftime('%Y-%m-%d %H:%M')}\n"
            f"Summary: {article['summary'] or 'No summary'}\n"
            f"Link: {article['link']}"
        )

    articles_block = "\n\n".join(lines)
    return f"""
오버나잇 시간창:
- 미국 시장 마감: {market_close_et.strftime('%Y-%m-%d %H:%M %Z')}
- 현재 한국시간: {now_kst.strftime('%Y-%m-%d %H:%M %Z')}

출력 형식:
📌 Overnight US Brief | {now_kst.strftime('%Y-%m-%d')}

1. [핵심 뉴스]
- 2문장 이내 설명

2. [핵심 뉴스]
- 2문장 이내 설명

3. [핵심 뉴스]
- 2문장 이내 설명

[시장 해석]
- 금리 / 달러 / 주식 관점에서 2~3문장

[오늘 체크 포인트]
- 2개만

규칙:
- 주어진 기사만 근거로 쓴다.
- 중복 기사는 하나로 합친다.
- 중요도가 높은 3~5개만 남긴다.
- 900자 안팎으로 간결하게 쓴다.
- 링크는 넣지 않는다.

기사 목록:
{articles_block}
""".strip()


def build_fallback_summary(articles: list[dict[str, Any]], now_kst: datetime) -> str:
    if not articles:
        return (
            f"📌 Overnight US Brief | {now_kst.strftime('%Y-%m-%d')}\n\n"
            "미국 전일장 마감 이후 현재까지 수집된 RSS 기사 중 조건에 맞는 주요 뉴스가 없었습니다."
        )

    lines = [f"📌 Overnight US Brief | {now_kst.strftime('%Y-%m-%d')}", "", "[주요 기사]"]
    for idx, article in enumerate(articles[:5], start=1):
        lines.append(
            f"{idx}. {article['title']}\n"
            f"- {article['source']} | {article['published_kst'].strftime('%m-%d %H:%M KST')}"
        )

    lines.extend(
        [
            "",
            "[메모]",
            "- Claude 요약 호출이 실패해 기사 제목 기반으로 대체 발송했습니다.",
            "- API quota 또는 billing 설정을 확인한 뒤 다시 Claude 요약을 활성화하세요.",
        ]
    )
    return "\n".join(lines)


def summarize_articles(articles: list[dict[str, Any]], market_close_et: datetime, now_kst: datetime) -> str:
    if not articles:
        return (
            f"📌 Overnight US Brief | {now_kst.strftime('%Y-%m-%d')}\n\n"
            "미국 전일장 마감 이후 현재까지 수집된 RSS 기사 중 조건에 맞는 주요 뉴스가 없었습니다."
        )

    if client is None:
        raise RuntimeError("Claude client is not configured. Set ANTHROPIC_API_KEY in .env")

    try:
        response = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=1200,
            system=SYSTEM_PROMPT,
            messages=[
                {
                    "role": "user",
                    "content": build_prompt(articles, market_close_et, now_kst),
                }
            ],
        )
    except Exception as exc:
        print(
            "Claude request failed, using fallback summary. "
            f"Check ANTHROPIC_API_KEY / CLAUDE_MODEL in .env. Details: {exc}"
        )
        return build_fallback_summary(articles, now_kst)
    parts = []
    for block in response.content:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    summary = "\n".join(parts).strip()
    if not summary:
        return build_fallback_summary(articles, now_kst)
    return summary


def split_telegram_messages(text: str, limit: int = 4000) -> list[str]:
    if len(text) <= limit:
        return [text]

    chunks = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, limit)
        if split_at <= 0:
            split_at = limit
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    return chunks


def send_telegram_message(text: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    for chunk in split_telegram_messages(text):
        try:
            response = requests.post(
                url,
                json={"chat_id": TELEGRAM_CHAT_ID, "text": chunk},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
        except requests.Timeout as exc:
            raise RuntimeError("Telegram request timed out") from exc
        except requests.RequestException as exc:
            raise RuntimeError(f"Telegram request failed: {exc}") from exc
        data = response.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram API rejected the message: {data}")


def build_digest_key(articles: list[dict[str, Any]], now_kst: datetime) -> str:
    joined = "|".join(article["link"] for article in articles)
    digest = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:12]
    return f"{now_kst.strftime('%Y-%m-%d')}::{digest}"


def job(reference_kst: Optional[datetime] = None, force: bool = False) -> None:
    require_env()
    print(f"[{datetime.now(KST).isoformat()}] job started")
    articles, market_close_et, now_kst = fetch_articles(reference_kst)
    cache = load_cache()
    digest_key = build_digest_key(articles, now_kst)

    if not force and cache.get("last_digest_key") == digest_key:
        print(f"[{datetime.now(KST).isoformat()}] skip duplicated digest")
        return

    summary = summarize_articles(articles, market_close_et, now_kst)
    send_telegram_message(summary)

    cache["last_digest_key"] = digest_key
    cache["last_sent_at"] = datetime.now(KST).isoformat()
    cache["last_article_count"] = len(articles)
    save_cache(cache)
    print(f"[{datetime.now(KST).isoformat()}] sent digest with {len(articles)} articles")


def main() -> None:
    parser = argparse.ArgumentParser(description="Send an overnight US RSS briefing to Telegram.")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run the job immediately once instead of starting the scheduler.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Send even if the latest digest matches the cached one.",
    )
    args = parser.parse_args()

    if args.once:
        job(force=args.force)
        return

    scheduler = BlockingScheduler(timezone=KST)
    scheduler.add_job(job, "cron", hour=SEND_HOUR, minute=SEND_MINUTE)
    print(f"Scheduler started: every day at {SEND_HOUR:02d}:{SEND_MINUTE:02d} KST")
    scheduler.start()


if __name__ == "__main__":
    main()
