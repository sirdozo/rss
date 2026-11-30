import os

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


API_ID = _int("API_ID", 21250503)
API_HASH = os.environ.get("API_HASH", "dc32d5392a299f1495ad7864be1f595a")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "8892760786:AAHFHRabh3awTQyDgVNjD5YzeBXr3tJAuE0")

FEED_URL = os.environ.get("FEED_URL", "https://thezake.vercel.app/rss/tamilmv")
CACHE_TTL = _int("CACHE_TTL", 120)
MAX_PAGE = _int("MAX_PAGE", 3600)
MAX_DEPTH = _int("MAX_DEPTH", 3)
BTN_PER_ROW = _int("BTN_PER_ROW", 5)

if not (API_ID and API_HASH and BOT_TOKEN):
    raise SystemExit("API_ID, API_HASH and BOT_TOKEN must be set (env or .env file).")
