import re
import unicodedata

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from project_options.assets import ASSET_CATEGORY_NAMES, ASSET_COMPANY_CODES, ASSET_DEPARTMENT_CODES

from .models import Asset, AssetImage, AssetNumberSequence, AssetRegistration, AssetRegistrationDailySequence


def asset_number_prefix(company, department, category, purchase_date):
    company_code = ASSET_COMPANY_CODES.get(company)
    department_name = getattr(department, "name", "")
    department_key = "".join(unicodedata.normalize("NFKC", department_name).split())
    department_code = next(
        (code for name, code in ASSET_DEPARTMENT_CODES.items()
         if "".join(unicodedata.normalize("NFKC", name).split()) == department_key),
        None,
    )
    category_key = "".join(unicodedata.normalize("NFKC", category or "").split()).upper()
    category_code = next(
        (code for code, name in ASSET_CATEGORY_NAMES.items()
         if category_key in (code, "".join(unicodedata.normalize("NFKC", name).split()).upper())),
        None,
    )
    missing = []
    if not company_code:
        missing.append(f"公司「{company or '未填寫'}」的代碼")
    if not department_code:
        missing.append(f"部門「{department_name or '未填寫'}」的代碼")
    if not category_code:
        missing.append(f"類別「{category or '未填寫'}」的代碼")
    if not purchase_date:
        missing.append("採購日期")
    if missing:
        return "", f"無法自動編號，缺少{'、'.join(missing)}。"
    return f"{company_code}-{department_code}{category_code}-{purchase_date.year % 100:02d}", ""


def suggest_asset_numbers(company, department, category, purchase_date, count, *, sequences=None):
    if count <= 0:
        return []
    prefix, _ = asset_number_prefix(company, department, category, purchase_date)
    if not prefix:
        return []

    if sequences is None:
        sequences = {}
    if prefix not in sequences:
        # 舊清冊可能依範例使用全形英文字母，亦計入同一組流水號。
        company_part, department_category, year = prefix.split("-")
        fullwidth_letter = chr(ord(department_category[2]) + 0xFEE0)
        fullwidth_prefix = f"{company_part}-{department_category[:2]}{fullwidth_letter}{department_category[3:]}-{year}"
        existing = Asset.objects.filter(
            Q(asset_no__istartswith=prefix) | Q(asset_no__istartswith=fullwidth_prefix)
        ).order_by().values_list("asset_no", flat=True)
        last = AssetNumberSequence.objects.filter(prefix=prefix).values_list(
            "last_sequence", flat=True
        ).first() or 0
        for number in existing:
            suffix = unicodedata.normalize("NFKC", number)[len(prefix):]
            if re.fullmatch(r"[0-9]{3}", suffix):
                last = max(last, int(suffix))
        sequences[prefix] = last
    numbers = []
    while len(numbers) < count and sequences[prefix] < 999:
        sequences[prefix] += 1
        numbers.append(f"{prefix}{sequences[prefix]:03d}")
    return numbers


def remember_asset_number(number):
    normalized = unicodedata.normalize("NFKC", number).upper()
    match = re.fullmatch(r"([A-Z]{3}-[0-9]{2}[A-Z][0-9]{2}-[0-9]{2})([0-9]{3})", normalized)
    if match:
        prefix, suffix = match.groups()
        sequence = int(suffix)
        AssetNumberSequence.objects.get_or_create(prefix=prefix, defaults={"last_sequence": sequence})
        AssetNumberSequence.objects.filter(prefix=prefix, last_sequence__lt=sequence).update(last_sequence=sequence)


def _store_asset_image(image, upload, stored_files):
    image.image.save(upload.name, upload, save=False)
    stored_files.append((image.image.storage, image.image.name))
    image.save()


def _delete_asset_image(image):
    storage, name = image.image.storage, image.image.name
    image.delete()

    def delete_if_unused():
        if not AssetImage.objects.filter(image=name).exists():
            storage.delete(name)

    transaction.on_commit(delete_if_unused)


@transaction.atomic
def delete_asset(pk):
    asset = Asset.objects.select_for_update().get(pk=pk)
    revisions = asset.revision_registrations.all()
    if revisions.filter(status__in=[
        AssetRegistration.Status.PENDING, AssetRegistration.Status.RETURNED,
    ]).exists():
        raise ValidationError("這筆財產仍有未結案的異動申請，請先處理申請再刪除。")

    # Keep the original registration and point it at a remaining asset from the same case.
    registration = getattr(asset, "registration", None)
    if registration is not None:
        registration.asset = registration.created_assets.exclude(pk=pk).order_by("pk").first()
        registration.save(update_fields=["asset"])
    for revision in revisions:
        revision.target_asset = None
        revision.save(update_fields=["target_asset"])

    for image in asset.images.all():
        if image.registration_id:
            image.asset = None
            image.save(update_fields=["asset"])
        else:
            _delete_asset_image(image)

    remember_asset_number(asset.asset_no)
    asset.delete()
    return asset


def create_registered_assets(registration, asset_data, numbers, user, uploads=()):
    stored_files = []
    try:
        with transaction.atomic():
            assets = [
                Asset(
                    **asset_data, asset_no=number, quantity=1, source_registration=registration,
                    created_by=user, updated_by=user,
                )
                for number in numbers
            ]
            assets[0].full_clean(exclude={"asset_no"})
            for asset in assets:
                asset.save()
            first = assets[0]
            registration.asset = first
            close_registration(registration, user, ["asset"])
            registration.images.update(asset=first)
            for upload in uploads:
                _store_asset_image(AssetImage(asset=first), upload, stored_files)
            if len(assets) > 1:
                # Each asset owns its image rows and can remove them independently.
                filenames = list(first.images.values_list("image", flat=True))
                for asset in assets[1:]:
                    AssetImage.objects.bulk_create(
                        AssetImage(asset=asset, image=name) for name in filenames
                    )
        return assets
    except Exception:
        for storage, name in stored_files:
            storage.delete(name)
        raise


def close_registration(registration, user, extra_fields=()):
    registration.status = AssetRegistration.Status.APPROVED
    registration.closed_at = timezone.now()
    registration.approved_by = user
    registration.save(update_fields=["status", "closed_at", "approved_by", "modified_at", *extra_fields])


def save_asset_form(form, user):
    stored_files = []
    try:
        with transaction.atomic():
            asset = form.save(commit=False)
            if not asset.pk:
                asset.created_by = user
            else:
                previous = Asset.objects.select_for_update().get(pk=asset.pk)
                if "asset_no" in form.changed_data and previous.asset_no != asset.asset_no:
                    remember_asset_number(previous.asset_no)
            asset.updated_by = user
            asset.save()
            for upload in form.cleaned_data.get("images", []):
                _store_asset_image(AssetImage(asset=asset), upload, stored_files)
            for image in form.cleaned_data.get("remove_images", []):
                if image.registration_id:
                    image.asset = None
                    image.save(update_fields=["asset"])
                    continue
                _delete_asset_image(image)
        return asset
    except Exception:
        for storage, name in stored_files:
            storage.delete(name)
        raise


def save_registration_images(form, registration):
    stored_files = []
    try:
        for upload in form.cleaned_data.get("images", []):
            _store_asset_image(AssetImage(registration=registration), upload, stored_files)
        for image in form.cleaned_data.get("remove_images", []):
            _delete_asset_image(image)
        if "asset_images_to_remove" in form.cleaned_data:
            registration.asset_images_to_remove.set(
                form.cleaned_data.get("asset_images_to_remove", [])
            )
    except Exception:
        for storage, name in stored_files:
            storage.delete(name)
        raise


def apply_registration_image_changes(registration, asset):
    for image in registration.asset_images_to_remove.select_for_update():
        if image.asset_id != asset.pk:
            continue
        if image.registration_id:
            image.asset = None
            image.save(update_fields=["asset"])
        else:
            _delete_asset_image(image)
    registration.images.update(asset=asset)


def next_registration_case_no():
    """在交易鎖內取得 YYMMDDNNN 格式的每日案件編號。"""
    today = timezone.localdate()
    with transaction.atomic():
        sequence, _ = AssetRegistrationDailySequence.objects.select_for_update().get_or_create(
            sequence_date=today
        )
        if sequence.last_sequence >= 999:
            raise ValidationError("當日資產登記案件已達 999 件上限。")
        sequence.last_sequence += 1
        sequence.save(update_fields=["last_sequence"])
    return f"{today:%y%m%d}{sequence.last_sequence:03d}"
