import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, models
from django.core.validators import RegexValidator
from django.utils import timezone


class Room(models.Model):
    """A physical room. Each room gets a QR code linking to its public
    status page, meant to be printed and pinned on the door."""

    SEAT_TYPE_CHOICES = [
        ('chairs', 'Chairs only'),
        ('sofas', 'Sofas / lounge seating'),
        ('mixed', 'Mixed seating'),
        ('desks', 'Individual desks'),
        ('boardroom', 'Boardroom table'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=20, unique=True, help_text="Short room code, e.g. 'A101'")
    building = models.CharField(max_length=100, blank=True)
    floor = models.CharField(max_length=50, blank=True)

    capacity = models.PositiveIntegerField(default=1)
    seat_type = models.CharField(max_length=20, choices=SEAT_TYPE_CHOICES, default='chairs')

    has_tv = models.BooleanField(default=False)
    has_projector = models.BooleanField(default=False)
    has_whiteboard = models.BooleanField(default=False)
    has_wifi = models.BooleanField(default=False)
    wifi_ssid = models.CharField(max_length=100, blank=True)
    wifi_password = models.CharField(max_length=100, blank=True)
    other_resources = models.CharField(
        max_length=255, blank=True,
        help_text="Comma-separated, e.g. 'HDMI cable, Flip chart, Coffee machine'"
    )

    key_pickup_location = models.CharField(max_length=255, blank=True,
                                            help_text="Where to collect the key, e.g. 'Front desk, Reception'")
    key_return_location = models.CharField(max_length=255, blank=True,
                                            help_text="Where to return the key after the session")
    key_contact_name = models.CharField(max_length=150, blank=True)
    key_contact_phone = models.CharField(
        max_length=32,
        blank=True,
        validators=[RegexValidator(
            regex=r'^\+?[0-9][0-9\s().-]{5,30}$',
            message='Enter a valid phone number, including country code if needed.',
        )],
        help_text='Include the country code for international calls, e.g. +254 712 345 678.',
    )

    qr_code = models.ImageField(upload_to='qrcodes/', blank=True, null=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['building', 'name']

    def __str__(self):
        return f"{self.name} ({self.code})"

    @property
    def location(self):
        return ', '.join(part for part in (self.building, self.floor) if part) or self.name

    @property
    def resource_list(self):
        items = []
        if self.has_tv:
            items.append('TV')
        if self.has_projector:
            items.append('Projector')
        if self.has_whiteboard:
            items.append('Whiteboard')
        if self.has_wifi:
            items.append(f"WiFi ({self.wifi_ssid})" if self.wifi_ssid else 'WiFi')
        if self.other_resources:
            items.extend([r.strip() for r in self.other_resources.split(',') if r.strip()])
        return items

    @property
    def key_contact_tel(self):
        return ''.join(character for character in self.key_contact_phone if character.isdigit() or character == '+')

    def current_booking(self, at=None):
        at = at or timezone.now()
        return self.bookings.filter(status='confirmed', start_time__lte=at, end_time__gt=at).first()

    def bookings_for_date(self, date):
        return self.bookings.filter(status='confirmed', start_time__date=date).order_by('start_time')


class BookingApprover(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='booking_approver',
    )
    all_rooms = models.BooleanField(
        default=False,
        help_text='Allow this approver to review requests for every room.',
    )
    rooms = models.ManyToManyField(
        Room,
        related_name='booking_approvers',
        blank=True,
        help_text='Choose one or more rooms when this is not a global approver.',
    )
    whatsapp_phone = models.CharField(
        max_length=32,
        blank=True,
        validators=[RegexValidator(
            regex=r'^\+?[0-9][0-9\s().-]{5,30}$',
            message='Enter a valid phone number, including country code if needed.',
        )],
        help_text='WhatsApp number for opted-in notifications; include country code, e.g. +254 712 345 678.',
    )
    whatsapp_opt_in = models.BooleanField(
        default=False,
        help_text='The approver has agreed to receive booking notifications on WhatsApp.',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['user__username']
        verbose_name = 'booking approver'
        verbose_name_plural = 'booking approvers'

    def __str__(self):
        scope = 'all rooms' if self.all_rooms else f'{self.rooms.count()} assigned room(s)'
        return f'{self.user} ({scope})'

    def clean(self):
        if self.whatsapp_opt_in and not self.whatsapp_phone:
            raise ValidationError({'whatsapp_phone': 'A WhatsApp phone number is required when opt-in is enabled.'})

    def can_review(self, room):
        if not self.user.is_active:
            return False
        return self.all_rooms or self.rooms.filter(pk=room.pk).exists()


class Booking(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending approval'),
        ('confirmed', 'Confirmed'),
        ('rejected', 'Rejected'),
        ('cancelled', 'Cancelled'),
        ('expired', 'Expired'),
    ]

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name='bookings')
    booked_by_name = models.CharField(max_length=150)
    booked_by_email = models.EmailField(blank=True)
    booked_by_phone = models.CharField(
        max_length=32,
        blank=True,
        validators=[RegexValidator(
            regex=r'^\+?[0-9][0-9\s().-]{5,30}$',
            message='Enter a valid phone number, including country code if needed.',
        )],
        help_text='Optional WhatsApp number; include country code, e.g. +254 712 345 678.',
    )
    booked_by_whatsapp_opt_in = models.BooleanField(
        default=False,
        help_text='The booker has agreed to receive booking notifications on WhatsApp.',
    )
    purpose = models.CharField(max_length=255, blank=True)
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    rejection_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    cancellation_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    class Meta:
        ordering = ['start_time']

    def __str__(self):
        return f"{self.room.code}: {self.booked_by_name} ({self.start_time:%Y-%m-%d %H:%M})"

    def clean(self):
        if self.booked_by_whatsapp_opt_in and not self.booked_by_phone:
            raise ValidationError({
                'booked_by_phone': 'A WhatsApp phone number is required when opt-in is enabled.',
            })
        if self.start_time and self.end_time and self.start_time >= self.end_time:
            raise ValidationError('End time must be after start time.')
        if self.room_id and self.start_time and self.end_time:
            overlap = Booking.objects.filter(
                room=self.room, status__in=('pending', 'confirmed'),
                start_time__lt=self.end_time, end_time__gt=self.start_time,
            ).exclude(pk=self.pk)
            if overlap.exists():
                raise ValidationError('This room is already booked for part of that time window.')

    def is_active_now(self):
        now = timezone.now()
        return self.status == 'confirmed' and self.start_time <= now < self.end_time

    def save(self, *args, **kwargs):
        if self.room_id and self.start_time and self.end_time:
            overlap = Booking.objects.filter(
                room_id=self.room_id,
                status__in=('pending', 'confirmed'),
                start_time__lt=self.end_time,
                end_time__gt=self.start_time,
            ).exclude(pk=self.pk)
            if overlap.exists():
                raise IntegrityError('Overlapping booking request for room')
        super().save(*args, **kwargs)

    @property
    def blocks_room(self):
        return self.status in {'pending', 'confirmed'}


class Attendance(models.Model):
    """A single sign-in record for someone using a room during a booking."""
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='attendees')
    full_name = models.CharField(max_length=150)
    email = models.EmailField(blank=True)
    signed_in_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['signed_in_at']

    def __str__(self):
        return f"{self.full_name} @ {self.booking}"
