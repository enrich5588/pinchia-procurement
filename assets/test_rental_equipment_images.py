from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from organization.models import PermissionRule
from organization.testing import OpenPanelsTestCase

from .models import RentalEquipment, RentalEquipmentImage
from .test_images import picture


class RentalEquipmentImageTests(OpenPanelsTestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.image_path = Path(directory)
        self.storage = FileSystemStorage(location=directory)
        self.enterContext(patch.object(RentalEquipmentImage._meta.get_field("image"), "storage", self.storage))
        users = get_user_model().objects
        manager = users.create_user("equipment-image-manager")
        PermissionRule.objects.create(user=manager, permission="assets.manage", effect="allow")
        self.client.force_login(manager)
        self.staff = Client()
        self.staff.force_login(users.create_user("equipment-image-staff"))
        self.create_url = reverse("rental_equipment_create")
        self.catalog_url = reverse("rental_catalog")

    def data(self, **fields):
        return {"code": "PHOTO-01", "name": "照相機", "active": "on", **fields}

    def test_uploads_are_visible_and_existing_images_can_be_managed(self):
        response = self.client.get(self.create_url)
        self.assertContains(response, 'enctype="multipart/form-data"')
        self.assertContains(response, "multiple")
        self.assertRedirects(self.client.post(self.create_url, self.data(images=[picture(), picture()])), self.catalog_url)
        equipment = RentalEquipment.objects.get(code="PHOTO-01")
        first, second = equipment.images.all()
        self.assertNotEqual(first.image.name, second.image.name)
        first_url = reverse("rental_equipment_image", args=[first.pk])
        catalog = self.staff.get(self.catalog_url)
        self.assertContains(catalog, first_url)
        self.assertContains(catalog, reverse("rental_equipment_image", args=[second.pk]))
        thumbnail = self.staff.get(first_url)
        self.assertEqual(thumbnail.status_code, 200)
        self.assertEqual(thumbnail["Content-Type"], "image/png")
        self.assertEqual(thumbnail["Cache-Control"], "private, no-store")
        thumbnail.close()
        self.assertEqual(Client().get(first_url).status_code, 302)

        edit_url = reverse("rental_equipment_edit", args=[equipment.pk])
        self.assertContains(self.client.get(edit_url), "現有圖片")
        self.client.post(edit_url, self.data(images=[picture()]))
        self.assertEqual(equipment.images.count(), 3)
        with self.captureOnCommitCallbacks(execute=True):
            removal = self.client.post(edit_url, self.data(remove_images=[first.pk]))
        self.assertRedirects(removal, self.catalog_url)
        self.assertEqual(equipment.images.count(), 2)
        self.assertFalse(self.storage.exists(first.image.name))
        self.assertTrue(self.storage.exists(second.image.name))
        self.assertEqual(self.staff.post(edit_url, self.data(images=[picture()])).status_code, 403)

        self.client.post(edit_url, self.data(active=""))
        second_url = reverse("rental_equipment_image", args=[second.pk])
        self.assertEqual(self.staff.get(second_url).status_code, 404)
        managed_image = self.client.get(second_url)
        self.assertEqual(managed_image.status_code, 200)
        managed_image.close()

    def test_invalid_batch_keeps_existing_equipment_and_files_unchanged(self):
        file = SimpleUploadedFile("fake.png", b"not an image", content_type="image/png")
        response = self.client.post(self.create_url, self.data(images=[picture(), file]))
        self.assertContains(response, "errorlist")
        self.assertFalse(RentalEquipment.objects.exists())
        self.assertFalse(RentalEquipmentImage.objects.exists())
        self.assertFalse(any(self.image_path.rglob("*")))

    def test_camera_control_accepts_multiple_captures_alongside_gallery_photos(self):
        form = self.client.get(self.create_url)
        self.assertContains(form, 'capture="environment"')
        self.assertContains(form, '<label class="btn secondary" for="id_camera_images">直接拍照</label>', html=True)
        response = self.client.post(self.create_url, self.data(
            images=[picture("gallery.png")], camera_images=[picture("first.png"), picture("second.png")],
        ))
        self.assertRedirects(response, self.catalog_url)
        equipment = RentalEquipment.objects.get(code="PHOTO-01")
        self.assertEqual(equipment.images.count(), 3)
        edit_url = reverse("rental_equipment_edit", args=[equipment.pk])
        self.assertRedirects(self.client.post(edit_url, self.data(camera_images=[picture()])), self.catalog_url)
        self.assertEqual(equipment.images.count(), 4)

    def test_camera_and_gallery_share_the_upload_limit(self):
        response = self.client.post(self.create_url, self.data(
            images=[picture() for _ in range(6)], camera_images=[picture() for _ in range(5)],
        ))
        self.assertContains(response, "拍照與選取的圖片合計最多 10 張。")
        self.assertFalse(RentalEquipmentImage.objects.exists())
        self.assertFalse(any(self.image_path.rglob("*")))

    def test_later_storage_failure_rolls_back_other_photos_and_equipment(self):
        save = self.storage.save

        def simulate_failure(*args, **kwargs):
            if failing_save.call_count == 2:
                raise OSError("image storage failed")
            return save(*args, **kwargs)

        with patch.object(self.storage, "save", side_effect=simulate_failure) as failing_save:
            with self.assertRaisesMessage(OSError, "image storage failed"):
                self.client.post(self.create_url, self.data(images=[picture(), picture()]))
        self.assertFalse(RentalEquipment.objects.exists())
        self.assertFalse(RentalEquipmentImage.objects.exists())
        self.assertFalse(any(path.is_file() for path in self.image_path.rglob("*")))
