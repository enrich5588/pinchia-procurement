from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.http import FileResponse, Http404


def asset_image_storage():
    # Images are served through a permission-checked view, never a public media URL.
    return FileSystemStorage(location=getattr(
        settings, "ASSET_IMAGE_ROOT", Path(settings.BASE_DIR) / "private-media" / "assets"
    ))


def asset_image_path(instance, filename):
    if instance.registration_id:
        return f"registrations/{instance.registration_id}/{uuid4().hex}{Path(filename).suffix.lower()}"
    return f"{instance.asset_id}/{uuid4().hex}{Path(filename).suffix.lower()}"


def asset_import_path(instance, filename):
    return f"imports/{instance.created_by_id}/{uuid4().hex}.xlsx"


def rental_equipment_image_path(instance, filename):
    return f"rentals/{instance.equipment_id}/{uuid4().hex}{Path(filename).suffix.lower()}"


def private_image_response(image):
    try:
        response = FileResponse(image.image.open("rb"))
    except FileNotFoundError:
        raise Http404("圖片不存在。")
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
