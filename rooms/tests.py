from datetime import datetime, time, timedelta
from tempfile import TemporaryDirectory
from uuid import uuid4
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.conf import settings
from django.core.cache import cache
from django.core import mail
from django.core.management import call_command
from django.contrib.staticfiles import finders
from django.db import IntegrityError, OperationalError, transaction
from django.template.exceptions import TemplateDoesNotExist
from django.utils.html import strip_tags
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .admin import BookingAdmin, booking_admin_site
from .forms import BookingForm
from .models import Attendance, Booking, BookingApprover, Room


class BookingFormTests(SimpleTestCase):
    def setUp(self):
        self.booking_date = (timezone.localdate() + timedelta(days=1)).isoformat()
        self.data = {
            'booked_by_name': 'Test Booker',
            'booked_by_email': 'booker@example.com',
            'purpose': '',
            'date': self.booking_date,
            'start': '09:00',
            'end': '10:00',
            'slot_start': '07:00',
            'slot_end': '19:00',
        }

    def test_accepts_booking_inside_working_hours_and_slot(self):
        form = BookingForm(self.data)

        self.assertTrue(form.is_valid(), form.errors)

    def test_booking_phone_is_optional_but_validated_when_provided(self):
        valid_form = BookingForm({**self.data, 'booked_by_phone': '+254 712 345 678'})
        invalid_form = BookingForm({**self.data, 'booked_by_phone': 'not-a-phone'})
        missing_consent_phone = BookingForm({
            **self.data,
            'booked_by_whatsapp_opt_in': 'on',
        })

        self.assertTrue(valid_form.is_valid(), valid_form.errors)
        self.assertFalse(invalid_form.is_valid())
        self.assertIn('booked_by_phone', invalid_form.errors)
        self.assertFalse(missing_consent_phone.is_valid())
        self.assertIn('booked_by_phone', missing_consent_phone.errors)

    def test_accepts_manual_12_hour_time_entry(self):
        form = BookingForm({**self.data, 'start': '2:30 PM', 'end': '3:30 PM'})

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['start'], time(14, 30))
        self.assertEqual(form.cleaned_data['end'], time(15, 30))

    def test_booking_time_fields_use_text_with_cross_browser_selectors(self):
        form = BookingForm(self.data)

        start_widget = str(form['start'])
        end_widget = str(form['end'])
        self.assertIn('type="text"', start_widget)
        self.assertIn('type="text"', end_widget)
        self.assertIn('placeholder="e.g. 9:30 AM"', start_widget)
        self.assertIn('aria-expanded="false"', start_widget)
        self.assertIn('aria-controls="start-time-picker"', start_widget)
        self.assertIn('class="form-control booking-time-input"', start_widget)
        self.assertIn('readonly', start_widget)
        self.assertIn('readonly', end_widget)

    def test_accepts_24_hour_time_from_selector_controls(self):
        form = BookingForm({**self.data, 'start': '09:56', 'end': '10:01'})

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['start'], time(9, 56))
        self.assertEqual(form.cleaned_data['end'], time(10, 1))

    def test_rejects_booking_outside_working_hours(self):
        form = BookingForm({**self.data, 'start': '06:00', 'end': '06:30'})

        self.assertFalse(form.is_valid())
        self.assertIn('__all__', form.errors)

    def test_rejects_booking_outside_selected_slot(self):
        form = BookingForm({**self.data, 'start': '11:30', 'end': '12:30', 'slot_end': '12:00'})

        self.assertFalse(form.is_valid())
        self.assertIn('__all__', form.errors)


class SessionTimeoutTests(SimpleTestCase):
    def test_sessions_expire_after_30_minutes_of_inactivity(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, 30 * 60)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)

    def test_only_active_superusers_can_access_admin_site(self):
        request = RequestFactory().get('/admin/')
        request.user = get_user_model()(is_active=True, is_staff=True, is_superuser=False)
        self.assertFalse(booking_admin_site.has_permission(request))

        request.user = get_user_model()(is_active=True, is_staff=True, is_superuser=True)
        self.assertTrue(booking_admin_site.has_permission(request))


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    EMAIL_HOST='smtp.example.test',
    DEFAULT_FROM_EMAIL='rooms@example.test',
)
class BookingWorkflowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.room = Room(
            name='Test room',
            code='T' + uuid4().hex[:8],
            building='Education Centre',
            floor='Level 2',
        )
        Room.objects.bulk_create([self.room])
        self.booking_date = timezone.localdate() + timedelta(days=1)

    def booking_data(self, start='09:00', end='10:00'):
        return {
            'booked_by_name': 'Test Booker',
            'booked_by_email': 'booker@example.com',
            'booked_by_phone': '+254 712 345 678',
            'purpose': 'Test booking',
            'date': self.booking_date.isoformat(),
            'start': start,
            'end': end,
            'slot_start': '07:00',
            'slot_end': '19:00',
        }

    def test_booking_page_shows_time_panel_and_live_duration_preview(self):
        response = self.client.get(reverse('book_room', args=[self.room.pk]))

        self.assertContains(response, 'Choose your booking time')
        self.assertContains(response, 'Select a time using the hour, minute and AM/PM controls.')
        self.assertContains(response, 'type="text"')
        self.assertContains(response, 'data-time-part="hour"')
        self.assertContains(response, 'data-time-part="minute"')
        self.assertContains(response, 'data-time-part="period"')
        self.assertContains(response, "input.addEventListener('click', openPicker)")
        self.assertContains(response, 'booking-time-field.is-picker-open .booking-time-selects.is-ready')
        self.assertContains(response, 'booking-time-preview')
        self.assertContains(response, 'durationLabel')
        self.assertContains(response, 'typing is disabled.')
        self.assertContains(response, 'Bookings must be within working hours.')

    def test_booking_page_opens_with_selected_slot_query_parameters(self):
        response = self.client.get(
            reverse('book_room', args=[self.room.pk]),
            {
                'date': '2026-11-24',
                'slot_start': '09:56',
                'slot_end': '10:01',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="date"')
        self.assertContains(response, 'value="2026-11-24"')
        self.assertContains(response, 'name="start"')
        self.assertContains(response, 'value="09:56"')
        self.assertContains(response, 'name="end"')
        self.assertContains(response, 'value="10:01"')

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend')
    @patch('rooms.views.get_connection')
    def test_smtp_email_sends_use_short_timeout(self, get_connection):
        connection = get_connection.return_value
        email = type('Email', (), {
            'send': lambda self, fail_silently: 1,
        })()

        from .views import _send_email
        self.assertTrue(_send_email(email))

        get_connection.assert_called_once_with(fail_silently=True, timeout=3)
        connection.close.assert_called_once_with()

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend')
    @patch('rooms.views.get_connection')
    def test_smtp_timeout_does_not_raise_after_booking_is_saved(self, get_connection):
        connection = get_connection.return_value

        class TimedOutEmail:
            subject = 'Room booking request received'

            def send(self, fail_silently):
                raise TimeoutError('SMTP server did not respond')

        from .views import _send_email
        self.assertFalse(_send_email(TimedOutEmail()))
        connection.close.assert_called_once_with()

    def test_room_scan_shows_click_to_call_key_contact(self):
        Room.objects.filter(pk=self.room.pk).update(
            key_contact_name='Key Holder',
            key_contact_phone='+254 712-345-678',
        )

        response = self.client.get(reverse('room_scan', args=[self.room.pk]))

        self.assertContains(response, 'Key Holder')
        self.assertContains(response, 'href="tel:+254712345678"')

    def test_room_scan_shows_distinct_facility_icons(self):
        Room.objects.filter(pk=self.room.pk).update(
            has_tv=True,
            has_projector=True,
            has_whiteboard=True,
            has_wifi=True,
            other_resources='Flip chart',
        )

        response = self.client.get(reverse('room_scan', args=[self.room.pk]))

        for icon in ('bi-tv', 'bi-projector', 'bi-easel2', 'bi-wifi', 'bi-box-seam'):
            self.assertContains(response, icon)

    def test_room_scan_identifies_an_active_booking_as_in_use(self):
        now = timezone.now()
        Booking.objects.create(
            room=self.room,
            booked_by_name='Current user',
            purpose='Training session',
            start_time=now - timedelta(minutes=10),
            end_time=now + timedelta(minutes=30),
            status='confirmed',
        )

        response = self.client.get(reverse('room_scan', args=[self.room.pk]))

        self.assertContains(response, 'In use now')
        self.assertContains(response, 'Training session')

    def test_room_scan_shows_next_booking_time_and_purpose(self):
        start = timezone.now() + timedelta(days=1)
        Booking.objects.create(
            room=self.room,
            booked_by_name='Future booker',
            purpose='Staff training',
            start_time=start,
            end_time=start + timedelta(hours=1),
            status='confirmed',
        )

        response = self.client.get(reverse('room_scan', args=[self.room.pk]))

        self.assertContains(response, 'Next booking')
        self.assertContains(response, 'Future booker')
        self.assertContains(response, 'Staff training')
        expected_local_time = timezone.localtime(start).strftime('%I:%M %p').lstrip('0')
        self.assertContains(response, expected_local_time)

    def test_room_scan_hides_expired_bookings_and_starts_slots_in_future(self):
        local_today = timezone.localdate()
        fixed_now = timezone.make_aware(datetime.combine(local_today, time(12)))
        expired_start = fixed_now - timedelta(hours=1)
        Booking.objects.create(
            room=self.room,
            booked_by_name='Past booker',
            purpose='Expired booking purpose',
            start_time=expired_start,
            end_time=expired_start + timedelta(minutes=30),
        )

        with patch('rooms.views.timezone.now', return_value=fixed_now):
            response = self.client.get(reverse('room_scan', args=[self.room.pk]))

        self.assertNotContains(response, 'Expired booking purpose')
        self.assertContains(response, '12:00 PM')

    def test_room_scan_refreshes_automatically(self):
        response = self.client.get(reverse('room_scan', args=[self.room.pk]))

        self.assertContains(response, '60000')

    @override_settings(SITE_URL='http://127.0.0.1:8000')
    def test_qr_print_page_warns_when_url_is_localhost(self):
        response = self.client.get(reverse('room_qr_print', args=[self.room.pk]))

        self.assertContains(response, 'only works on this computer')
        self.assertContains(response, 'http://127.0.0.1:8000')

    @override_settings(SITE_URL='http://192.168.2.22:8082')
    def test_qr_print_page_uses_app_qr_image_without_showing_destination_url(self):
        response = self.client.get(reverse('room_qr_print', args=[self.room.pk]))

        self.assertContains(response, f'src="{reverse("room_qr_image", args=[self.room.pk])}"')
        self.assertNotContains(response, f'http://192.168.2.22:8082/r/{self.room.pk}/')
        self.assertNotContains(response, 'Scan for room availability')

    @override_settings(SITE_URL='http://192.168.2.22:8082', DEBUG=False)
    def test_qr_image_endpoint_returns_png_for_configured_room_url(self):
        response = self.client.get(reverse('room_qr_image', args=[self.room.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertTrue(response.content.startswith(b'\x89PNG\r\n\x1a\n'))

    def test_new_rooms_automatically_receive_a_qr_image(self):
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                room = Room.objects.create(
                    name='QR signal room',
                    code='Q' + uuid4().hex[:8],
                )

                self.assertTrue(room.qr_code)
                self.assertTrue(room.qr_code.storage.exists(room.qr_code.name))

    def test_rejects_slot_that_is_no_longer_free(self):
        start = timezone.make_aware(datetime.combine(self.booking_date, time(9)))
        Booking.objects.create(
            room=self.room,
            booked_by_name='Existing booking',
            start_time=start,
            end_time=start + timedelta(hours=1),
        )

        response = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            self.booking_data(start='09:30', end='10:30'),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'That time slot is no longer available')
        self.assertEqual(Booking.objects.filter(room=self.room).count(), 1)

    @patch('rooms.views.Booking.save', side_effect=OperationalError('database is locked'))
    def test_booking_database_lock_returns_retry_message_instead_of_server_error(self, save):
        response = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            self.booking_data(),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Please wait a moment and submit again.')
        self.assertEqual(Booking.objects.count(), 0)

    def test_database_rejects_overlapping_pending_requests(self):
        start = timezone.make_aware(datetime.combine(self.booking_date, time(9)))
        Booking.objects.create(
            room=self.room,
            booked_by_name='First booker',
            start_time=start,
            end_time=start + timedelta(hours=1),
            status='pending',
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Booking.objects.create(
                    room=self.room,
                    booked_by_name='Overlapping booker',
                    start_time=start + timedelta(minutes=30),
                    end_time=start + timedelta(hours=2),
                    status='pending',
                )

    def test_booking_can_be_cancelled_with_confirmation_token(self):
        response = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            self.booking_data(),
        )

        self.assertEqual(response.status_code, 302)
        booking = Booking.objects.get(room=self.room)
        confirmation_url = reverse('booking_confirmation', args=[booking.cancellation_token])
        self.assertEqual(response.url, confirmation_url)
        csrf_client = self.client_class(enforce_csrf_checks=True)
        self.assertContains(csrf_client.get(confirmation_url), 'Cancel my booking')
        self.assertEqual(csrf_client.post(confirmation_url).status_code, 403)

        csrf_token = csrf_client.cookies['csrftoken'].value
        response = csrf_client.post(confirmation_url, {'csrfmiddlewaretoken': csrf_token})
        booking.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(booking.status, 'cancelled')

    def test_booking_sends_confirmation_email_with_booking_hours(self):
        reviewer = get_user_model().objects.create_user(
            username='email-reviewer',
            password='test-password',
            email='reviewer@example.com',
        )
        BookingApprover.objects.create(user=reviewer, all_rooms=True)
        admin_user = get_user_model().objects.create_superuser(
            username='email-admin',
            password='test-password',
            email='admin@example.com',
        )
        BookingApprover.objects.create(user=admin_user, all_rooms=True)

        response = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            self.booking_data(),
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 2)
        message = mail.outbox[0]
        self.assertEqual(message.to, ['booker@example.com'])
        self.assertIn('Thank you for requesting Test room', message.body)
        self.assertIn('waiting for approver approval', message.body)
        self.assertIn('Location: Education Centre, Level 2', message.body)
        self.assertIn('Date:', message.body)
        self.assertIn('Time:', message.body)
        self.assertIn('Purpose: Test booking', message.body)
        self.assertIn('Room bookings are strictly available between 7:00 AM and 7:00 PM', message.body)
        self.assertIn('/booking/', message.body)
        self.assertEqual(len(message.alternatives), 1)
        html_message = message.alternatives[0][0]
        visible_html_text = ' '.join(strip_tags(html_message).split())
        self.assertIn('Room information', visible_html_text)
        self.assertIn('View or cancel your request', visible_html_text)
        self.assertIn('Location: Education Centre, Level 2', visible_html_text)
        self.assertIn('waiting for approver approval', visible_html_text)
        self.assertRegex(html_message, r'href="https?://[^"]+/r/')
        self.assertRegex(html_message, r'href="https?://[^"]+/booking/')
        self.assertNotRegex(visible_html_text, r'https?://')
        self.assertIn('cid:aic-kijabe-logo', html_message)
        self.assertTrue(any(
            getattr(attachment, 'get', lambda key: None)('Content-ID') == '<aic-kijabe-logo>'
            for attachment in message.attachments
            if not isinstance(attachment, tuple)
        ))
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].to, ['reviewer@example.com'])
        self.assertIn('Approval required: Test room', mail.outbox[1].subject)
        self.assertIn('Booked by: Test Booker <booker@example.com>', mail.outbox[1].body)
        self.assertIn('WhatsApp phone: +254 712 345 678', mail.outbox[1].body)
        self.assertIn('Location: Education Centre, Level 2', mail.outbox[1].body)
        self.assertIn('Purpose: Test booking', mail.outbox[1].body)
        self.assertIn(reverse('review_booking_action', args=[Booking.objects.get(room=self.room).pk, 'approve']), mail.outbox[1].body)
        self.assertIn(reverse('review_booking_action', args=[Booking.objects.get(room=self.room).pk, 'reject']), mail.outbox[1].body)
        approver_html = mail.outbox[1].alternatives[0][0]
        self.assertIn('Approve request', approver_html)
        self.assertIn('Reject request', approver_html)
        self.assertNotIn('admin@example.com', [
            recipient for message in mail.outbox for recipient in message.to
        ])

    def test_booking_confirmation_says_it_is_waiting_for_approver(self):
        response = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            self.booking_data(),
        )

        confirmation = self.client.get(response.url)

        self.assertContains(confirmation, 'Waiting for approver')
        self.assertContains(confirmation, 'Booked by')
        self.assertContains(confirmation, 'Test Booker')
        self.assertContains(confirmation, 'Test booking')

    def test_approver_email_uses_room_name_when_location_is_empty(self):
        Room.objects.filter(pk=self.room.pk).update(building='', floor='')
        reviewer = get_user_model().objects.create_user(
            username='no-location-reviewer',
            password='test-password',
            email='reviewer@example.com',
        )
        BookingApprover.objects.create(user=reviewer, all_rooms=True)

        self.client.post(reverse('book_room', args=[self.room.pk]), self.booking_data())

        approver_email = mail.outbox[1]
        self.assertIn('Location: Test room', approver_email.body)
        self.assertIn('Test room', approver_email.alternatives[0][0])

    def test_approver_action_link_requires_assignment_and_does_not_decide_on_get(self):
        booking = Booking.objects.create(
            room=self.room,
            booked_by_name='Test Booker',
            booked_by_email='booker@example.com',
            purpose='Test booking',
            start_time=timezone.now() + timedelta(days=1),
            end_time=timezone.now() + timedelta(days=1, minutes=30),
        )
        action_url = reverse('review_booking_action', args=[booking.pk, 'approve'])
        unassigned = get_user_model().objects.create_user(
            username='unassigned', password='test-password',
        )
        self.client.force_login(unassigned)
        self.assertEqual(self.client.get(action_url).status_code, 403)

        reviewer = get_user_model().objects.create_user(
            username='assigned-reviewer', password='test-password',
        )
        BookingApprover.objects.create(user=reviewer, all_rooms=True)
        self.client.force_login(reviewer)
        response = self.client.get(action_url)

        booking.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Confirm approve')
        self.assertContains(response, 'Test booking')
        self.assertEqual(booking.status, 'pending')

    def test_booking_requests_start_pending_and_occupy_the_slot(self):
        response = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            self.booking_data(),
        )

        self.assertEqual(response.status_code, 302)
        booking = Booking.objects.get(room=self.room)
        self.assertEqual(booking.status, 'pending')
        overlapping = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            self.booking_data(start='09:30', end='10:30'),
        )
        self.assertEqual(overlapping.status_code, 200)
        self.assertContains(overlapping, 'That time slot is no longer available')
        self.assertEqual(Booking.objects.filter(room=self.room).count(), 1)

    @patch('rooms.views._send_booking_request_notifications', side_effect=RuntimeError('Notification service failed'))
    def test_booking_survives_unexpected_notification_failure(self, send_notifications):
        response = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            self.booking_data(),
            follow=True,
        )

        booking = Booking.objects.get(room=self.room)
        self.assertEqual(booking.status, 'pending')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Waiting for approver')
        self.assertContains(response, 'Booking request submitted and waiting for approver approval.')
        self.assertContains(response, 'Your booking is saved, but email notification failed.')
        send_notifications.assert_called_once()

    def test_repeated_submission_of_same_booking_explains_that_request_is_pending(self):
        data = self.booking_data()
        first_response = self.client.post(reverse('book_room', args=[self.room.pk]), data)
        self.assertEqual(first_response.status_code, 302)

        repeated_response = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            data,
            follow=True,
        )
        self.assertEqual(repeated_response.status_code, 200)
        self.assertContains(repeated_response, 'Waiting for approver')
        self.assertContains(repeated_response, 'This booking was already submitted.')
        self.assertEqual(Booking.objects.filter(room=self.room).count(), 1)

    def test_missing_approver_email_template_does_not_break_saved_booking(self):
        from django.template.loader import render_to_string as django_render_to_string

        def render_email(template_name, context):
            if template_name == 'rooms/emails/booking_approver_notification.html':
                raise TemplateDoesNotExist(template_name)
            return django_render_to_string(template_name, context)

        with patch('rooms.views.render_to_string', side_effect=render_email):
            response = self.client.post(
                reverse('book_room', args=[self.room.pk]),
                self.booking_data(),
            )

        self.assertEqual(response.status_code, 302)
        booking = Booking.objects.get(room=self.room)
        self.assertEqual(booking.status, 'pending')

    def test_staff_can_approve_pending_booking_and_requester_is_emailed(self):
        reviewer = get_user_model().objects.create_user(
            username='reviewer', password='test-password',
            email='reviewer@example.com',
        )
        BookingApprover.objects.create(user=reviewer, all_rooms=True)
        booking_response = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            self.booking_data(),
        )
        self.assertEqual(booking_response.status_code, 302)
        booking = Booking.objects.get(room=self.room)
        self.client.force_login(reviewer)

        response = self.client.post(reverse(
            'decide_booking',
            args=[booking.pk, 'approve'],
        ))

        booking.refresh_from_db()
        self.assertRedirects(response, reverse('booking_approvals'))
        self.assertEqual(booking.status, 'confirmed')
        self.assertEqual(len(mail.outbox), 3)
        self.assertIn('approved', mail.outbox[2].subject)
        decision_email = mail.outbox[2]
        self.assertIn('has been approved', decision_email.body)
        self.assertIn('Location: Education Centre, Level 2', decision_email.body)
        self.assertIn('Purpose: Test booking', decision_email.body)
        self.assertIn('Date:', decision_email.body)
        self.assertIn('Time:', decision_email.body)
        self.assertEqual(len(decision_email.alternatives), 1)
        decision_html = ' '.join(strip_tags(decision_email.alternatives[0][0]).split())
        self.assertIn('Booking request approved', decision_html)
        self.assertIn('Location: Education Centre, Level 2', decision_html)
        self.assertIn('Your booking request has been approved.', decision_html)
        self.assertIn('accepted', decision_html)
        self.assertIn('Thank you for booking the room', decision_html)

    def test_staff_can_reject_pending_booking(self):
        reviewer = get_user_model().objects.create_user(
            username='reject-reviewer',
            password='test-password',
            email='reject-reviewer@example.com',
        )
        BookingApprover.objects.create(user=reviewer, all_rooms=True)
        self.client.force_login(reviewer)
        booking_response = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            self.booking_data(),
        )
        self.assertEqual(booking_response.status_code, 302)
        booking = Booking.objects.get(room=self.room)
        no_reason_response = self.client.post(reverse(
            'decide_booking',
            args=[booking.pk, 'reject'],
        ))
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'pending')
        self.assertRedirects(no_reason_response, reverse(
            'review_booking_action', args=[booking.pk, 'reject'],
        ))

        response = self.client.post(
            reverse('decide_booking', args=[booking.pk, 'reject']),
            {'rejection_reason': 'The room is unavailable for the requested event type.'},
        )

        booking.refresh_from_db()
        self.assertRedirects(response, reverse('booking_approvals'))
        self.assertEqual(booking.status, 'rejected')
        self.assertEqual(
            booking.rejection_reason,
            'The room is unavailable for the requested event type.',
        )
        rejection_email = mail.outbox[-1]
        self.assertIn('has been rejected', rejection_email.body)
        self.assertIn('Unfortunately', rejection_email.body)
        self.assertIn('The room is unavailable for the requested event type.', rejection_email.body)
        self.assertIn('Location: Education Centre, Level 2', rejection_email.body)
        self.assertIn('Purpose: Test booking', rejection_email.body)
        rejection_html = ' '.join(strip_tags(rejection_email.alternatives[0][0]).split())
        self.assertIn('Hello Test Booker', rejection_html)
        self.assertIn('Unfortunately', rejection_html)
        self.assertIn('The room is unavailable for the requested event type.', rejection_html)

    def test_expire_pending_bookings_command_marks_past_requests_expired(self):
        booking = Booking.objects.create(
            room=self.room,
            booked_by_name='Expired Booker',
            booked_by_email='booker@example.com',
            purpose='Past meeting',
            start_time=timezone.now() - timedelta(hours=2),
            end_time=timezone.now() - timedelta(hours=1),
            status='pending',
        )

        call_command('expire_pending_bookings')

        booking.refresh_from_db()
        self.assertEqual(booking.status, 'expired')
        self.assertIn('expired', mail.outbox[-1].subject)
        self.assertIn('Past meeting', mail.outbox[-1].body)

    def test_approval_dashboard_expires_past_pending_requests(self):
        booking = Booking.objects.create(
            room=self.room,
            booked_by_name='Expired Booker',
            booked_by_email='booker@example.com',
            start_time=timezone.now() - timedelta(hours=2),
            end_time=timezone.now() - timedelta(hours=1),
            status='pending',
        )
        reviewer = get_user_model().objects.create_user(
            username='reviewer', password='test-password',
        )
        BookingApprover.objects.create(user=reviewer, all_rooms=True)
        self.client.force_login(reviewer)

        response = self.client.get(reverse('booking_approvals'))

        booking.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(booking.status, 'expired')
        self.assertEqual(list(response.context['pending_bookings']), [])
        self.assertContains(response, 'Expired')

    def test_reviewer_cannot_approve_a_request_after_its_end_time(self):
        booking = Booking.objects.create(
            room=self.room,
            booked_by_name='Expired Booker',
            booked_by_email='booker@example.com',
            start_time=timezone.now() - timedelta(hours=2),
            end_time=timezone.now() - timedelta(hours=1),
            status='pending',
        )
        reviewer = get_user_model().objects.create_user(
            username='reviewer', password='test-password',
        )
        BookingApprover.objects.create(user=reviewer, all_rooms=True)
        self.client.force_login(reviewer)

        response = self.client.post(reverse(
            'decide_booking',
            args=[booking.pk, 'approve'],
        ))

        booking.refresh_from_db()
        self.assertRedirects(response, reverse('booking_approvals'))
        self.assertEqual(booking.status, 'expired')

    def test_unassigned_user_cannot_view_approval_dashboard(self):
        ordinary_user = get_user_model().objects.create_user(
            username='ordinary', password='test-password',
        )
        self.client.force_login(ordinary_user)

        response = self.client.get(reverse('booking_approvals'))

        self.assertEqual(response.status_code, 403)

    def test_room_approver_only_sees_assigned_rooms(self):
        other_room = Room.objects.create(
            name='Other room',
            code='O' + uuid4().hex[:8],
        )
        start = timezone.now() + timedelta(days=1)
        assigned_booking = Booking.objects.create(
            room=self.room,
            booked_by_name='Assigned requester',
            purpose='Assigned purpose',
            start_time=start,
            end_time=start + timedelta(hours=1),
            status='pending',
        )
        Booking.objects.create(
            room=other_room,
            booked_by_name='Unassigned requester',
            purpose='Private other room purpose',
            start_time=start + timedelta(hours=2),
            end_time=start + timedelta(hours=3),
            status='pending',
        )
        reviewer = get_user_model().objects.create_user(
            username='room-reviewer',
            password='test-password',
        )
        profile = BookingApprover.objects.create(user=reviewer)
        profile.rooms.add(self.room)
        self.client.force_login(reviewer)

        response = self.client.get(reverse('booking_approvals'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Assigned requester')
        self.assertNotContains(response, 'Unassigned requester')
        self.assertNotContains(response, 'Private other room purpose')

        decision_response = self.client.post(reverse(
            'decide_booking',
            args=[Booking.objects.get(room=other_room).pk, 'approve'],
        ))
        self.assertEqual(decision_response.status_code, 403)
        assigned_booking.refresh_from_db()
        self.assertEqual(assigned_booking.status, 'pending')

    def test_assigned_room_approver_is_emailed_for_matching_room_only(self):
        reviewer = get_user_model().objects.create_user(
            username='room-reviewer',
            password='test-password',
            email='room-reviewer@example.com',
        )
        profile = BookingApprover.objects.create(user=reviewer)
        profile.rooms.add(self.room)

        response = self.client.post(
            reverse('book_room', args=[self.room.pk]),
            self.booking_data(),
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('room-reviewer@example.com', [recipient for message in mail.outbox for recipient in message.to])

    def test_staff_approval_dashboard_displays_request_details(self):
        start = timezone.now() + timedelta(days=1)
        Booking.objects.create(
            room=self.room,
            booked_by_name='Review this requester',
            booked_by_email='requester@example.com',
            purpose='Planning meeting',
            start_time=start,
            end_time=start + timedelta(hours=1),
            status='pending',
        )
        reviewer = get_user_model().objects.create_user(
            username='reviewer', password='test-password', is_staff=True,
        )
        BookingApprover.objects.create(user=reviewer, all_rooms=True)
        self.client.force_login(reviewer)

        response = self.client.get(reverse('booking_approvals'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Review this requester')
        self.assertContains(response, 'requester@example.com')
        self.assertContains(response, 'Planning meeting')
        self.assertContains(response, 'Approve request')
        self.assertContains(response, 'Reject request')

    def test_pending_requests_are_not_shown_as_public_confirmed_bookings(self):
        start = timezone.now() + timedelta(days=1)
        Booking.objects.create(
            room=self.room,
            booked_by_name='Private pending requester',
            purpose='Private pending purpose',
            start_time=start,
            end_time=start + timedelta(hours=1),
            status='pending',
        )

        response = self.client.get(reverse('room_scan', args=[self.room.pk]), {
            'date': start.date().isoformat(),
        })

        self.assertContains(response, 'Awaiting approval')
        self.assertNotContains(response, 'Private pending requester')
        self.assertNotContains(response, 'Private pending purpose')
        self.assertNotContains(response, 'Next booking')

    def test_current_pending_request_is_not_shown_as_available_or_in_use(self):
        now = timezone.now()
        Booking.objects.create(
            room=self.room,
            booked_by_name='Private current requester',
            purpose='Private current purpose',
            start_time=now - timedelta(minutes=5),
            end_time=now + timedelta(minutes=30),
            status='pending',
        )

        response = self.client.get(reverse('room_scan', args=[self.room.pk]))

        self.assertEqual(response.context['current_pending_booking'].status, 'pending')
        self.assertContains(response, 'Awaiting approval')
        self.assertNotContains(response, '<span class="scan-status">Available now</span>', html=True)
        self.assertNotContains(response, '<span class="scan-status">In use now</span>', html=True)
        self.assertNotContains(response, 'Private current requester')

    def test_public_directory_marks_room_with_current_pending_request(self):
        now = timezone.now()
        Booking.objects.create(
            room=self.room,
            booked_by_name='Private current requester',
            start_time=now - timedelta(minutes=5),
            end_time=now + timedelta(minutes=30),
            status='pending',
        )

        response = self.client.get(reverse('public_room_list'))

        self.assertContains(response, 'Awaiting approval')
        self.assertNotContains(response, 'Private current requester')

    def test_admin_can_cancel_selected_bookings(self):
        booking = Booking.objects.create(
            room=self.room,
            booked_by_name='Test Booker',
            booked_by_email='booker@example.com',
            purpose='Test booking',
            start_time=timezone.now() + timedelta(days=1),
            end_time=timezone.now() + timedelta(days=1, hours=1),
            status='confirmed',
        )
        request = RequestFactory().post('/admin/rooms/booking/')
        booking_admin = BookingAdmin(Booking, admin.site)
        booking_admin.message_user = lambda *args, **kwargs: None

        booking_admin.cancel_selected_bookings(
            request,
            Booking.objects.filter(pk=booking.pk),
        )

        booking.refresh_from_db()
        self.assertEqual(booking.status, 'cancelled')
        self.assertIn('cancelled', mail.outbox[-1].subject)
        self.assertIn('Location: Education Centre, Level 2', mail.outbox[-1].body)

    def test_admin_can_reject_pending_requests_and_email_requester(self):
        booking = Booking.objects.create(
            room=self.room,
            booked_by_name='Pending Booker',
            booked_by_email='pending@example.com',
            purpose='Planning',
            start_time=timezone.now() + timedelta(days=1),
            end_time=timezone.now() + timedelta(days=1, hours=1),
            status='pending',
        )
        request = RequestFactory().post('/admin/rooms/booking/')
        booking_admin = BookingAdmin(Booking, admin.site)
        booking_admin.message_user = lambda *args, **kwargs: None

        booking_admin.reject_selected_requests(
            request,
            Booking.objects.filter(pk=booking.pk),
        )

        booking.refresh_from_db()
        self.assertEqual(booking.status, 'rejected')
        self.assertEqual(mail.outbox[-1].to, ['pending@example.com'])
        self.assertIn('rejected', mail.outbox[-1].subject)
        self.assertIn('Purpose: Planning', mail.outbox[-1].body)
        self.assertIn('No specific reason was provided.', mail.outbox[-1].body)

    def test_admin_booking_actions_include_reject_and_cancel(self):
        booking_admin = BookingAdmin(Booking, admin.site)

        self.assertIn('reject_selected_requests', booking_admin.actions)
        self.assertIn('cancel_selected_bookings', booking_admin.actions)

    def test_admin_booking_list_includes_booker_email_and_purpose(self):
        booking_admin = BookingAdmin(Booking, admin.site)

        self.assertIn('room', booking_admin.list_display)
        self.assertIn('booked_by_name', booking_admin.list_display)
        self.assertIn('booked_by_email', booking_admin.list_display)
        self.assertIn('purpose', booking_admin.list_display)
        self.assertIn('start_time', booking_admin.list_display)
        self.assertIn('end_time', booking_admin.list_display)

    def test_booking_approver_model_is_registered_in_superuser_admin(self):
        self.assertIn(BookingApprover, booking_admin_site._registry)


class RoomDirectoryTests(TestCase):
    def setUp(self):
        self.room = Room.objects.create(
            name='Seminar Room',
            code='S' + uuid4().hex[:8],
            building='Education Centre',
            capacity=24,
            has_projector=True,
        )
        Room.objects.create(
            name='Small Office',
            code='O' + uuid4().hex[:8],
            capacity=3,
        )
        user = get_user_model().objects.create_user(username='staff', password='test-password')
        self.client.force_login(user)

    def test_public_home_is_accessible_without_login(self):
        self.client.logout()
        response = self.client.get(reverse('home'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Welcome to Room Booking')
        self.assertContains(response, reverse('public_room_list'))
        self.assertContains(response, 'rooms/images/kijabe-logo.png')
        self.assertContains(response, 'rooms/images/aic-kijabe-favicon.png')

    def test_public_room_directory_is_accessible_without_login(self):
        self.client.logout()
        response = self.client.get(reverse('public_room_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Seminar Room')

    def test_staff_login_uses_hospital_logo_favicon(self):
        self.client.logout()
        response = self.client.get(reverse('login'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'rooms/images/aic-kijabe-favicon.png')

    def test_admin_pages_use_hospital_logo_favicon(self):
        superuser = get_user_model().objects.create_superuser(
            username='admin',
            email='admin@example.com',
            password='test-password',
        )
        self.client.force_login(superuser)

        response = self.client.get(reverse('admin:index'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'rooms/images/aic-kijabe-favicon.png')

    def test_hospital_favicon_asset_is_available_to_staticfiles(self):
        self.assertIsNotNone(finders.find('rooms/images/aic-kijabe-favicon.png'))

    def test_staff_login_has_a_separate_route(self):
        self.client.logout()
        response = self.client.get(reverse('login'))

        self.assertEqual(response.status_code, 200)

    def test_search_filters_by_text_resource_and_capacity(self):
        response = self.client.get(reverse('room_list'), {
            'q': 'seminar',
            'resource': 'projector',
            'capacity': '20',
        })

        self.assertContains(response, 'Seminar Room')
        self.assertNotContains(response, 'Small Office')

    def test_occupied_rooms_remain_visible_in_search(self):
        now = timezone.now()
        Booking.objects.create(
            room=self.room,
            booked_by_name='Current user',
            start_time=now - timedelta(minutes=10),
            end_time=now + timedelta(minutes=30),
            status='confirmed',
        )

        response = self.client.get(reverse('room_list'), {'q': 'Seminar'})

        self.assertContains(response, 'Seminar Room')
        self.assertContains(response, 'In use')
        self.assertNotContains(response, 'Small Office')


class RateLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.room = Room(name='Rate limit room', code='L' + uuid4().hex[:8])
        Room.objects.bulk_create([self.room])

    def tearDown(self):
        cache.clear()

    def test_booking_post_limit_is_five_per_hour(self):
        url = reverse('book_room', args=[self.room.pk])

        for _ in range(5):
            self.assertEqual(self.client.post(url, {}).status_code, 200)

        self.assertEqual(self.client.post(url, {}).status_code, 302)

    def test_attendance_post_limit_is_ten_per_hour(self):
        now = timezone.now()
        booking = Booking.objects.create(
            room=self.room,
            booked_by_name='Test Booker',
            start_time=now - timedelta(minutes=5),
            end_time=now + timedelta(hours=1),
            status='confirmed',
        )
        url = reverse('mark_attendance', args=[self.room.pk])
        data = {'full_name': 'Test Attendee', 'email': ''}

        for _ in range(10):
            self.assertEqual(self.client.post(url, data).status_code, 302)

        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(Attendance.objects.filter(booking=booking).count(), 10)


class ManagementFrontendTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            username='management-admin',
            email='management-admin@example.com',
            password='StrongAdminPass!928',
        )

    def test_custom_admin_can_manage_records_and_assign_approver_roles(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('management_home')).status_code, 200)

        for resource in ('rooms', 'bookings', 'attendances', 'approvers', 'users'):
            self.assertEqual(self.client.get(reverse('manage_resource', args=[resource])).status_code, 200)

        response = self.client.post(reverse('manage_resource', args=['users']), {
            'action': 'save',
            'username': 'managed-reviewer',
            'email': 'managed-reviewer@example.com',
            'role': 'approver',
            'password': 'StrongReviewerPass!731',
            'is_active': 'on',
            'all_rooms': 'on',
            'whatsapp_phone': '+254 722 123 456',
        })
        self.assertRedirects(response, reverse('manage_resource', args=['users']))
        reviewer = get_user_model().objects.get(username='managed-reviewer')
        profile = reviewer.booking_approver
        self.assertTrue(profile.all_rooms)
        self.assertEqual(profile.whatsapp_phone, '+254 722 123 456')

        response = self.client.post(
            f"{reverse('manage_resource', args=['users'])}?edit={reviewer.pk}",
            {
                'action': 'save',
                'record_id': str(reviewer.pk),
                'username': reviewer.username,
                'email': reviewer.email,
                'role': 'user',
                'is_active': 'on',
            },
        )
        self.assertRedirects(response, reverse('manage_resource', args=['users']))
        reviewer.refresh_from_db()
        self.assertFalse(BookingApprover.objects.filter(user=reviewer).exists())

        response = self.client.post(reverse('manage_resource', args=['users']), {
            'action': 'delete',
            'record_id': str(reviewer.pk),
        })
        self.assertRedirects(response, reverse('manage_resource', args=['users']))
        self.assertFalse(get_user_model().objects.filter(pk=reviewer.pk).exists())

    def test_custom_admin_rejects_non_superusers(self):
        user = get_user_model().objects.create_user(
            username='regular-user',
            password='StrongRegularPass!591',
        )
        self.client.force_login(user)

        self.assertEqual(self.client.get(reverse('management_home')).status_code, 403)
        self.assertEqual(self.client.get(reverse('manage_resource', args=['rooms'])).status_code, 403)

    def test_custom_admin_cannot_remove_its_own_administrator_role(self):
        self.client.force_login(self.admin)

        response = self.client.post(
            f"{reverse('manage_resource', args=['users'])}?edit={self.admin.pk}",
            {
                'action': 'save',
                'record_id': str(self.admin.pk),
                'username': self.admin.username,
                'email': self.admin.email,
                'role': 'user',
                'is_active': 'on',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'You cannot deactivate or remove your own administrator access.')
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_superuser)
