from django.db import migrations


DEPARTMENT_NAMES = (
    "公用",
    "高階主管(胡董、徐律師、高總)",
    "董事長室",
    "總經理室",
    "財會部",
    "品牌策略部",
    "營銷事業部",
    "客服與客戶關係部",
    "管理與事業發展部",
    "土地開發一部",
    "土地開發二部",
    "開發事業部",
    "創新研發部",
    "專案一組",
    "專案二組",
    "專案三組",
    "工程顧問部",
    "都更計畫部",
    "採購部",
    "工程事業處",
    "AI資訊部",
)


def seed_asset_departments(apps, schema_editor):
    department = apps.get_model("platform_stub", "Department")
    permission_rule = apps.get_model("platform_stub", "PermissionRule")
    alias = schema_editor.connection.alias
    for name in DEPARTMENT_NAMES:
        row, created = department.objects.using(alias).get_or_create(name=name)
        # Historical models do not run the Department creation signal.
        if created and name == "管理與事業發展部":
            permission_rule.objects.using(alias).bulk_create([
                permission_rule(department_id=row.pk, permission=code, effect="allow")
                for code in (
                    "supplies.manage", "equipment.manage", "assets.manage",
                    "registrations.manage", "collaboration.manage",
                )
            ])


class Migration(migrations.Migration):
    dependencies = [
        ("assets", "0019_rental_equipment_notes_and_order"),
        ("platform_stub", "0009_operationlog"),
    ]

    operations = [
        migrations.RunPython(seed_asset_departments, migrations.RunPython.noop),
    ]
