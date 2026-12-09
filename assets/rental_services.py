from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone

from organization.permission_service import revision_for
from project_options.assets import RENTAL_CLOSE_HOUR, RENTAL_OPEN_HOUR

from .models import EquipmentRental, EquipmentRentalItem, RentalEquipment, RentalEquipmentImage


Status = EquipmentRental.Status
HOUR = timedelta(hours=1)


def save_rental_equipment(form):
    stored_files = []
    equipment = form.save(commit=False)
    try:
        with transaction.atomic():
            if equipment.pk:
                # Serialize edits and file removals before reading the saved equipment state.
                if connection.vendor == "sqlite":
                    RentalEquipment._base_manager.filter(pk=equipment.pk).update(code=F("code"))
                RentalEquipment.objects.select_for_update().get(pk=equipment.pk)
                changed = [field for field in form.changed_data if field not in {"images", "camera_images", "remove_images"}]
                if changed:
                    equipment.save(update_fields=changed)
            else:
                equipment.save()

            for upload in form.cleaned_data["images"] + form.cleaned_data["camera_images"]:
                extension = {"JPEG": "jpg"}.get(upload.image.format, upload.image.format.lower())
                photo = RentalEquipmentImage(equipment=equipment)
                photo.image.save(f"image.{extension}", upload, save=False)
                stored_files.append((photo.image.storage, photo.image.name))
                photo.save()

            remove_ids = [photo.pk for photo in form.cleaned_data.get("remove_images", [])]
            for photo in equipment.images.filter(pk__in=remove_ids):
                storage, filename = photo.image.storage, photo.image.name
                photo.delete()
                transaction.on_commit(lambda s=storage, name=filename: s.delete(name), robust=True)
    except Exception:
        for storage, filename in stored_files:
            storage.delete(filename)
        raise
    return equipment


def rental_week_rows(week_start, entries, now):
    intervals = []
    current_hour_end = now.replace(minute=0, second=0, microsecond=0) + HOUR
    for entry in entries:
        start, end = entry.start_at, entry.due_at
        status, label = entry.status, entry.get_status_display()
        if entry.status == Status.RETURNED:
            start, end = entry.checkout_at, entry.returned_at
        elif entry.status == Status.BORROWED:
            checkout = entry.checkout_at or start
            if checkout >= end:
                status, label = Status.RESERVED, Status.RESERVED.label
            else:
                start = min(start, checkout)
            if end <= now:
                intervals.append((max(end, checkout), current_hour_end, entry.borrower_name, "overdue", "逾期未還"))
        intervals.append((start, end, entry.borrower_name, status, label))

    rows = []
    for hour in range(RENTAL_OPEN_HOUR, RENTAL_CLOSE_HOUR):
        cells = []
        for day in range(7):
            slot = week_start + timedelta(days=day, hours=hour)
            cells.append({
                "time": slot,
                "rentals": [
                    {"borrower": borrower, "status": status, "label": label}
                    for start, end, borrower, status, label in intervals
                    if start < slot + HOUR and (end > slot or start == end == slot)
                ],
            })
        rows.append({"label": f"{hour:02}:00", "cells": cells})
    return rows


def conflicting_equipment(start, due, *, excluding=None):
    overlapping = (
        Q(rental__status__in=[Status.RESERVED, Status.BORROWED], rental__start_at__lt=due, rental__due_at__gt=start)
        | Q(rental__status=Status.BORROWED, rental__checkout_at__lt=due, rental__due_at__gt=start)
        | Q(rental__status=Status.RETURNED, rental__checkout_at__lt=due, rental__returned_at__gt=start)
    )
    now = timezone.now()
    if start <= now:
        overlapping |= Q(rental__status=Status.BORROWED, rental__due_at__lte=now, rental__checkout_at__lt=due)
    conflicts = EquipmentRentalItem.objects.filter(overlapping)
    if excluding is not None:
        conflicts = conflicts.exclude(rental_id=excluding)
    return conflicts.order_by().values("equipment_id")


def check_rental_conflicts(start, due, equipment_ids, *, excluding=None):
    conflicts = list(RentalEquipment.objects.filter(pk__in=equipment_ids).filter(
        pk__in=conflicting_equipment(start, due, excluding=excluding),
    ))
    if conflicts:
        raise ValidationError("所選時段與以下設備的租借紀錄衝突：" + "、".join(map(str, conflicts)))


def add_rental_items(rental, equipment):
    EquipmentRentalItem.objects.bulk_create([
        EquipmentRentalItem(rental=rental, equipment=item, equipment_label=str(item), accessories=item.accessories)
        for item in equipment
    ])


@transaction.atomic
def create_rental(form, applicant):
    rental = form.save(commit=False)
    rental.applicant = applicant
    selected = [item.pk for item in form.cleaned_data["equipment"]]
    rental.save()
    equipment = list(RentalEquipment.objects.select_for_update().filter(pk__in=selected).order_by("pk"))
    if len(equipment) != len(selected) or any(not unit.active for unit in equipment):
        raise ValidationError("所選設備已停止開放租借，請更新選擇。")
    check_rental_conflicts(rental.start_at, rental.due_at, selected)
    add_rental_items(rental, equipment)
    return rental


def lock_rental(pk, *, applicant=None):
    lookup = {"pk": pk}
    if applicant is not None:
        lookup["applicant"] = applicant
    if connection.vendor == "sqlite":
        # SQLite has no row locks. Acquire its write lock before reading transaction state.
        EquipmentRental._base_manager.filter(**lookup).update(status=F("status"))
    return get_object_or_404(EquipmentRental.objects.select_for_update(), **lookup)


RENTAL_EDIT_FIELDS = ("borrower_name", "contact_phone", "purpose", "start_at", "due_at")


def rental_revision(rental, equipment_ids):
    return revision_for({
        "values": [str(getattr(rental, field)) for field in RENTAL_EDIT_FIELDS],
        "status": rental.status,
        "equipment": sorted(equipment_ids),
    })


@transaction.atomic
def update_rental(form):
    rental = lock_rental(form.instance.pk)
    current_ids = set(rental.items.values_list("equipment_id", flat=True))
    data = form.cleaned_data
    if rental_revision(rental, current_ids) != data["revision"]:
        raise ValidationError("這張租借單已變更，請重新載入後再編輯。")

    changes = {field: data[field] for field in RENTAL_EDIT_FIELDS
               if field in data and data[field] != getattr(rental, field)}
    selected_ids = {unit.pk for unit in data["equipment"]} if "equipment" in data else current_ids
    added_ids = selected_ids - current_ids
    if selected_ids != current_ids or {"start_at", "due_at"} & changes.keys():
        units = list(RentalEquipment.objects.select_for_update().filter(
            pk__in=current_ids | selected_ids,
        ).order_by("pk"))
        added = [unit for unit in units if unit.pk in added_ids and unit.active]
        if len(added) != len(added_ids):
            raise ValidationError("新增的設備已停止開放租借，請更新選擇。")
        start = changes.get("start_at", rental.start_at)
        due = changes.get("due_at", rental.due_at)
        check_rental_conflicts(start, due, selected_ids, excluding=rental.pk)
        rental.items.filter(equipment_id__in=current_ids - selected_ids).delete()
        add_rental_items(rental, added)

    if changes:
        for field, value in changes.items():
            setattr(rental, field, value)
        rental.save(update_fields=changes.keys())
    return rental


TRANSITIONS = {
    "checkout": ({Status.RESERVED}, Status.BORROWED, "已登記設備領用。"),
    "return": ({Status.BORROWED}, Status.RETURNED, "已登記設備歸還。"),
    "cancel": ({Status.RESERVED}, Status.CANCELLED, "已取消設備租借。"),
}


@transaction.atomic
def change_rental(pk, action, actor, manager, data):
    if not manager and action != "cancel":
        raise PermissionDenied
    rental = lock_rental(pk, applicant=None if manager else actor)
    allowed, target, _ = TRANSITIONS[action]
    if rental.status not in allowed:
        raise ValidationError("案件狀態已變更，請重新確認後再操作。")

    equipment = RentalEquipment.objects.filter(pk__in=rental.items.order_by().values("equipment_id")).order_by("pk")
    # Lock equipment in a fixed order so two orders sharing a unit serialize their checks.
    list(equipment.select_for_update())
    now = timezone.now()
    if action == "checkout":
        if EquipmentRentalItem.objects.filter(
            equipment__in=equipment, rental__status=Status.BORROWED,
        ).exists():
            raise ValidationError("有設備仍未歸還，請確認歸還後再辦理領用。")
        rental.checkout_at = now.replace(second=0, microsecond=0)
    elif action == "return":
        if not rental.checkout_at <= data["returned_at"] <= now:
            raise ValidationError("實際歸還時間須介於實際領用時間與現在之間。")

    for field, value in data.items():
        setattr(rental, field, value)
    rental.status = target
    rental.save()
