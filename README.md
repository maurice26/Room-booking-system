# Room Booking (QR Door Sign System)

A Django app for booking meeting/rooms via a QR code pinned on the door.

## What it does

- Each **Room** has a capacity, seat type, resources (TV, projector, whiteboard,
  WiFi + password, etc.), and key pickup/return locations.
- Every room automatically gets a **QR code** pointing to its public status page
  (`/r/<room-id>/`). Print it from `/r/<room-id>/qr/` and pin it on the door.
- Scanning the code shows: whether the room is **currently booked** (and until
  when, by whom), the day's schedule, **free windows** available for booking,
  and a **"Book this room"** button.
- While a room has an **active booking**, the scan page also shows an embedded
  **attendance form** — people in the session sign in with their name (and
  optional email), and the list of attendees is visible on the page and in the
  admin.
- No login required to view a room's status, book it, or sign attendance —
  it's meant to be used straight from a phone camera. Superusers manage the
  system from the themed management frontend or Django admin.

## Project layout

```
roombooking/
  roombooking/        # project settings, urls
  rooms/
    models.py          # Room, Booking, Attendance
    views.py            # public scan page, booking form, attendance, QR print
    forms.py
    utils.py            # QR code generation, free-window calculation
    signals.py           # auto-generates QR code when a Room is saved
    admin.py
    templates/rooms/
```

## Setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

The home page at `http://127.0.0.1:8000/` is the public room directory, where
visitors can search rooms and continue to room status or booking. Staff sign in
at `http://127.0.0.1:8000/staff/login/`; the dashboard is at
`http://127.0.0.1:8000/dashboard/`. Only an active superuser can access the
management frontend at `http://127.0.0.1:8000/manage/` or the admin site at
`http://127.0.0.1:8000/admin/`.

Use the management frontend to create and update rooms (capacity, seating,
TV/WiFi, key locations, key-holder name and phone number, etc.), bookings,
attendance, users, and booking approvers. The QR code image is generated
automatically. The key-holder phone appears as a tap-to-call link on the room
page and booking details. Create accounts and assign administrator or
room-scoped approver roles in **Users and roles**. Active approvers can review
booking requests at
`http://127.0.0.1:8000/approvals/`; only superusers can access Django admin.

`http://127.0.0.1:8000/r/<room-id>/qr/` to print a door sign for a room.

## Important: set SITE_URL before printing QR codes for real use

The QR code encodes an absolute URL built from the `SITE_URL` setting
(`roombooking/settings.py`), so phones scanning the printed sign can reach it.
For local testing this defaults to `http://127.0.0.1:8000`, which only works
on the same machine. Before deploying, set it to your real public domain,
e.g.:

```bash
export SITE_URL="https://booking.yourcompany.com"
```

Then re-save each Room in the admin (or run a small script) so the QR image
is regenerated with the correct URL.

### Testing QR scans from a phone on your local Wi-Fi

For development, find this computer's LAN IP with `hostname -I`, stop the
current server, and restart it with the LAN address in `SITE_URL`:

```bash
export SITE_URL="http://<LAN-IP>:8001"
python manage.py runserver 0.0.0.0:8001
```

Connect the phone to the same trusted Wi-Fi and open the QR print page at
`http://<LAN-IP>:8001/r/<room-id>/qr/`. To update existing QR images, select
the rooms in Django admin and choose **Regenerate QR codes from current
SITE_URL** from the actions menu. New rooms get a QR code automatically when
saved. The development server is not suitable for public production access;
use the production HTTPS domain for deployed QR codes.

## Booking approval and email notifications

New booking submissions require the booker's email address and start in
**Pending approval**. Pending requests reserve their time slots so another
request cannot take the same room and time. Public room pages only show
approved bookings. Active staff reviewers can view requester, room, purpose,
date/time, capacity, and facilities at `/approvals/`, then approve or reject
each request. After submitting, the requester sees that the booking is waiting
for an approver. The requester receives an email when the request is submitted
and another email after the reviewer decides. Approver notification emails
include Approve and Reject buttons; approvers must sign in and confirm their
decision. If a room has no building/floor location, its room name is shown as
the location. Approved requests become confirmed bookings; rejected requests
release their time slot.

Superusers manage reviewers in the management frontend under **Users and
roles** or Django admin under **Booking approvers**. Choose either **All
rooms** or one or more assigned rooms.
Reviewers sign in at `/staff/login/` and use the **Review bookings** link or
open `/approvals/` directly. They do not need Django staff or admin privileges;
their explicit approver assignment controls access. A reviewer only sees and
decides requests for assigned rooms. Superusers can review all rooms.

The booking form collects an optional WhatsApp number and explicit opt-in from
the requester. Approvers can provide a number and opt in under **Users and
roles**. Opted-in requesters receive booking updates; opted-in approvers receive
new request details. See the local gateway setup below.


4. On `/manage/users/`, edit each approver, add their international phone
   number, and enable WhatsApp opt-in. When booking, the requester must enter
   their number and check the WhatsApp consent box. A booking is still saved
   if the gateway is offline; the page reports that opted-in WhatsApp messages
   could not be sent.

The gateway listens on `127.0.0.1:3010` by default and requires the shared
secret for sends. Do not expose this port to the public internet. The shared
secret and linked-device session are credentials; keep them out of source
control and logs.

Pending requests automatically expire once their requested end time has
passed. Expiration preserves the booking in history, releases its time slot,
and emails the requester. The approval dashboard also expires overdue requests
when opened, but production should schedule the command below so expiration
does not depend on someone visiting the dashboard:

```bash
docker exec roombooking python manage.py expire_pending_bookings
```

For Docker deployments, add this line to the host's crontab (`crontab -e`) to
run it every minute:

```cron
* * * * * /usr/bin/docker exec roombooking python manage.py expire_pending_bookings >> /var/log/roombooking-expiry.log 2>&1
```

Booking request notifications are sent to the requester and active, non-admin
approver accounts assigned to that room (or assigned to all rooms). Admins are
not sent booking request notifications. The location in these emails comes
from the room's building and floor.

Configure SMTP through environment variables; do not commit real credentials
to source control:

```bash
DJANGO_EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_HOST_USER=support@kchs.ac.ke
EMAIL_HOST_PASSWORD=<provider-app-password>
EMAIL_USE_TLS=True
EMAIL_USE_SSL=False
DEFAULT_FROM_EMAIL=support@kchs.ac.ke
```

Store these values in the server's protected environment file, never in source
control. For Google Workspace, use an app password where allowed and confirm
the organization permits SMTP access for this mailbox. If SMTP is disabled or
blocked, ask the mail administrator for an approved relay or API-based
provider. Recreate the app container after changing environment values. If
SMTP is unavailable, the request remains pending and can still be reviewed in
the dashboard; the page reports email delivery failure. SMTP network
operations made during web requests use a short timeout so an unresponsive
mail server cannot hold a Gunicorn worker for its full request timeout.

The booking form uses non-editable time fields with hour, minute, and AM/PM
selectors and submits a consistent 24-hour time value. The room status page refreshes every minute when
it is visible and no attendance field is being edited. Ended bookings
disappear from its public schedule; records remain in the admin booking
history. Pending and confirmed booking overlaps are rejected by the
application and protected by database constraints/triggers, including when
two requests arrive concurrently.

## Working hours for "free windows"

The scan page computes free booking windows within working hours, set via:

```python
BOOKING_DAY_START_HOUR = 7   # 07:00
BOOKING_DAY_END_HOUR = 19    # 19:00
```

in `settings.py` (or the `BOOKING_DAY_START_HOUR` / `BOOKING_DAY_END_HOUR`
environment variables).

## Booking rules, cancellation, and request limits

Bookings must be in the future, within the configured working hours, and
inside the selected free window. The server rechecks availability when the
form is submitted. Each request redirects to a private confirmation URL; keep
that URL to view the request or cancel it. Cancellation is a CSRF-protected
POST and does not require an account.

Booking submissions are limited to 5 per IP per hour, and attendance
submissions to 10 per IP per hour. For a single local development process, the
default cache is sufficient. For multiple workers or application servers, use
a shared Redis cache so all workers enforce the same limits:

```bash
export REDIS_URL="redis://127.0.0.1:6379/1"
```

## PostgreSQL overlap protection

SQLite remains the default for local development. For production, configure
PostgreSQL before running migrations:

```bash
export DJANGO_DB_ENGINE="postgresql"
export POSTGRES_DB="roombooking"
export POSTGRES_USER="roombooking"
export POSTGRES_PASSWORD="change-this"
export POSTGRES_HOST="localhost"
export POSTGRES_PORT="5432"
python manage.py migrate
```

The migration enables PostgreSQL's `btree_gist` extension and adds a database
exclusion constraint preventing overlapping confirmed bookings for the same
room. The database user must be allowed to create the extension, or a database
administrator must enable it first. Existing overlapping confirmed bookings
must be resolved before applying the constraint. Selecting PostgreSQL does
not copy data from the SQLite database; migrate existing data separately.

## Extending this

Ideas for a v2, not implemented here to keep things simple:
- Require login for booking (swap the open `booked_by_name` field for
  `request.user`), and add per-department room visibility.
- Email/SMS confirmation and reminders (e.g. via Celery + Twilio/SendGrid).
- Auto-cancel bookings if nobody signs attendance within e.g. 15 minutes.
- A real "key" tracking model (who currently holds the key) instead of just
  displaying pickup/return locations as text.
- REST API (Django REST Framework) if you want a native mobile scanning app
  instead of the mobile web page.

## Production notes

Before deploying: set `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=False`,
`DJANGO_ALLOWED_HOSTS`, switch off SQLite for Postgres, and serve static/media
via whitenoise or a proper web server / object storage. SQLite waits up to 20
seconds for a short write lock, but it is not suitable for a multi-worker
production deployment; use PostgreSQL to avoid database-wide write contention.

### Docker Compose deployment on a Linux VPS

The included `Dockerfile`, `docker-compose.yml`, and `Caddyfile` run Django
with PostgreSQL and Redis. Caddy obtains HTTPS certificates automatically.
Point a DNS `A` record for your domain at the VPS public IP and allow inbound
ports 80 and 443 in the VPS firewall before starting.

```bash
cp .env.example .env
openssl rand -hex 48
```

Edit `.env`: set `SITE_DOMAIN` to your real domain, paste a newly generated
random value into `DJANGO_SECRET_KEY`, generate a separate random value for
`POSTGRES_PASSWORD` (run `openssl rand -hex 32` for that value), and set the
SMTP values if booking emails are required.
Keep `.env` private; it is excluded from Git and Docker build context.

Start the application from the project directory:

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f web
docker compose exec web python manage.py createsuperuser
```

Open `https://your-domain/`, then add rooms in the admin. To regenerate QR
codes with the production domain, use the **Regenerate QR codes from current
SITE_URL** action in Django admin. Back up the `postgres_data` and
`media_data` Docker volumes regularly. To deploy code updates, run
`docker compose up -d --build`; to stop the services, run
`docker compose down` (do not add `-v`, which deletes persistent data).
