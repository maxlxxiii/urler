#!/usr/bin/env python3
"""Check that required environment variables are set. Exit 0 if OK, 1 with message otherwise."""
import sys
from pathlib import Path

# Project root on path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import MINIMAX_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID


def main() -> int:
    missing = []
    if not MINIMAX_API_KEY:
        missing.append("MINIMAX_API_KEY (from https://platform.minimax.io)")
    if not TELEGRAM_BOT_TOKEN:
        missing.append("TELEGRAM_BOT_TOKEN (from @BotFather)")
    if not TELEGRAM_CHAT_ID:
        missing.append("TELEGRAM_CHAT_ID (e.g. from @userinfobot)")
    if missing:
        print("Missing required env vars. Copy .env.example to .env and set:", file=sys.stderr)
        for m in missing:
            print(f"  - {m}", file=sys.stderr)
        return 1
    print("All required env vars are set.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
