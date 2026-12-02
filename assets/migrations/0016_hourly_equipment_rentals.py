from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import migrations, models


TAIPEI = ZoneInfo("Asia/Taipei")


def at_midnight(day):
    return datetime.combine(day, time.min, tzinfo=TAIPEI) if day is not None else None


def to_hours(apps, schema_editor):
    rentals = apps.get_model("assets", "EquipmentRental").objects.using(schema_editor.connection.alias)
    for rental in rentals.iterator(chunk_size=500):
        rental.start_at = at_midnight(rental.start_date)
        # Old bookings occupied the whole due date, including same-day bookings.
        rental.due_at = (
            at_midnight(rental.due_date + timedelta(days=1)) if rental.due_date < date.max
            else datetime.combine(date.max, time.max, tzinfo=TAIPEI)
        )
        rental.checkout_at = at_midnight(rental.checkout_date)
        rental.returned_at = at_midnight(rental.returned_date)
        rental.save(update_fields=["start_at", "due_at", "checkout_at", "returned_at"])


def to_dates(apps, schema_editor):
    rentals = apps.get_model("assets", "EquipmentRental").objects.using(schema_editor.connection.alias)
    for rental in rentals.iterator(chunk_size=500):
        rental.start_date = rental.start_at.astimezone(TAIPEI).date()
        rental.due_date = (rental.due_at.astimezone(TAIPEI) - timedelta(microseconds=1)).date()
        rental.checkout_date = rental.checkout_at.astimezone(TAIPEI).date() if rental.checkout_at else None
        rental.returned_date = rental.returned_at.astimezone(TAIPEI).date() if rental.returned_at else None
        rental.save(update_fields=["start_date", "due_date", "checkout_date", "returned_date"])


class Migration(migrations.Migration):
    dependencies = [("assets", "0015_equipment_rentals")]

    operations = [
        migrations.RemoveConstraint("equipmentrental", "rental_due_on_or_after_start"),
        migrations.RemoveConstraint("equipmentrental", "rental_return_on_or_after_checkout"),
        migrations.AlterField("equipmentrental", "start_date", models.DateField("借用日", null=True)),
        migrations.AlterField("equipmentrental", "due_date", models.DateField("預計歸還日", null=True)),
        migrations.AddField("equipmentrental", "start_at", models.DateTimeField("借用時間", null=True)),
        migrations.AddField("equipmentrental", "due_at", models.DateTimeField("預計歸還時間", null=True)),
        migrations.AddField("equipmentrental", "checkout_at", models.DateTimeField("實際領用時間", null=True, blank=True)),
        migrations.AddField("equipmentrental", "returned_at", models.DateTimeField("實際歸還時間", null=True, blank=True)),
        migrations.RunPython(to_hours, to_dates),
        migrations.RemoveField("equipmentrental", "start_date"),
        migrations.RemoveField("equipmentrental", "due_date"),
        migrations.RemoveField("equipmentrental", "checkout_date"),
        migrations.RemoveField("equipmentrental", "returned_date"),
        migrations.AlterField("equipmentrental", "start_at", models.DateTimeField("借用時間")),
        migrations.AlterField("equipmentrental", "due_at", models.DateTimeField("預計歸還時間")),
        migrations.AddConstraint("equipmentrental", models.CheckConstraint(
            condition=models.Q(due_at__gt=models.F("start_at")), name="rental_due_after_start",
        )),
        migrations.AddConstraint("equipmentrental", models.CheckConstraint(
            condition=models.Q(returned_at__isnull=True) | models.Q(
                checkout_at__isnull=False, returned_at__gte=models.F("checkout_at"),
            ), name="rental_return_on_or_after_checkout",
        )),
    ]
