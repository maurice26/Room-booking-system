import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from .models import Booking, BookingApprover, Room
from .views import _send_booking_decision_whatsapp, _send_booking_request_whatsapp
from .whatsapp import normalize_whatsapp_phone, send_whatsapp_message


class WhatsAppGatewayClientTests(SimpleTestCase):
    def test_normalizes_local_and_international_phone_numbers(self):
        self.assertEqual(normalize_whatsapp_phone('+254 712 345 678'), '254712345678')
        self.assertEqual(normalize_whatsapp_phone('0712-345-678'), '254712345678')

    def test_rejects_phone_numbers_that_are_not_in_e164_length_range(self):
        with self.assertRaises(ValueError):
            normalize_whatsapp_phone('1234')

    @override_settings(
        WHATSAPP_ENABLED=False,
        WHATSAPP_GATEWAY_TOKEN='',
    )
    @patch('rooms.whatsapp.urlopen')
    def test_disabled_gateway_reports_not_sent_without_network_request(self, open_url):
        status = send_whatsapp_message('+254 712 345 678', 'Test message', 'booking-1')

        self.assertEqual(status, 'disabled')
        open_url.assert_not_called()

    @override_settings(
        WHATSAPP_ENABLED=True,
        WHATSAPP_GATEWAY_URL='http://127.0.0.1:3010',
        WHATSAPP_GATEWAY_TOKEN='test-shared-token',
        WHATSAPP_REQUEST_TIMEOUT=3,
    )
    @patch('rooms.whatsapp.urlopen')
    def test_posts_normalized_number_and_message_to_authenticated_gateway(self, open_url):
        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"status":"sent","messageId":"test-id"}'

        open_url.return_value = FakeResponse()
        status = send_whatsapp_message('+254 712 345 678', 'Booking confirmed', 'booking-1')

        request = open_url.call_args.args[0]
        self.assertEqual(status, 'sent')
        self.assertEqual(request.full_url, 'http://127.0.0.1:3010/send')
        self.assertEqual(request.get_header('Authorization'), 'Bearer test-shared-token')
        self.assertEqual(
            json.loads(request.data),
            {'to': '254712345678', 'message': 'Booking confirmed'},
        )
        self.assertEqual(open_url.call_args.kwargs['timeout'], 3)

    @override_settings(
        WHATSAPP_ENABLED=True,
        WHATSAPP_GATEWAY_TOKEN='',
    )
    @patch('rooms.whatsapp.urlopen')
    def test_enabled_gateway_without_shared_token_is_explicitly_unconfigured(self, open_url):
        status = send_whatsapp_message('+254 712 345 678', 'Test message', 'booking-1')

        self.assertEqual(status, 'not_configured')
        open_url.assert_not_called()


class BookingWhatsAppNotificationTests(TestCase):
    def setUp(self):
        self.room = Room.objects.create(name='WhatsApp room', code='WA1')
        self.booking = Booking.objects.create(
            room=self.room,
            booked_by_name='Test Booker',
            booked_by_email='booker@example.com',
            booked_by_phone='+254 712 345 678',
            booked_by_whatsapp_opt_in=True,
            purpose='Team meeting',
            start_time=timezone.now() + timedelta(days=1),
            end_time=timezone.now() + timedelta(days=1, minutes=30),
        )

    @patch('rooms.views.send_whatsapp_message', return_value='sent')
    def test_new_request_notifies_opted_in_booker_and_assigned_approver(self, send_message):
        reviewer = get_user_model().objects.create_user(
            username='whatsapp-reviewer',
            email='reviewer@example.com',
            password='StrongReviewerPass!731',
        )
        BookingApprover.objects.create(
            user=reviewer,
            all_rooms=True,
            whatsapp_phone='+254 722 123 456',
            whatsapp_opt_in=True,
        )

        results = _send_booking_request_whatsapp(self.booking)

        self.assertEqual(results[0], ('booker', 'sent'))
        self.assertEqual(results[1][0].split(':', 1)[0], 'approver')
        self.assertEqual(results[1][1], 'sent')
        self.assertEqual(send_message.call_count, 2)
        self.assertIn('waiting for approval', send_message.call_args_list[0].args[1])
        self.assertIn('Review requests:', send_message.call_args_list[1].args[1])
        self.assertIn('booker@example.com', send_message.call_args_list[1].args[1])

    @patch('rooms.views.send_whatsapp_message', return_value='sent')
    def test_decision_message_includes_rejection_reason_only_for_opted_in_booker(self, send_message):
        self.booking.status = 'rejected'
        self.booking.rejection_reason = 'The room is unavailable for that time.'
        self.booking.save(update_fields=['status', 'rejection_reason'])

        status = _send_booking_decision_whatsapp(self.booking)

        self.assertEqual(status, 'sent')
        self.assertIn('Unfortunately', send_message.call_args.args[1])
        self.assertIn('The room is unavailable for that time.', send_message.call_args.args[1])

    @patch('rooms.views.send_whatsapp_message')
    def test_requester_is_not_messaged_without_explicit_opt_in(self, send_message):
        self.booking.booked_by_whatsapp_opt_in = False
        self.booking.save(update_fields=['booked_by_whatsapp_opt_in'])

        results = _send_booking_request_whatsapp(self.booking)
        decision_status = _send_booking_decision_whatsapp(self.booking)

        self.assertEqual(results, [])
        self.assertEqual(decision_status, 'skipped')
        send_message.assert_not_called()
