import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ENABLE_DEEPSEEK = os.getenv("ENABLE_DEEPSEEK", "1").strip().lower() in ("1", "true", "yes", "on")
DEEPSEEK_KEY = (os.getenv("DEEPSEEK_API_KEY") or os.getenv("DEEPSEEK_KEY", "")) if ENABLE_DEEPSEEK else ""
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash")
DEEPSEEK_PROXY = os.getenv("DEEPSEEK_PROXY", "").strip()
DEEPSEEK_PROXIES = {"http": DEEPSEEK_PROXY, "https": DEEPSEEK_PROXY} if DEEPSEEK_PROXY else None

# 脚本生成专用配置（未配置时回落到 DeepSeek 通用 Key）
SCRIPT_GEN_KEY = os.getenv("SCRIPT_GEN_API_KEY", "").strip() or DEEPSEEK_KEY
SCRIPT_GEN_MODEL = os.getenv("SCRIPT_GEN_MODEL", "deepseek-v4-pro")

UPLOAD_DIR = os.getenv("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))
DEFAULT_EXCEL = os.getenv("DEFAULT_EXCEL", "")
DEFAULT_OUTDIR = os.getenv("DEFAULT_OUTDIR", os.path.join(UPLOAD_DIR, "outputs"))
DOUYIN_COOKIE_PATH = os.getenv("DOUYIN_COOKIE_PATH", "").strip()
YGJ_TOKEN = os.getenv("YGJ_TOKEN", "").strip()
DB_PATH = os.getenv("APP_DB_PATH", os.path.join(BASE_DIR, "platform.db"))
JOBS_DIR = os.getenv("JOBS_DIR", os.path.join(BASE_DIR, "data", "jobs"))
APP_SECRET = os.getenv("APP_SECRET", "change-me-intranet-video-tool")
USERS_FILE = os.getenv("PLATFORM_USERS_FILE", os.path.join(BASE_DIR, "platform_users.json"))
PRODUCT_PROFILES_FILE = os.getenv("PRODUCT_PROFILES_FILE", os.path.join(BASE_DIR, "data", "product_profiles.json"))

CAPCUT_MATE_URL = os.getenv("CAPCUT_MATE_URL", "http://localhost:30000")
EDIT_ASSETS_DIR = os.getenv("EDIT_ASSETS_DIR", os.path.join(UPLOAD_DIR, "edit_assets"))
TTS_DEFAULT_VOICE = os.getenv("TTS_DEFAULT_VOICE", "zh-CN-XiaoxiaoNeural")
REMIX_MEDIA_DIR = os.getenv("REMIX_MEDIA_DIR", os.path.join(BASE_DIR, "data", "remix_media"))
REMIX_OUTPUT_DIR = os.getenv("REMIX_OUTPUT_DIR", os.path.join(BASE_DIR, "data", "remix_outputs"))
REMIX_SPLIT_DIR = os.getenv("REMIX_SPLIT_DIR", os.path.join(BASE_DIR, "data", "remix_splits"))
