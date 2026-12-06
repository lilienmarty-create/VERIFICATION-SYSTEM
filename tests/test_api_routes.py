import os
import unittest
import uuid

os.environ['APP_ENV'] = 'development'
os.environ['DATABASE_URL'] = 'sqlite://'

from app import app, limiter
from database.models import (
    AdminAuditLog,
    OfficialStudentRecord,
    School,
    User,
    VerificationSession,
    db,
)


class IdentityApiTests(unittest.TestCase):
    def setUp(self):
        app.config.update(
            TESTING=True,
            WTF_CSRF_ENABLED=False,
            RATELIMIT_ENABLED=False,
        )
        limiter.reset()
        self.client = app.test_client()
        self.suffix = uuid.uuid4().hex[:10].upper()
        with app.app_context():
            self.school = School.query.filter_by(name='BASEC Academy').one()
            self.school_id = self.school.id

    def create_official_record(self):
        with app.app_context():
            record = OfficialStudentRecord(
                school_id=self.school_id,
                full_name=f'API Student {self.suffix}',
                student_id=f'API-ST-{self.suffix}',
                index_number=f'API-IDX-{self.suffix}',
                form_class='Form 2',
                course='Mathematics',
                house='House 1',
                guardian_phone='+233000000000',
            )
            db.session.add(record)
            db.session.commit()

    def register_payload(self):
        return {
            'school_id': self.school_id,
            'full_name': f'API Student {self.suffix}',
            'student_id': f'API-ST-{self.suffix}',
            'password': 'api-test-password',
            'index_number': f'API-IDX-{self.suffix}',
            'form_class': 'Form 2',
            'course': 'Mathematics',
            'house': 'House 1',
            'guardian_phone': '+233000000000',
        }

    def login_admin(self):
        response = self.client.post('/admin/login', data={
            'email': 'admin@basec.local',
            'password': 'admin123',
        })
        self.assertEqual(response.status_code, 302)

    def test_registration_record_match_profile_and_history(self):
        self.create_official_record()
        response = self.client.post(
            '/api/student/register',
            json=self.register_payload(),
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json['student']['status'], 'PENDING')
        self.assertTrue(response.json['student']['verification']['record_match'])
        self.assertNotIn('guardian_phone', response.json['student'])

        self.assertEqual(self.client.post('/api/student/verify-record').status_code, 200)
        profile = self.client.get('/api/student/profile')
        self.assertEqual(profile.status_code, 200)
        self.assertEqual(profile.json['course'], 'Mathematics')
        self.assertNotIn('guardian_phone', profile.json)
        history = self.client.get('/api/student/verification-status')
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.json['history'][0]['status'], 'PENDING')

    def test_mismatch_and_duplicate_registration_are_not_approved(self):
        self.create_official_record()
        payload = self.register_payload()
        payload['course'] = 'Science'
        response = self.client.post('/api/student/register', json=payload)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json['student']['status'], 'MANUAL REVIEW')
        self.assertFalse(response.json['student']['verification']['record_match'])
        duplicate = self.client.post('/api/student/register', json=payload)
        self.assertEqual(duplicate.status_code, 409)

    def test_login_and_marketplace_access_remains_verification_gated(self):
        response = self.client.post('/api/student/register', json=self.register_payload())
        self.assertEqual(response.status_code, 201)
        self.client.post('/logout')
        login = self.client.post('/api/student/login', json={
            'student_id': self.register_payload()['student_id'],
            'password': 'api-test-password',
        })
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json['student']['status'], 'MANUAL REVIEW')
        self.assertNotEqual(self.client.get('/student/marketplace').status_code, 200)
        self.assertEqual(self.client.post('/api/student/send-otp').status_code, 503)
        self.assertEqual(self.client.post('/api/student/verify-otp').status_code, 503)
        self.assertEqual(self.client.post('/api/student/face-verification').status_code, 503)

    def test_admin_api_review_students_and_enforce_tenant_scope(self):
        self.client.post('/api/student/register', json=self.register_payload())
        with app.app_context():
            student_db_id = User.query.filter_by(
                student_id=self.register_payload()['student_id'],
            ).one().id
        self.client.post('/logout')
        self.login_admin()

        listing = self.client.get('/api/admin/students')
        self.assertEqual(listing.status_code, 200)
        listed = next(
            entry for entry in listing.json['students']
            if entry['student_id'] == self.register_payload()['student_id']
        )
        self.assertEqual(listed['status'], 'MANUAL REVIEW')
        self.assertNotIn('guardian_phone', listed)

        reviewed = self.client.post('/api/admin/approve-student', json={
            'user_id': student_db_id,
            'action': 'approve',
            'reason': 'Official school record reviewed successfully.',
        })
        self.assertEqual(reviewed.status_code, 200)
        self.assertEqual(reviewed.json['status'], 'VERIFIED')
        with app.app_context():
            self.assertTrue(VerificationSession.query.filter_by(
                user_id=student_db_id,
                status='VERIFIED',
            ).first())
            self.assertTrue(AdminAuditLog.query.filter_by(
                school_id=self.school_id,
                action='student_approve',
            ).first())

    def test_admin_import_api_validates_and_audits_csv(self):
        self.login_admin()
        csv_content = (
            'full_name,student_id,index_number,form_class,course,house,guardian_phone\n'
            f'Import {self.suffix},IMPORT-{self.suffix},IDX-{self.suffix},Form 1,ICT,House 2,+233000000001\n'
            f'Import {self.suffix},IMPORT-{self.suffix},IDX-DUP-{self.suffix},Form 1,ICT,House 2,+233000000001\n'
        )
        response = self.client.post(
            '/api/admin/import-students',
            data={'students_csv': (io_bytes(csv_content), 'students.csv')},
            content_type='multipart/form-data',
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json, {'imported': 1, 'skipped': 1})
        with app.app_context():
            imported = OfficialStudentRecord.query.filter_by(
                school_id=self.school_id,
                student_id=f'IMPORT-{self.suffix}',
            ).one()
            self.assertEqual(imported.index_number, f'IDX-{self.suffix}')
            self.assertTrue(AdminAuditLog.query.filter_by(
                school_id=self.school_id,
                action='school_record_import',
            ).first())

    def test_api_write_routes_reject_missing_csrf_token(self):
        app.config['WTF_CSRF_ENABLED'] = True
        try:
            response = self.client.post('/api/student/register', json=self.register_payload())
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json['error'], 'csrf_validation_failed')
        finally:
            app.config['WTF_CSRF_ENABLED'] = False

    def test_api_requires_authentication_and_admin_listing_is_tenant_scoped(self):
        unauthenticated = self.client.get('/api/student/profile')
        self.assertEqual(unauthenticated.status_code, 401)
        self.assertEqual(unauthenticated.json['error'], 'authentication_required')
        self.login_admin()
        with app.app_context():
            other_school = School(name=f'API Other School {self.suffix}', status='active')
            db.session.add(other_school)
            db.session.flush()
            foreign_student = User(
                username=f'foreign-api-{self.suffix}',
                student_id=f'FOREIGN-API-{self.suffix}',
                full_name='Foreign API Student',
                role='student',
                status='PENDING',
                school_id=other_school.id,
            )
            foreign_student.set_password('foreign-api-password')
            db.session.add(foreign_student)
            db.session.commit()
        listing = self.client.get('/api/admin/students')
        self.assertEqual(listing.status_code, 200)
        self.assertNotIn(
            f'FOREIGN-API-{self.suffix}',
            [student['student_id'] for student in listing.json['students']],
        )


def io_bytes(value):
    from io import BytesIO

    return BytesIO(value.encode('utf-8'))


if __name__ == '__main__':
    unittest.main()
