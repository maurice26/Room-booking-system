from django.db import migrations


def install_overlap_guards(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == 'sqlite':
        schema_editor.execute('DROP TRIGGER IF EXISTS rooms_booking_no_overlap_insert;')
        schema_editor.execute('DROP TRIGGER IF EXISTS rooms_booking_no_overlap_update;')
        schema_editor.execute(
            '''
            CREATE TRIGGER rooms_booking_no_overlap_insert
            BEFORE INSERT ON rooms_booking
            FOR EACH ROW
            WHEN NEW.status IN ('pending', 'confirmed')
            AND EXISTS (
                SELECT 1 FROM rooms_booking AS existing
                WHERE existing.room_id = NEW.room_id
                  AND existing.status IN ('pending', 'confirmed')
                  AND NEW.start_time < existing.end_time
                  AND NEW.end_time > existing.start_time
            )
            BEGIN
                SELECT RAISE(ABORT, 'Overlapping booking request for room');
            END;
            '''
        )
        schema_editor.execute(
            '''
            CREATE TRIGGER rooms_booking_no_overlap_update
            BEFORE UPDATE OF room_id, start_time, end_time, status ON rooms_booking
            FOR EACH ROW
            WHEN NEW.status IN ('pending', 'confirmed')
            AND EXISTS (
                SELECT 1 FROM rooms_booking AS existing
                WHERE existing.room_id = NEW.room_id
                  AND existing.status IN ('pending', 'confirmed')
                  AND existing.id != NEW.id
                  AND NEW.start_time < existing.end_time
                  AND NEW.end_time > existing.start_time
            )
            BEGIN
                SELECT RAISE(ABORT, 'Overlapping booking request for room');
            END;
            '''
        )
    elif vendor == 'postgresql':
        schema_editor.execute(
            'ALTER TABLE "rooms_booking" DROP CONSTRAINT IF EXISTS '
            '"exclude_overlapping_confirmed_room_bookings"'
        )
        schema_editor.execute(
            'ALTER TABLE "rooms_booking" ADD CONSTRAINT '
            '"exclude_overlapping_confirmed_room_bookings" EXCLUDE USING GIST '
            '("room_id" WITH =, '
            '(TSTZRANGE("start_time", "end_time", \'[)\')) WITH &&) '
            'WHERE ("status" IN (\'pending\', \'confirmed\'))'
        )


def restore_confirmed_only_guard(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == 'sqlite':
        schema_editor.execute('DROP TRIGGER IF EXISTS rooms_booking_no_overlap_insert;')
        schema_editor.execute('DROP TRIGGER IF EXISTS rooms_booking_no_overlap_update;')
        schema_editor.execute(
            '''
            CREATE TRIGGER rooms_booking_no_overlap_insert
            BEFORE INSERT ON rooms_booking
            FOR EACH ROW
            WHEN NEW.status = 'confirmed'
            AND EXISTS (
                SELECT 1 FROM rooms_booking AS existing
                WHERE existing.room_id = NEW.room_id
                  AND existing.status = 'confirmed'
                  AND NEW.start_time < existing.end_time
                  AND NEW.end_time > existing.start_time
            )
            BEGIN
                SELECT RAISE(ABORT, 'Overlapping confirmed booking for room');
            END;
            '''
        )
        schema_editor.execute(
            '''
            CREATE TRIGGER rooms_booking_no_overlap_update
            BEFORE UPDATE OF room_id, start_time, end_time, status ON rooms_booking
            FOR EACH ROW
            WHEN NEW.status = 'confirmed'
            AND EXISTS (
                SELECT 1 FROM rooms_booking AS existing
                WHERE existing.room_id = NEW.room_id
                  AND existing.status = 'confirmed'
                  AND existing.id != NEW.id
                  AND NEW.start_time < existing.end_time
                  AND NEW.end_time > existing.start_time
            )
            BEGIN
                SELECT RAISE(ABORT, 'Overlapping confirmed booking for room');
            END;
            '''
        )
    elif vendor == 'postgresql':
        schema_editor.execute(
            'ALTER TABLE "rooms_booking" DROP CONSTRAINT IF EXISTS '
            '"exclude_overlapping_confirmed_room_bookings"'
        )
        schema_editor.execute(
            'ALTER TABLE "rooms_booking" ADD CONSTRAINT '
            '"exclude_overlapping_confirmed_room_bookings" EXCLUDE USING GIST '
            '("room_id" WITH =, '
            '(TSTZRANGE("start_time", "end_time", \'[)\')) WITH &&) '
            'WHERE ("status" = \'confirmed\')'
        )


class Migration(migrations.Migration):

    dependencies = [
        ('rooms', '0006_booking_approval_status'),
    ]

    operations = [
        migrations.RunPython(install_overlap_guards, restore_confirmed_only_guard),
    ]
