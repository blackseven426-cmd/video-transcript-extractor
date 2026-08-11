import os
import secrets

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ENABLE_DEEPSEEK = os.getenv("ENABLE_DEEPSEEK", "1").strip().lower() in ("1", "true", "yes", "on")
DEEPSEEK_KEY = (os.getenv("DEEPSEEK_API_KEY") or os.getenv("DEEPSEEK_KEY", "")) if ENABLE_DEEPSEEK else ""
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash")
# 文案结构化独立使用 Flash，避免受通用/脚本模型配置影响。
STRUCTURE_MODEL = os.getenv("STRUCTURE_MODEL", "deepseek-v4-flash").strip() or "deepseek-v4-flash"
DEEPSEEK_PROXY = os.getenv("DEEPSEEK_PROXY", "").strip()
DEEPSEEK_PROXIES = {"http": DEEPSEEK_PROXY, "https": DEEPSEEK_PROXY} if DEEPSEEK_PROXY else None

# 脚本生成专用配置（未配置时回落到 DeepSeek 通用 Key）
SCRIPT_GEN_KEY = os.getenv("SCRIPT_GEN_API_KEY", "").strip() or DEEPSEEK_KEY
SCRIPT_GEN_MODEL = os.getenv("SCRIPT_GEN_MODEL", "deepseek-v4-pro")

# 文案工作台画面审核：文字仍由 DeepSeek 处理，视觉初筛单独使用 Kimi K2.6。
KIMI_API_KEY = (os.getenv("KIMI_API_KEY") or os.getenv("MOONSHOT_API_KEY", "")).strip()
KIMI_API_BASE = os.getenv("KIMI_API_BASE", "https://api.moonshot.cn/v1").strip()
KIMI_VISION_MODEL = os.getenv("KIMI_VISION_MODEL", "kimi-k2.6").strip() or "kimi-k2.6"

UPLOAD_DIR = os.getenv("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))
DEFAULT_EXCEL = os.getenv("DEFAULT_EXCEL", "")
DEFAULT_OUTDIR = os.getenv("DEFAULT_OUTDIR", os.path.join(UPLOAD_DIR, "outputs"))
DOUYIN_COOKIE_PATH = os.getenv("DOUYIN_COOKIE_PATH", "").strip()
YGJ_TOKEN = os.getenv("YGJ_TOKEN", "").strip()
DB_PATH = os.getenv("APP_DB_PATH", os.path.join(BASE_DIR, "platform.db"))
JOBS_DIR = os.getenv("JOBS_DIR", os.path.join(BASE_DIR, "data", "jobs"))
_configured_secret = os.getenv("APP_SECRET", "").strip()
# 未配置时每次启动生成随机密钥，避免继续使用公开的固定默认值；公网模式必须显式配置。
APP_SECRET = _configured_secret or secrets.token_urlsafe(48)
APP_SECRET_CONFIGURED = bool(_configured_secret)
PUBLIC_TRIAL_MODE = os.getenv("PUBLIC_TRIAL_MODE", "0").strip().lower() in ("1", "true", "yes", "on")
TRUST_PROXY_HEADERS = os.getenv("TRUST_PROXY_HEADERS", "0").strip().lower() in ("1", "true", "yes", "on")
SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "0").strip().lower() in ("1", "true", "yes", "on")
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(1024 * 1024 * 1024)))
MAX_SOURCE_FILES_PER_REQUEST = int(os.getenv("MAX_SOURCE_FILES_PER_REQUEST", "20"))
MAX_MEDIA_FILES_PER_REQUEST = int(os.getenv("MAX_MEDIA_FILES_PER_REQUEST", "50"))
LOGIN_MAX_FAILURES = int(os.getenv("LOGIN_MAX_FAILURES", "5"))
LOGIN_WINDOW_SECONDS = int(os.getenv("LOGIN_WINDOW_SECONDS", "900"))
LOGIN_LOCK_SECONDS = int(os.getenv("LOGIN_LOCK_SECONDS", "900"))


def _positive_int_env(name, default):
    try:
        return max(1, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


# 混剪视频编码与并发：auto 会优先使用 NVIDIA H.264 编码器，失败时回落 CPU 编码。
REMIX_VIDEO_ENCODER = os.getenv("REMIX_VIDEO_ENCODER", "auto").strip().lower()
REMIX_RENDER_WORKERS = _positive_int_env("REMIX_RENDER_WORKERS", 3)
REMIX_PREVIEW_WORKERS = _positive_int_env("REMIX_PREVIEW_WORKERS", 2)
REMIX_SPLIT_WORKERS = _positive_int_env("REMIX_SPLIT_WORKERS", 2)
VISUAL_REVIEW_WORKERS = _positive_int_env("VISUAL_REVIEW_WORKERS", 2)
VISUAL_REVIEW_KEEP_MEDIA = os.getenv("VISUAL_REVIEW_KEEP_MEDIA", "1").strip().lower() in ("1", "true", "yes", "on")
VISUAL_REVIEW_AUDIO_COMMAND = os.getenv("VISUAL_REVIEW_AUDIO_COMMAND", "").strip()
VISUAL_REVIEW_AUDIO_AI_THRESHOLD = float(os.getenv("VISUAL_REVIEW_AUDIO_AI_THRESHOLD", "0.70"))
VISUAL_REVIEW_AUDIO_REAL_THRESHOLD = float(os.getenv("VISUAL_REVIEW_AUDIO_REAL_THRESHOLD", "0.30"))
USERS_FILE = os.getenv("PLATFORM_USERS_FILE", os.path.join(BASE_DIR, "platform_users.json"))
PRODUCT_PROFILES_FILE = os.getenv("PRODUCT_PROFILES_FILE", os.path.join(BASE_DIR, "data", "product_profiles.json"))

REMIX_MEDIA_DIR = os.getenv("REMIX_MEDIA_DIR", os.path.join(BASE_DIR, "data", "remix_media"))
REMIX_OUTPUT_DIR = os.getenv("REMIX_OUTPUT_DIR", os.path.join(BASE_DIR, "data", "remix_outputs"))
REMIX_SPLIT_DIR = os.getenv("REMIX_SPLIT_DIR", os.path.join(BASE_DIR, "data", "remix_splits"))
