import os
import subprocess
import sys
import unittest
import uuid
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class PlatformAdminBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.school_name = f'Bootstrap School {uuid.uuid4().hex[:8]}'
        self.email = f'bootstrap-{uuid.uuid4().hex[:8]}@example.test'
        self.password = 'safe-bootstrap-password-123'

    def test_bootstrap_creates_initial_school_platform_admin_and_audit_entry(self):
        short_password_input = (
            f'{self.school_name}\n'
            'Platform Admin\n'
            f'{self.email}\n'
            'short\n'
            'short\n'
        )
        valid_password_input = (
            f'{self.school_name}\n'
            'Platform Admin\n'
            f'{self.email}\n'
            f'{self.password}\n'
            f'{self.password}\n'
        )
        script = f"""
from app import app
from database.models import AdminAuditLog, School, User

runner = app.test_cli_runner()
initialized = runner.invoke(args=['initialize-database'])
assert initialized.exit_code == 0, initialized.output
short = runner.invoke(
    args=['bootstrap-platform-admin'],
    input={short_password_input!r},
)
assert short.exit_code != 0, short.output
assert 'at least 12 characters' in short.output, short.output
with app.app_context():
    assert School.query.filter_by(name={self.school_name!r}).first() is None

created = runner.invoke(
    args=['bootstrap-platform-admin'],
    input={valid_password_input!r},
)
assert created.exit_code == 0, created.output
with app.app_context():
    school = School.query.filter_by(name={self.school_name!r}).one()
    admin = User.query.filter_by(email={self.email!r}).one()
    audit_log = AdminAuditLog.query.filter_by(
        school_id=school.id,
        action='platform_admin_bootstrap',
    ).one()
    assert admin.school_id == school.id
    assert admin.role == 'platform_admin'
    assert admin.check_password({self.password!r})
    assert audit_log.actor_id == admin.id
    assert {self.password!r} not in audit_log.details
assert {self.password!r} not in created.output
"""
        environment = os.environ.copy()
        environment.update({
            'APP_ENV': 'test',
            'DATABASE_URL': 'sqlite://',
            'RATELIMIT_STORAGE_URI': 'memory://',
        })
        result = subprocess.run(
            [sys.executable, '-c', script],
            cwd=PROJECT_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
