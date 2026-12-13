import re
from typing import Optional, Protocol

import requests
from flask import current_app


AFRICAS_TALKING_SANDBOX_URL = (
    'https://api.sandbox.africastalking.com/version1/messaging'
)
ACCEPTED_MESSAGE_STATUSES = {'100', '101', '102'}


class SmsProviderError(RuntimeError):
    pass


class SmsProvider(Protocol):
    def send_sms(self, *, phone_number: str, message: str) -> None:
        """Submit one SMS to the explicitly configured provider."""


class AfricasTalkingSandboxClient:
    def __init__(
        self,
        *,
        api_key: str,
        http_session: Optional[requests.Session] = None,
    ):
        if not api_key:
            raise ValueError('Africa’s Talking sandbox API key is required.')
        self.api_key = api_key
        self.http = http_session or requests.Session()

    def send_sms(self, *, phone_number: str, message: str) -> None:
        if not re.fullmatch(r'\+[1-9]\d{7,14}', phone_number):
            raise ValueError('SMS recipient must be an E.164 phone number.')
        if not message or len(message) > 480:
            raise ValueError('SMS message must be between 1 and 480 characters.')

        try:
            response = self.http.post(
                AFRICAS_TALKING_SANDBOX_URL,
                headers={
                    'Accept': 'application/json',
                    'apiKey': self.api_key,
                },
                data={
                    'username': 'sandbox',
                    'to': phone_number,
                    'message': message,
                },
                timeout=(3.05, 9.05),
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise SmsProviderError(
                'Africa’s Talking sandbox did not accept the SMS request.'
            ) from exc

        recipients = (
            payload.get('SMSMessageData', {}).get('Recipients')
            if isinstance(payload, dict)
            else None
        )
        if not isinstance(recipients, list) or len(recipients) != 1:
            raise SmsProviderError(
                'Africa’s Talking sandbox returned an unexpected response.'
            )
        recipient_status = recipients[0].get('statusCode') if isinstance(
            recipients[0],
            dict,
        ) else None
        if str(recipient_status) not in ACCEPTED_MESSAGE_STATUSES:
            raise SmsProviderError(
                'Africa’s Talking sandbox did not accept the SMS recipient.'
            )


def get_sms_provider() -> Optional[SmsProvider]:
    if not current_app.config.get('SMS_OTP_ENABLED'):
        return None
    if current_app.config.get('APP_ENV') not in {'development', 'test'}:
        return None
    hash_secret = current_app.config.get('OTP_HASH_SECRET')
    if (
        not isinstance(hash_secret, str)
        or len(hash_secret) < 32
        or hash_secret == current_app.config.get('SECRET_KEY')
    ):
        return None

    if current_app.config.get('AFRICASTALKING_USERNAME') != 'sandbox':
        return None
    api_key = current_app.config.get('AFRICASTALKING_API_KEY')
    if not api_key:
        return None
    return AfricasTalkingSandboxClient(api_key=api_key)
