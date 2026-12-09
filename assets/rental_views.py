from datetime import datetime, time, timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from organization.gate import feature_required
from organization.permissions import has_permission
from organization.shell import WEEKDAYS

from .models import EquipmentRental, RentalEquipment, RentalEquipmentImage
from .permissions import can_manage_assets, can_view_rental_schedule
from .rental_forms import (
    RentalApplicationForm, RentalCancellationForm, RentalEditForm, RentalEquipmentForm, RentalPeriodForm, RentalReturnForm,
    RentalScheduleForm, default_period,
)
from .rental_services import (
    Status, TRANSITIONS, change_rental, conflicting_equipment, create_rental, rental_week_rows, save_rental_equipment,
    update_rental,
)
from .storage import private_image_response


def rental_scope(user, manager):
    rentals = EquipmentRental.objects.all()
    return rentals if manager else rentals.filter(applicant=user)


@login_required
@never_cache
@require_safe
def rental_list(request):
    if not can_view_rental_schedule(request.user):
        raise PermissionDenied
    now = timezone.now()
    context = {"schedule": rental_schedule_context(request.GET, now), "now": now}
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        invalid = bool(context["schedule"]["form"].errors)
        return render(
            request, "assets/_rental_schedule_results.html", {**context, "show_schedule_errors": invalid},
            status=422 if invalid else 200,
        )
    if has_permission(request.user, "assets.access"):
        context.update(rental_records_context(request, now))
    return render(request, "assets/rental_list.html", context)


def rental_records_context(request, now):
    manager = can_manage_assets(request.user)
    rentals = rental_scope(request.user, manager)
    overdue = Q(status=Status.BORROWED, due_at__lte=now)
    summary = rentals.aggregate(
        reserved=Count("id", filter=Q(status=Status.RESERVED)),
        borrowed=Count("id", filter=Q(status=Status.BORROWED)),
        overdue=Count("id", filter=overdue),
    )
    status = request.GET.get("status", "")
    if status == "overdue":
        rentals = rentals.filter(overdue)
    elif status in Status.values:
        rentals = rentals.filter(status=status)
    query = request.GET.get("q", "").strip()[:100]
    if query:
        match = Q(borrower_name__icontains=query) | Q(items__equipment_label__icontains=query)
        number = query.upper().removeprefix("RL-")
        if number.isascii() and number.isdecimal() and len(number) <= 18:
            match |= Q(pk=int(number))
        rentals = rentals.filter(match).distinct()
    page = Paginator(rentals.prefetch_related("items"), 25).get_page(request.GET.get("page"))
    return {
        "summary": summary, "page_obj": page, "status": status, "query": query,
        "statuses": [*Status.choices, ("overdue", "逾期未還")], "manager": manager,
        "show_records": True,
    }


@transaction.non_atomic_requests
@login_required
@feature_required
@require_http_methods(["GET", "POST"])
def rental_create(request):
    initial = {
        **default_period(),
        "borrower_name": request.user.get_full_name().strip() or request.user.get_username(),
        "equipment": request.GET.getlist("equipment"),
    }
    if request.method == "GET" and "start_at_0" in request.GET:
        period = RentalPeriodForm(request.GET)
        if period.is_valid():
            initial.update(period.cleaned_data)
    form = RentalApplicationForm(request.POST if request.method == "POST" else None, initial=initial)
    if form.is_valid():
        try:
            rental = create_rental(form, request.user)
        except ValidationError as error:
            form.add_error("equipment", error)
        else:
            messages.success(request, "設備租借已預約成功。")
            return redirect("rental_detail", pk=rental.pk)
    return render(request, "assets/rental_form.html", {
        "form": form, "title": "申請設備租借", "submit": "確認預約", "back_url": reverse("rental_list"),
        "application": True, "has_equipment": form.fields["equipment"].queryset.exists(),
    })


def render_rental(request, rental, manager, *, return_form=None, cancellation_form=None):
    actions = {action for action, (allowed, _, _) in TRANSITIONS.items()
               if rental.status in allowed and (manager or action == "cancel")}
    now = timezone.now()
    return render(request, "assets/rental_detail.html", {
        "rental": rental, "actions": actions, "now": now, "can_edit": manager,
        "return_form": return_form if return_form is not None else RentalReturnForm(initial={
            "returned_at": now, "returned_by_name": rental.borrower_name,
        }),
        "cancellation_form": cancellation_form if cancellation_form is not None else RentalCancellationForm(),
    })


@login_required
@feature_required
@require_safe
def rental_detail(request, pk):
    manager = can_manage_assets(request.user)
    rental = get_object_or_404(rental_scope(request.user, manager).prefetch_related("items"), pk=pk)
    return render_rental(request, rental, manager)


@transaction.non_atomic_requests
@login_required
@feature_required
@require_http_methods(["GET", "POST"])
def rental_edit(request, pk):
    if not can_manage_assets(request.user):
        raise PermissionDenied
    rental = get_object_or_404(EquipmentRental.objects.prefetch_related("items"), pk=pk)
    form = RentalEditForm(request.POST if request.method == "POST" else None, instance=rental)
    if form.is_valid():
        try:
            update_rental(form)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "已更新設備租借紀錄。")
            return redirect("rental_detail", pk=pk)
    subtitle = {
        Status.RESERVED: "可修改借用資料、時段與設備。儲存時會重新檢查設備時段。",
        Status.BORROWED: "設備已領用，可修改借用資料與預計歸還時間。",
    }.get(rental.status, "可修正租借人、聯絡電話與借用用途。")
    return render(request, "assets/rental_form.html", {
        "form": form, "title": f"編輯租借紀錄 {rental.number}", "subtitle": subtitle,
        "submit": "儲存變更", "back_url": reverse("rental_detail", args=[pk]),
        "has_equipment": "equipment" in form.fields and form.fields["equipment"].queryset.exists(),
    })


@transaction.non_atomic_requests
@login_required
@feature_required
@require_POST
def rental_action(request, pk, action):
    if action not in TRANSITIONS:
        raise Http404
    manager = can_manage_assets(request.user)
    rental = get_object_or_404(rental_scope(request.user, manager), pk=pk)
    if action != "cancel" and not manager:
        raise PermissionDenied
    form_class = {"return": RentalReturnForm, "cancel": RentalCancellationForm}.get(action)
    form = form_class(request.POST) if form_class else None
    if form is not None and not form.is_valid():
        return render_rental(request, rental, manager, **{
            "return_form" if action == "return" else "cancellation_form": form,
        })
    try:
        change_rental(pk, action, request.user, manager, form.cleaned_data if form is not None else {})
    except ValidationError as error:
        if form is not None:
            rental.refresh_from_db()
            allowed, _, _ = TRANSITIONS[action]
            if rental.status in allowed:
                form.add_error(None, error)
                return render_rental(request, rental, manager, **{
                    "return_form" if action == "return" else "cancellation_form": form,
                })
        messages.error(request, error.messages[0])
    else:
        messages.success(request, TRANSITIONS[action][2])
    return redirect("rental_detail", pk=pk)


@login_required
@feature_required
@require_safe
def rental_catalog(request):
    manager = can_manage_assets(request.user)
    equipment = RentalEquipment.objects.prefetch_related("images")
    if not manager:
        equipment = equipment.filter(active=True)
    initial = default_period()
    period = RentalPeriodForm(request.GET or None, initial=initial)
    values = period.cleaned_data if period.is_valid() else initial
    start, due = values["start_at"], values["due_at"]
    period_query = ""
    if not period.errors:
        equipment = equipment.annotate(unavailable=Exists(conflicting_equipment(start, due).filter(equipment_id=OuterRef("pk"))))
        period_query = urlencode({
            f"{key}_{index}": timezone.localtime(value).strftime(format_string)
            for key, value in values.items()
            for index, format_string in enumerate(("%Y-%m-%d", "%H:%M"))
        })
    return render(request, "assets/rental_catalog.html", {
        "equipment": equipment, "period": period, "period_query": period_query, "start": start, "due": due, "manager": manager,
    })


@require_safe
def rental_schedule_redirect(request):
    query = request.GET.urlencode()
    return redirect(reverse("rental_list") + (f"?{query}" if query else "") + "#rental-schedule")


def rental_schedule_context(params, now):
    equipment = RentalEquipment.objects.all()
    schedule_params = params if "equipment" in params or "date" in params else None
    first = (equipment.filter(active=True).first() or equipment.first()) if schedule_params is None else None
    today = timezone.localdate(now)
    form = RentalScheduleForm(schedule_params, equipment=equipment, initial={"equipment": first, "date": today})
    if form.is_bound and not form.is_valid():
        return {"form": form}

    selected = form.cleaned_data["equipment"] if form.is_bound else first
    if selected is None:
        return {"form": form, "no_equipment": True}
    day = form.cleaned_data["date"] if form.is_bound else today
    week = day - timedelta(days=day.weekday())
    end = week + timedelta(days=7)
    week_start = timezone.make_aware(datetime.combine(week, time.min))
    week_end = timezone.make_aware(datetime.combine(end, time.min))
    reservations = EquipmentRental.objects.filter(items__equipment=selected)
    overdue = Q(status=Status.BORROWED, due_at__lte=now)
    in_week = (
        Q(status__in=[Status.RESERVED, Status.BORROWED], start_at__lt=week_end, due_at__gt=week_start)
        | Q(status=Status.BORROWED, checkout_at__lt=week_end, due_at__gt=week_start)
        | Q(status=Status.RETURNED, returned_at__gte=week_start, checkout_at__lt=week_end)
    )
    if week_start <= now:
        in_week |= overdue & Q(checkout_at__lt=week_end)
    entries = reservations.filter(in_week).order_by("start_at", "due_at").only(
        "start_at", "due_at", "status", "checkout_at", "returned_at", "borrower_name",
    )
    recent_return = reservations.filter(status=Status.RETURNED, returned_at__lte=now, returned_at__lt=week_end).order_by(
        "-returned_at", "-pk",
    ).values("borrower_name", "returned_at").first()
    return {
        "form": form, "selected": selected, "day": day,
        "days": [(week + timedelta(days=offset), weekday) for offset, weekday in enumerate(WEEKDAYS)],
        "today": today,
        "rows": rental_week_rows(week_start, entries, now),
        "week": week, "last_day": end - timedelta(days=1), "previous_week": week - timedelta(days=7),
        "next_week": end, "overdue": reservations.filter(overdue).exists(), "recent_return": recent_return,
    }


@login_required
@feature_required
@require_safe
def rental_equipment_image(request, pk):
    images = RentalEquipmentImage.objects.all()
    if not can_manage_assets(request.user):
        images = images.filter(equipment__active=True)
    return private_image_response(get_object_or_404(images, pk=pk))


@transaction.non_atomic_requests
@login_required
@feature_required
@require_http_methods(["GET", "POST"])
def rental_equipment_edit(request, pk=None):
    if not can_manage_assets(request.user):
        raise PermissionDenied
    equipment = get_object_or_404(RentalEquipment, pk=pk) if pk is not None else None
    is_post = request.method == "POST"
    form = RentalEquipmentForm(
        data=request.POST if is_post else None,
        files=request.FILES if is_post else None,
        instance=equipment,
    )
    if form.is_valid():
        code = form.cleaned_data["code"]
        try:
            save_rental_equipment(form)
        except IntegrityError:
            if not RentalEquipment.objects.filter(code=code).exclude(pk=pk).exists():
                raise
            form.add_error("code", "這個設備編號已存在。")
        else:
            messages.success(request, "已儲存可租借設備。")
            return redirect("rental_catalog")
    return render(request, "assets/rental_form.html", {
        "form": form, "title": "編輯可租借設備" if equipment else "新增可租借設備",
        "submit": "儲存設備", "back_url": reverse("rental_catalog"),
    })
