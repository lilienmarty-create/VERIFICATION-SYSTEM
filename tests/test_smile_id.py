import base64
import hashlib
import hmac
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from verification.smile_id import SANDBOX_URL, SmileIDClient


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class SmileIDClientTests(unittest.TestCase):
    def setUp(self):
        self.http = Mock()
        self.http.post.side_effect = [
            FakeResponse({'token': 'sandbox-token'}),
            FakeResponse({
                'status': 'accepted',
                'job_id': 'job-test-123',
                'user_id': 'user-test-123',
            }),
        ]
        self.client = SmileIDClient(
            partner_id='12345',
            api_key='sandbox-test-key',
            base_url=SANDBOX_URL,
            http_session=self.http,
        )

    def test_submit_comparison_uses_sandbox_and_active_liveness_frames(self):
        image = b'\xff\xd8test-image\xff\xd9'
        result = self.client.submit_comparison(
            selfie_image=image,
            comparison_image=image,
            comparison_image_type='PORTRAIT',
            liveness_images=[image] * 6,
            consent={
                'granted': True,
                'granted_at': '2026-11-09T00:00:00Z',
                'notice_language': 'EN',
                'notice_privacy_policy_url': 'https://example.test/privacy',
            },
            user_details={
                'given_names': 'Amina Fatou',
                'last_name': 'Clearwater',
                'email': 'amina.clearwater@example.com',
            },
            callback_url='https://example.test/verification/callback',
            verification_reference='local-test-reference',
        )

        self.assertEqual(result['job_id'], 'job-test-123')
        self.assertEqual(result['verification_reference'], 'local-test-reference')
        token_call, compare_call = self.http.post.call_args_list
        self.assertEqual(token_call.args[0], f'{SANDBOX_URL}/v3/token')
        self.assertEqual(compare_call.args[0], f'{SANDBOX_URL}/v3/compare')
        self.assertEqual(compare_call.kwargs['headers']['SmileID-Token'], 'sandbox-token')
        self.assertEqual(len([
            item for item in compare_call.kwargs['files']
            if item[0] == 'liveness_images'
        ]), 6)
        self.assertNotIn('user_id', compare_call.kwargs['data'])
        self.assertEqual(
            json.loads(compare_call.kwargs['data']['partner_params']),
            {'verification_reference': 'local-test-reference'},
        )

    def test_rejects_missing_consent_and_insufficient_liveness_without_network_call(self):
        image = b'\xff\xd8test-image\xff\xd9'
        with self.assertRaises(ValueError):
            self.client.submit_comparison(
                selfie_image=image,
                comparison_image=image,
                comparison_image_type='PORTRAIT',
                liveness_images=[image] * 5,
                consent={'granted': False},
                user_details={
                    'given_names': 'Amina',
                    'last_name': 'Clearwater',
                    'email': 'amina.clearwater@example.com',
                },
                callback_url='https://example.test/callback',
                verification_reference='local-test-reference',
            )
        self.http.post.assert_not_called()

    def test_verifies_smile_id_hmac_signature(self):
        timestamp = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
        message = f'{timestamp}12345sid_request'.encode('utf-8')
        signature = base64.b64encode(
            hmac.new(b'sandbox-test-key', message, hashlib.sha256).digest()
        ).decode('ascii')
        self.assertTrue(self.client.verify_webhook_signature(
            timestamp=timestamp,
            signature=signature,
        ))
        self.assertFalse(self.client.verify_webhook_signature(
            timestamp=timestamp,
            signature='not-a-valid-signature',
        ))

    def test_rejects_stale_future_and_malformed_webhook_timestamps(self):
        now = datetime.now(timezone.utc)
        for timestamp_value in (
            now - timedelta(minutes=6),
            now + timedelta(minutes=1),
        ):
            timestamp = timestamp_value.isoformat().replace('+00:00', 'Z')
            message = f'{timestamp}12345sid_request'.encode('utf-8')
            signature = base64.b64encode(
                hmac.new(b'sandbox-test-key', message, hashlib.sha256).digest()
            ).decode('ascii')
            with self.subTest(timestamp=timestamp):
                self.assertFalse(self.client.verify_webhook_signature(
                    timestamp=timestamp,
                    signature=signature,
                ))
        self.assertFalse(self.client.verify_webhook_signature(
            timestamp='not-a-timestamp',
            signature='not-a-signature',
        ))

    def test_environment_factory_only_creates_sandbox_client(self):
        with patch.dict(os.environ, {
            'SMILE_ID_PARTNER_ID': '12345',
            'SMILE_ID_API_KEY': 'sandbox-test-key',
            'SMILE_ID_ENVIRONMENT': 'sandbox',
        }, clear=True):
            client = SmileIDClient.from_environment()
            self.assertEqual(client.base_url, SANDBOX_URL)

        with patch.dict(os.environ, {
            'SMILE_ID_PARTNER_ID': '12345',
            'SMILE_ID_API_KEY': 'sandbox-test-key',
            'SMILE_ID_ENVIRONMENT': 'production',
        }, clear=True):
            with self.assertRaises(ValueError):
                SmileIDClient.from_environment()

        with patch.dict(os.environ, {
            'SMILE_ID_PARTNER_ID': '12345',
            'SMILE_ID_API_KEY': 'sandbox-test-key',
        }, clear=True):
            with self.assertRaisesRegex(ValueError, 'SMILE_ID_ENVIRONMENT=sandbox'):
                SmileIDClient.from_environment()

    def test_constructor_rejects_non_sandbox_endpoint(self):
        with self.assertRaisesRegex(ValueError, 'restricted to the Smile ID sandbox'):
            SmileIDClient(
                partner_id='12345',
                api_key='sandbox-test-key',
                base_url='https://api.smileidentity.com',
                http_session=self.http,
            )


if __name__ == '__main__':
    unittest.main()
