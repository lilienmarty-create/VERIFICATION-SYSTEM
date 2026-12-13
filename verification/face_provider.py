from typing import Dict, Iterable, Mapping, Optional, Protocol


class FaceVerificationProvider(Protocol):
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
        """Submit a sandbox face comparison and active-liveness request."""

    def verify_webhook_signature(
        self,
        *,
        timestamp: str,
        signature: str,
    ) -> bool:
        """Verify Smile ID's callback signature."""


def get_face_verification_provider() -> Optional[FaceVerificationProvider]:
    from flask import current_app
    from urllib.parse import urlparse

    config = current_app.config
    if (
        config.get('APP_ENV') not in {'development', 'test', 'sandbox'}
        or not config.get('FACE_SANDBOX_ENABLED')
        or config.get('SMILE_ID_ENVIRONMENT') != 'sandbox'
        or not config.get('FACE_SANDBOX_TEST_STUDENT_IDS')
        or not config.get('FACE_CONSENT_VERSION')
    ):
        return None

    for key in ('FACE_CALLBACK_URL', 'FACE_CONSENT_NOTICE_URL'):
        value = config.get(key)
        if not isinstance(value, str) or urlparse(value).scheme != 'https':
            return None

    configured = config.get('FACE_VERIFICATION_PROVIDER')
    if configured is not None:
        return configured

    from verification.smile_id import SmileIDClient

    return SmileIDClient.from_environment()
