from datetime import datetime, time

from django import forms
from django.contrib.auth import get_user_model
from django.conf import settings
from django.core.validators import RegexValidator
from django.utils import timezone

from .models import Attendance, Booking, BookingApprover, Room


class BookingTimeInput(forms.TimeInput):
    input_type = 'text'


class BookingForm(forms.ModelForm):
    date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}))
    booked_by_email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={'placeholder': 'you@example.com', 'class': 'form-control'}),
    )
    time_input_formats = ('%I:%M %p', '%I:%M%p', '%I %p', '%I%p', '%H:%M', '%H:%M:%S')
    start = forms.TimeField(
        input_formats=time_input_formats,
        widget=BookingTimeInput(format='%H:%M', attrs={
            'inputmode': 'none',
            'placeholder': 'e.g. 9:30 AM',
            'autocomplete': 'off',
            'class': 'form-control booking-time-input',
            'readonly': True,
            'aria-readonly': 'true',
            'aria-expanded': 'false',
            'aria-controls': 'start-time-picker',
        }),
        label='Start time',
    )
    end = forms.TimeField(
        input_formats=time_input_formats,
        widget=BookingTimeInput(format='%H:%M', attrs={
            'inputmode': 'none',
            'placeholder': 'e.g. 10:30 AM',
            'autocomplete': 'off',
            'class': 'form-control booking-time-input',
            'readonly': True,
            'aria-readonly': 'true',
            'aria-expanded': 'false',
            'aria-controls': 'end-time-picker',
        }),
        label='End time',
    )
    slot_start = forms.TimeField(required=False, widget=forms.HiddenInput)
    slot_end = forms.TimeField(required=False, widget=forms.HiddenInput)
    booked_by_phone = forms.CharField(
        required=False,
        validators=[RegexValidator(
            regex=r'^\+?[0-9][0-9\s().-]{5,30}$',
            message='Enter a valid phone number, including country code if needed.',
        )],
        widget=forms.TextInput(attrs={
            'placeholder': '+254 712 345 678',
            'autocomplete': 'tel',
            'class': 'form-control',
        }),
        label='WhatsApp phone number (optional)',
    )
    booked_by_whatsapp_opt_in = forms.BooleanField(
        required=False,
        label='I agree to receive booking notifications at this number via WhatsApp.',
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
    )

    class Meta:
        model = Booking
        fields = [
            'booked_by_name', 'booked_by_email', 'booked_by_phone',
            'booked_by_whatsapp_opt_in', 'purpose',
        ]
        widgets = {
            'booked_by_name': forms.TextInput(attrs={'placeholder': 'Your full name', 'class': 'form-control'}),
            'booked_by_email': forms.EmailInput(attrs={'placeholder': 'you@example.com', 'class': 'form-control'}),
            'purpose': forms.TextInput(attrs={'placeholder': 'e.g. Team standup', 'class': 'form-control'}),
        }

    def clean(self):
        cleaned = super().clean()
        date = cleaned.get('date')
        start = cleaned.get('start')
        end = cleaned.get('end')
        if date and start and end:
            tz = timezone.get_current_timezone()
            start_dt = timezone.make_aware(datetime.combine(date, start), tz)
            end_dt = timezone.make_aware(datetime.combine(date, end), tz)
            if start_dt <= timezone.now():
                self.add_error('start', 'Please choose a start time in the future.')
            if start_dt >= end_dt:
                self.add_error('end', 'End time must be after start time.')
            day_start = time(hour=settings.BOOKING_DAY_START_HOUR)
            day_end = time(hour=settings.BOOKING_DAY_END_HOUR)
            if start < day_start or end > day_end:
                self.add_error(None, f'Bookings must be between {day_start:%H:%M} and {day_end:%H:%M}.')

            slot_start = cleaned.get('slot_start')
            slot_end = cleaned.get('slot_end')
            if (slot_start is None) != (slot_end is None):
                self.add_error(None, 'The selected time slot is invalid. Please choose a slot again.')
            elif slot_start and slot_end:
                if slot_start >= slot_end or start < slot_start or end > slot_end:
                    self.add_error(None, 'Your booking must fit within the selected free time slot.')

            cleaned['start_time'] = start_dt
            cleaned['end_time'] = end_dt
        return cleaned


class AttendanceForm(forms.ModelForm):
    class Meta:
        model = Attendance
        fields = ['full_name', 'email']
        widgets = {
            'full_name': forms.TextInput(attrs={'placeholder': 'Your full name', 'class': 'form-control', 'autofocus': True}),
            'email': forms.EmailInput(attrs={'placeholder': 'you@example.com (optional)', 'class': 'form-control'}),
        }


class RoomManagementForm(forms.ModelForm):
    class Meta:
        model = Room
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style_management_fields(self)


class BookingManagementForm(forms.ModelForm):
    class Meta:
        model = Booking
        fields = '__all__'
        widgets = {
            'start_time': forms.DateTimeInput(
                format='%Y-%m-%dT%H:%M',
                attrs={'type': 'datetime-local', 'class': 'form-control'},
            ),
            'end_time': forms.DateTimeInput(
                format='%Y-%m-%dT%H:%M',
                attrs={'type': 'datetime-local', 'class': 'form-control'},
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in ('start_time', 'end_time'):
            self.fields[field].input_formats = ['%Y-%m-%dT%H:%M']
        _style_management_fields(self)


class AttendanceManagementForm(forms.ModelForm):
    class Meta:
        model = Attendance
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style_management_fields(self)


class BookingApproverManagementForm(forms.ModelForm):
    class Meta:
        model = BookingApprover
        fields = '__all__'
        widgets = {
            'whatsapp_phone': forms.TextInput(attrs={
                'placeholder': '+254 712 345 678',
                'autocomplete': 'tel',
                'class': 'form-control',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style_management_fields(self)

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get('all_rooms') and not cleaned.get('rooms'):
            raise forms.ValidationError('Select at least one room, or enable approval for all rooms.')
        return cleaned


def _style_management_fields(form):
    for field in form.fields.values():
        if isinstance(field.widget, forms.CheckboxInput):
            css_class = 'form-check-input'
        elif isinstance(field.widget, forms.Select):
            css_class = 'form-select'
        else:
            css_class = 'form-control'
        field.widget.attrs.setdefault('class', css_class)


class UserManagementForm(forms.Form):
    ROLE_CHOICES = (
        ('user', 'Standard user'),
        ('approver', 'Booking approver'),
        ('admin', 'Administrator'),
    )

    username = forms.CharField(max_length=150, widget=forms.TextInput(attrs={'class': 'form-control'}))
    first_name = forms.CharField(required=False, max_length=150, widget=forms.TextInput(attrs={'class': 'form-control'}))
    last_name = forms.CharField(required=False, max_length=150, widget=forms.TextInput(attrs={'class': 'form-control'}))
    email = forms.EmailField(required=False, widget=forms.EmailInput(attrs={'class': 'form-control'}))
    role = forms.ChoiceField(choices=ROLE_CHOICES, widget=forms.Select(attrs={'class': 'form-select'}))
    is_active = forms.BooleanField(required=False, initial=True, label='Account is active')
    password = forms.CharField(
        required=False,
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'autocomplete': 'new-password'}),
        help_text='Required for new users; leave blank to keep the current password.',
    )
    all_rooms = forms.BooleanField(required=False, label='Approver can review all rooms')
    whatsapp_phone = forms.CharField(
        required=False,
        max_length=32,
        validators=[RegexValidator(
            regex=r'^\+?[0-9][0-9\s().-]{5,30}$',
            message='Enter a valid phone number, including country code if needed.',
        )],
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': '+254 712 345 678',
            'autocomplete': 'tel',
        }),
        label='Approver WhatsApp phone number',
    )
    whatsapp_opt_in = forms.BooleanField(
        required=False,
        label='Approver agrees to receive booking notifications via WhatsApp',
    )
    rooms = forms.ModelMultipleChoiceField(
        queryset=Room.objects.all(),
        required=False,
        widget=forms.SelectMultiple(attrs={'class': 'form-select', 'size': 6}),
        label='Rooms assigned to approver',
    )

    def __init__(self, *args, instance=None, **kwargs):
        self.instance = instance
        super().__init__(*args, **kwargs)
        _style_management_fields(self)
        if instance:
            profile = getattr(instance, 'booking_approver', None)
            self.initial.update({
                'username': instance.username,
                'first_name': instance.first_name,
                'last_name': instance.last_name,
                'email': instance.email,
                'role': 'admin' if instance.is_superuser else ('approver' if profile else 'user'),
                'is_active': instance.is_active,
                'all_rooms': profile.all_rooms if profile else False,
                'whatsapp_phone': profile.whatsapp_phone if profile else '',
                'whatsapp_opt_in': profile.whatsapp_opt_in if profile else False,
                'rooms': profile.rooms.all() if profile else Room.objects.none(),
            })

    def clean_username(self):
        username = self.cleaned_data['username']
        users = get_user_model().objects.filter(username=username)
        if self.instance:
            users = users.exclude(pk=self.instance.pk)
        if users.exists():
            raise forms.ValidationError('A user with this username already exists.')
        return username

    def clean(self):
        cleaned = super().clean()
        if not self.instance and not cleaned.get('password'):
            self.add_error('password', 'A password is required for a new user.')
        if cleaned.get('role') == 'approver' and not cleaned.get('all_rooms') and not cleaned.get('rooms'):
            self.add_error('rooms', 'Choose at least one room or allow access to all rooms.')
        if (
            cleaned.get('role') == 'approver'
            and cleaned.get('whatsapp_opt_in')
            and not cleaned.get('whatsapp_phone')
        ):
            self.add_error('whatsapp_phone', 'Enter a phone number to enable WhatsApp notifications.')
        if cleaned.get('password'):
            from django.contrib.auth.password_validation import validate_password

            try:
                validate_password(cleaned['password'], self.instance)
            except forms.ValidationError as error:
                self.add_error('password', error)
        return cleaned

    def save(self):
        User = get_user_model()
        user = self.instance or User()
        user.username = self.cleaned_data['username']
        user.first_name = self.cleaned_data['first_name']
        user.last_name = self.cleaned_data['last_name']
        user.email = self.cleaned_data['email']
        user.is_active = self.cleaned_data['is_active']
        role = self.cleaned_data['role']
        user.is_staff = role == 'admin'
        user.is_superuser = role == 'admin'
        if self.cleaned_data.get('password'):
            user.set_password(self.cleaned_data['password'])
        user.save()

        if role == 'approver':
            profile, _ = BookingApprover.objects.get_or_create(user=user)
            profile.all_rooms = self.cleaned_data['all_rooms']
            profile.whatsapp_phone = self.cleaned_data.get('whatsapp_phone', '')
            profile.whatsapp_opt_in = self.cleaned_data.get('whatsapp_opt_in', False)
            profile.save()
            profile.rooms.set(self.cleaned_data['rooms'])
        else:
            BookingApprover.objects.filter(user=user).delete()
        return user
