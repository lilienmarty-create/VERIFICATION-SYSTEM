import base64
import hashlib
import hmac
import json
import os
import time
from datetime import datetime, timezone
from typing import Dict, Iterable, Mapping, Optional
from urllib.parse import urlparse

import requests


SANDBOX_URL = 'https://testapi.smileidentity.com'
MAX_IMAGE_BYTES = 8 * 1024 * 1024


class SmileIDError(RuntimeError):
    pass


class SmileIDClient:
    def __init__(
        self,
        *,
        partner_id: str,
        api_key: str,
        base_url: str = SANDBOX_URL,
        http_session: Optional[requests.Session] = None,
    ):
        if not partner_id.isdigit() or partner_id.startswith('0'):
            raise ValueError('Smile ID partner ID must be numeric and must not start with zero.')
        if not api_key:
            raise ValueError('Smile ID API key is required.')
        if base_url != SANDBOX_URL:
            raise ValueError('This integration is restricted to the Smile ID sandbox.')

        self.partner_id = partner_id
        self.api_key = api_key
        self.base_url = base_url
        self.http = http_session or requests.Session()
        self._token: Optional[str] = None
        self._token_expires_at = 0.0

    @classmethod
    def from_environment(cls):
        partner_id = os.getenv('SMILE_ID_PARTNER_ID')
        api_key = os.getenv('SMILE_ID_API_KEY')
        if not partner_id or not api_key:
            return None

        environment = os.getenv('SMILE_ID_ENVIRONMENT', '').strip().lower()
        if environment != 'sandbox':
            raise ValueError(
                'Set SMILE_ID_ENVIRONMENT=sandbox to use this sandbox-only integration.'
            )
        return cls(
            partner_id=partner_id,
            api_key=api_key,
            base_url=SANDBOX_URL,
        )

    def _get_token(self) -> str:
        if self._token and time.monotonic() < self._token_expires_at:
            return self._token

        response = self.http.post(
            f'{self.base_url}/v3/token',
            headers={
                'smileid-partner-id': self.partner_id,
                'smileid-api-key': self.api_key,
                'Accept': 'application/json',
            },
            data={'product': 'smart_selfie_compare'},
            timeout=15,
        )
        response.raise_for_status()
        token = response.json().get('token')
        if not token:
            raise SmileIDError('Smile ID token response did not contain a token.')
        self._token = token
        self._token_expires_at = time.monotonic() + 14 * 60
        return token

    @staticmethod
    def _validate_consent(consent: Mapping[str, object]):
        required = {
            'granted',
            'granted_at',
            'notice_language',
            'notice_privacy_policy_url',
        }
        if set(consent) != required or consent.get('granted') is not True:
            raise ValueError('A complete, affirmative consent record is required.')
        language = consent.get('notice_language')
        if not isinstance(language, str) or len(language) != 2 or not language.isalpha() or language.upper() != language:
            raise ValueError('Consent notice language must be a two-letter uppercase code.')
        privacy_url = consent.get('notice_privacy_policy_url')
        if not isinstance(privacy_url, str) or urlparse(privacy_url).scheme != 'https':
            raise ValueError('Consent privacy notice URL must use HTTPS.')

    @staticmethod
    def _validate_user_details(user_details: Mapping[str, object]):
        if not user_details.get('given_names') or not user_details.get('last_name'):
            raise ValueError('Given names and last name are required by Smile ID.')
        if not user_details.get('email') and not user_details.get('phone_number'):
            raise ValueError('An email address or E.164 phone number is required by Smile ID.')

    @staticmethod
    def _validate_jpeg(data: bytes, field_name: str):
        if not isinstance(data, bytes) or len(data) < 4 or len(data) > MAX_IMAGE_BYTES:
            raise ValueError(f'{field_name} must be a non-empty JPEG no larger than 8 MB.')
        if not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9'):
            raise ValueError(f'{field_name} must be encoded as JPEG.')

    def submit_comparison(
        self,
        *,
        selfie_image: bytes,
        comparison_image: bytes,
        comparison_image_type: str,
        liveness_images: Iterable[bytes],
        consent: Mapping[str, object],
        user_details: Mapping[str, object],
        callback_url: str,
        verification_reference: str,
    ) -> Dict[str, str]:
        if comparison_image_type not in {'DOCUMENT', 'ID_PHOTO', 'PORTRAIT'}:
            raise ValueError('Unsupported Smile ID comparison image type.')
        if urlparse(callback_url).scheme != 'https':
            raise ValueError('Smile ID callback URL must use HTTPS.')
        if not verification_reference:
            raise ValueError('A local verification reference is required.')

        self._validate_consent(consent)
        self._validate_user_details(user_details)
        self._validate_jpeg(selfie_image, 'Selfie image')
        self._validate_jpeg(comparison_image, 'Comparison image')
        liveness_frames = list(liveness_images)
        if not 6 <= len(liveness_frames) <= 8:
            raise ValueError('Smile ID active liveness requires 6 to 8 frames.')
        for index, frame in enumerate(liveness_frames, start=1):
            self._validate_jpeg(frame, f'Liveness frame {index}')

        files = [
            ('selfie_image', ('selfie.jpg', selfie_image, 'image/jpeg')),
            ('comparison_image', ('comparison.jpg', comparison_image, 'image/jpeg')),
        ]
        files.extend(
            ('liveness_images', (f'liveness-{index}.jpg', frame, 'image/jpeg'))
            for index, frame in enumerate(liveness_frames, start=1)
        )
        form_data = {
            'comparison_image_type': comparison_image_type,
            'consent': json.dumps(dict(consent)),
            'user_details': json.dumps(dict(user_details)),
            'callback_url': callback_url,
            'partner_params': json.dumps({'verification_reference': verification_reference}),
        }
        response = self.http.post(
            f'{self.base_url}/v3/compare',
            headers={
                'SmileID-Partner-ID': self.partner_id,
                'SmileID-Token': self._get_token(),
                'Accept': 'application/json',
            },
            data=form_data,
            files=files,
            timeout=30,
        )
        response.raise_for_status()
        result = response.json()
        if result.get('status') != 'accepted' or not result.get('job_id'):
            raise SmileIDError('Smile ID did not accept the comparison request.')
        return {
            'job_id': str(result['job_id']),
            'user_id': str(result.get('user_id', '')),
            'verification_reference': verification_reference,
        }

    def verify_webhook_signature(self, *, timestamp: str, signature: str) -> bool:
        if not timestamp or not signature:
            return False
        try:
            parsed_timestamp = datetime.fromisoformat(
                timestamp.replace('Z', '+00:00'),
            )
            if parsed_timestamp.tzinfo is None:
                return False
            age_seconds = (datetime.now(timezone.utc) - parsed_timestamp).total_seconds()
        except ValueError:
            return False
        if age_seconds < 0 or age_seconds > 300:
            return False
        message = f'{timestamp}{self.partner_id}sid_request'.encode('utf-8')
        expected = base64.b64encode(
            hmac.new(self.api_key.encode('utf-8'), message, hashlib.sha256).digest()
        ).decode('ascii')
        return hmac.compare_digest(expected, signature)
