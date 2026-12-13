import unittest
from unittest.mock import Mock

from flask import Flask

from verification.sms_provider import (
    AFRICAS_TALKING_SANDBOX_URL,
    AfricasTalkingSandboxClient,
    SmsProviderError,
    get_sms_provider,
)


class AfricasTalkingSandboxClientTests(unittest.TestCase):
    def setUp(self):
        self.http = Mock()
        self.response = Mock()
        self.response.json.return_value = {
            'SMSMessageData': {
                'Recipients': [{'statusCode': 101}],
            },
        }
        self.http.post.return_value = self.response
        self.client = AfricasTalkingSandboxClient(
            api_key='sandbox-test-key',
            http_session=self.http,
        )

    def test_sends_only_to_sandbox_endpoint_with_sandbox_username(self):
        self.client.send_sms(
            phone_number='+233000000000',
            message='Synthetic sandbox verification code.',
        )

        self.http.post.assert_called_once_with(
            AFRICAS_TALKING_SANDBOX_URL,
            headers={
                'Accept': 'application/json',
                'apiKey': 'sandbox-test-key',
            },
            data={
                'username': 'sandbox',
                'to': '+233000000000',
                'message': 'Synthetic sandbox verification code.',
            },
            timeout=(3.05, 9.05),
        )

    def test_rejects_non_e164_numbers_before_network_request(self):
        with self.assertRaises(ValueError):
            self.client.send_sms(
                phone_number='233000000000',
                message='Synthetic test.',
            )

        self.http.post.assert_not_called()

    def test_rejects_unaccepted_provider_status(self):
        self.response.json.return_value = {
            'SMSMessageData': {
                'Recipients': [{'statusCode': 401}],
            },
        }

        with self.assertRaises(SmsProviderError):
            self.client.send_sms(
                phone_number='+233000000000',
                message='Synthetic test.',
            )

    def test_provider_factory_requires_sandbox_opt_in_and_hash_secret(self):
        app = Flask(__name__)
        app.config.update(
            APP_ENV='development',
            SMS_OTP_ENABLED=True,
            OTP_HASH_SECRET='test-otp-hash-secret-with-32-bytes',
            AFRICASTALKING_USERNAME='sandbox',
            AFRICASTALKING_API_KEY='sandbox-test-key',
        )

        with app.app_context():
            provider = get_sms_provider()

        self.assertIsInstance(provider, AfricasTalkingSandboxClient)

    def test_provider_factory_rejects_demo_and_missing_hash_secret(self):
        app = Flask(__name__)
        app.config.update(
            APP_ENV='demo',
            SMS_OTP_ENABLED=True,
            OTP_HASH_SECRET='test-otp-hash-secret-with-32-bytes',
            AFRICASTALKING_USERNAME='sandbox',
            AFRICASTALKING_API_KEY='sandbox-test-key',
        )

        with app.app_context():
            self.assertIsNone(get_sms_provider())
            app.config['APP_ENV'] = 'development'
            app.config['OTP_HASH_SECRET'] = None
            self.assertIsNone(get_sms_provider())
            app.config['OTP_HASH_SECRET'] = 'same-secret-with-at-least-32-characters'
            app.config['SECRET_KEY'] = app.config['OTP_HASH_SECRET']
            self.assertIsNone(get_sms_provider())
