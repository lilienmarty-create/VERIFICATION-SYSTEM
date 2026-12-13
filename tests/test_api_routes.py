import io
import os
import re
import unittest
import uuid
from datetime import datetime
from unittest.mock import Mock, patch

os.environ['APP_ENV'] = 'development'
os.environ['DATABASE_URL'] = 'sqlite://'

from app import app, limiter
from database.models import (
    AdminAuditLog,
    BiometricConsent,
    FaceVerificationResult,
    OfficialStudentRecord,
    OTPChallenge,
    School,
    User,
    VerificationSession,
    db,
)
from verification.sms_provider import SmsProviderError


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

    def test_verification_endpoints_remain_disabled_with_sandbox_credentials(self):
        response = self.client.post('/api/student/register', json=self.register_payload())
        self.assertEqual(response.status_code, 201)
        provider = Mock()
        with patch.dict(os.environ, {
            'SMILE_ID_PARTNER_ID': '12345',
            'SMILE_ID_API_KEY': 'sandbox-test-key',
            'SMILE_ID_ENVIRONMENT': 'sandbox',
        }), patch.dict(app.config, {
            'SMS_OTP_ENABLED': False,
            'AFRICASTALKING_USERNAME': 'sandbox',
            'AFRICASTALKING_API_KEY': 'sandbox-test-key',
            'FACE_VERIFICATION_PROVIDER': provider,
        }):
            otp_start = self.client.post('/api/student/send-otp')
            otp_verify = self.client.post('/api/student/verify-otp')
            face = self.client.post('/api/student/face-verification')
            face_page = self.client.get('/student/face-verification')

        self.assertEqual(otp_start.status_code, 503)
        self.assertEqual(otp_start.json['error'], 'otp_delivery_not_configured')
        self.assertEqual(otp_verify.status_code, 503)
        self.assertEqual(otp_verify.json['error'], 'otp_delivery_not_configured')
        self.assertEqual(face.status_code, 503)
        self.assertEqual(face.json['error'], 'face_verification_disabled')
        self.assertEqual(face_page.status_code, 200)
        self.assertIn(b'Face verification', face_page.data)
        self.assertIn(b'School review (available)', face_page.data)
        self.assertNotIn(b'type="file"', face_page.data)
        provider.submit_comparison.assert_not_called()

    def sandbox_face_config(self):
        return {
            'APP_ENV': 'test',
            'FACE_SANDBOX_ENABLED': True,
            'FACE_SANDBOX_TEST_STUDENT_IDS': {
                f'SANDBOX-{self.suffix}',
            },
            'SMILE_ID_ENVIRONMENT': 'sandbox',
            'FACE_CALLBACK_URL': 'https://sandbox.example.test/api/face/smile-id/callback',
            'FACE_CONSENT_NOTICE_URL': 'https://sandbox.example.test/privacy',
            'FACE_CONSENT_VERSION': 'synthetic-sandbox-v1',
        }

    def synthetic_face_uploads(self):
        jpeg = b'\xff\xd8synthetic-test\xff\xd9'
        return {
            'sandbox_consent': 'yes',
            'selfie_image': (io.BytesIO(jpeg), 'synthetic-selfie.jpg'),
            'comparison_image': (
                io.BytesIO(jpeg),
                'synthetic-reference.jpg',
            ),
            'liveness_images': [
                (io.BytesIO(jpeg), f'synthetic-frame-{index}.jpg')
                for index in range(6)
            ],
        }

    def test_face_sandbox_submission_is_allowlisted_synthetic_and_not_approval(self):
        payload = self.register_payload()
        payload['student_id'] = f'SANDBOX-{self.suffix}'
        payload['index_number'] = f'SANDBOX-IDX-{self.suffix}'
        payload['full_name'] = f'Sandbox Student {self.suffix}'
        self.create_official_record()
        with app.app_context():
            record = OfficialStudentRecord.query.filter_by(
                school_id=self.school_id,
                index_number=f'API-IDX-{self.suffix}',
            ).one()
            record.student_id = payload['student_id']
            record.index_number = payload['index_number']
            record.full_name = payload['full_name']
            db.session.commit()
        response = self.client.post('/api/student/register', json=payload)
        self.assertEqual(response.status_code, 201)
        provider = Mock()
        provider.submit_comparison.return_value = {
            'job_id': f'face-job-{self.suffix}',
            'user_id': 'sandbox-user',
            'verification_reference': 'sandbox-reference',
        }

        with patch.dict(app.config, self.sandbox_face_config()), patch(
            'app.get_face_verification_provider',
            return_value=provider,
        ):
            page = self.client.get('/student/face-verification')
            self.assertIn(b'Submit synthetic sandbox test', page.data)
            self.assertIn(b'provider-approved fictitious test identity', page.data)
            submitted = self.client.post(
                '/api/student/face-verification',
                data=self.synthetic_face_uploads(),
                content_type='multipart/form-data',
            )

        self.assertEqual(submitted.status_code, 202)
        self.assertIn(b'does not verify or approve', submitted.data)
        provider.submit_comparison.assert_called_once()
        provider_arguments = provider.submit_comparison.call_args.kwargs
        self.assertEqual(len(provider_arguments['liveness_images']), 6)
        self.assertEqual(
            provider_arguments['user_details']['given_names'],
            'Sandbox',
        )
        self.assertIn('@example.invalid', provider_arguments['user_details']['email'])
        self.assertEqual(
            provider_arguments['callback_url'],
            'https://sandbox.example.test/api/face/smile-id/callback',
        )

        with app.app_context():
            student = User.query.filter_by(student_id=payload['student_id']).one()
            result = FaceVerificationResult.query.filter_by(
                user_id=student.id,
                provider='smile_id_sandbox',
            ).one()
            self.assertEqual(result.outcome, 'SUBMITTED')
            self.assertEqual(result.provider_job_id, f'face-job-{self.suffix}')
            self.assertFalse(student.face_verified)
            self.assertEqual(student.status, 'PENDING')
            self.assertEqual(BiometricConsent.query.filter_by(
                user_id=student.id,
                consented=True,
                version='synthetic-sandbox-v1',
            ).count(), 1)

    def test_face_browser_submission_route_is_rate_limited(self):
        registration = self.client.post(
            '/api/student/register',
            json=self.register_payload(),
        )
        self.assertEqual(registration.status_code, 201)
        self.client.post('/logout')
        login = self.client.post('/api/student/login', json={
            'student_id': self.register_payload()['student_id'],
            'password': 'api-test-password',
        })
        self.assertEqual(login.status_code, 200)

        app.config['RATELIMIT_ENABLED'] = True
        limiter.reset()
        try:
            responses = [
                self.client.post('/student/face-verification')
                for _ in range(4)
            ]
        finally:
            app.config['RATELIMIT_ENABLED'] = False
            limiter.reset()

        self.assertEqual([response.status_code for response in responses], [
            302,
            302,
            302,
            429,
        ])

    def test_face_browser_and_api_routes_share_rate_limit(self):
        registration = self.client.post(
            '/api/student/register',
            json=self.register_payload(),
        )
        self.assertEqual(registration.status_code, 201)
        self.client.post('/logout')
        login = self.client.post('/api/student/login', json={
            'student_id': self.register_payload()['student_id'],
            'password': 'api-test-password',
        })
        self.assertEqual(login.status_code, 200)

        app.config['RATELIMIT_ENABLED'] = True
        limiter.reset()
        try:
            responses = [
                self.client.post('/api/student/face-verification'),
                self.client.post('/student/face-verification'),
                self.client.post('/api/student/face-verification'),
                self.client.post('/student/face-verification'),
            ]
        finally:
            app.config['RATELIMIT_ENABLED'] = False
            limiter.reset()

        self.assertEqual([response.status_code for response in responses], [
            503,
            302,
            503,
            429,
        ])

    def test_face_sandbox_callback_requires_valid_signature_and_never_approves(self):
        payload = self.register_payload()
        payload['student_id'] = f'SANDBOX-{self.suffix}'
        payload['index_number'] = f'SANDBOX-IDX-{self.suffix}'
        payload['full_name'] = f'Sandbox Student {self.suffix}'
        self.create_official_record()
        with app.app_context():
            record = OfficialStudentRecord.query.filter_by(
                school_id=self.school_id,
                index_number=f'API-IDX-{self.suffix}',
            ).one()
            record.student_id = payload['student_id']
            record.index_number = payload['index_number']
            record.full_name = payload['full_name']
            db.session.commit()
        self.assertEqual(
            self.client.post('/api/student/register', json=payload).status_code,
            201,
        )
        with app.app_context():
            student = User.query.filter_by(student_id=payload['student_id']).one()
            db.session.add(FaceVerificationResult(
                user_id=student.id,
                school_id=student.school_id,
                provider='smile_id_sandbox',
                outcome='SUBMITTED',
                reference='sandbox-reference',
                provider_job_id='sandbox-callback-job',
            ))
            db.session.commit()

        provider = Mock()
        provider.verify_webhook_signature.return_value = False
        headers = {
            'Response-Signature': 'bad-signature',
            'Response-Timestamp': '2026-12-10T00:00:00Z',
            'smileid-job-id': 'sandbox-callback-job',
        }
        with patch.dict(app.config, self.sandbox_face_config()), patch(
            'app.get_face_verification_provider',
            return_value=provider,
        ):
            rejected = self.client.post(
                '/api/face/smile-id/callback',
                json={'ResultCode': '0810'},
                headers=headers,
            )
            self.assertEqual(rejected.status_code, 401)

            provider.verify_webhook_signature.return_value = True
            accepted = self.client.post(
                '/api/face/smile-id/callback',
                json={'ResultCode': '0810', 'ResultText': 'Synthetic result'},
                headers=headers,
            )

        self.assertEqual(accepted.status_code, 200)
        with app.app_context():
            student = User.query.filter_by(student_id=payload['student_id']).one()
            result = FaceVerificationResult.query.filter_by(
                provider_job_id='sandbox-callback-job',
            ).one()
            self.assertEqual(result.outcome, 'RESULT_RECEIVED')
            self.assertFalse(student.face_verified)
            self.assertEqual(student.status, 'PENDING')

    def test_sandbox_otp_uses_school_record_and_does_not_approve_student(self):
        self.create_official_record()
        registration = self.client.post(
            '/api/student/register',
            json=self.register_payload(),
        )
        self.assertEqual(registration.status_code, 201)
        provider = Mock()
        with patch.dict(app.config, {
            'APP_ENV': 'test',
            'SMS_OTP_ENABLED': True,
            'AFRICASTALKING_USERNAME': 'sandbox',
            'AFRICASTALKING_API_KEY': 'sandbox-test-key',
            'OTP_HASH_SECRET': 'test-otp-hash-secret-with-32-bytes',
        }), patch('app.get_sms_provider', return_value=provider):
            sent = self.client.post('/api/student/send-otp')
            self.assertEqual(sent.status_code, 200)
            self.assertEqual(sent.json['expires_in_seconds'], 300)
            self.assertNotIn('code', sent.json)
            self.assertNotIn('+233000000000', sent.get_data(as_text=True))
            provider.send_sms.assert_called_once()
            sent_arguments = provider.send_sms.call_args.kwargs
            self.assertEqual(
                sent_arguments['phone_number'],
                '+233000000000',
            )
            match = re.search(
                r'(\d{6})',
                sent_arguments['message'],
            )
            self.assertIsNotNone(match)
            code = match.group(1)

            repeated_send = self.client.post('/api/student/send-otp')
            self.assertEqual(repeated_send.status_code, 429)
            self.assertEqual(provider.send_sms.call_count, 1)

            with app.app_context():
                student = User.query.filter_by(
                    student_id=self.register_payload()['student_id'],
                ).one()
                challenge = OTPChallenge.query.filter_by(
                    user_id=student.id,
                ).one()
                self.assertNotEqual(challenge.otp_hash, code)
                self.assertEqual(challenge.guardian_phone, '+233000000000')

            verified = self.client.post(
                '/api/student/verify-otp',
                json={'code': code},
            )

        self.assertEqual(verified.status_code, 200)
        self.assertTrue(verified.json['verified'])
        self.assertEqual(verified.json['status'], 'PENDING')
        self.assertIn('School review is still required', verified.json['message'])
        with app.app_context():
            student = User.query.filter_by(
                student_id=self.register_payload()['student_id'],
            ).one()
            challenge = OTPChallenge.query.filter_by(
                user_id=student.id,
            ).one()
            self.assertTrue(challenge.verified)
            self.assertEqual(student.status, 'PENDING')

    def test_sandbox_otp_expires_after_five_incorrect_attempts(self):
        self.create_official_record()
        registration = self.client.post(
            '/api/student/register',
            json=self.register_payload(),
        )
        self.assertEqual(registration.status_code, 201)
        provider = Mock()
        with patch.dict(app.config, {
            'APP_ENV': 'test',
            'SMS_OTP_ENABLED': True,
            'AFRICASTALKING_USERNAME': 'sandbox',
            'AFRICASTALKING_API_KEY': 'sandbox-test-key',
            'OTP_HASH_SECRET': 'test-otp-hash-secret-with-32-bytes',
        }), patch('app.get_sms_provider', return_value=provider):
            sent = self.client.post('/api/student/send-otp')
            self.assertEqual(sent.status_code, 200)
            for attempt in range(5):
                rejected = self.client.post(
                    '/api/student/verify-otp',
                    json={'code': '999999'},
                )
                self.assertEqual(rejected.status_code, 400)
                self.assertEqual(rejected.json['error'], 'invalid_otp_code')
        with app.app_context():
            student = User.query.filter_by(
                student_id=self.register_payload()['student_id'],
            ).one()
            challenge = OTPChallenge.query.filter_by(
                user_id=student.id,
            ).one()
            self.assertEqual(challenge.attempts, 5)
            self.assertFalse(challenge.verified)
            self.assertLessEqual(challenge.expires_at, datetime.utcnow())

    def test_sandbox_otp_delivery_failure_expires_the_challenge(self):
        self.create_official_record()
        registration = self.client.post(
            '/api/student/register',
            json=self.register_payload(),
        )
        self.assertEqual(registration.status_code, 201)
        provider = Mock()
        provider.send_sms.side_effect = SmsProviderError('sandbox rejected request')
        with patch.dict(app.config, {
            'APP_ENV': 'test',
            'SMS_OTP_ENABLED': True,
            'AFRICASTALKING_USERNAME': 'sandbox',
            'AFRICASTALKING_API_KEY': 'sandbox-test-key',
            'OTP_HASH_SECRET': 'test-otp-hash-secret-with-32-bytes',
        }), patch('app.get_sms_provider', return_value=provider):
            response = self.client.post('/api/student/send-otp')

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json['error'], 'otp_delivery_failed')
        with app.app_context():
            student = User.query.filter_by(
                student_id=self.register_payload()['student_id'],
            ).one()
            challenge = OTPChallenge.query.filter_by(
                user_id=student.id,
            ).one()
            self.assertLessEqual(challenge.expires_at, datetime.utcnow())
            self.assertFalse(challenge.verified)

    def test_explicit_otp_opt_in_is_ignored_in_demo_environment(self):
        registration = self.client.post(
            '/api/student/register',
            json=self.register_payload(),
        )
        self.assertEqual(registration.status_code, 201)
        provider = Mock()
        with patch.dict(app.config, {
            'APP_ENV': 'demo',
            'SMS_OTP_ENABLED': True,
            'AFRICASTALKING_USERNAME': 'sandbox',
            'AFRICASTALKING_API_KEY': 'sandbox-test-key',
            'OTP_HASH_SECRET': 'test-otp-hash-secret-with-32-bytes',
        }):
            response = self.client.post('/api/student/send-otp')

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json['error'], 'otp_delivery_not_configured')
        provider.send_sms.assert_not_called()

    def test_sandbox_otp_requires_a_dedicated_hash_secret(self):
        self.create_official_record()
        registration = self.client.post(
            '/api/student/register',
            json=self.register_payload(),
        )
        self.assertEqual(registration.status_code, 201)
        provider = Mock()
        with patch.dict(app.config, {
            'APP_ENV': 'test',
            'SMS_OTP_ENABLED': True,
            'AFRICASTALKING_USERNAME': 'sandbox',
            'AFRICASTALKING_API_KEY': 'sandbox-test-key',
            'OTP_HASH_SECRET': None,
            'SMS_PROVIDER_CLIENT': provider,
        }):
            response = self.client.post('/api/student/send-otp')

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json['error'], 'otp_delivery_not_configured')
        provider.send_sms.assert_not_called()

    def test_admin_api_review_students_and_enforce_tenant_scope(self):
        registration = self.client.post(
            '/api/student/register',
            json=self.register_payload(),
        )
        self.assertEqual(registration.status_code, 201)
        self.assertEqual(
            registration.json['student']['status'],
            'MANUAL REVIEW',
        )
        self.client.post('/logout')
        student_login = self.client.post('/api/student/login', json={
            'student_id': self.register_payload()['student_id'],
            'password': 'api-test-password',
        })
        self.assertEqual(student_login.status_code, 200)
        self.assertEqual(student_login.json['student']['status'], 'MANUAL REVIEW')
        student_status = self.client.get('/api/student/verification-status')
        self.assertEqual(student_status.status_code, 200)
        self.assertEqual(student_status.json['status'], 'MANUAL REVIEW')
        self.assertNotEqual(
            self.client.get('/student/marketplace').status_code,
            200,
        )

        self.client.post('/logout')
        self.login_admin()
        with app.app_context():
            student_db_id = User.query.filter_by(
                student_id=self.register_payload()['student_id'],
            ).one().id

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

        self.client.post('/logout')
        verified_login = self.client.post('/api/student/login', json={
            'student_id': self.register_payload()['student_id'],
            'password': 'api-test-password',
        })
        self.assertEqual(verified_login.status_code, 200)
        self.assertEqual(verified_login.json['student']['status'], 'VERIFIED')
        verified_status = self.client.get('/api/student/verification-status')
        self.assertEqual(verified_status.status_code, 200)
        self.assertEqual(verified_status.json['status'], 'VERIFIED')
        self.assertEqual(
            self.client.get('/student/marketplace').status_code,
            200,
        )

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
