from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Case, When
from django.forms import BaseFormSet, formset_factory

from organization.models import Department, user_department
from project_options.assets import ASSET_CATEGORY_NAMES, ASSET_DEPARTMENT_CODES

from .display import custodian_label
from .models import Asset, AssetImage, AssetRegistration, calculate_asset_total
from .services import asset_number_prefix, suggest_asset_numbers


MAX_IMAGE_UPLOADS = 10
MAX_IMAGE_BYTES = 5 * 1024 * 1024
ASSET_NUMBER_SOURCE_FIELDS = ("company", "department", "category", "purchase_date")
REGISTRATION_TOTAL_HELP = "合計為（單價＋營業稅）× 數量，由系統自動計算。"


def asset_category_field(current_category):
    choices = [("", "請選擇財產類別")]
    choices.extend((name, f"{code} {name}") for code, name in ASSET_CATEGORY_NAMES.items())
    if current_category and current_category not in ASSET_CATEGORY_NAMES.values():
        label = dict(Asset.Category.choices).get(current_category, current_category)
        choices.append((current_category, f"{label}（原有類別）"))
    return forms.ChoiceField(label="財產類別", choices=choices)


class MultipleImageInput(forms.FileInput):
    allow_multiple_selected = True


class MultipleImageField(forms.ImageField):
    widget = MultipleImageInput(attrs={"accept": "image/jpeg,image/png,image/webp,image/gif"})

    def clean(self, data, initial=None):
        if not data:
            return []
        files = data if isinstance(data, (list, tuple)) else [data]
        if len(files) > MAX_IMAGE_UPLOADS:
            raise forms.ValidationError("每次最多上傳 10 張圖片。")
        cleaned = []
        for upload in files:
            if upload.size > MAX_IMAGE_BYTES:
                raise forms.ValidationError("每張圖片不可超過 5 MB。")
            image = super().clean(upload, initial)
            if image.image.format not in {"JPEG", "PNG", "WEBP", "GIF"}:
                raise forms.ValidationError("僅支援 JPG、PNG、WebP 與 GIF 圖片。")
            cleaned.append(image)
        return cleaned


def asset_number_count_error(count, quantity):
    return f"財產數量為 {quantity} 件，已填寫 {count} 組財產編號。每件財產需有一組編號。"


class AssetNumberLinesField(forms.CharField):
    def __init__(self):
        super().__init__(
            label="財產編號", required=False,
            widget=forms.Textarea(attrs={"rows": 3, "data-asset-number-lines": ""}),
            help_text="每行一組財產編號。",
        )

    def clean(self, value):
        lines = super().clean(value).replace("\r\n", "\n").replace("\r", "\n").split("\n")
        numbers = [line.strip().upper() for line in lines if line.strip()]
        if any(len(number) > 50 for number in numbers):
            raise forms.ValidationError("每組財產編號最多 50 個字元。")
        return numbers


class CustodianSelect(forms.Select):
    template_name = "assets/widgets/custodian_select.html"


class CustodianChoiceField(forms.ModelChoiceField):
    def __init__(self, *, empty_label="部門資產（共用資源）"):
        super().__init__(
            label="保管人員", queryset=get_user_model().objects.none(),
            required=False, empty_label=empty_label,
            widget=CustodianSelect(attrs={"class": "custodian-select"}),
        )

    def label_from_instance(self, user):
        return custodian_label(user, rich=True)


def asset_custodian_choices(department):
    department_id = getattr(department, "pk", department)
    try:
        department_id = int(department_id)
    except (TypeError, ValueError):
        return get_user_model().objects.none()
    if not 0 < department_id < 2**63:
        return get_user_model().objects.none()
    return get_user_model().objects.filter(profile__department_id=department_id).order_by("username")


class AssetForm(forms.ModelForm):
    custodian = CustodianChoiceField()
    total = forms.DecimalField(
        label="合計", required=False, disabled=True, decimal_places=2,
        widget=forms.NumberInput(attrs={"readonly": True, "data-asset-total": ""}),
        help_text="由單價與營業稅自動加總，無法修改。",
    )
    images = MultipleImageField(
        label="上傳財產圖片", required=False,
        help_text="可一次選取多張 JPG、PNG、WebP 或 GIF；每張最多 5 MB，每次最多 10 張。",
    )
    remove_images = forms.ModelMultipleChoiceField(
        label="移除圖片", queryset=AssetImage.objects.none(), required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="勾選後按儲存變更，才會移除圖片。",
    )
    class Meta:
        model = Asset
        fields = [
            "asset_no",
            "name",
            "company",
            "category",
            "brand",
            "specification",
            "accessories",
            "quantity",
            "unit_price",
            "business_tax",
            "department",
            "custodian",
            "purchase_date",
            "useful_life_years",
            "notes",
        ]
        widgets = {
            "accessories": forms.Textarea(attrs={"rows": 2}),
            "quantity": forms.NumberInput(attrs={"min": 1, "step": 1}),
            "unit_price": forms.NumberInput(attrs={
                "min": 0, "step": "0.01", "data-asset-unit-price": "",
            }),
            "business_tax": forms.NumberInput(attrs={
                "min": 0, "step": "0.01", "data-asset-business-tax": "",
            }),
            "purchase_date": forms.DateInput(
                format="%Y-%m-%d", attrs={"type": "date"}
            ),
            "notes": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, suggest_number=False, lock_asset_number=False, registration_total=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"] = asset_category_field(self.initial.get("category"))
        self.fields["department"].required = True
        self.fields["department"].queryset = Department.objects.order_by(
            Case(
                *(When(name=name, then=int(code)) for name, code in ASSET_DEPARTMENT_CODES.items()),
                default=len(ASSET_DEPARTMENT_CODES),
            ),
            "name",
        )
        self.suggest_number = suggest_number and not self.instance.pk
        if self.suggest_number:
            self.fields["asset_no"] = AssetNumberLinesField()
            self.fields["asset_no"].help_text = "每行一組財產編號。系統會自動預填，可手動修改。"
            if not self.is_bound:
                source = [self.initial.get(field) for field in ASSET_NUMBER_SOURCE_FIELDS]
                numbers = suggest_asset_numbers(
                    *source, count=self.initial.get("quantity", 1),
                )
                _, self.number_suggestion_warning = asset_number_prefix(*source)
                if not self.number_suggestion_warning and len(numbers) < self.initial.get("quantity", 1):
                    self.number_suggestion_warning = "可用流水號不足，請手動補齊每件財產的編號。"
                self.initial["asset_no"] = "\n".join(numbers)
        self.registration_total = registration_total
        total_field = self.fields["total"]
        if registration_total:
            total_field.widget.attrs["data-total-by-quantity"] = ""
            total_field.help_text = REGISTRATION_TOTAL_HELP
        total_field.initial = self.initial.get("total", self.instance.total)
        if self.instance.pk:
            self.fields["remove_images"].queryset = self.instance.images.all()
        else:
            self.fields.pop("remove_images")
        department = (
            self.data.get(self.add_prefix("department")) if self.is_bound else self.initial.get("department")
        )
        self.fields["custodian"].queryset = asset_custodian_choices(department)
        self.fields["custodian"].error_messages["invalid_choice"] = "保管人員必須屬於財產的所屬部門。"
        if lock_asset_number:
            self.fields["asset_no"].disabled = True
        if self.instance.source_registration_id:
            self.fields["quantity"].disabled = True
        self.order_fields([
            "asset_no", "name", "company", "category", "brand", "specification",
            "accessories", "quantity", "unit_price", "business_tax", "total",
            "department", "custodian", "purchase_date", "useful_life_years",
            "notes", "images", "remove_images",
        ])

    def clean_asset_no(self):
        if self.suggest_number:
            return self.cleaned_data["asset_no"]
        asset_no = self.cleaned_data["asset_no"].strip().upper()
        if not asset_no:
            return asset_no
        duplicates = Asset.objects.filter(asset_no__iexact=asset_no)
        if self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise forms.ValidationError("財產編號已存在，請使用其他編號。")
        return asset_no

    def clean(self):
        cleaned = super().clean()
        if not self.suggest_number or "asset_no" not in cleaned:
            return cleaned
        numbers = cleaned["asset_no"]
        cleaned["asset_no"] = next(iter(numbers), "")
        quantity = cleaned.get("quantity")
        if quantity is not None and len(numbers) != quantity:
            self.add_error("asset_no", asset_number_count_error(len(numbers), quantity))
            return cleaned
        if len({number.casefold() for number in numbers}) != len(numbers):
            self.add_error("asset_no", "同一申請的財產編號不可重複。")
            return cleaned
        existing = [number for number in numbers if Asset.objects.filter(asset_no__iexact=number).exists()]
        if existing:
            self.add_error("asset_no", f"下列財產編號已存在：{', '.join(existing)}")
            return cleaned
        cleaned["asset_numbers"] = numbers
        return cleaned


class AssetRegistrationForm(forms.ModelForm):
    custodian = CustodianChoiceField()
    total = forms.DecimalField(
        label="合計", required=False, disabled=True, decimal_places=2,
        widget=forms.NumberInput(attrs={
            "readonly": True, "data-asset-total": "", "data-total-by-quantity": "",
        }),
        help_text=REGISTRATION_TOTAL_HELP,
    )
    images = MultipleImageField(
        label="上傳財產圖片", required=False,
        help_text="可一次選取多張 JPG、PNG、WebP 或 GIF；每張最多 5 MB，每次最多 10 張。核准後會一併加入財產清冊。",
    )
    remove_images = forms.ModelMultipleChoiceField(
        label="移除圖片", queryset=AssetImage.objects.none(), required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="勾選後重新送出申請，才會移除圖片。",
    )
    asset_images_to_remove = forms.ModelMultipleChoiceField(
        label="核准後移除的現有圖片", queryset=AssetImage.objects.none(), required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="財產清冊中的圖片會保留至管理與事業發展部核准；勾選的圖片將於核准後移除。",
    )
    class Meta:
        model = AssetRegistration
        fields = [
            "name", "company", "category", "brand", "specification", "accessories",
            "quantity", "unit_price", "business_tax", "department", "custodian",
            "purchase_date", "useful_life_years", "notes",
        ]
        widgets = {
            "accessories": forms.Textarea(attrs={"rows": 2}),
            "quantity": forms.NumberInput(attrs={"min": 1, "step": 1}),
            "unit_price": forms.NumberInput(attrs={
                "min": 0, "step": "0.01", "data-asset-unit-price": "",
            }),
            "business_tax": forms.NumberInput(attrs={
                "min": 0, "step": "0.01", "data-asset-business-tax": "",
            }),
            "purchase_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, department, target_asset=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"] = asset_category_field(self.initial.get("category"))
        self.fields["department"].required = True
        self.initial["total"] = calculate_asset_total(
            self.initial.get("unit_price"), self.initial.get("business_tax")
        ) * self.initial.get("quantity", 1)
        self.target_asset = target_asset or getattr(self.instance, "target_asset", None)
        if self.target_asset and self.target_asset.source_registration_id:
            self.fields["quantity"].disabled = True
        if self.instance.pk:
            self.fields["remove_images"].queryset = self.instance.images.all()
        else:
            self.fields.pop("remove_images")
        if self.target_asset:
            self.fields["asset_images_to_remove"].queryset = self.target_asset.images.all()
            if self.instance.pk:
                self.initial["asset_images_to_remove"] = self.instance.asset_images_to_remove.all()
        else:
            self.fields.pop("asset_images_to_remove")
        self.initial["department"] = department.pk
        department_field = self.fields["department"]
        department_field.queryset = Department.objects.filter(pk=department.pk)
        department_field.empty_label = None
        department_field.disabled = True
        self.fields["custodian"].queryset = get_user_model().objects.filter(
            profile__department=department
        ).order_by("username")
        self.fields["custodian"].help_text = "共用資產未指定個人保管時，請選擇「部門資產」。"
        self.order_fields([
            "name", "company", "category", "brand", "specification", "accessories",
            "quantity", "unit_price", "business_tax", "total", "department", "custodian",
            "purchase_date", "useful_life_years", "notes", "images",
            "remove_images", "asset_images_to_remove",
        ])

    def clean_department(self):
        department = self.cleaned_data["department"]
        submitted = self.data.get(self.add_prefix("department"))
        if submitted is not None and str(submitted) != str(department.pk):
            raise forms.ValidationError("只能申請自己所屬部門的財產。")
        return department


class AssetBulkApprovalRowForm(forms.Form):
    registration_id = forms.IntegerField(widget=forms.HiddenInput)
    asset_no = AssetNumberLinesField()


class BaseAssetBulkApprovalFormSet(BaseFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        numbers = [
            number for form in self.forms
            for number in form.cleaned_data["asset_no"]
        ]
        normalized = [number.casefold() for number in numbers]
        if len(normalized) != len(set(normalized)):
            raise forms.ValidationError("批量核准中的財產編號不可重複。")
        existing = [
            number for number in numbers
            if Asset.objects.filter(asset_no__iexact=number).exists()
        ]
        if existing:
            raise forms.ValidationError(
                f"下列財產編號已存在：{', '.join(existing)}"
            )


AssetBulkApprovalFormSet = formset_factory(
    AssetBulkApprovalRowForm,
    formset=BaseAssetBulkApprovalFormSet,
    extra=0,
    min_num=1,
    validate_min=True,
)


class AssetWorkbookUploadForm(forms.Form):
    excel_file = forms.FileField(
        label="Excel 檔案",
        help_text="請上傳 .xlsx 檔案，檔案上限 150 MB。",
        widget=forms.FileInput(attrs={"accept": ".xlsx"}),
    )

    def clean_excel_file(self):
        upload = self.cleaned_data["excel_file"]
        if not upload.name.lower().endswith(".xlsx"):
            raise forms.ValidationError("僅支援 .xlsx 格式的 Excel 檔案。")
        if upload.size > 150 * 1024 * 1024:
            raise forms.ValidationError("Excel 檔案不可超過 150 MB。")
        return upload


class AssetRegistrationUploadForm(AssetWorkbookUploadForm):
    def clean(self):
        cleaned = super().clean()
        if self.data.get("testing_compatibility") or self.data.get("fallback_department"):
            if not settings.DEBUG:
                raise forms.ValidationError("正式環境不支援測試相容模式，請使用正確的部門與人員資料。")
            raise forms.ValidationError("資產登記須使用申請人所屬部門。")
        return cleaned


class AssetBulkUploadForm(AssetWorkbookUploadForm):
    testing_compatibility = forms.BooleanField(
        label="測試環境相容模式",
        required=False,
        help_text=(
            "找不到的部門會改用下方指定部門；找不到或部門不符的使用者會先留空。"
            "Excel 原始資料會保留在財產備註。"
        ),
    )
    fallback_department = forms.ModelChoiceField(
        label="替代部門",
        queryset=Department.objects.none(),
        required=False,
        empty_label="請選擇測試用替代部門",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.testing_controls_enabled = settings.DEBUG
        if self.testing_controls_enabled:
            self.fields["fallback_department"].queryset = Department.objects.order_by("name")
        else:
            self.fields.pop("testing_compatibility")
            self.fields.pop("fallback_department")

    def clean(self):
        cleaned = super().clean()
        if not settings.DEBUG and (self.data.get("testing_compatibility") or self.data.get("fallback_department")):
            raise forms.ValidationError("正式環境不支援測試相容模式，請使用正確的部門與人員資料。")
        if cleaned.get("testing_compatibility") and not cleaned.get("fallback_department"):
            self.add_error("fallback_department", "啟用測試環境相容模式時，請選擇替代部門。")
        return cleaned


class AssetLedgerUploadForm(AssetBulkUploadForm):
    overwrite_existing = forms.BooleanField(label="依財產編號更新既有資料（覆蓋）", required=False,
        help_text="相同編號更新，不同編號新增；預覽確認後才寫入。預覽欄位完整覆蓋（包含空值），既有圖片保留，Excel 圖片另行新增。")


class AssetImportPreviewRowForm(forms.Form):
    row_index = forms.IntegerField(widget=forms.HiddenInput)
    source_row_number = forms.IntegerField(label="Excel 列", required=False, disabled=True)
    image_status = forms.CharField(label="圖片", required=False, disabled=True)
    include = forms.BooleanField(label="匯入", required=False, initial=True)
    asset_no = forms.CharField(label="財產編號", max_length=50, required=False)
    name = forms.CharField(label="財產名稱", max_length=200, required=False)
    company = forms.ChoiceField(
        label="公司", choices=[("", "請選擇")] + list(Asset.Company.choices), required=False
    )
    category = forms.CharField(label="財產類別", max_length=100, required=False)
    brand = forms.CharField(label="廠牌", max_length=100, required=False)
    specification = forms.CharField(
        label="財產規格型號", max_length=255, required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    accessories = forms.CharField(
        label="配件", required=False, widget=forms.Textarea(attrs={"rows": 2})
    )
    quantity = forms.IntegerField(label="數量", min_value=1, required=False)
    unit_price = forms.DecimalField(
        label="單價", min_value=0, max_digits=12, decimal_places=2, required=False
    )
    business_tax = forms.DecimalField(
        label="營業稅", min_value=0, max_digits=12, decimal_places=2, required=False
    )
    department = forms.ModelChoiceField(
        label="所屬部門", queryset=Department.objects.none(), required=False
    )
    custodian = CustodianChoiceField(empty_label="未指定")
    purchase_date = forms.DateField(
        label="採購日期", required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    notes = forms.CharField(label="備註", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["department"].queryset = Department.objects.order_by("name")
        self.fields["custodian"].queryset = (
            get_user_model().objects.filter(profile__isnull=False).order_by("username")
        )

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("include"):
            return cleaned
        for field in ("asset_no", "name", "company", "category", "quantity", "purchase_date"):
            if cleaned.get(field) in (None, ""):
                self.add_error(field, "此欄位為必要欄位。")
        asset_no = cleaned.get("asset_no")
        if asset_no:
            cleaned["asset_no"] = asset_no.strip().upper()
        custodian = cleaned.get("custodian")
        department = cleaned.get("department")
        if custodian and department and user_department(custodian) != department:
            self.add_error("custodian", "保管人員必須屬於所選部門。")
        return cleaned


class BaseAssetImportPreviewFormSet(BaseFormSet):
    def __init__(self, *args, overwrite_existing=False, **kwargs):
        self.overwrite_existing = overwrite_existing
        super().__init__(*args, **kwargs)

    def clean(self):
        super().clean()
        selected = [
            form for form in self.forms
            if getattr(form, "cleaned_data", {}).get("include")
        ]
        if not selected:
            raise forms.ValidationError("請至少選擇一筆資料匯入。")
        if any(form.errors for form in selected):
            return
        numbers = [form.cleaned_data["asset_no"] for form in selected]
        normalized = [number.casefold() for number in numbers]
        if len(normalized) != len(set(normalized)):
            raise forms.ValidationError("匯入資料中的財產編號不可重複。")
        requested = set(normalized)
        existing = [
            number for number in Asset.objects.values_list("asset_no", flat=True)
            if number.casefold() in requested
        ]
        if existing and not self.overwrite_existing:
            raise forms.ValidationError(f"下列財產編號已存在：{', '.join(existing)}；請重新上傳並勾選覆蓋選項。")


AssetImportPreviewFormSet = formset_factory(
    AssetImportPreviewRowForm,
    formset=BaseAssetImportPreviewFormSet,
    extra=0,
    max_num=500,
    validate_max=True,
)


class RegistrationImportPreviewRowForm(forms.Form):
    row_index = forms.IntegerField(widget=forms.HiddenInput)
    source_row_number = forms.IntegerField(label="Excel 列", required=False, disabled=True)
    image_status = forms.CharField(label="圖片", required=False, disabled=True)
    include = forms.BooleanField(label="匯入", required=False, initial=True)
    name = forms.CharField(label="財產名稱", max_length=200, required=False)
    company = forms.ChoiceField(
        label="公司", choices=[("", "請選擇")] + list(Asset.Company.choices), required=False
    )
    category = forms.CharField(label="財產類別", max_length=100, required=False)
    brand = forms.CharField(label="廠牌", max_length=100, required=False)
    specification = forms.CharField(
        label="財產規格型號", max_length=255, required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    accessories = forms.CharField(
        label="配件", required=False, widget=forms.Textarea(attrs={"rows": 2})
    )
    quantity = forms.IntegerField(label="數量", min_value=1, required=False)
    unit_price = forms.DecimalField(
        label="單價", min_value=0, max_digits=12, decimal_places=2, required=False
    )
    business_tax = forms.DecimalField(
        label="營業稅", min_value=0, max_digits=12, decimal_places=2, required=False
    )
    department = forms.ModelChoiceField(
        label="所屬部門", queryset=Department.objects.none(), disabled=True, empty_label=None,
    )
    custodian = CustodianChoiceField()
    purchase_date = forms.DateField(
        label="採購日期", required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    notes = forms.CharField(label="備註", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, department, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["department"] = department.pk
        self.fields["department"].queryset = Department.objects.filter(pk=department.pk)
        self.fields["custodian"].queryset = (
            get_user_model().objects.filter(profile__department=department).order_by("username")
        )

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("include"):
            return cleaned
        for field in (
            "name", "company", "category", "quantity",
            "purchase_date",
        ):
            if cleaned.get(field) in (None, ""):
                self.add_error(field, "此欄位為必要欄位。")
        return cleaned


class BaseRegistrationImportPreviewFormSet(BaseFormSet):
    def clean(self):
        super().clean()
        selected = [
            form for form in self.forms
            if getattr(form, "cleaned_data", {}).get("include")
        ]
        if not selected:
            raise forms.ValidationError("請至少選擇一筆資料送出申請。")


RegistrationImportPreviewFormSet = formset_factory(
    RegistrationImportPreviewRowForm,
    formset=BaseRegistrationImportPreviewFormSet,
    extra=0,
    max_num=500,
    validate_max=True,
)
