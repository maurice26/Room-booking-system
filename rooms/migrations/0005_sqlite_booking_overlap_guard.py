from django.db import migrations


def add_sqlite_overlap_triggers(apps, schema_editor):
    if schema_editor.connection.vendor != 'sqlite':
        return

    schema_editor.execute(
        '''
        CREATE TRIGGER IF NOT EXISTS rooms_booking_no_overlap_insert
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
        CREATE TRIGGER IF NOT EXISTS rooms_booking_no_overlap_update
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


def remove_sqlite_overlap_triggers(apps, schema_editor):
    if schema_editor.connection.vendor != 'sqlite':
        return

    schema_editor.execute('DROP TRIGGER IF EXISTS rooms_booking_no_overlap_insert;')
    schema_editor.execute('DROP TRIGGER IF EXISTS rooms_booking_no_overlap_update;')


class Migration(migrations.Migration):

    dependencies = [
        ('rooms', '0004_room_key_contact_name_room_key_contact_phone'),
    ]

    operations = [
        migrations.RunPython(add_sqlite_overlap_triggers, remove_sqlite_overlap_triggers),
    ]