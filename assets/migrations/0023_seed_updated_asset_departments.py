from django.db import migrations


def seed_updated_departments(apps, schema_editor):
    department = apps.get_model("platform_stub", "Department")
    departments = department.objects.using(schema_editor.connection.alias)
    for name in (
        "都市更新開發一部",
        "都市更新開發二部",
        "工程事業部",
        "都市更新開發三部",
        "都市更新開發四部",
    ):
        departments.get_or_create(name=name)


class Migration(migrations.Migration):
    dependencies = [
        ("assets", "0022_registration_quantity_total"),
    ]

    operations = [
        migrations.RunPython(seed_updated_departments, migrations.RunPython.noop),
    ]
