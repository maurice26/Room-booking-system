from io import BytesIO

import qrcode
from django.conf import settings
from django.core.files.base import ContentFile


def room_scan_url(room):
    return f"{settings.SITE_URL.rstrip('/')}/r/{room.id}/"


def generate_qr_png(url):
    image = qrcode.make(url, box_size=10, border=2)
    buffer = BytesIO()
    image.save(buffer, format='PNG')
    return buffer.getvalue()


def generate_qr_code(room):
    """Generate a QR PNG pointing at the room's public scan page and
    attach it to room.qr_code. Does not call room.save()."""
    url = room_scan_url(room)
    filename = f"room-{room.code}.png"
    room.qr_code.save(filename, ContentFile(generate_qr_png(url)), save=False)


def compute_free_windows(room, date, day_start_hour, day_end_hour, bookings=None, earliest_start=None):
    """Return list of (start_datetime, end_datetime) free gaps for a room on
    a given date, within the working-hours window."""
    from datetime import datetime, time

    from django.utils import timezone

    tz = timezone.get_current_timezone()
    day_start = timezone.make_aware(datetime.combine(date, time(hour=day_start_hour)), tz)
    day_end = timezone.make_aware(datetime.combine(date, time(hour=day_end_hour)), tz)
    if earliest_start is not None:
        day_start = max(day_start, earliest_start)

    bookings = list(
        bookings if bookings is not None else
        room.bookings.filter(
            status__in=('pending', 'confirmed'),
            start_time__date=date,
        ).order_by('start_time')
    )
    free = []
    cursor = day_start
    for b in bookings:
        b_start = max(b.start_time, day_start)
        b_end = min(b.end_time, day_end)
        if b_start > cursor:
            free.append((cursor, b_start))
        if b_end > cursor:
            cursor = b_end
    if cursor < day_end:
        free.append((cursor, day_end))
    return free
