import json
import logging
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings

logger = logging.getLogger(__name__)


def normalize_whatsapp_phone(raw_phone):
    digits = re.sub(r'\D', '', raw_phone or '')
    if digits.startswith('00'):
        digits = digits[2:]
    elif digits.startswith('0'):
        digits = f'{settings.WHATSAPP_DEFAULT_COUNTRY_CODE}{digits[1:]}'
    if not 8 <= len(digits) <= 15:
        raise ValueError('Enter the phone number in international format, including its country code.')
    return digits


def send_whatsapp_message(raw_phone, message, booking_reference=None):
    if not raw_phone:
        return 'skipped'
    if not settings.WHATSAPP_ENABLED:
        logger.warning(
            'WhatsApp is disabled; opted-in booking contact was not messaged (booking %s).',
            booking_reference,
        )
        return 'disabled'
    if not settings.WHATSAPP_GATEWAY_TOKEN:
        logger.error('WhatsApp is enabled but WHATSAPP_GATEWAY_TOKEN is not configured.')
        return 'not_configured'

    try:
        recipient = normalize_whatsapp_phone(raw_phone)
    except ValueError:
        logger.exception('Could not normalize WhatsApp recipient for booking %s.', booking_reference)
        return 'failed'

    payload = json.dumps({'to': recipient, 'message': message}).encode('utf-8')
    try:
        request = Request(
            f'{settings.WHATSAPP_GATEWAY_URL}/send',
            data=payload,
            headers={
                'Authorization': f'Bearer {settings.WHATSAPP_GATEWAY_TOKEN}',
                'Content-Type': 'application/json',
            },
            method='POST',
        )
        with urlopen(request, timeout=settings.WHATSAPP_REQUEST_TIMEOUT) as response:
            result = json.loads(response.read().decode('utf-8'))
            if (
                response.status != 200
                or not isinstance(result, dict)
                or result.get('status') != 'sent'
            ):
                logger.error('WhatsApp gateway returned an unexpected response for booking %s.', booking_reference)
                return 'failed'
    except HTTPError as error:
        logger.error(
            'WhatsApp gateway returned HTTP %s for booking %s.',
            error.code,
            booking_reference,
        )
        return 'failed'
    except (URLError, TimeoutError, OSError) as error:
        logger.error(
            'WhatsApp gateway request failed for booking %s (%s).',
            booking_reference,
            type(error).__name__,
        )
        return 'failed'
    except (ValueError, UnicodeDecodeError):
        logger.error('WhatsApp gateway URL or response is invalid for booking %s.', booking_reference)
        return 'failed'

    logger.info('WhatsApp message submitted to gateway for booking %s.', booking_reference)
    return 'sent'
