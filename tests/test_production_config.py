import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class ProductionConfigTests(unittest.TestCase):
    def run_config_import(self, code='import config', **environment):
        env = os.environ.copy()
        env.pop('APP_ENV', None)
        env.pop('SECRET_KEY', None)
        env.pop('DATABASE_URL', None)
        env.pop('DATABASE_SSL_CA', None)
        env.pop('RATELIMIT_STORAGE_URI', None)
        env.pop('DEMO_PLATFORM_ADMIN_PASSWORD', None)
        env.pop('DEMO_SCHOOL_ADMIN_PASSWORD', None)
        env.pop('DEMO_STUDENT_PASSWORD', None)
        env.pop('FACE_SANDBOX_ENABLED', None)
        env.pop('FACE_SANDBOX_TEST_STUDENT_IDS', None)
        env.pop('FACE_CONSENT_NOTICE_URL', None)
        env.pop('FACE_CONSENT_VERSION', None)
        env.pop('FACE_CALLBACK_URL', None)
        env.pop('SMILE_ID_ENVIRONMENT', None)
        env.pop('SMILE_ID_PARTNER_ID', None)
        env.pop('SMILE_ID_API_KEY', None)
        env.update(environment)
        return subprocess.run(
            [sys.executable, '-c', code],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_default_environment_fails_closed_without_production_secrets(self):
        result = self.run_config_import()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SECRET_KEY', result.stderr)

    def test_production_requires_mysql_and_secure_secret(self):
        secret = 'a' * 40
        missing_database = self.run_config_import(
            APP_ENV='production',
            SECRET_KEY=secret,
        )
        sqlite_database = self.run_config_import(
            APP_ENV='production',
            SECRET_KEY=secret,
            DATABASE_URL='sqlite:///production.db',
        )
        missing_rate_limit_storage = self.run_config_import(
            APP_ENV='production',
            SECRET_KEY=secret,
            DATABASE_URL='mysql://user:password@db.example.test/students',
        )
        memory_rate_limit_storage = self.run_config_import(
            APP_ENV='production',
            SECRET_KEY=secret,
            DATABASE_URL='mysql://user:password@db.example.test/students',
            RATELIMIT_STORAGE_URI='memory://',
        )
        short_secret = self.run_config_import(
            APP_ENV='production',
            SECRET_KEY='too-short',
            DATABASE_URL='mysql://user:password@db.example.test/students',
        )
        missing_database_ssl = self.run_config_import(
            APP_ENV='production',
            SECRET_KEY=secret,
            DATABASE_URL='mysql://user:password@db.example.test/students',
            RATELIMIT_STORAGE_URI='rediss://localhost:6379/0',
        )

        self.assertIn('DATABASE_URL', missing_database.stderr)
        self.assertIn('must use MySQL', sqlite_database.stderr)
        self.assertIn('at least 32 characters', short_secret.stderr)
        self.assertIn('RATELIMIT_STORAGE_URI', missing_rate_limit_storage.stderr)
        self.assertIn('must use Redis', memory_rate_limit_storage.stderr)
        self.assertIn('DATABASE_SSL_CA', missing_database_ssl.stderr)

    def test_production_accepts_mysql_and_adapts_pymysql_driver(self):
        with tempfile.NamedTemporaryFile(suffix='.pem') as ca_file:
            ca_file.write(b'test-rds-ca-certificate')
            ca_file.flush()
            result = self.run_config_import(
                code=(
                    'from config import Config; '
                    'print(Config.SQLALCHEMY_DATABASE_URI); '
                    'print(Config.SESSION_COOKIE_SECURE); '
                    'print(Config.SESSION_COOKIE_HTTPONLY); '
                    'print(Config.SESSION_COOKIE_SAMESITE); '
                    'print(Config.RATELIMIT_STORAGE_URI)'
                ),
                APP_ENV='production',
                SECRET_KEY='a' * 40,
                DATABASE_URL='mysql://user:password@db.example.test/students',
                DATABASE_SSL_CA=ca_file.name,
                RATELIMIT_STORAGE_URI='rediss://localhost:6379/0',
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('ssl_verify_cert=true', result.stdout)
        self.assertIn('ssl_verify_identity=true', result.stdout)
        self.assertIn('ssl_ca=', result.stdout)
        self.assertIn(Path(ca_file.name).name, result.stdout)

    def test_sandbox_requires_hardened_host_and_explicit_provider_configuration(self):
        with tempfile.NamedTemporaryFile(suffix='.pem') as ca_file:
            ca_file.write(b'test-sandbox-ca-certificate')
            ca_file.flush()
            base_config = {
                'APP_ENV': 'sandbox',
                'SECRET_KEY': 's' * 40,
                'DATABASE_URL': 'mysql://db.example.test/students',
                'DATABASE_SSL_CA': ca_file.name,
                'RATELIMIT_STORAGE_URI': 'rediss://redis.example.test:6379/0',
            }
            missing_face_opt_in = self.run_config_import(**base_config)
            insecure_redis = self.run_config_import(
                **{
                    **base_config,
                    'RATELIMIT_STORAGE_URI': 'redis://redis.example.test:6379/0',
                },
                FACE_SANDBOX_ENABLED='true',
                SMILE_ID_ENVIRONMENT='sandbox',
                SMILE_ID_PARTNER_ID='synthetic-partner',
                SMILE_ID_API_KEY='synthetic-api-key',
                FACE_SANDBOX_TEST_STUDENT_IDS='SANDBOX-TEST-001',
                FACE_CONSENT_NOTICE_URL='https://sandbox.example.test/privacy',
                FACE_CONSENT_VERSION='synthetic-sandbox-v1',
                FACE_CALLBACK_URL=(
                    'https://sandbox.example.test/api/face/smile-id/callback'
                ),
            )
            valid_sandbox = self.run_config_import(
                code=(
                    'from config import Config; '
                    'print(Config.APP_ENV); '
                    'print(Config.SESSION_COOKIE_SECURE); '
                    'print(Config.MAX_CONTENT_LENGTH)'
                ),
                **base_config,
                FACE_SANDBOX_ENABLED='true',
                SMILE_ID_ENVIRONMENT='sandbox',
                SMILE_ID_PARTNER_ID='synthetic-partner',
                SMILE_ID_API_KEY='synthetic-api-key',
                FACE_SANDBOX_TEST_STUDENT_IDS='SANDBOX-TEST-001',
                FACE_CONSENT_NOTICE_URL='https://sandbox.example.test/privacy',
                FACE_CONSENT_VERSION='synthetic-sandbox-v1',
                FACE_CALLBACK_URL=(
                    'https://sandbox.example.test/api/face/smile-id/callback'
                ),
            )

        self.assertIn('FACE_SANDBOX_ENABLED', missing_face_opt_in.stderr)
        self.assertIn('TLS-enabled Redis', insecure_redis.stderr)
        self.assertEqual(valid_sandbox.returncode, 0, valid_sandbox.stderr)
        self.assertIn('sandbox', valid_sandbox.stdout)
        self.assertIn('True', valid_sandbox.stdout)
        self.assertIn(str(22 * 1024 * 1024), valid_sandbox.stdout)

    def test_demo_requires_secret_and_uses_only_synthetic_sqlite(self):
        demo_passwords = {
            'DEMO_PLATFORM_ADMIN_PASSWORD': 'demo-platform-password',
            'DEMO_SCHOOL_ADMIN_PASSWORD': 'demo-school-admin-password',
            'DEMO_STUDENT_PASSWORD': 'demo-student-password',
        }
        missing_secret = self.run_config_import(APP_ENV='demo', **demo_passwords)
        non_sqlite_database = self.run_config_import(
            APP_ENV='demo',
            SECRET_KEY='d' * 40,
            DATABASE_URL='mysql://example.invalid/demo',
            **demo_passwords,
        )
        valid_demo = self.run_config_import(
            code=(
                'from config import Config; '
                'print(Config.SQLALCHEMY_DATABASE_URI); '
                'print(Config.SESSION_COOKIE_SECURE); '
                'print(Config.RATELIMIT_STORAGE_URI)'
            ),
            APP_ENV='demo',
            SECRET_KEY='d' * 40,
            **demo_passwords,
        )

        self.assertIn('SECRET_KEY', missing_secret.stderr)
        self.assertIn('only supports a synthetic SQLite database', non_sqlite_database.stderr)
        self.assertEqual(valid_demo.returncode, 0, valid_demo.stderr)
        self.assertIn('sqlite:////tmp/student_identity_demo.db', valid_demo.stdout)
        self.assertIn('True', valid_demo.stdout)
        self.assertIn('memory://', valid_demo.stdout)

    def test_demo_app_seeds_synthetic_accounts_and_serves_health_check(self):
        result = self.run_config_import(
            code='''from app import app
from database.models import School, User

with app.app_context():
    assert School.query.filter_by(name="BASEC Academy").one()
    platform_admin = User.query.filter_by(email="platform@basec.local").one()
    school_admin = User.query.filter_by(email="admin@basec.local").one()
    student = User.query.filter_by(student_id="DEMO-ST-1001").one()
    assert platform_admin.check_password("demo-platform-password")
    assert school_admin.check_password("demo-school-admin-password")
    assert student.check_password("demo-student-password")

response = app.test_client().get("/healthz")
assert response.status_code == 200
assert response.json == {"status": "ok"}
assert response.headers["Strict-Transport-Security"] == "max-age=31536000"
print("demo initialized")
''',
            APP_ENV='demo',
            SECRET_KEY='d' * 40,
            DATABASE_URL='sqlite:///:memory:',
            DEMO_PLATFORM_ADMIN_PASSWORD='demo-platform-password',
            DEMO_SCHOOL_ADMIN_PASSWORD='demo-school-admin-password',
            DEMO_STUDENT_PASSWORD='demo-student-password',
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('demo initialized', result.stdout)

    def test_demo_pages_warn_against_real_student_data(self):
        result = self.run_config_import(
            code='''from app import app

app.config["APP_ENV"] = "demo"
response = app.test_client().get("/")
assert response.status_code == 200
assert b"Demonstration only" in response.data
assert b"Do not enter real student or guardian information" in response.data
print("demo warning shown")
''',
            APP_ENV='development',
            DATABASE_URL='sqlite:///:memory:',
            SECRET_KEY='d' * 40,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('demo warning shown', result.stdout)

    def test_production_app_import_does_not_run_schema_changes(self):
        with tempfile.NamedTemporaryFile(suffix='.pem') as ca_file:
            ca_file.write(b'test-rds-ca-certificate')
            ca_file.flush()
            result = self.run_config_import(
                code='''from unittest.mock import patch
from database.models import db

with patch.object(db, "create_all") as create_all, patch(
    "database.migrations.upgrade_schema"
) as upgrade_schema:
    import app
    create_all.assert_not_called()
    upgrade_schema.assert_not_called()
print("production import ok")
''',
                APP_ENV='production',
                SECRET_KEY='a' * 40,
                DATABASE_URL='mysql://test:test@127.0.0.1/students',
                DATABASE_SSL_CA=ca_file.name,
                RATELIMIT_STORAGE_URI='rediss://127.0.0.1:6379/0',
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('production import ok', result.stdout)

    def test_sandbox_app_import_does_not_run_schema_changes(self):
        with tempfile.NamedTemporaryFile(suffix='.pem') as ca_file:
            ca_file.write(b'test-sandbox-ca-certificate')
            ca_file.flush()
            result = self.run_config_import(
                code='''from unittest.mock import patch
from database.models import db

with patch.object(db, "create_all") as create_all, patch(
    "database.migrations.upgrade_schema"
) as upgrade_schema:
    import app
    create_all.assert_not_called()
    upgrade_schema.assert_not_called()
print("sandbox import ok")
''',
                APP_ENV='sandbox',
                SECRET_KEY='s' * 40,
                DATABASE_URL='mysql://127.0.0.1/students',
                DATABASE_SSL_CA=ca_file.name,
                RATELIMIT_STORAGE_URI='rediss://127.0.0.1:6379/0',
                FACE_SANDBOX_ENABLED='true',
                SMILE_ID_ENVIRONMENT='sandbox',
                SMILE_ID_PARTNER_ID='synthetic-partner',
                SMILE_ID_API_KEY='synthetic-api-key',
                FACE_SANDBOX_TEST_STUDENT_IDS='SANDBOX-TEST-001',
                FACE_CONSENT_NOTICE_URL='https://sandbox.example.test/privacy',
                FACE_CONSENT_VERSION='synthetic-sandbox-v1',
                FACE_CALLBACK_URL=(
                    'https://sandbox.example.test/api/face/smile-id/callback'
                ),
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('sandbox import ok', result.stdout)


if __name__ == '__main__':
    unittest.main()
