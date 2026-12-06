import os
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

BASE_DIR = Path(__file__).resolve().parent


class Config:
    APP_ENV = os.getenv('APP_ENV', 'production').strip().lower()
    if APP_ENV not in {'development', 'test', 'demo', 'production'}:
        raise RuntimeError('APP_ENV must be development, test, demo, or production.')

    SECRET_KEY = os.getenv('SECRET_KEY')
    DATABASE_URL = os.getenv('DATABASE_URL')
    DATABASE_SSL_CA = os.getenv('DATABASE_SSL_CA')
    RATELIMIT_STORAGE_URI = os.getenv('RATELIMIT_STORAGE_URI')

    if APP_ENV == 'production':
        if not SECRET_KEY or len(SECRET_KEY) < 32:
            raise RuntimeError(
                'Production requires a SECRET_KEY with at least 32 characters.'
            )
        if not DATABASE_URL:
            raise RuntimeError('Production requires DATABASE_URL for the MySQL database.')
        if not DATABASE_URL.startswith(('mysql://', 'mysql+pymysql://')):
            raise RuntimeError('Production DATABASE_URL must use MySQL.')
        if DATABASE_URL.startswith('mysql://'):
            DATABASE_URL = DATABASE_URL.replace('mysql://', 'mysql+pymysql://', 1)
        if not RATELIMIT_STORAGE_URI:
            raise RuntimeError(
                'Production requires RATELIMIT_STORAGE_URI for shared rate-limit storage.'
            )
        if not RATELIMIT_STORAGE_URI.startswith(('redis://', 'rediss://')):
            raise RuntimeError(
                'Production RATELIMIT_STORAGE_URI must use Redis or TLS-enabled Redis.'
            )
        if not DATABASE_SSL_CA:
            raise RuntimeError(
                'Production requires DATABASE_SSL_CA pointing to the AWS RDS CA certificate.'
            )
        ca_path = Path(DATABASE_SSL_CA).expanduser().resolve()
        if not ca_path.is_file():
            raise RuntimeError(
                'Production DATABASE_SSL_CA must reference an existing CA certificate file.'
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
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024
    FACE_VERIFICATION_PROVIDER = None
    SESSION_COOKIE_SECURE = APP_ENV in {'production', 'demo'}
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    REMEMBER_COOKIE_SECURE = APP_ENV in {'production', 'demo'}
    REMEMBER_COOKIE_HTTPONLY = True
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600
