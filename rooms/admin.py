import logging

from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin, UserAdmin
from django.contrib.auth.models import Group, User
from django.contrib import messages
from django import forms
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils.html import format_html

from .models import Attendance, Booking, BookingApprover, Room
from .utils import generate_qr_code

logger = logging.getLogger(__name__)


class SuperuserAdminSite(admin.AdminSite):
    def has_permission(self, request):
        return request.user.is_active and request.user.is_superuser


booking_admin_site = SuperuserAdminSite(name='admin')
booking_admin_site.register(User, UserAdmin)
booking_admin_site.register(Group, GroupAdmin)


class BookingApproverAdminForm(forms.ModelForm):
    class Meta:
        model = BookingApprover
        fields = '__all__'

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get('all_rooms') and not cleaned.get('rooms'):
            raise ValidationError('Select at least one room, or enable approval for all rooms.')
        return cleaned


@admin.register(BookingApprover, site=booking_admin_site)
class BookingApproverAdmin(admin.ModelAdmin):
    form = BookingApproverAdminForm
    list_display = ('user', 'approver_email', 'whatsapp_phone', 'whatsapp_opt_in', 'scope', 'assigned_room_count', 'created_at')
    list_select_related = ('user',)
    list_filter = ('all_rooms',)
    search_fields = ('user__username', 'user__first_name', 'user__last_name', 'user__email')
    filter_horizontal = ('rooms',)
    fields = ('user', 'all_rooms', 'rooms', 'whatsapp_phone', 'whatsapp_opt_in')
    readonly_fields = ('created_at',)

    def approver_email(self, obj):
        return obj.user.email
    approver_email.short_description = 'Email'

    def scope(self, obj):
        return 'All rooms' if obj.all_rooms else 'Selected rooms'
    scope.short_description = 'Approval scope'

    def assigned_room_count(self, obj):
        return 'All' if obj.all_rooms else obj.rooms.count()
    assigned_room_count.short_description = 'Rooms'

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(Room, site=booking_admin_site)
class RoomAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'building', 'capacity', 'seat_type', 'has_tv', 'has_wifi', 'is_active', 'qr_preview')
    search_fields = ('name', 'code', 'building')
    list_filter = ('building', 'has_tv', 'has_wifi', 'is_active')
    readonly_fields = ('qr_preview',)
    actions = ('regenerate_qr_codes',)

    @admin.action(description='Regenerate QR codes from current SITE_URL')
    def regenerate_qr_codes(self, request, queryset):
        regenerated = 0
        for room in queryset:
            old_name = room.qr_code.name if room.qr_code else None
            old_storage = room.qr_code.storage if room.qr_code else None
            generate_qr_code(room)
            room.save(update_fields=['qr_code'])
            if old_name:
                old_storage.delete(old_name)
            regenerated += 1
        self.message_user(
            request,
            f'Regenerated QR codes for {regenerated} room(s).',
            messages.SUCCESS,
        )

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser

    fieldsets = (
        (None, {'fields': ('name', 'code', 'building', 'floor', 'is_active')}),
        ('Capacity & seating', {'fields': ('capacity', 'seat_type')}),
        ('Resources', {'fields': ('has_tv', 'has_projector', 'has_whiteboard', 'has_wifi',
                                   'wifi_ssid', 'wifi_password', 'other_resources')}),
        ('Key handling', {'fields': ('key_pickup_location', 'key_return_location', 'key_contact_name', 'key_contact_phone')}),
        ('QR code', {'fields': ('qr_code', 'qr_preview')}),
    )

    def qr_preview(self, obj):
        if obj and obj.pk:
            return format_html('<img src="{}" alt="QR code for {}" style="height:120px;" />', reverse('room_qr_image', args=[obj.pk]), obj.name)
        return '(QR preview is available after saving the room)'
    qr_preview.short_description = 'QR preview'


class AttendanceInline(admin.TabularInline):
    model = Attendance
    extra = 0
    readonly_fields = ('signed_in_at',)


@admin.register(Booking, site=booking_admin_site)
class BookingAdmin(admin.ModelAdmin):
    list_display = (
        'room', 'booked_by_name', 'booked_by_email', 'booked_by_phone',
        'booked_by_whatsapp_opt_in', 'purpose', 'start_time', 'end_time', 'status',
    )
    list_filter = ('status', 'room')
    search_fields = ('booked_by_name', 'booked_by_email', 'purpose')
    list_select_related = ('room',)
    date_hierarchy = 'start_time'
    inlines = [AttendanceInline]
    actions = ('reject_selected_requests', 'cancel_selected_bookings')

    @admin.action(description='Cancel selected bookings', permissions=['change'])
    def cancel_selected_bookings(self, request, queryset):
        bookings = list(
            queryset.filter(status__in=('pending', 'confirmed')).select_related('room')
        )
        for booking in bookings:
            booking.status = 'cancelled'
            booking.save(update_fields=['status'])
        self._notify_bookers(bookings)
        self.message_user(
            request,
            f'Cancelled {len(bookings)} pending or approved booking(s).',
            messages.SUCCESS,
        )

    @admin.action(description='Reject selected pending requests', permissions=['change'])
    def reject_selected_requests(self, request, queryset):
        bookings = list(
            queryset.filter(status='pending').select_related('room')
        )
        for booking in bookings:
            booking.status = 'rejected'
            booking.save(update_fields=['status'])
        self._notify_bookers(bookings)
        self.message_user(
            request,
            f'Rejected {len(bookings)} pending request(s).',
            messages.SUCCESS,
        )

    @staticmethod
    def _notify_bookers(bookings):
        from .views import _send_booking_decision_notifications

        for booking in bookings:
            email_sent, whatsapp_status = _send_booking_decision_notifications(booking)
            if not email_sent:
                logger.warning(
                    'Could not email requester for booking %s after admin status change.',
                    booking.pk,
                )
            if whatsapp_status not in {'sent', 'skipped'}:
                logger.warning(
                    'Could not send WhatsApp notification for booking %s after admin status change (%s).',
                    booking.pk,
                    whatsapp_status,
                )


@admin.register(Attendance, site=booking_admin_site)
class AttendanceAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'booking', 'signed_in_at')
    search_fields = ('full_name', 'email')
