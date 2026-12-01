from django.core.management.base import BaseCommand

from rooms.views import _expire_pending_bookings


class Command(BaseCommand):
    help = 'Expire pending room requests whose requested end time has passed.'

    def handle(self, *args, **options):
        count = _expire_pending_bookings()
        self.stdout.write(self.style.SUCCESS(f'Expired {count} pending booking request(s).'))
