from datetime import date, timedelta

from django import forms
from django.core.validators import MaxValueValidator, MinValueValidator
from django.utils import timezone

from project_options.assets import RENTAL_CLOSE_HOUR, RENTAL_OPEN_HOUR

from .forms import MAX_IMAGE_BYTES, MAX_IMAGE_UPLOADS, MultipleImageField, MultipleImageInput
from .models import EquipmentRental, RentalEquipment, RentalEquipmentImage


class RentalHourWidget(forms.SplitDateTimeWidget):
    def __init__(self, hours):
        super().__init__(date_format="%Y-%m-%d", date_attrs={"type": "date", "aria-label": "日期"})
        choices = [("", "選擇整點")] + [(f"{hour:02}:00", f"{hour:02}:00") for hour in hours]
        self.widgets[1] = forms.Select(choices=choices, attrs={"aria-label": "整點"})

    def decompress(self, value):
        date, time = super().decompress(value)
        return [date, time.strftime("%H:%M") if time is not None else None]


class RentalHourField(forms.SplitDateTimeField):
    def __init__(self, first_hour, last_hour, **kwargs):
        self.first_hour = first_hour
        self.last_hour = last_hour
        super().__init__(widget=RentalHourWidget(range(first_hour, last_hour + 1)), **kwargs)

    def validate(self, value):
        super().validate(value)
        if value is None:
            return
        if value.minute or value.second or value.microsecond:
            raise forms.ValidationError("請選擇整點，例如 09:00。")
        if not self.first_hour <= value.hour <= self.last_hour:
            raise forms.ValidationError(f"請選擇 {self.first_hour:02}:00 至 {self.last_hour:02}:00 之間的整點。")


def default_period():
    start = timezone.localtime().replace(minute=0, second=0, microsecond=0)
    if start.hour >= RENTAL_CLOSE_HOUR:
        start = (start + timedelta(days=1)).replace(hour=RENTAL_OPEN_HOUR)
    elif start.hour < RENTAL_OPEN_HOUR:
        start = start.replace(hour=RENTAL_OPEN_HOUR)
    return {"start_at": start, "due_at": start + timedelta(hours=1)}


class RentalPeriodForm(forms.ModelForm):
    start_at = RentalHourField(RENTAL_OPEN_HOUR, RENTAL_CLOSE_HOUR - 1, label="借用時間")
    due_at = RentalHourField(RENTAL_OPEN_HOUR + 1, RENTAL_CLOSE_HOUR, label="預計歸還時間")

    class Meta:
        model = EquipmentRental
        fields = ["start_at", "due_at"]

    def clean(self):
        data = super().clean()
        start, due = data.get("start_at"), data.get("due_at")
        if start and due and due <= start:
            self.add_error("due_at", "預計歸還時間須晚於借用時間，至少相隔一小時。")
        return data


class RentalApplicationForm(RentalPeriodForm):
    equipment = forms.ModelMultipleChoiceField(
        label="設備名稱與型號", queryset=RentalEquipment.objects.filter(active=True),
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = EquipmentRental
        fields = ["borrower_name", "contact_phone", "start_at", "due_at", "purpose"]
        widgets = {
            "contact_phone": forms.TextInput(attrs={"type": "tel", "autocomplete": "tel"}),
            "purpose": forms.Textarea(attrs={"rows": 3}),
        }

class RentalReturnForm(forms.Form):
    returned_at = forms.DateTimeField(label="實際歸還時間", widget=forms.DateTimeInput(
        format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"},
    ))
    returned_by_name = forms.CharField(label="歸還人", max_length=100)
    return_condition = forms.CharField(label="歸還狀況", max_length=1000, widget=forms.Textarea(attrs={"rows": 3}))


class RentalScheduleForm(forms.Form):
    equipment = forms.ModelChoiceField(label="租借設備", queryset=RentalEquipment.objects.none(), empty_label=None)
    date = forms.DateField(label="選擇日期", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
                           validators=[MinValueValidator(date.min + timedelta(days=7)),
                                       MaxValueValidator(date.max - timedelta(days=14))])

    def __init__(self, *args, equipment, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["equipment"].queryset = equipment


class RentalCancellationForm(forms.Form):
    cancellation_reason = forms.CharField(label="取消原因", max_length=300)


class RentalEquipmentForm(forms.ModelForm):
    images = MultipleImageField(
        label="設備圖片", required=False,
        help_text="可一次選取多張 JPG、PNG、WebP 或 GIF。每張最多 5 MB，每次最多 10 張。",
    )
    camera_images = MultipleImageField(
        label="直接拍照", required=False,
        widget=MultipleImageInput(attrs={
            "accept": "image/*",
            "capture": "environment",
            "multiple": False,
            "class": "sr-only",
            "data-camera-input": "",
            "data-max-images": MAX_IMAGE_UPLOADS,
            "data-max-bytes": MAX_IMAGE_BYTES,
        }),
        help_text="用手機相機拍照，可接著拍下一張，再一起儲存。",
    )
    remove_images = forms.ModelMultipleChoiceField(
        label="移除圖片", queryset=RentalEquipmentImage.objects.none(), required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="勾選要移除的圖片，儲存後生效。",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["remove_images"].queryset = self.instance.images.all()
        else:
            self.fields.pop("remove_images")

    def clean(self):
        data = super().clean()
        uploads = data.get("images", []) + data.get("camera_images", [])
        if len(uploads) > MAX_IMAGE_UPLOADS:
            self.add_error("camera_images", f"拍照與選取的圖片合計最多 {MAX_IMAGE_UPLOADS} 張。")
        return data

    class Meta:
        model = RentalEquipment
        fields = ["code", "name", "specification", "accessories", "active", "images", "camera_images", "remove_images"]
        help_texts = {"active": "關閉後停止接受新申請，已成立的預約仍可領用。"}
