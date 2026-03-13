import os

import requests
from dotenv import load_dotenv

load_dotenv()

TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()


def main() -> None:
    if not TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is missing in .env")
    if not CHAT_ID:
        raise RuntimeError("TELEGRAM_CHAT_ID is missing in .env")

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": "안녕하세요",
    }

    try:
        response = requests.post(url, json=payload, timeout=30)
        response.raise_for_status()
    except requests.HTTPError as exc:
        body = exc.response.text if exc.response is not None else ""
        raise RuntimeError(f"Telegram API returned an error: {body}") from exc
    except requests.RequestException as exc:
        raise RuntimeError(f"Telegram request failed: {exc}") from exc

    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API rejected the message: {data}")

    print("Message sent successfully.")
    print(data)


if __name__ == "__main__":
    main()
