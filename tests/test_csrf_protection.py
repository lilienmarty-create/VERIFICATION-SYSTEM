import os
import re
import unittest

os.environ['APP_ENV'] = 'development'
os.environ['DATABASE_URL'] = 'sqlite://'

from app import app


class CsrfProtectionTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True, WTF_CSRF_ENABLED=True)
        self.client = app.test_client()

    def test_registration_form_includes_csrf_token(self):
        response = self.client.get('/student/register')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'name="csrf_token"', response.data)

    def test_public_login_pages_do_not_display_demo_credentials(self):
        for path in ('/student/login', '/admin/login', '/platform/login'):
            with self.subTest(path=path):
                response = self.client.get(path)

                self.assertEqual(response.status_code, 200)
                self.assertNotIn(b'admin123', response.data)
                self.assertNotIn(b'student123', response.data)
                self.assertNotIn(b'platform123', response.data)

    def test_state_changing_post_without_token_is_rejected(self):
        response = self.client.post('/student/register', data={'school_id': '1'})

        self.assertEqual(response.status_code, 400)
        self.assertIn(b'CSRF token is missing', response.data)

    def test_state_changing_post_with_token_passes_csrf_validation(self):
        form_response = self.client.get('/student/register')
        match = re.search(
            rb'name="csrf_token" value="([^"]+)"',
            form_response.data,
        )
        self.assertIsNotNone(match)

        response = self.client.post(
            '/student/register',
            data={'csrf_token': match.group(1).decode(), 'school_id': '0'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'CSRF token is missing', response.data)

    def test_marketplace_admin_forms_enforce_csrf_tokens(self):
        login_page = self.client.get('/admin/login')
        match = re.search(
            rb'name="csrf_token" value="([^"]+)"',
            login_page.data,
        )
        self.assertIsNotNone(match)
        csrf_token = match.group(1).decode()
        login = self.client.post(
            '/admin/login',
            data={
                'csrf_token': csrf_token,
                'email': 'admin@basec.local',
                'password': 'admin123',
            },
            environ_base={'REMOTE_ADDR': '198.51.100.47'},
        )
        self.assertEqual(login.status_code, 302)

        dashboard = self.client.get('/admin/dashboard')
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b'name="csrf_token"', dashboard.data)
        rejected = self.client.post('/admin/products', data={
            'name': 'CSRF protected product',
            'price': '1.00',
            'stock_quantity': '1',
        })
        self.assertEqual(rejected.status_code, 400)
        self.assertIn(b'CSRF token is missing', rejected.data)

    def test_logout_does_not_allow_get_requests(self):
        response = self.client.get('/logout')

        self.assertEqual(response.status_code, 405)

    def test_student_login_is_rate_limited(self):
        app.config['WTF_CSRF_ENABLED'] = False
        self.addCleanup(app.config.update, WTF_CSRF_ENABLED=True)
        limited_client = app.test_client()

        for attempt in range(5):
            response = limited_client.post('/student/login', data={
                'student_id': f'UNKNOWN-{attempt}',
                'password': 'incorrect-password',
            }, environ_base={'REMOTE_ADDR': '192.0.2.55'})
            self.assertEqual(response.status_code, 200)

        response = limited_client.post('/student/login', data={
            'student_id': 'UNKNOWN-6',
            'password': 'incorrect-password',
        }, environ_base={'REMOTE_ADDR': '192.0.2.55'})
        self.assertEqual(response.status_code, 429)

    def test_security_headers_are_set_in_production(self):
        original_environment = app.config['APP_ENV']
        app.config['APP_ENV'] = 'production'
        self.addCleanup(app.config.update, APP_ENV=original_environment)

        response = self.client.get('/')

        self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(response.headers['X-Frame-Options'], 'DENY')
        self.assertEqual(
            response.headers['Referrer-Policy'],
            'strict-origin-when-cross-origin',
        )
        self.assertIn("default-src 'self'", response.headers['Content-Security-Policy'])
        self.assertEqual(
            response.headers['Strict-Transport-Security'],
            'max-age=31536000',
        )

    def test_face_reference_files_are_not_publicly_served(self):
        response = self.client.get('/static/faces/ama_boateng_face.png')

        self.assertEqual(response.status_code, 404)


if __name__ == '__main__':
    unittest.main()
