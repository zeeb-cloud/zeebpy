"""
Default settings for Zeeb API.

These are the sensible defaults that can be overridden in your project's settings.py.
"""

# Debug mode - set to False in production
DEBUG = False

# Secret key for JWT tokens - MUST be overridden in production!
SECRET_KEY = "INSECURE-DEFAULT-KEY-CHANGE-IN-PRODUCTION"

# Database configuration
DATABASE = {
    "url": "sqlite+aiosqlite:///db.sqlite3",
}

# Migrations
# Directory holding migration files (None = the framework default location).
MIGRATIONS_DIR = None
# Refuse to start with unapplied migrations outside DEBUG (create_app startup).
ENFORCE_MIGRATIONS = True

# URL configuration - path to your urls module (like Django's ROOT_URLCONF)
ROOT_URLCONF = None

# Middleware classes (executed in order, top to bottom for requests, bottom to top for responses)
MIDDLEWARE = [
    "zeeb_api.middleware.CORSMiddleware",
    "zeeb_api.middleware.JWTAuthMiddleware",
]

# Installed apps - list your app modules here
INSTALLED_APPS = []

# Custom user model (like Django's AUTH_USER_MODEL)
# Set to your custom User model path, e.g., "apps.accounts.models.CustomUser"
AUTH_USER_MODEL = None  # Uses default zeeb_api.auth.models.User

# JWT Settings
JWT_SECRET_KEY = None  # Falls back to SECRET_KEY if not set
JWT_ALGORITHM = "HS256"
JWT_ACCESS_TOKEN_EXPIRE_MINUTES = 60
JWT_REFRESH_TOKEN_EXPIRE_DAYS = 7
JWT_ISSUER = None
JWT_AUDIENCE = None

# Auth settings
AUTH_LOAD_USER_FROM_DB = True  # Load full user from database vs just token claims

# OAuth2 / OIDC settings (requires the "oauth" extra: pip install zeebpy[oauth])
# Provider registry, e.g.
#   OAUTH_PROVIDERS = {
#       "azure": {"tenant": "common", "client_id": "...", "client_secret": "..."},
#       "google": {"client_id": "...", "client_secret": "..."},
#       "custom": {"class": "myapp.oauth.MyProvider", "client_id": "..."},
#   }
# The provider class is inferred for the well-known names azure/google/github;
# any other name requires an explicit "class" dotted path.
OAUTH_PROVIDERS = {}
# Auto-create a local user on first OAuth login (when the provider supplies an email)
OAUTH_AUTO_CREATE_USERS = True
# Link an OAuth identity to an existing local user with the same email address.
# Off by default: a local account made through /register never proves it owns
# its address, so whoever registered it first would receive the owner's later
# SSO login. Even when enabled, linking only happens to a local account whose
# email is verified (a truthy `email_verified` attribute on the user model, or
# an earlier identity whose provider verified the address).
OAUTH_LINK_BY_EMAIL = False
# Require the IdP to assert `email_verified` before an email is used to link to
# an existing account or auto-provision a new one. SECURITY: leave True unless a
# provider is fully trusted to verify ownership; otherwise an attacker can seed
# an unverified email matching a victim's account and be linked to it.
OAUTH_REQUIRE_VERIFIED_EMAIL = True
# Let an external bearer token (OAUTH_ACCEPT_EXTERNAL_TOKENS) with no linked
# local account carry roles: its `roles` claim feeds require_auth(roles=...) and
# its is_staff/is_superuser claims the permission classes. SECURITY: off by
# default — the IdP's admins, not this app, decide what those claims say. Never
# honoured for a multi-tenant Azure provider without `allowed_tenants`.
# Override per provider with `trust_token_roles=`.
OAUTH_TRUST_TOKEN_ROLES = False
# Minimum seconds between forced JWKS refetches triggered by an unknown `kid`
# (the kid comes from an unverified token header, so this bounds outbound
# fetches an anonymous client can cause). Per provider: jwks_refetch_cooldown_seconds=
OAUTH_JWKS_REFETCH_COOLDOWN_SECONDS = 60
# Lifetime of the signed OAuth state token (seconds)
OAUTH_STATE_TTL_SECONDS = 600
# Explicit redirect URI (defaults to the callback route URL derived from the request)
OAUTH_REDIRECT_URI = None
# Where to redirect after a successful browser login (tokens are appended in the
# URL fragment). None returns a JSON TokenResponse instead.
OAUTH_SUCCESS_REDIRECT = None
# Hosts permitted as post-login `next` redirect targets (browser flow). Relative
# paths are always allowed; absolute URLs must match a host here (otherwise the
# supplied `next` is ignored and the configured success redirect is used).
# SECURITY: prevents leaking the access/refresh tokens (appended in the redirect
# fragment) to an attacker-controlled origin.
OAUTH_ALLOWED_REDIRECT_HOSTS = []
# Provider names whose externally-issued JWTs (e.g. Azure AD access/ID tokens)
# are accepted as Bearer tokens by JWTAuthMiddleware.
OAUTH_ACCEPT_EXTERNAL_TOKENS = []

# FGA (requires the "fga" extra: pip install zeebpy[fga])
# zeeb_fga.client_from_settings() builds its client from these.
# The OpenFGA server's HTTP API, e.g. "https://fga.internal:8080".
FGA_API_URL = ""
# Its preshared key (sent as a bearer token). Empty sends none.
FGA_API_KEY = ""
# The store's name; the client looks its id up once.
FGA_STORE_NAME = ""
# A CA bundle for a server behind a private CA. Empty uses the system's trust.
FGA_CA_FILE = ""
# The longest one call may take, retries included; a caller's deadline can cap it further.
FGA_TIMEOUT_SECONDS = 2.0
# Retries of a 429/5xx or a lost connection, inside the timeout.
FGA_MAX_RETRIES = 1
# The model JSON `manage.py fga migrate` writes and `fga check-model` compares.
FGA_MODEL_FILE = ""

# CORS settings
CORS_ALLOW_ORIGINS = []
# For frontends whose hostname changes per build (preview deployments on
# Lovable, Vercel, Netlify …), where an exact origin list would need editing on
# every deploy. Anchor it and escape the dots.
CORS_ALLOW_ORIGIN_REGEX = None
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOW_METHODS = ["*"]
CORS_ALLOW_HEADERS = ["*"]
# Response headers exposed to the browser (Access-Control-Expose-Headers).
CORS_EXPOSE_HEADERS = []
# Preflight cache lifetime in seconds (Access-Control-Max-Age).
CORS_MAX_AGE = 600

# API settings
API_TITLE = "Zeeb API"
API_DESCRIPTION = ""
API_VERSION = "1.0.0"
API_PREFIX = ""

# Pagination settings
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
# Longest `filter` string POST /query accepts (characters). Parsing runs on the
# event loop, so an unbounded filter (a megabyte-long __in list) stalls the
# worker; a longer one is a 422.
QUERY_FILTER_MAX_LENGTH = 4096
# Paginator for viewsets that declare no pagination_class, as a dotted path,
# e.g. "zeeb_api.pagination.LimitOffsetPagination". None returns the whole
# queryset from GET on a collection.
DEFAULT_PAGINATION_CLASS = None

# Viewset defaults (dotted paths), applied where a viewset declares none.
# [] permission classes means every request is allowed.
DEFAULT_PERMISSION_CLASSES = []
DEFAULT_FILTER_BACKENDS = []

# Throttling settings
# Dotted paths to throttle classes applied to all viewsets, e.g.
# ["zeeb_api.throttling.AnonRateThrottle"]
DEFAULT_THROTTLE_CLASSES = []
# Rates per throttle scope, e.g. {"anon": "100/min", "user": "1000/min"}.
# None disables the throttle for that scope.
DEFAULT_THROTTLE_RATES = {
    "anon": None,
    "user": None,
}
# Number of trusted proxies in front of the app. When set, throttles
# identify clients by the first hop of X-Forwarded-For.
THROTTLE_NUM_PROXIES = None

# API versioning settings
# Dotted path to a versioning scheme, e.g. "zeeb_api.versioning.HeaderVersioning"
DEFAULT_VERSIONING_CLASS = None
DEFAULT_VERSION = None
ALLOWED_VERSIONS = None
VERSION_PARAM = "version"
VERSION_HEADER = "X-API-Version"

# Logging configuration
LOGGING = {
    "level": "INFO",
    "json_logs": False,
    "log_file": None,
    "log_rotation": True,
    "log_retention_days": 30,
}

# Exception handlers - set to False to disable default handlers
INSTALL_EXCEPTION_HANDLERS = True

# Liveness/readiness probes - when True, create_app() registers /health and
# /ready. Off by default so apps that define their own probes aren't shadowed;
# generated projects opt in via their settings.py.
INSTALL_HEALTH_ROUTES = False
