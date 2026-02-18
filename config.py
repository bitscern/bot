import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent


def _load_env_file(env_path: Path) -> None:
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue

        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]

        # Allow .env to fill values when the parent environment provides an empty string.
        if key not in os.environ or os.environ.get(key, "") == "":
            os.environ[key] = value


_load_env_file(BASE_DIR / ".env")


def _abs_path(path_value: str) -> str:
    p = Path(path_value)
    if p.is_absolute():
        return str(p)
    return str((BASE_DIR / p).resolve())

STATUS_FILE = BASE_DIR / "status.json"
DATABASE_FILE = BASE_DIR / "database.json"
TOKEN_CACHE_FILE = BASE_DIR / "wechat_token_cache.json"
IMAGE_CACHE_DIR = BASE_DIR / "images_cache"

POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "60"))
REQUEST_TIMEOUT_SECONDS = int(os.getenv("REQUEST_TIMEOUT_SECONDS", "60"))
HTTP_MAX_RETRIES = int(os.getenv("HTTP_MAX_RETRIES", "3"))
HTTP_RETRY_BACKOFF_SECONDS = float(os.getenv("HTTP_RETRY_BACKOFF_SECONDS", "1.5"))

HTTP_PROXY = os.getenv("HTTP_PROXY", "http://127.0.0.1:7897")
HTTPS_PROXY = os.getenv("HTTPS_PROXY", "http://127.0.0.1:7897")
USER_AGENT = os.getenv(
    "USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
)

# Keep compatibility with existing modules.
HTTP_USER_AGENT = USER_AGENT
HTTP_ACCEPT_LANGUAGE = os.getenv("HTTP_ACCEPT_LANGUAGE", "en-US,en;q=0.9")

CRYPTOCOMPARE_API_URL = os.getenv(
    "CRYPTOCOMPARE_API_URL",
    "https://min-api.cryptocompare.com/data/v2/news/?lang=EN",
)
DOMAIN_WHITELIST = [
    "coindesk.com",
    "theblock.co",
    "decrypt.co",
    "twitter.com",
    "x.com",
    "bloomberg.com",
]
SOURCE_NAME_WHITELIST = [
    "CoinDesk",
    "The Block",
    "Decrypt",
    "Bloomberg",
]

AI_PROVIDER = os.getenv("AI_PROVIDER", "openai").lower()
AI_API_KEY = os.getenv("AI_API_KEY", "sk-ffc43e26679347dbb928588c28de5742")
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://api.deepseek.com")
AI_MODEL_SCORER = os.getenv("AI_MODEL_SCORER", "deepseek-chat")
AI_MODEL_WRITER = os.getenv("AI_MODEL_WRITER", "deepseek-chat")
AI_REQUEST_TIMEOUT_SECONDS = int(os.getenv("AI_REQUEST_TIMEOUT_SECONDS", "120"))
AI_MAX_RETRIES = int(os.getenv("AI_MAX_RETRIES", "3"))

ENABLE_AI_COVER_IMAGE = os.getenv("ENABLE_AI_COVER_IMAGE", "true").lower() == "true"
SILICONFLOW_IMAGE_BASE_URL = os.getenv("SILICONFLOW_IMAGE_BASE_URL", "https://api.siliconflow.cn/v1")
SILICONFLOW_IMAGE_API_KEY = os.getenv("SILICONFLOW_IMAGE_API_KEY", "")
SILICONFLOW_IMAGE_MODEL = os.getenv("SILICONFLOW_IMAGE_MODEL", "Kwai-Kolors/Kolors")
SILICONFLOW_IMAGE_SIZE = os.getenv("SILICONFLOW_IMAGE_SIZE", "1344x768")
SILICONFLOW_IMAGE_N = int(os.getenv("SILICONFLOW_IMAGE_N", "1"))

WECHAT_APP_ID = os.getenv("WECHAT_APP_ID", "wx5d1ba28b3e9e0986")
WECHAT_APP_SECRET = os.getenv("WECHAT_APP_SECRET", "46b89712607ce7118a2a55865d0f777f")
WECHAT_AUTHOR = os.getenv("WECHAT_AUTHOR", "Byn")
WECHAT_OFFICIAL_ID = os.getenv("WECHAT_OFFICIAL_ID", "gh_63e439307971")
WECHAT_DEFAULT_THUMB_MEDIA_ID = os.getenv("WECHAT_DEFAULT_THUMB_MEDIA_ID", "")
WECHAT_FIXED_COVER_PATH = _abs_path(os.getenv("WECHAT_FIXED_COVER_PATH", str(BASE_DIR / "cover_image.jpg")))
WECHAT_FIXED_CARD_PATH = _abs_path(os.getenv("WECHAT_FIXED_CARD_PATH", str(BASE_DIR / "business_card.jpg")))
WECHAT_STRICT_FIXED_ASSETS = os.getenv("WECHAT_STRICT_FIXED_ASSETS", "true").lower() == "true"
WECHAT_AUTO_PUBLISH = os.getenv("WECHAT_AUTO_PUBLISH", "true").lower() == "true"
AUTO_PUBLISH_WITHOUT_CONFIRM = os.getenv("AUTO_PUBLISH_WITHOUT_CONFIRM", "false").lower() == "true"
WECHAT_TITLE_MIN_CHARS = int(os.getenv("WECHAT_TITLE_MIN_CHARS", "14"))
WECHAT_TITLE_MAX_CHARS = int(os.getenv("WECHAT_TITLE_MAX_CHARS", "20"))
WECHAT_DEFAULT_THUMB_URL = os.getenv(
    "WECHAT_DEFAULT_THUMB_URL",
    (
        "https://mp.weixin.qq.com/cgi-bin/appmsg?t=media/appmsg_edit&action=edit&type=77&"
        "appmsgid=100000481&isMul=1&replaceScene=0&isSend=0&isFreePublish=0&"
        "token=1073624243&lang=zh_CN&timestamp=1771253949407"
    ),
)
WECHAT_BUSINESS_CARD_LINK = os.getenv(
    "WECHAT_BUSINESS_CARD_LINK",
    (
        "https://mp.weixin.qq.com/cgi-bin/appmsg?t=media/appmsg_edit&action=edit&type=77&"
        "appmsgid=100000481&isMul=1&replaceScene=0&isSend=0&isFreePublish=0&"
        "token=1073624243&lang=zh_CN&timestamp=1771253949407"
    ),
)

ENABLE_BUSINESS_CARD = os.getenv("ENABLE_BUSINESS_CARD", "true").lower() == "true"
BUSINESS_CARD_HTML = os.getenv(
    "BUSINESS_CARD_HTML",
    (
        '<section style="margin-top:24px;padding:16px;border:1px solid #eee;'
        'border-radius:12px;background:#fafafa;">'
        "<p><strong>作者名片</strong></p>"
        f"<p><a href=\"{WECHAT_BUSINESS_CARD_LINK}\">点击查看完整名片</a></p>"
        "</section>"
    ),
)

# DingTalk robot settings for pending-review notifications.
DINGTALK_WEBHOOK = os.getenv("DINGTALK_WEBHOOK", "")
_dingtalk_token_from_webhook = ""
if DINGTALK_WEBHOOK:
    try:
        _parsed = urlparse(DINGTALK_WEBHOOK)
        _query = parse_qs(_parsed.query)
        _dingtalk_token_from_webhook = (_query.get("access_token") or [""])[0]
    except Exception:
        _dingtalk_token_from_webhook = ""

DINGTALK_ACCESS_TOKEN = (os.getenv("DINGTALK_ACCESS_TOKEN", "") or "").strip() or _dingtalk_token_from_webhook
DINGTALK_SECRET = os.getenv("DINGTALK_SECRET", "")

# DingTalk Stream mode app credentials (for receiving commands from DingTalk).
DINGTALK_STREAM_APP_KEY = os.getenv("DINGTALK_STREAM_APP_KEY", "")
DINGTALK_STREAM_APP_SECRET = os.getenv("DINGTALK_STREAM_APP_SECRET", "")
DINGTALK_COMMAND_ALLOWLIST = os.getenv("DINGTALK_COMMAND_ALLOWLIST", "")
DINGTALK_DEFAULT_CONVERSATION_ID = os.getenv("DINGTALK_DEFAULT_CONVERSATION_ID", "")
DINGTALK_CONTEXT_FILE = BASE_DIR / os.getenv("DINGTALK_CONTEXT_FILE", "dingtalk_context.json")
# When enabled, pending_review must be delivered as Stream card (with buttons),
# and will not fallback to the webhook text bot.
# Default false: prefer text notifications + manual "发布/忽略" command flow.
DINGTALK_PENDING_REVIEW_REQUIRE_CARD = os.getenv("DINGTALK_PENDING_REVIEW_REQUIRE_CARD", "true").lower() == "true"
DINGTALK_MIN_ALERT_INTERVAL_SECONDS = int(os.getenv("DINGTALK_MIN_ALERT_INTERVAL_SECONDS", "300"))

# Score thresholds for publish routing.
SCORE_THRESHOLD_AUTO = int(os.getenv("SCORE_THRESHOLD_AUTO", "80"))
SCORE_THRESHOLD_REVIEW = int(os.getenv("SCORE_THRESHOLD_REVIEW", "60"))

# Daily cognitive article schedule (local time).
COGNITIVE_PUBLISH_ENABLED = os.getenv("COGNITIVE_PUBLISH_ENABLED", "true").lower() == "true"
COGNITIVE_ARTICLES_DIR = BASE_DIR / os.getenv("COGNITIVE_ARTICLES_DIR", "cognitive_articles")
COGNITIVE_STATE_FILE = BASE_DIR / os.getenv("COGNITIVE_STATE_FILE", "cognitive_state.json")
COGNITIVE_PUBLISH_HOUR_LOCAL = int(os.getenv("COGNITIVE_PUBLISH_HOUR_LOCAL", "20"))
COGNITIVE_PUBLISH_MINUTE_LOCAL = int(os.getenv("COGNITIVE_PUBLISH_MINUTE_LOCAL", "0"))
COGNITIVE_TRIGGER_WINDOW_MINUTES = int(os.getenv("COGNITIVE_TRIGGER_WINDOW_MINUTES", "15"))
COGNITIVE_SOURCE_NAME = os.getenv("COGNITIVE_SOURCE_NAME", "认知文章")
COGNITIVE_SEND_DINGTALK_RESULT = os.getenv("COGNITIVE_SEND_DINGTALK_RESULT", "true").lower() == "true"
COGNITION_USE_PROXY = os.getenv("COGNITION_USE_PROXY", "true").lower() == "true"
COGNITION_HTTP_PROXY = os.getenv("COGNITION_HTTP_PROXY", os.getenv("HTTP_PROXY", ""))
COGNITION_HTTPS_PROXY = os.getenv("COGNITION_HTTPS_PROXY", os.getenv("HTTPS_PROXY", ""))

# Optional feed sources for daily cognition article selection.
# Each feed item format:
# {"name": "...", "url": "...", "desc": "...", "weight": 1-10}
COGNITION_FEEDS = [
    # Macro / economics
    {
        "name": "A Wealth of Common Sense",
        "url": "https://awealthofcommonsense.com/feed/",
        "desc": "Macro and long-term investing behavior.",
        "weight": 10,
    },
    {
        "name": "Noahpinion",
        "url": "https://www.noahpinion.blog/feed",
        "desc": "Macro policy and industry trend analysis.",
        "weight": 9,
    },
    {
        "name": "Marginal Revolution",
        "url": "https://marginalrevolution.com/feed",
        "desc": "Economics and policy commentary with high posting frequency.",
        "weight": 8,
    },
    # Personal growth / thinking frameworks
    {
        "name": "Paul Graham",
        "url": "http://www.aaronsw.com/2002/feeds/pgessays.rss",
        "desc": "Startup thinking, writing, and long-term decision quality.",
        "weight": 9,
    },
    {
        "name": "Naval Ravikant",
        "url": "https://nav.al/feed",
        "desc": "Leverage, wealth, judgment, and life strategy.",
        "weight": 9,
    },
    {
        "name": "James Clear",
        "url": "https://jamesclear.com/feed",
        "desc": "Habits, systems, and personal growth with strong signal-to-noise.",
        "weight": 8,
    },
    {
        "name": "Farnam Street",
        "url": "https://fs.blog/feed/",
        "desc": "Mental models and better thinking.",
        "weight": 8,
    },
    {
        "name": "Ryan Holiday",
        "url": "https://ryanholiday.net/feed/",
        "desc": "Stoicism, discipline, and execution mindset.",
        "weight": 7,
    },
    {
        "name": "Mark Manson",
        "url": "https://markmanson.net/feed",
        "desc": "Psychology and practical self-improvement.",
        "weight": 7,
    },
    {
        "name": "Tim Ferriss",
        "url": "https://tim.blog/feed/",
        "desc": "Performance habits and personal systems.",
        "weight": 7,
    },
    # Business strategy (non-crypto specific)
    {
        "name": "The Generalist",
        "url": "https://thegeneralist.substack.com/feed",
        "backup_urls": ["https://www.thegeneralist.com/rss"],
        "desc": "Deep business analysis and founder/operator lessons.",
        "weight": 8,
    },
    {
        "name": "Not Boring (Packy McCormick)",
        "url": "https://notboring.substack.com/feed",
        "desc": "Long-form tech and business analysis.",
        "weight": 7,
    },
]
