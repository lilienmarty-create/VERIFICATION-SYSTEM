import os
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

BASE_DIR = Path(__file__).resolve().parent


class Config:
    APP_ENV = os.getenv('APP_ENV', 'production').strip().lower()
    if APP_ENV not in {'development', 'test', 'demo', 'sandbox', 'production'}:
        raise RuntimeError(
            'APP_ENV must be development, test, demo, sandbox, or production.'
        )

    SECRET_KEY = os.getenv('SECRET_KEY')
    DATABASE_URL = os.getenv('DATABASE_URL')
    DATABASE_SSL_CA = os.getenv('DATABASE_SSL_CA')
    RATELIMIT_STORAGE_URI = os.getenv('RATELIMIT_STORAGE_URI')
    SMS_OTP_ENABLED = os.getenv('SMS_OTP_ENABLED', '').strip().lower() == 'true'
    AFRICASTALKING_USERNAME = os.getenv('AFRICASTALKING_USERNAME')
    AFRICASTALKING_API_KEY = os.getenv('AFRICASTALKING_API_KEY')
    OTP_HASH_SECRET = os.getenv('OTP_HASH_SECRET')
    FACE_SANDBOX_ENABLED = os.getenv(
        'FACE_SANDBOX_ENABLED',
        '',
    ).strip().lower() == 'true'
    FACE_SANDBOX_TEST_STUDENT_IDS = {
        value.strip().upper()
        for value in os.getenv('FACE_SANDBOX_TEST_STUDENT_IDS', '').split(',')
        if value.strip()
    }
    FACE_CONSENT_NOTICE_URL = os.getenv('FACE_CONSENT_NOTICE_URL')
    FACE_CONSENT_VERSION = os.getenv('FACE_CONSENT_VERSION')
    FACE_CALLBACK_URL = os.getenv('FACE_CALLBACK_URL')
    SMILE_ID_ENVIRONMENT = os.getenv('SMILE_ID_ENVIRONMENT', '').strip().lower()

    if APP_ENV in {'production', 'sandbox'}:
        if not SECRET_KEY or len(SECRET_KEY) < 32:
            raise RuntimeError(
                f'{APP_ENV.capitalize()} requires a SECRET_KEY with at least 32 characters.'
            )
        if not DATABASE_URL:
            raise RuntimeError(
                f'{APP_ENV.capitalize()} requires DATABASE_URL for the MySQL database.'
            )
        if not DATABASE_URL.startswith(('mysql://', 'mysql+pymysql://')):
            raise RuntimeError(f'{APP_ENV.capitalize()} DATABASE_URL must use MySQL.')
        if DATABASE_URL.startswith('mysql://'):
            DATABASE_URL = DATABASE_URL.replace('mysql://', 'mysql+pymysql://', 1)
        if not RATELIMIT_STORAGE_URI:
            raise RuntimeError(
                f'{APP_ENV.capitalize()} requires RATELIMIT_STORAGE_URI for shared rate-limit storage.'
            )
        if not RATELIMIT_STORAGE_URI.startswith(('redis://', 'rediss://')):
            raise RuntimeError(
                f'{APP_ENV.capitalize()} RATELIMIT_STORAGE_URI must use Redis or TLS-enabled Redis.'
            )
        if APP_ENV == 'sandbox' and not RATELIMIT_STORAGE_URI.startswith('rediss://'):
            raise RuntimeError(
                'Sandbox hosting requires TLS-enabled Redis using a rediss:// URI.'
            )
        if not DATABASE_SSL_CA:
            raise RuntimeError(
                f'{APP_ENV.capitalize()} requires DATABASE_SSL_CA pointing to the database CA certificate.'
            )
        ca_path = Path(DATABASE_SSL_CA).expanduser().resolve()
        if not ca_path.is_file():
            raise RuntimeError(
                f'{APP_ENV.capitalize()} DATABASE_SSL_CA must reference an existing CA certificate file.'
            )

        database_parts = urlsplit(DATABASE_URL)
        database_query = dict(parse_qsl(database_parts.query, keep_blank_values=True))
        database_query.update({
            'ssl_ca': str(ca_path),
            'ssl_verify_cert': 'true',
            'ssl_verify_identity': 'true',
        })
        DATABASE_URL = urlunsplit(database_parts._replace(
            query=urlencode(database_query),
        ))
        if APP_ENV == 'sandbox':
            if not FACE_SANDBOX_ENABLED:
                raise RuntimeError(
                    'Sandbox hosting requires FACE_SANDBOX_ENABLED=true.'
                )
            if SMILE_ID_ENVIRONMENT != 'sandbox':
                raise RuntimeError(
                    'Sandbox hosting requires SMILE_ID_ENVIRONMENT=sandbox.'
                )
            if (
                not os.getenv('SMILE_ID_PARTNER_ID')
                or not os.getenv('SMILE_ID_API_KEY')
            ):
                raise RuntimeError(
                    'Sandbox hosting requires Smile ID sandbox credentials.'
                )
            if not FACE_SANDBOX_TEST_STUDENT_IDS:
                raise RuntimeError(
                    'Sandbox hosting requires FACE_SANDBOX_TEST_STUDENT_IDS.'
                )
            if not FACE_CONSENT_VERSION:
                raise RuntimeError(
                    'Sandbox hosting requires FACE_CONSENT_VERSION.'
                )
            callback_parts = urlsplit(FACE_CALLBACK_URL or '')
            if (
                callback_parts.scheme != 'https'
                or not callback_parts.hostname
            ):
                raise RuntimeError(
                    'Sandbox hosting requires an HTTPS FACE_CALLBACK_URL.'
                )
            if not FACE_CALLBACK_URL.rstrip('/').endswith(
                '/api/face/smile-id/callback',
            ):
                raise RuntimeError(
                    'FACE_CALLBACK_URL must end with /api/face/smile-id/callback.'
                )
            notice_parts = urlsplit(FACE_CONSENT_NOTICE_URL or '')
            if notice_parts.scheme != 'https' or not notice_parts.hostname:
                raise RuntimeError(
                    'Sandbox hosting requires an HTTPS FACE_CONSENT_NOTICE_URL.'
                )
    elif APP_ENV == 'demo':
        if not SECRET_KEY or len(SECRET_KEY) < 32:
            raise RuntimeError(
                'Demo hosting requires a generated SECRET_KEY with at least 32 characters.'
            )
        for key in (
            'DEMO_PLATFORM_ADMIN_PASSWORD',
            'DEMO_SCHOOL_ADMIN_PASSWORD',
            'DEMO_STUDENT_PASSWORD',
        ):
            if len(os.getenv(key, '')) < 12:
                raise RuntimeError(
                    f'Demo hosting requires {key} with at least 12 characters.'
                )
        if DATABASE_URL and not DATABASE_URL.startswith('sqlite:///'):
            raise RuntimeError('The public demo environment only supports a synthetic SQLite database.')
        DATABASE_URL = DATABASE_URL or 'sqlite:////tmp/student_identity_demo.db'
        RATELIMIT_STORAGE_URI = RATELIMIT_STORAGE_URI or 'memory://'
    else:
        SECRET_KEY = SECRET_KEY or 'dev-secret-key-change-me'
        DATABASE_URL = DATABASE_URL or f"sqlite:///{BASE_DIR / 'student_identity.db'}"
        RATELIMIT_STORAGE_URI = RATELIMIT_STORAGE_URI or 'memory://'

    SQLALCHEMY_DATABASE_URI = DATABASE_URL
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    MAX_CONTENT_LENGTH = 22 * 1024 * 1024 if (
        APP_ENV == 'sandbox'
        or (
            APP_ENV in {'development', 'test'}
            and FACE_SANDBOX_ENABLED
        )
    ) else 2 * 1024 * 1024
    FACE_VERIFICATION_PROVIDER = None
    SESSION_COOKIE_SECURE = APP_ENV in {'production', 'demo', 'sandbox'}
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    REMEMBER_COOKIE_SECURE = APP_ENV in {'production', 'demo', 'sandbox'}
    REMEMBER_COOKIE_HTTPONLY = True
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600
