from organization.audit_models import AuditedModel
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models

from organization.models import Department, user_department
from project_options.assets import AssetCategory, AssetRegistrationStatus
from .storage import asset_image_path, asset_image_storage, asset_import_path, rental_equipment_image_path


class AssetCompany(models.TextChoices):
    PINJIA_DEVELOPMENT = "品嘉建設", "品嘉建設"
    PINJIA_CONSTRUCTION = "品嘉營造", "品嘉營造"
    PINJIA_ASSET = "品佳資產", "品佳資產"
    VENDOR_EQUIPMENT = "廠商設備", "廠商設備"
    OTHER = "其他", "其他"


def calculate_asset_total(unit_price, business_tax):
    return Decimal(str(unit_price or 0)) + Decimal(str(business_tax or 0))


class Asset(AuditedModel):
    Company = AssetCompany
    Category = AssetCategory

    asset_no = models.CharField("財產編號", max_length=50, unique=True)
    name = models.CharField("財產名稱", max_length=200)
    company = models.CharField(
        "公司", max_length=20, choices=Company.choices,
        default=Company.PINJIA_DEVELOPMENT,
    )
    category = models.CharField("財產類別", max_length=100)
    brand = models.CharField("廠牌", max_length=100, blank=True)
    specification = models.CharField("財產規格型號", max_length=255, blank=True)
    accessories = models.TextField("配件", blank=True)
    quantity = models.PositiveIntegerField(
        "數量", default=1, validators=[MinValueValidator(1)]
    )
    unit_price = models.DecimalField(
        "單價", max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0"))],
    )
    business_tax = models.DecimalField(
        "營業稅", max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0"))],
    )
    total = models.DecimalField(
        "合計", max_digits=13, decimal_places=2, default=0, editable=False
    )
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="assets", verbose_name="所屬部門", null=True, blank=True
    )
    custodian = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="assets_in_custody",
        null=True,
        blank=True,
        verbose_name="保管人員",
    )
    purchase_date = models.DateField("採購日期")
    useful_life_years = models.PositiveSmallIntegerField(
        "使用年限（年）", null=True, blank=True
    )
    notes = models.TextField("備註（保固期限等）", blank=True)
    source_registration = models.ForeignKey(
        "AssetRegistration", on_delete=models.PROTECT, null=True, blank=True,
        related_name="created_assets", verbose_name="來源登記", editable=False,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_assets",
        verbose_name="建立者",
    )
    created_at = models.DateTimeField("建立日期", auto_now_add=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="updated_assets",
        verbose_name="最後修改者",
    )
    updated_at = models.DateTimeField("修改日期", auto_now=True)

    class Meta:
        verbose_name = "公司財產"
        verbose_name_plural = "公司財產"
        ordering = ["department__name", "asset_no"]

    def __str__(self):
        return f"{self.asset_no} {self.name}"

    def save(self, *args, **kwargs):
        if self.updated_by_id is None and self.created_by_id is not None:
            self.updated_by_id = self.created_by_id
        self.total = calculate_asset_total(self.unit_price, self.business_tax)
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.department_id and self.custodian and user_department(self.custodian) != self.department:
            raise ValidationError({"custodian": "保管人員必須屬於財產的所屬部門。"})


class RentalEquipment(AuditedModel):
    code = models.CharField("設備編號", max_length=50, unique=True)
    name = models.CharField("設備名稱", max_length=100)
    specification = models.CharField("型號／識別", max_length=150, blank=True)
    accessories = models.CharField("隨附配件", max_length=250, blank=True)
    notes = models.TextField("備註", blank=True)
    active = models.BooleanField("開放租借", default=True)

    class Meta:
        ordering = ["code"]
        verbose_name = "可租借設備"
        verbose_name_plural = "可租借設備"

    def __str__(self):
        return " · ".join(filter(None, [self.code, self.name, self.specification]))


class RentalEquipmentImage(AuditedModel):
    equipment = models.ForeignKey(RentalEquipment, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField("圖片", storage=asset_image_storage, upload_to=rental_equipment_image_path)

    class Meta:
        ordering = ["pk"]
        verbose_name = "租借設備圖片"
        verbose_name_plural = "租借設備圖片"

    def __str__(self):
        return f"{self._meta.verbose_name} #{self.pk}"


class EquipmentRental(AuditedModel):
    class Status(models.TextChoices):
        RESERVED = "reserved", "已預約"
        BORROWED = "borrowed", "借用中"
        RETURNED = "returned", "已歸還"
        CANCELLED = "cancelled", "已取消"

    applicant = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    borrower_name = models.CharField("租借人", max_length=100)
    contact_phone = models.CharField("聯絡電話", max_length=50)
    start_at = models.DateTimeField("借用時間")
    due_at = models.DateTimeField("預計歸還時間")
    purpose = models.TextField("借用用途", max_length=1000)
    status = models.CharField("狀態", max_length=12, choices=Status.choices, default=Status.RESERVED)
    checkout_at = models.DateTimeField("實際領用時間", null=True, blank=True)
    returned_at = models.DateTimeField("實際歸還時間", null=True, blank=True)
    returned_by_name = models.CharField("歸還人", max_length=100, blank=True)
    return_condition = models.TextField("歸還狀況", max_length=1000, blank=True)
    cancellation_reason = models.CharField("取消原因", max_length=300, blank=True)
    created_at = models.DateTimeField("申請時間", auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "設備租借單"
        verbose_name_plural = "設備租借單"
        constraints = [
            models.CheckConstraint(condition=models.Q(due_at__gt=models.F("start_at")),
                                   name="rental_due_after_start"),
            models.CheckConstraint(condition=models.Q(returned_at__isnull=True) | models.Q(
                checkout_at__isnull=False, returned_at__gte=models.F("checkout_at")
            ), name="rental_return_on_or_after_checkout"),
        ]

    @property
    def number(self):
        return f"RL-{self.pk:06d}"

    def __str__(self):
        return self.number


class EquipmentRentalItem(AuditedModel):
    rental = models.ForeignKey(EquipmentRental, on_delete=models.CASCADE, related_name="items")
    equipment = models.ForeignKey(RentalEquipment, on_delete=models.PROTECT, related_name="rental_items")
    equipment_label = models.CharField("設備名稱與型號", max_length=310)
    accessories = models.CharField("隨附配件", max_length=250, blank=True)

    class Meta:
        ordering = ["equipment_label", "pk"]
        constraints = [models.UniqueConstraint(fields=["rental", "equipment"], name="unique_rental_equipment")]

    def __str__(self):
        return self.equipment_label


class AssetImage(AuditedModel):
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="images", null=True, blank=True)
    registration = models.ForeignKey(
        "AssetRegistration", on_delete=models.SET_NULL, related_name="images", null=True, blank=True,
    )
    image = models.ImageField("圖片", storage=asset_image_storage, upload_to=asset_image_path)
    uploaded_at = models.DateTimeField("上傳時間", auto_now_add=True)

    class Meta:
        ordering = ["pk"]
        verbose_name = "財產圖片"
        verbose_name_plural = "財產圖片"


class AssetImportBatch(AuditedModel):
    class ImportType(models.TextChoices):
        ASSET = "asset", "財產清冊"
        REGISTRATION = "registration", "資產登記"

    import_type = models.CharField(
        "匯入類型", max_length=20, choices=ImportType.choices,
        default=ImportType.ASSET,
    )
    source_file = models.FileField(
        "Excel 暫存檔", storage=asset_image_storage, upload_to=asset_import_path
    )
    overwrite_existing = models.BooleanField("依財產編號覆蓋", default=False)
    testing_compatibility = models.BooleanField("測試環境批次", default=False)
    source_filename = models.CharField("原始檔名", max_length=255)
    rows = models.JSONField("預覽資料", default=list)
    skipped = models.JSONField("跳過資料", default=list)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name="asset_import_batches", verbose_name="建立者",
    )
    created_at = models.DateTimeField("建立時間", auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "財產批量匯入暫存"
        verbose_name_plural = "財產批量匯入暫存"


class AssetRegistrationDailySequence(models.Model):
    sequence_date = models.DateField("日期", unique=True)
    last_sequence = models.PositiveSmallIntegerField("最後流水號", default=0)

    class Meta:
        verbose_name = "資產登記每日流水號"
        verbose_name_plural = "資產登記每日流水號"


class AssetNumberSequence(models.Model):
    prefix = models.CharField(max_length=12, primary_key=True)
    last_sequence = models.PositiveSmallIntegerField()


class AssetRegistration(AuditedModel):
    Status = AssetRegistrationStatus
    Company = AssetCompany

    case_no = models.CharField("案件編號", max_length=9, unique=True, editable=False)
    name = models.CharField("財產名稱", max_length=200)
    company = models.CharField(
        "公司", max_length=20, choices=Company.choices,
        default=Company.PINJIA_DEVELOPMENT,
    )
    category = models.CharField("財產類別", max_length=100)
    brand = models.CharField("廠牌", max_length=100, blank=True)
    specification = models.CharField("財產規格型號", max_length=255, blank=True)
    accessories = models.TextField("配件", blank=True)
    quantity = models.PositiveIntegerField(
        "數量", default=1, validators=[MinValueValidator(1)]
    )
    unit_price = models.DecimalField(
        "單價", max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0"))],
    )
    business_tax = models.DecimalField(
        "營業稅", max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0"))],
    )
    total = models.DecimalField(
        "合計", max_digits=22, decimal_places=2, default=0, editable=False
    )
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="asset_registrations",
        verbose_name="所屬部門", null=True, blank=True,
    )
    custodian = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="asset_registration_custody", verbose_name="保管人員",
        null=True, blank=True,
    )
    purchase_date = models.DateField("採購日期")
    useful_life_years = models.PositiveSmallIntegerField(
        "使用年限（年）", null=True, blank=True
    )
    notes = models.TextField("備註（保固期限等）", blank=True)
    status = models.CharField(
        "狀態", max_length=12, choices=Status.choices, default=Status.PENDING
    )
    applied_at = models.DateTimeField("申請日期", auto_now_add=True)
    applicant = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="asset_registrations", verbose_name="申請人",
    )
    modified_at = models.DateTimeField("修改日期", auto_now=True)
    closed_at = models.DateTimeField("結案日期", null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="approved_asset_registrations", verbose_name="核准人員",
    )
    asset = models.OneToOneField(
        Asset, on_delete=models.PROTECT, null=True, blank=True,
        related_name="registration", verbose_name="建立的公司財產",
    )
    target_asset = models.ForeignKey(
        Asset, on_delete=models.PROTECT, null=True, blank=True,
        related_name="revision_registrations", verbose_name="異動的公司財產",
    )
    asset_images_to_remove = models.ManyToManyField(
        AssetImage, blank=True, related_name="removal_requests",
        verbose_name="核准後移除的財產圖片",
    )

    class Meta:
        verbose_name = "資產登記申請"
        verbose_name_plural = "資產登記申請"
        ordering = ["-applied_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["target_asset"],
                condition=models.Q(
                    target_asset__isnull=False,
                    status__in=[
                        AssetRegistrationStatus.PENDING,
                        AssetRegistrationStatus.RETURNED,
                    ],
                ),
                name="unique_active_asset_revision",
            ),
        ]

    def __str__(self):
        return f"{self.case_no} {self.name}"

    def save(self, *args, **kwargs):
        self.total = calculate_asset_total(self.unit_price, self.business_tax) * self.quantity
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and {"unit_price", "business_tax", "quantity"}.intersection(update_fields):
            kwargs["update_fields"] = {*update_fields, "total"}
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.department_id and self.custodian_id and user_department(self.custodian) != self.department:
            raise ValidationError({"custodian": "保管人員必須屬於所選部門。"})
