"""All environment-dependent configuration stays outside the source tree."""
import os
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("AGENTDESK_DATA_DIR", Path.home() / ".agentdesk-server")).expanduser().resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
BLOB_DIR = DATA_DIR / "artifacts"
BLOB_DIR.mkdir(exist_ok=True, mode=0o700)

DEV = os.environ.get("AGENTDESK_DEV") == "1"
ORIGIN = os.environ.get("AGENTDESK_ORIGIN", "http://localhost:8100" if DEV else "").rstrip("/")
url = urlsplit(ORIGIN)
if (not url.hostname or url.username or url.password or url.path or url.query or url.fragment
        or url.scheme not in {"http", "https"}
        or (DEV and url.hostname not in {"localhost", "127.0.0.1", "::1"})
        or (not DEV and url.scheme != "https")):
    raise ImproperlyConfigured("Set AGENTDESK_ORIGIN to the HTTPS URL, or AGENTDESK_DEV=1 for local loopback.")
SECRET_KEY = os.environ.get("AGENTDESK_SECRET_KEY", "")
if len(SECRET_KEY) < 50:
    raise ImproperlyConfigured("Set a random AGENTDESK_SECRET_KEY (50+ characters); see README.")
ALLOWED_HOSTS = ["[" + url.hostname + "]" if ":" in url.hostname else url.hostname]
if DEV and url.hostname in {"localhost", "127.0.0.1"}:
    ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
DEBUG = False
ROOT_URLCONF = "agentdesk.urls"
WSGI_APPLICATION = "agentdesk.wsgi.application"
INSTALLED_APPS = ["django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions", "agentdesk.apps.AgentDeskConfig"]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "agentdesk.security.ResponsePolicy",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "agentdesk.language.workspace_language",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
}]
if os.environ.get("AGENTDESK_PGHOST"):
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ["AGENTDESK_PGHOST"],
        "PORT": os.environ.get("AGENTDESK_PGPORT", "5432"),
        "NAME": os.environ.get("AGENTDESK_PGDATABASE", "agentdesk"),
        "USER": os.environ.get("AGENTDESK_PGUSER", "agentdesk"),
        "PASSWORD": os.environ.get("AGENTDESK_PGPASSWORD", ""),
    }}
else:
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.sqlite3", "NAME": DATA_DIR / "agentdesk.sqlite3",
        "OPTIONS": {"timeout": 15, "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;"},
        "TEST": {"NAME": os.environ.get("AGENTDESK_TEST_DB")},
    }}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher", "django.contrib.auth.hashers.PBKDF2PasswordHasher"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = "/login/"
SESSION_COOKIE_NAME = "agentdesk_session"
SESSION_COOKIE_AGE = 60 * 60 * 12
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = not DEV
SESSION_COOKIE_SAMESITE = "Strict"
CSRF_COOKIE_NAME = "agentdesk_csrf"
CSRF_COOKIE_SECURE = not DEV
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Strict"
CSRF_TRUSTED_ORIGINS = [ORIGIN]
CSRF_FAILURE_VIEW = "agentdesk.security.csrf_failure"
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_SSL_REDIRECT = not DEV
SECURE_HSTS_SECONDS = 0 if DEV else 31536000
if os.environ.get("AGENTDESK_TRUST_PROXY") == "1":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_TZ = True
LANGUAGE_CODE = "en"
LANGUAGES = (("en", "English"), ("tr", "Türkçe"))
LANGUAGE_COOKIE_NAME = "agentdesk_language"
LANGUAGE_COOKIE_AGE = 365 * 24 * 60 * 60
LANGUAGE_COOKIE_HTTPONLY = True
LANGUAGE_COOKIE_SECURE = not DEV
LANGUAGE_COOKIE_SAMESITE = "Lax"
TIME_ZONE = "UTC"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
DATA_UPLOAD_MAX_MEMORY_SIZE = 64 * 1024  # JSON/forms. Artifacts are streamed separately.
DATA_UPLOAD_MAX_NUMBER_FIELDS = 20
MAX_ARTIFACT_BYTES = 20 * 1024 * 1024
LEASE_MINUTES = 30

LOG_OPERATION_DAYS = int(os.getenv("AGENTDESK_LOG_OPERATION_DAYS", "14"))
LOG_AUDIT_DAYS = int(os.getenv("AGENTDESK_LOG_AUDIT_DAYS", "30"))
LOG_BUDGET_BYTES = int(os.getenv("AGENTDESK_LOG_BUDGET_BYTES", "0"))
if min(LOG_OPERATION_DAYS, LOG_AUDIT_DAYS) < 1 or (LOG_BUDGET_BYTES != 0 and LOG_BUDGET_BYTES < 2048):
    raise ImproperlyConfigured("Invalid log retention or budget")
