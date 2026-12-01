from datetime import datetime, time, timedelta
from email.mime.image import MIMEImage
import logging
from pathlib import Path
from smtplib import SMTPException
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.http import HttpResponse, HttpResponseForbidden
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.template.exceptions import TemplateDoesNotExist, TemplateSyntaxError
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from django_ratelimit.decorators import ratelimit

from .forms import (
    AttendanceForm,
    AttendanceManagementForm,
    BookingApproverManagementForm,
    BookingForm,
    BookingManagementForm,
    RoomManagementForm,
    UserManagementForm,
)
from .models import Attendance, Booking, BookingApprover, Room
from .utils import compute_free_windows, generate_qr_png, room_scan_url
from .whatsapp import send_whatsapp_message

logger = logging.getLogger(__name__)

SMTP_REQUEST_TIMEOUT_SECONDS = 3


def _send_booking_request_whatsapp(booking):
    start_time = timezone.localtime(booking.start_time)
    end_time = timezone.localtime(booking.end_time)
    room_url = room_scan_url(booking.room)
    booking_url = f"{settings.SITE_URL.rstrip('/')}{reverse('booking_confirmation', args=[booking.cancellation_token])}"
    date_text = start_time.strftime('%A, %d %B %Y')
    time_text = (
        f"{start_time.strftime('%I:%M %p').lstrip('0')}–"
        f"{end_time.strftime('%I:%M %p').lstrip('0')} ({settings.TIME_ZONE})"
    )
    results = []

    if booking.booked_by_whatsapp_opt_in and booking.booked_by_phone:
        requester_message = (
            f"Hello {booking.booked_by_name}, your room booking request has been received and is waiting for approval.\n\n"
            f"Room: {booking.room.name} ({booking.room.code})\n"
            f"Location: {booking.room.location}\n"
            f"Date: {date_text}\n"
            f"Time: {time_text}\n"
            f"Purpose: {booking.purpose or 'Not specified'}\n\n"
            f"Room information: {room_url}\n"
            f"View or cancel your request: {booking_url}"
        )
        results.append((
            'booker',
            send_whatsapp_message(booking.booked_by_phone, requester_message, booking.pk),
        ))

    approver_url = f"{settings.SITE_URL.rstrip('/')}{reverse('booking_approvals')}"
    approvers = BookingApprover.objects.filter(
        user__is_active=True,
        user__is_superuser=False,
        whatsapp_opt_in=True,
    ).exclude(whatsapp_phone='').filter(
        Q(all_rooms=True) | Q(rooms=booking.room),
    ).select_related('user').distinct()
    for approver in approvers:
        approver_message = (
            f"A room booking request needs your review.\n\n"
            f"Room: {booking.room.name} ({booking.room.code})\n"
            f"Location: {booking.room.location}\n"
            f"Booked by: {booking.booked_by_name}\n"
            f"Email: {booking.booked_by_email or 'Not provided'}\n"
            f"WhatsApp phone: {booking.booked_by_phone or 'Not provided'}\n"
            f"Date: {date_text}\n"
            f"Time: {time_text}\n"
            f"Purpose: {booking.purpose or 'Not specified'}\n\n"
            f"Review requests: {approver_url}"
        )
        results.append((
            f'approver:{approver.pk}',
            send_whatsapp_message(approver.whatsapp_phone, approver_message, booking.pk),
        ))
    return results


def _send_booking_decision_whatsapp(booking):
    if not booking.booked_by_whatsapp_opt_in or not booking.booked_by_phone:
        return 'skipped'
    decision = {
        'confirmed': 'approved',
        'rejected': 'rejected',
        'cancelled': 'cancelled',
        'expired': 'expired',
    }.get(booking.status)
    if decision is None:
        return 'skipped'

    start_time = timezone.localtime(booking.start_time)
    end_time = timezone.localtime(booking.end_time)
    if decision == 'approved':
        status_text = 'Thank you for booking the room. Your request has been accepted and your booking is confirmed.'
        next_steps = 'Please arrive at the scheduled time.'
    elif decision == 'rejected':
        reason = booking.rejection_reason or 'No specific reason was provided.'
        status_text = f"Unfortunately, your request has been rejected. Reason: {reason}"
        next_steps = 'You may submit a new request for another available time or room.'
    elif decision == 'cancelled':
        status_text = 'Your booking has been cancelled and no longer reserves the room.'
        next_steps = 'Submit a new request if you still need the room.'
    else:
        status_text = 'Your booking request expired because its requested time has passed.'
        next_steps = 'Submit a new request for a future available time.'

    message = (
        f"Hello {booking.booked_by_name}, {status_text}\n\n"
        f"Room: {booking.room.name} ({booking.room.code})\n"
        f"Location: {booking.room.location}\n"
        f"Date: {start_time:%A, %d %B %Y}\n"
        f"Time: {start_time.strftime('%I:%M %p').lstrip('0')}–"
        f"{end_time.strftime('%I:%M %p').lstrip('0')} ({settings.TIME_ZONE})\n"
        f"Purpose: {booking.purpose or 'Not specified'}\n\n"
        f"{next_steps}\n"
        f"Room information: {room_scan_url(booking.room)}\n"
        f"View booking details: {settings.SITE_URL.rstrip('/')}"
        f"{reverse('booking_confirmation', args=[booking.cancellation_token])}"
    )
    return send_whatsapp_message(booking.booked_by_phone, message, booking.pk)


def _send_email(email):
    connection_options = {}
    if settings.EMAIL_BACKEND.endswith('.smtp.EmailBackend'):
        connection_options['timeout'] = SMTP_REQUEST_TIMEOUT_SECONDS
    connection = get_connection(fail_silently=True, **connection_options)
    email.connection = connection
    try:
        try:
            return email.send(fail_silently=True) == 1
        except (OSError, SMTPException):
            logger.exception('Email delivery failed for message: %s', email.subject)
            return False
    finally:
        try:
            connection.close()
        except (OSError, SMTPException):
            logger.exception('Failed to close email connection for message: %s', email.subject)


def _send_booking_request_notifications(booking):
    if not booking.booked_by_email:
        return False, False
    if settings.EMAIL_BACKEND.endswith('smtp.EmailBackend') and not settings.EMAIL_HOST:
        return False, False

    start_time = timezone.localtime(booking.start_time)
    end_time = timezone.localtime(booking.end_time)
    booking_hours_start = time(hour=settings.BOOKING_DAY_START_HOUR).strftime('%I:%M %p').lstrip('0')
    booking_hours_end = time(hour=settings.BOOKING_DAY_END_HOUR).strftime('%I:%M %p').lstrip('0')
    room_location = booking.room.location
    confirmation_url = f"{settings.SITE_URL.rstrip('/')}{reverse('booking_confirmation', args=[booking.cancellation_token])}"
    room_url = room_scan_url(booking.room)
    message = (
        f"Hello {booking.booked_by_name},\n\n"
        f"Thank you for requesting {booking.room.name} ({booking.room.code}).\n"
        f"Your booking is waiting for approver approval. We will email you when a decision is made.\n\n"
        f"Location: {room_location}\n"
        f"Date: {start_time:%A, %d %B %Y}\n"
        f"Time: {start_time.strftime('%I:%M %p').lstrip('0')}–{end_time.strftime('%I:%M %p').lstrip('0')}\n"
        f"Purpose: {booking.purpose or 'Not specified'}\n\n"
        f"Room bookings are strictly available between {booking_hours_start} and {booking_hours_end} "
        f"({settings.TIME_ZONE}).\n\n"
        f"Room information: {room_url}\n"
        f"View or cancel your request: {confirmation_url}\n"
    )
    try:
        html_message = render_to_string('rooms/emails/booking_confirmation.html', {
            'booker_name': booking.booked_by_name,
            'room_name': booking.room.name,
            'room_code': booking.room.code,
            'room_location': room_location,
            'booking_date': start_time.strftime('%A, %d %B %Y'),
            'start_time': start_time.strftime('%I:%M %p').lstrip('0'),
            'end_time': end_time.strftime('%I:%M %p').lstrip('0'),
            'purpose': booking.purpose or 'Not specified',
            'booking_hours_start': booking_hours_start,
            'booking_hours_end': booking_hours_end,
            'time_zone': settings.TIME_ZONE,
            'room_url': room_url,
            'confirmation_url': confirmation_url,
            'pending_approval': True,
            'email_heading': 'Booking request received',
            'email_intro': 'Thank you for requesting',
            'status_message': 'Your booking is waiting for approver approval. We will email you when a decision is made.',
            'status_background': '#fff7e6',
            'status_color': '#805b10',
            'request_button_label': 'View or cancel your request',
        })
    except (TemplateDoesNotExist, TemplateSyntaxError):
        logger.exception('Could not render requester email for booking %s; sending plain text.', booking.pk)
        html_message = None
    email = EmailMultiAlternatives(
        subject=f"Room booking request received: {booking.room.name}",
        body=message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[booking.booked_by_email],
    )
    if html_message:
        email.attach_alternative(html_message, 'text/html')

    logo_path = Path(__file__).parent / 'static/rooms/images/kijabe-logo.png'
    if logo_path.is_file():
        logo = MIMEImage(logo_path.read_bytes(), _subtype='png')
        logo.add_header('Content-ID', '<aic-kijabe-logo>')
        logo.add_header('Content-Disposition', 'inline', filename='kijabe-logo.png')
        email.attach(logo)

    requester_notified = _send_email(email)
    approver_emails = set(
        BookingApprover.objects.filter(
            user__is_active=True,
            user__is_superuser=False,
        ).filter(
            Q(all_rooms=True) | Q(rooms=booking.room),
        ).exclude(user__email='').values_list('user__email', flat=True)
    )
    approver_emails.discard(booking.booked_by_email)
    if not approver_emails:
        logger.error('Booking %s is pending but no booking approver email is configured.', booking.pk)
        return requester_notified, False

    approve_url = f"{settings.SITE_URL.rstrip('/')}{reverse('review_booking_action', args=[booking.pk, 'approve'])}"
    reject_url = f"{settings.SITE_URL.rstrip('/')}{reverse('review_booking_action', args=[booking.pk, 'reject'])}"
    approver_message = (
        f"A room booking request needs your review.\n\n"
        f"Room: {booking.room.name} ({booking.room.code})\n"
        f"Location: {booking.room.location}\n"
        f"Booked by: {booking.booked_by_name} <{booking.booked_by_email}>\n"
        f"WhatsApp phone: {booking.booked_by_phone or 'Not provided'}\n"
        f"Date: {start_time:%A, %d %B %Y}\n"
        f"Time: {start_time.strftime('%I:%M %p').lstrip('0')}–{end_time.strftime('%I:%M %p').lstrip('0')}\n"
        f"Purpose: {booking.purpose or 'Not specified'}\n\n"
        f"Approve request: {approve_url}\n"
        f"Reject request: {reject_url}\n"
    )
    approver_email = EmailMultiAlternatives(
        subject=f"Approval required: {booking.room.name}",
        body=approver_message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=sorted(approver_emails),
    )
    try:
        approver_html = render_to_string(
            'rooms/emails/booking_approver_notification.html',
            {
                'booking': booking,
                'room_location': booking.room.location,
                'booker_phone': booking.booked_by_phone or 'Not provided',
                'booking_date': start_time.strftime('%A, %d %B %Y'),
                'start_time': start_time.strftime('%I:%M %p').lstrip('0'),
                'end_time': end_time.strftime('%I:%M %p').lstrip('0'),
                'approve_url': approve_url,
                'reject_url': reject_url,
            },
        )
    except (TemplateDoesNotExist, TemplateSyntaxError):
        logger.exception('Could not render approver email for booking %s; sending plain text.', booking.pk)
        approver_html = None
    if approver_html:
        approver_email.attach_alternative(approver_html, 'text/html')
    approver_notified = _send_email(approver_email)
    if not approver_notified:
        logger.error('Failed to notify approvers for pending booking %s.', booking.pk)
    return requester_notified, approver_notified


def _send_booking_decision_email(booking):
    if not booking.booked_by_email:
        return False
    decision = {
        'confirmed': 'approved',
        'rejected': 'rejected',
        'cancelled': 'cancelled',
        'expired': 'expired',
    }.get(booking.status)
    if decision is None:
        return False
    local_start = timezone.localtime(booking.start_time)
    local_end = timezone.localtime(booking.end_time)
    room_location = booking.room.location
    booking_hours_start = time(hour=settings.BOOKING_DAY_START_HOUR).strftime('%I:%M %p').lstrip('0')
    booking_hours_end = time(hour=settings.BOOKING_DAY_END_HOUR).strftime('%I:%M %p').lstrip('0')
    room_url = room_scan_url(booking.room)
    confirmation_url = f"{settings.SITE_URL.rstrip('/')}{reverse('booking_confirmation', args=[booking.cancellation_token])}"
    if decision == 'approved':
        opening = (
            f"Hello {booking.booked_by_name},\n\n"
            "Your booking request has been approved. Thank you for booking the room; "
            "your request has been accepted and your booking is confirmed.\n"
        )
        status_message = (
            'Your booking request has been approved. Thank you for booking the room; '
            'your request has been accepted and your booking is confirmed.'
        )
        next_steps = (
            'Please arrive at the scheduled time. If your plans change, use the booking details link to cancel '
            'or contact the room booking team.'
        )
    elif decision == 'rejected':
        opening = (
            f"Hello {booking.booked_by_name},\n\n"
            f"Unfortunately, your request to book {booking.room.name} ({booking.room.code}) has been rejected.\n"
            "This request is not an active booking. You may submit a new request for another available time or room.\n"
        )
        status_message = (
            'Unfortunately, your booking request has been rejected. Please review the reason above. '
            'You may submit a new request for another available time or room.'
        )
        next_steps = ''
    elif decision == 'cancelled':
        opening = f"Hello {booking.booked_by_name},\n\nYour booking has been cancelled.\n"
        status_message = 'This booking has been cancelled and no longer reserves the room.'
        next_steps = 'If you still need the room, please submit a new request for an available time.'
    else:
        opening = f"Hello {booking.booked_by_name},\n\nYour booking request has expired because its requested time has passed.\n"
        status_message = 'This request expired because its requested time has passed and is no longer active.'
        next_steps = 'If you still need the room, please submit a new request for a future available time.'

    body = (
        opening
        + (f"\nRejection reason: {booking.rejection_reason or 'No specific reason was provided.'}\n" if decision == 'rejected' else "")
        + "\n"
        f"Room: {booking.room.name} ({booking.room.code})\n"
        f"Location: {room_location}\n"
        f"Date: {local_start:%A, %d %B %Y}\n"
        f"Time: {local_start.strftime('%I:%M %p').lstrip('0')}–{local_end.strftime('%I:%M %p').lstrip('0')}\n"
        f"Purpose: {booking.purpose or 'Not specified'}\n"
        f"Room bookings are strictly available between {booking_hours_start} and {booking_hours_end} "
        f"({settings.TIME_ZONE}).\n\n"
        f"{next_steps}\n\n"
        f"Room information: {room_url}\n"
        f"View booking details: {confirmation_url}\n"
    )
    html_message = render_to_string('rooms/emails/booking_confirmation.html', {
        'booker_name': booking.booked_by_name,
        'room_name': booking.room.name,
        'room_code': booking.room.code,
        'room_location': room_location,
        'booking_date': local_start.strftime('%A, %d %B %Y'),
        'start_time': local_start.strftime('%I:%M %p').lstrip('0'),
        'end_time': local_end.strftime('%I:%M %p').lstrip('0'),
        'purpose': booking.purpose or 'Not specified',
        'booking_hours_start': booking_hours_start,
        'booking_hours_end': booking_hours_end,
        'time_zone': settings.TIME_ZONE,
        'room_url': room_url,
        'confirmation_url': confirmation_url,
        'pending_approval': False,
        'email_heading': f'Booking request {decision}',
        'email_intro': {
            'approved': 'Thank you for booking the room. Your request has been accepted for',
            'rejected': 'Unfortunately, your request to book',
            'cancelled': 'Your booking has been cancelled for',
            'expired': 'Your booking request has expired for',
        }[decision],
        'status_message': status_message,
        'decision_next_steps': next_steps,
        'rejection_reason': (booking.rejection_reason or 'No specific reason was provided.') if decision == 'rejected' else '',
        'status_background': {
            'approved': '#eaf6ee',
            'rejected': '#fff1ef',
            'cancelled': '#f1f5f9',
            'expired': '#f1f5f9',
        }[decision],
        'status_color': {
            'approved': '#21623b',
            'rejected': '#903e38',
            'cancelled': '#475569',
            'expired': '#475569',
        }[decision],
        'request_button_label': 'View booking details',
    })
    email = EmailMultiAlternatives(
        subject=f"Room booking {decision}: {booking.room.name}",
        body=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[booking.booked_by_email],
    )
    email.attach_alternative(html_message, 'text/html')
    logo_path = Path(__file__).parent / 'static/rooms/images/kijabe-logo.png'
    if logo_path.is_file():
        logo = MIMEImage(logo_path.read_bytes(), _subtype='png')
        logo.add_header('Content-ID', '<aic-kijabe-logo>')
        logo.add_header('Content-Disposition', 'inline', filename='kijabe-logo.png')
        email.attach(logo)
    return _send_email(email)


def _send_booking_decision_notifications(booking):
    email_sent = _send_booking_decision_email(booking)
    whatsapp_status = _send_booking_decision_whatsapp(booking)
    return email_sent, whatsapp_status


def _add_whatsapp_delivery_message(request, statuses):
    attempted = [status for status in statuses if status != 'skipped']
    if not attempted:
        return
    if 'sent' in attempted:
        messages.info(
            request,
            'WhatsApp notification(s) were submitted to the linked WhatsApp account; delivery is not confirmed.',
        )
    if any(status != 'sent' for status in attempted):
        messages.warning(
            request,
            'At least one opted-in WhatsApp notification could not be sent. Check the linked WhatsApp gateway and its logs.',
        )


def _render_room_list(request):
    now = timezone.now()
    current_bookings = Booking.objects.filter(
        room_id=OuterRef('pk'),
        status='confirmed',
        start_time__lte=now,
        end_time__gt=now,
    )
    pending_bookings = Booking.objects.filter(
        room_id=OuterRef('pk'),
        status='pending',
        start_time__lte=now,
        end_time__gt=now,
    )
    rooms = Room.objects.filter(is_active=True).annotate(
        is_booked_now=Exists(current_bookings),
        current_booking_end=Subquery(current_bookings.values('end_time')[:1]),
        is_pending_now=Exists(pending_bookings),
    )

    query = request.GET.get('q', '').strip()
    resource = request.GET.get('resource', '')
    capacity = request.GET.get('capacity', '').strip()
    if query:
        matching_rooms = (
            Q(name__icontains=query)
            | Q(code__icontains=query)
            | Q(building__icontains=query)
            | Q(floor__icontains=query)
            | Q(other_resources__icontains=query)
            | Q(wifi_ssid__icontains=query)
        )
        resource_fields = {
            'tv': 'has_tv',
            'projector': 'has_projector',
            'whiteboard': 'has_whiteboard',
            'wifi': 'has_wifi',
        }
        for keyword, field in resource_fields.items():
            if keyword in query.lower():
                matching_rooms |= Q(**{field: True})
        rooms = rooms.filter(matching_rooms)

    resource_fields = {
        'tv': 'has_tv',
        'projector': 'has_projector',
        'whiteboard': 'has_whiteboard',
        'wifi': 'has_wifi',
    }
    if resource in resource_fields:
        rooms = rooms.filter(**{resource_fields[resource]: True})

    try:
        min_capacity = int(capacity) if capacity else None
    except ValueError:
        min_capacity = None
    if min_capacity and min_capacity > 0:
        rooms = rooms.filter(capacity__gte=min_capacity)

    return render(request, 'rooms/room_list.html', {
        'rooms': rooms,
        'query': query,
        'resource': resource,
        'capacity': capacity,
    })


def public_home(request):
    return render(request, 'rooms/home.html')


def public_room_list(request):
    return _render_room_list(request)


@login_required
def room_list(request):
    return _render_room_list(request)


def room_scan(request, pk):
    """Public page shown when someone scans the QR code on the door."""
    room = get_object_or_404(Room, pk=pk, is_active=True)
    now = timezone.now()

    date_str = request.GET.get('date')
    try:
        view_date = datetime.strptime(date_str, '%Y-%m-%d').date() if date_str else now.date()
    except ValueError:
        view_date = now.date()

    current_booking = room.current_booking(now)
    current_pending_booking = room.bookings.filter(
        status='pending',
        start_time__lte=now,
        end_time__gt=now,
    ).first()
    next_booking = room.bookings.filter(
        status='confirmed',
        start_time__gt=now,
    ).order_by('start_time').first()
    slot_holds = list(
        room.bookings.filter(
            status__in=('pending', 'confirmed'),
            start_time__date=view_date,
            end_time__gt=now,
        ).order_by('start_time')
    )
    todays_bookings = [
        booking for booking in slot_holds
        if booking.status == 'confirmed'
    ]
    if view_date < now.date():
        free_windows = []
    else:
        earliest_start = None
        if view_date == now.date():
            local_now = timezone.localtime(now)
            earliest_start = local_now.replace(second=0, microsecond=0)
            if local_now.second or local_now.microsecond:
                earliest_start += timedelta(minutes=1)
        free_windows = compute_free_windows(
            room,
            view_date,
            settings.BOOKING_DAY_START_HOUR,
            settings.BOOKING_DAY_END_HOUR,
            bookings=slot_holds,
            earliest_start=earliest_start,
        )

    attendance_form = None
    attendees = []
    if current_booking:
        attendance_form = AttendanceForm()
        attendees = list(current_booking.attendees.all())

    context = {
        'room': room,
        'now': now,
        'view_date': view_date,
        'prev_date': view_date - timedelta(days=1),
        'next_date': view_date + timedelta(days=1),
        'current_booking': current_booking,
        'current_pending_booking': current_pending_booking,
        'next_booking': next_booking,
        'attendees': attendees,
        'todays_bookings': todays_bookings,
        'schedule_bookings': slot_holds,
        'free_windows': free_windows,
        'attendance_form': attendance_form,
    }
    return render(request, 'rooms/room_scan.html', context)


@ratelimit(key='ip', rate='10/h', method='POST', block=False)
def mark_attendance(request, pk):
    room = get_object_or_404(Room, pk=pk, is_active=True)
    if getattr(request, 'limited', False):
        messages.error(request, 'Too many attendance submissions. Please try again later.')
        return redirect('room_scan', pk=room.pk)

    current_booking = room.current_booking()
    if not current_booking:
        messages.error(request, 'There is no active session on this room right now, so attendance cannot be recorded.')
        return redirect('room_scan', pk=room.pk)

    if request.method == 'POST':
        form = AttendanceForm(request.POST)
        if form.is_valid():
            attendance = form.save(commit=False)
            attendance.booking = current_booking
            attendance.save()
            messages.success(request, f"Thanks {attendance.full_name}, attendance recorded!")
            return redirect('room_scan', pk=room.pk)
    return redirect('room_scan', pk=room.pk)


@ratelimit(key='ip', rate='5/h', method='POST', block=False)
def book_room(request, pk):
    room = get_object_or_404(Room, pk=pk, is_active=True)
    if getattr(request, 'limited', False):
        messages.error(request, 'Too many booking attempts. Please try again later.')
        return redirect('room_scan', pk=room.pk)

    if request.method == 'POST':
        form = BookingForm(request.POST)
        if form.is_valid():
            booking_date = form.cleaned_data['date']
            existing_request = Booking.objects.filter(
                room=room,
                status__in=('pending', 'confirmed'),
                booked_by_name=form.cleaned_data['booked_by_name'],
                booked_by_email=form.cleaned_data['booked_by_email'],
                purpose=form.cleaned_data['purpose'],
                start_time=form.cleaned_data['start_time'],
                end_time=form.cleaned_data['end_time'],
            ).first()
            if existing_request:
                messages.success(
                    request,
                    'This booking was already submitted. Its current status is shown below.',
                )
                return redirect(
                    'booking_confirmation',
                    token=existing_request.cancellation_token,
                )
            else:
                available_windows = compute_free_windows(
                    room,
                    booking_date,
                    settings.BOOKING_DAY_START_HOUR,
                    settings.BOOKING_DAY_END_HOUR,
                )
            fits_available_window = not existing_request and any(
                window_start <= form.cleaned_data['start_time']
                and form.cleaned_data['end_time'] <= window_end
                for window_start, window_end in available_windows
            )
            if not existing_request and not fits_available_window:
                form.add_error(
                    None,
                    'That time slot is no longer available. A booking request may already be waiting for approval; '
                    'check your email or choose another slot.',
                )
            elif not existing_request:
                booking = form.save(commit=False)
                booking.room = room
                booking.start_time = form.cleaned_data['start_time']
                booking.end_time = form.cleaned_data['end_time']
                booking.status = 'pending'
                try:
                    booking.full_clean()
                except ValidationError as e:
                    for err in e.messages:
                        form.add_error(None, err)
                else:
                    try:
                        with transaction.atomic():
                            booking.save()
                    except IntegrityError:
                        form.add_error(None, 'That time was just booked. Please choose another slot.')
                    except OperationalError as error:
                        if 'locked' not in str(error).lower():
                            raise
                        logger.warning(
                            'Booking save for room %s was blocked by a database lock.',
                            room.pk,
                        )
                        form.add_error(
                            None,
                            'The booking service is busy processing another request. '
                            'Please wait a moment and submit again.',
                        )
                    else:
                        messages.success(
                            request,
                            'Booking request submitted and waiting for approver approval.',
                        )
                        try:
                            requester_notified, approvers_notified = _send_booking_request_notifications(booking)
                        except Exception:
                            logger.exception(
                                'Booking %s was saved, but request notification processing failed.',
                                booking.pk,
                            )
                            requester_notified, approvers_notified = False, False
                        if requester_notified and approvers_notified:
                            messages.info(request, 'You will be emailed after an approver decides.')
                        elif not requester_notified:
                            messages.warning(
                                request,
                                'Your booking is saved, but email notification failed. '
                                'Keep this booking link and contact the booking administrator.',
                            )
                        elif not approvers_notified:
                            messages.warning(
                                request,
                                'Your booking is saved and your email was sent, but no approver was notified by email. '
                                'Contact the booking administrator.',
                            )
                        whatsapp_results = _send_booking_request_whatsapp(booking)
                        _add_whatsapp_delivery_message(
                            request,
                            [status for _, status in whatsapp_results],
                        )
                        return redirect('booking_confirmation', token=booking.cancellation_token)
    else:
        initial = {}
        date_str = request.GET.get('date')
        if date_str:
            initial['date'] = date_str
        slot_start = request.GET.get('slot_start')
        slot_end = request.GET.get('slot_end')
        if slot_start and slot_end:
            initial.update({
                'start': slot_start,
                'end': slot_end,
                'slot_start': slot_start,
                'slot_end': slot_end,
            })
        form = BookingForm(initial=initial)

    return render(request, 'rooms/book_room.html', {
        'room': room,
        'form': form,
        'booking_hours_start': time(hour=settings.BOOKING_DAY_START_HOUR),
        'booking_hours_end': time(hour=settings.BOOKING_DAY_END_HOUR),
        'booking_time_zone': settings.TIME_ZONE,
    })


@require_http_methods(['GET', 'POST'])
def booking_confirmation(request, token):
    booking = get_object_or_404(
        Booking.objects.select_related('room'),
        cancellation_token=token,
    )
    if request.method == 'POST' and booking.status in {'pending', 'confirmed'}:
        booking.status = 'cancelled'
        booking.save(update_fields=['status'])
        messages.success(request, 'Your booking request has been cancelled.')
        return redirect('booking_confirmation', token=token)

    return render(request, 'rooms/booking_confirmation.html', {'booking': booking})


def _can_review_booking(user, room):
    if not user.is_active:
        return False
    if user.is_superuser:
        return True
    try:
        approver = user.booking_approver
    except BookingApprover.DoesNotExist:
        return False
    return approver.can_review(room)


def _expire_pending_bookings(now=None):
    now = now or timezone.now()
    expired = []
    with transaction.atomic():
        bookings = list(
            Booking.objects.select_for_update()
            .filter(status='pending', end_time__lte=now)
            .select_related('room')
        )
        for booking in bookings:
            booking.status = 'expired'
            booking.save(update_fields=['status'])
            expired.append(booking)

    for booking in expired:
        email_sent, whatsapp_status = _send_booking_decision_notifications(booking)
        if not email_sent:
            logger.warning('Could not send expiry email for booking %s.', booking.pk)
        if whatsapp_status not in {'sent', 'skipped'}:
            logger.warning(
                'Could not send expiry WhatsApp notification for booking %s (%s).',
                booking.pk,
                whatsapp_status,
            )
    return len(expired)


@login_required
def review_booking_action(request, pk, decision):
    if not request.user.is_active:
        return HttpResponseForbidden('Only authorized booking reviewers may access this page.')
    if decision not in {'approve', 'reject'}:
        return HttpResponseForbidden('Invalid booking decision.')
    booking = get_object_or_404(Booking.objects.select_related('room'), pk=pk)
    if not _can_review_booking(request.user, booking.room):
        return HttpResponseForbidden('You are not assigned to review this room.')
    if booking.status == 'pending' and booking.end_time <= timezone.now():
        _expire_pending_bookings()
        booking.refresh_from_db()
    return render(request, 'rooms/booking_action_confirmation.html', {
        'booking': booking,
        'decision': decision,
    })


@login_required
def booking_approvals(request):
    if not request.user.is_active:
        return HttpResponseForbidden('Only authorized booking reviewers may access this page.')
    _expire_pending_bookings()
    if request.user.is_superuser:
        room_scope = None
    else:
        try:
            approver = request.user.booking_approver
        except BookingApprover.DoesNotExist:
            return HttpResponseForbidden('Only assigned booking reviewers may access this page.')
        room_scope = Room.objects.all() if approver.all_rooms else approver.rooms.all()

    pending_bookings = Booking.objects.filter(status='pending').select_related('room')
    recent_decisions = Booking.objects.filter(
        status__in=('confirmed', 'rejected', 'cancelled', 'expired'),
    ).select_related('room')
    if room_scope is not None:
        pending_bookings = pending_bookings.filter(room__in=room_scope)
        recent_decisions = recent_decisions.filter(room__in=room_scope)
    return render(request, 'rooms/booking_approvals.html', {
        'pending_bookings': pending_bookings,
        'recent_decisions': recent_decisions,
    })


@login_required
@require_http_methods(['POST'])
def decide_booking(request, pk, decision):
    if not request.user.is_active:
        return HttpResponseForbidden('Only authorized booking reviewers may decide booking requests.')
    if decision not in {'approve', 'reject'}:
        return HttpResponseForbidden('Invalid booking decision.')

    rejection_reason = request.POST.get('rejection_reason', '').strip()
    if decision == 'reject' and len(rejection_reason) < 10:
        messages.error(request, 'Please provide a clear rejection reason of at least 10 characters.')
        return redirect('review_booking_action', pk=pk, decision='reject')

    try:
        with transaction.atomic():
            booking = Booking.objects.select_for_update().select_related('room').get(pk=pk)
            if not _can_review_booking(request.user, booking.room):
                return HttpResponseForbidden('You are not assigned to review this room.')
            if booking.status != 'pending':
                messages.info(request, 'This request has already been processed.')
                return redirect('booking_approvals')
            if booking.end_time <= timezone.now():
                booking.status = 'expired'
                booking.save(update_fields=['status'])
                expired_booking = booking
            else:
                expired_booking = None
                booking.status = 'confirmed' if decision == 'approve' else 'rejected'
                if decision == 'reject':
                    booking.rejection_reason = rejection_reason
                    booking.save(update_fields=['status', 'rejection_reason'])
                else:
                    booking.save(update_fields=['status'])
    except Booking.DoesNotExist:
        return HttpResponse('Booking request not found.', status=404)
    except IntegrityError:
        messages.error(request, 'This time conflicts with another booking and cannot be approved.')
        return redirect('booking_approvals')

    if expired_booking:
        email_sent, whatsapp_status = _send_booking_decision_notifications(expired_booking)
        if email_sent:
            messages.info(request, 'This request had expired and the requester was notified.')
        else:
            messages.warning(request, 'This request had expired; email notification could not be sent.')
        _add_whatsapp_delivery_message(request, [whatsapp_status])
        return redirect('booking_approvals')

    email_sent, whatsapp_status = _send_booking_decision_notifications(booking)
    if email_sent:
        messages.success(request, f'Request {booking.get_status_display().lower()}; the booker was emailed.')
    else:
        messages.warning(request, f'Request {booking.get_status_display().lower()}, but the booker email could not be sent.')
    _add_whatsapp_delivery_message(request, [whatsapp_status])
    return redirect('booking_approvals')


def _management_resources():
    User = get_user_model()
    return {
        'rooms': {
            'title': 'Rooms',
            'singular': 'Room',
            'model': Room,
            'form': RoomManagementForm,
            'queryset': Room.objects.order_by('name'),
            'columns': ('Room', 'Code', 'Location', 'Capacity', 'Status'),
            'values': lambda obj: (
                obj.name, obj.code, obj.location, obj.capacity,
                'Active' if obj.is_active else 'Inactive',
            ),
        },
        'bookings': {
            'title': 'Bookings',
            'singular': 'Booking',
            'model': Booking,
            'form': BookingManagementForm,
            'queryset': Booking.objects.select_related('room').order_by('-created_at'),
            'columns': ('Room', 'Requester', 'WhatsApp contact', 'Date', 'Time', 'Status'),
            'values': lambda obj: (
                obj.room.name, obj.booked_by_name, obj.booked_by_phone or 'Not provided',
                timezone.localtime(obj.start_time).strftime('%d %b %Y'),
                f"{timezone.localtime(obj.start_time):%I:%M %p}–{timezone.localtime(obj.end_time):%I:%M %p}",
                obj.get_status_display(),
            ),
        },
        'attendances': {
            'title': 'Attendance',
            'singular': 'Attendance record',
            'model': Attendance,
            'form': AttendanceManagementForm,
            'queryset': Attendance.objects.select_related('booking', 'booking__room').order_by('-signed_in_at'),
            'columns': ('Attendee', 'Email', 'Room', 'Booking date', 'Signed in'),
            'values': lambda obj: (
                obj.full_name, obj.email or '—', obj.booking.room.name,
                timezone.localtime(obj.booking.start_time).strftime('%d %b %Y'),
                timezone.localtime(obj.signed_in_at).strftime('%d %b %Y, %I:%M %p'),
            ),
        },
        'approvers': {
            'title': 'Booking approvers',
            'singular': 'Booking approver',
            'model': BookingApprover,
            'form': BookingApproverManagementForm,
            'queryset': BookingApprover.objects.select_related('user').prefetch_related('rooms'),
            'columns': ('User', 'Email', 'WhatsApp phone', 'Opted in', 'Scope', 'Assigned rooms'),
            'values': lambda obj: (
                obj.user.get_full_name() or obj.user.username, obj.user.email or '—',
                obj.whatsapp_phone or 'Not provided',
                'Yes' if obj.whatsapp_opt_in else 'No',
                'All rooms' if obj.all_rooms else 'Selected rooms',
                'All rooms' if obj.all_rooms else ', '.join(room.name for room in obj.rooms.all()),
            ),
        },
        'users': {
            'title': 'Users and roles',
            'singular': 'User',
            'model': User,
            'form': UserManagementForm,
            'queryset': User.objects.order_by('username'),
            'columns': ('Username', 'Name', 'Email', 'Role', 'Status'),
            'values': lambda obj: (
                obj.username, obj.get_full_name() or '—', obj.email or '—',
                'Administrator' if obj.is_superuser else (
                    'Booking approver' if BookingApprover.objects.filter(user=obj).exists() else 'Standard user'
                ),
                'Active' if obj.is_active else 'Inactive',
            ),
        },
    }


@login_required
def management_home(request):
    if not request.user.is_active or not request.user.is_superuser:
        return HttpResponseForbidden('Only administrators may access system management.')
    resources = _management_resources()
    cards = [
        {'key': key, 'title': config['title'], 'count': config['queryset'].count()}
        for key, config in resources.items()
    ]
    return render(request, 'rooms/management_home.html', {'resource_cards': cards})


@login_required
@require_http_methods(['GET', 'POST'])
def manage_resource(request, resource):
    if not request.user.is_active or not request.user.is_superuser:
        return HttpResponseForbidden('Only administrators may manage system records.')
    resources = _management_resources()
    config = resources.get(resource)
    if config is None:
        return HttpResponse('Management section not found.', status=404)
    queryset = config['queryset']

    if request.method == 'POST' and request.POST.get('action') == 'delete':
        obj = get_object_or_404(queryset, pk=request.POST.get('record_id'))
        if obj == request.user:
            messages.error(request, 'You cannot delete your own administrator account here.')
        else:
            obj.delete()
            messages.success(request, f'{config["singular"]} deleted.')
        return redirect('manage_resource', resource=resource)

    edit_id = request.POST.get('record_id') if request.method == 'POST' else request.GET.get('edit')
    instance = get_object_or_404(queryset, pk=edit_id) if edit_id else None
    form_class = config['form']
    if request.method == 'POST':
        form = form_class(request.POST, instance=instance) if form_class is not UserManagementForm else form_class(
            request.POST, instance=instance,
        )
        if form.is_valid():
            if (
                isinstance(form, UserManagementForm)
                and instance == request.user
                and (form.cleaned_data['role'] != 'admin' or not form.cleaned_data['is_active'])
            ):
                form.add_error('role', 'You cannot deactivate or remove your own administrator access.')
            else:
                try:
                    with transaction.atomic():
                        form.save()
                except (IntegrityError, ValidationError) as error:
                    detail = '; '.join(error.messages) if isinstance(error, ValidationError) else (
                        'This change conflicts with an existing record. Check room, user, and time assignments.'
                    )
                    form.add_error(None, detail)
                else:
                    messages.success(request, f'{config["singular"]} saved.')
                    return redirect('manage_resource', resource=resource)
    else:
        form = form_class(instance=instance) if instance else form_class()

    page_obj = Paginator(queryset, 50).get_page(request.GET.get('page'))
    rows = [
        {'object': obj, 'cells': config['values'](obj)}
        for obj in page_obj.object_list
    ]
    return render(request, 'rooms/manage_resource.html', {
        'resource': resource,
        'title': config['title'],
        'columns': config['columns'],
        'rows': rows,
        'form': form,
        'editing': instance is not None,
        'adding': request.GET.get('add') == '1' or (request.method == 'POST' and not instance),
        'record_count': page_obj.paginator.count,
        'page_obj': page_obj,
    })


def room_qr_print(request, pk):
    """Printable page: QR code + key room info, meant to be pinned on the door."""
    room = get_object_or_404(Room, pk=pk)
    qr_host = urlparse(settings.SITE_URL).hostname
    return render(request, 'rooms/room_qr.html', {
        'room': room,
        'qr_scan_url': room_scan_url(room),
        'qr_uses_localhost': qr_host in {'localhost', '127.0.0.1', '::1'},
    })


def room_qr_image(request, pk):
    room = get_object_or_404(Room, pk=pk)
    response = HttpResponse(generate_qr_png(room_scan_url(room)), content_type='image/png')
    response['Cache-Control'] = 'no-store'
    return response
