from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from organization.models import FeaturePanel, PermissionRule
from organization.testing import OpenPanelsTestCase

from .models import EquipmentRental, RentalEquipment


class EquipmentRentalTests(OpenPanelsTestCase):
    def setUp(self):
        users = get_user_model().objects
        self.applicant = users.create_user("renter")
        self.other = users.create_user("other-renter")
        self.manager = users.create_user("rental-manager")
        PermissionRule.objects.create(user=self.manager, permission="assets.manage", effect="allow")
        self.staff_client = Client()
        self.staff_client.force_login(self.applicant)
        self.manager_client = Client()
        self.manager_client.force_login(self.manager)
        self.now = datetime(2026, 12, 1, 9, 15, tzinfo=ZoneInfo("Asia/Taipei"))
        self.enterContext(patch("django.utils.timezone.now", return_value=self.now))
        self.start = self.now.replace(minute=0)
        self.due = self.start + timedelta(hours=1)
        self.projector = RentalEquipment.objects.create(code="PR-01", name="投影機", specification="白色 A", accessories="遙控器")
        self.screen = RentalEquipment.objects.create(code="SC-01", name="布幕")

    def period_data(self, start=None, due=None):
        start = timezone.localtime(start or self.start)
        due = timezone.localtime(due or self.due)
        return {
            "start_at_0": start.date(), "start_at_1": start.strftime("%H:%M"),
            "due_at_0": due.date(), "due_at_1": due.strftime("%H:%M"),
        }

    def application_data(self, start=None, due=None, **overrides):
        return {
            "borrower_name": "測試租借人", "contact_phone": "0912-000-000", "purpose": "會議",
            "equipment": [self.projector.pk], **self.period_data(start, due), **overrides,
        }

    def apply(self, **overrides):
        response = self.staff_client.post(reverse("rental_create"), self.application_data(**overrides))
        rental = EquipmentRental.objects.first()
        self.assertRedirects(response, reverse("rental_detail", args=[rental.pk]))
        return rental

    def action(self, rental, action, data=None, client=None):
        return (client or self.manager_client).post(reverse("rental_action", args=[rental.pk, action]), data or {})

    def test_manager_can_edit_a_reservation_and_conflicts_leave_it_unchanged(self):
        rental = self.apply()
        later = self.apply(start=self.due, due=self.due + timedelta(hours=1))
        edit_url = reverse("rental_edit", args=[rental.pk])
        detail_url = reverse("rental_detail", args=[rental.pk])
        self.assertEqual(self.staff_client.get(edit_url).status_code, 403)
        self.assertEqual(self.staff_client.post(edit_url, {}).status_code, 403)
        self.assertNotContains(self.staff_client.get(detail_url), edit_url)
        self.assertContains(self.manager_client.get(detail_url), edit_url)
        self.assertContains(self.manager_client.get(reverse("rental_list")), edit_url)
        form = self.manager_client.get(edit_url).context["form"]
        revision = form["revision"].value()
        self.assertIn(self.projector.pk, form["equipment"].value())

        conflict = self.manager_client.post(edit_url, self.application_data(
            self.start, later.due_at, equipment=[self.projector.pk, self.screen.pk],
            borrower_name="不可覆蓋", revision=revision,
        ))
        self.assertContains(conflict, "所選時段與以下設備的租借紀錄衝突")
        self.assertContains(conflict, self.projector.code)
        rental.refresh_from_db()
        self.assertEqual(rental.borrower_name, "測試租借人")
        self.assertEqual(rental.due_at, self.due)
        self.assertEqual(list(rental.items.values_list("equipment_id", flat=True)), [self.projector.pk])

        saved = self.manager_client.post(edit_url, self.application_data(
            equipment=[self.projector.pk, self.screen.pk], borrower_name="更新租借人", revision=revision,
        ))
        self.assertRedirects(saved, detail_url)
        rental.refresh_from_db()
        self.assertEqual(rental.borrower_name, "更新租借人")
        self.assertEqual(set(rental.items.values_list("equipment_id", flat=True)), {self.projector.pk, self.screen.pk})

        revision = self.manager_client.get(edit_url).context["form"]["revision"].value()
        moved = self.manager_client.post(edit_url, self.application_data(
            later.due_at, later.due_at + timedelta(hours=1), borrower_name="更新租借人", revision=revision,
        ))
        self.assertRedirects(moved, detail_url)
        rental.refresh_from_db()
        self.assertEqual(rental.start_at, later.due_at)
        self.assertEqual(list(rental.items.values_list("equipment_id", flat=True)), [self.projector.pk])
        self.apply()

        stale = self.manager_client.post(edit_url, self.application_data(revision=revision))
        self.assertContains(stale, "這張租借單已變更")
        rental.refresh_from_db()
        self.assertEqual(rental.borrower_name, "更新租借人")

    def test_borrowed_reservation_due_time_can_change_without_replacing_equipment(self):
        rental = self.apply(due=self.due + timedelta(hours=1))
        later = self.apply(start=rental.due_at, due=rental.due_at + timedelta(hours=1))
        self.action(rental, "checkout")
        edit_url = reverse("rental_edit", args=[rental.pk])
        form = self.manager_client.get(edit_url).context["form"]
        self.assertNotIn("equipment", form.fields)
        self.assertNotIn("start_at", form.fields)
        revision = form["revision"].value()
        blocked = self.manager_client.post(edit_url, self.application_data(due=later.due_at, revision=revision))
        self.assertContains(blocked, "所選時段與以下設備的租借紀錄衝突")
        saved = self.manager_client.post(edit_url, self.application_data(
            start=self.due, due=self.due, equipment=[self.screen.pk], revision=revision,
        ))
        self.assertRedirects(saved, reverse("rental_detail", args=[rental.pk]))
        rental.refresh_from_db()
        self.assertEqual(rental.due_at, self.due)
        self.assertEqual(rental.start_at, self.start)
        self.assertEqual(rental.checkout_at, self.now)
        self.assertEqual(list(rental.items.values_list("equipment_id", flat=True)), [self.projector.pk])

    def test_manager_can_correct_legacy_and_cancelled_rental_details(self):
        midnight = self.start.replace(hour=0)
        rental = EquipmentRental.objects.create(
            applicant=self.applicant, borrower_name="原租借人", contact_phone="123", purpose="會議",
            start_at=midnight, due_at=midnight + timedelta(days=1),
        )
        rental.items.create(equipment=self.projector, equipment_label=str(self.projector))
        edit_url = reverse("rental_edit", args=[rental.pk])
        form = self.manager_client.get(edit_url).context["form"]
        response = self.manager_client.post(edit_url, self.application_data(
            midnight, midnight + timedelta(days=1), borrower_name="修正租借人", revision=form["revision"].value(),
        ))
        self.assertRedirects(response, reverse("rental_detail", args=[rental.pk]))
        self.action(rental, "cancel", {"cancellation_reason": "行程取消"})
        form = self.manager_client.get(edit_url).context["form"]
        self.assertNotIn("start_at", form.fields)
        self.assertNotIn("due_at", form.fields)
        response = self.manager_client.post(edit_url, self.application_data(
            purpose="修正用途", revision=form["revision"].value(),
        ))
        self.assertRedirects(response, reverse("rental_detail", args=[rental.pk]))
        rental.refresh_from_db()
        self.assertEqual(rental.purpose, "修正用途")
        self.assertEqual(rental.start_at, midnight)
        self.assertEqual(rental.status, EquipmentRental.Status.CANCELLED)

    def test_multi_equipment_lifecycle_and_snapshot(self):
        rental_list = self.staff_client.get(reverse("rental_list"))
        self.assertContains(rental_list, "設備租借")
        markup = rental_list.content.decode()
        self.assertLess(markup.index('id="rental-schedule"'), markup.index('id="rental-records"'))
        catalog = self.staff_client.get(reverse("rental_catalog"))
        self.assertContains(catalog, "可申請")
        form = self.staff_client.get(reverse("rental_create"), {"equipment": self.projector.pk})
        self.assertContains(form, "checked")

        rental = self.apply(equipment=[self.projector.pk, self.screen.pk])
        self.projector.name = "新設備名稱"
        self.projector.save()
        self.assertContains(self.staff_client.get(reverse("rental_detail", args=[rental.pk])), "PR-01 · 投影機 · 白色 A")
        self.assertEqual(rental.items.count(), 2)
        self.assertEqual(rental.status, EquipmentRental.Status.RESERVED)
        status = self.staff_client.get(reverse("rental_catalog")).context["equipment"]
        self.assertTrue(all(item.unavailable for item in status))
        self.action(rental, "checkout")
        rental.refresh_from_db()
        self.assertEqual(rental.checkout_at, self.now)
        invalid = self.action(rental, "return", {
            "returned_at": (self.now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
            "returned_by_name": "代還人", "return_condition": "配件齊全",
        })
        self.assertContains(invalid, "實際歸還時間須介於實際領用時間與現在之間")
        self.action(rental, "return", {
            "returned_at": self.now.strftime("%Y-%m-%dT%H:%M"), "returned_by_name": "代還人", "return_condition": "配件齊全",
        })
        rental.refresh_from_db()
        self.assertEqual(rental.status, EquipmentRental.Status.RETURNED)
        self.assertEqual(rental.returned_at, self.now)
        self.assertEqual(rental.returned_by_name, "代還人")
        self.assertEqual(rental.return_condition, "配件齊全")
        later = self.period_data(self.due, self.due + timedelta(hours=1))
        self.assertContains(self.staff_client.get(reverse("rental_catalog"), later), "可申請", count=2)

    def test_overlap_checks_all_items_and_cancellation_frees_reservation(self):
        first = self.apply()
        blocked = self.staff_client.post(
            reverse("rental_create"), self.application_data(equipment=[self.screen.pk, self.projector.pk]),
        )
        self.assertContains(blocked, "所選時段與以下設備的租借紀錄衝突")
        self.assertEqual(EquipmentRental.objects.count(), 1)
        self.assertFalse(self.screen.rental_items.exists())
        self.action(first, "cancel", {"cancellation_reason": "行程取消"}, client=self.staff_client)
        second = self.apply(equipment=[self.screen.pk, self.projector.pk])
        self.assertEqual(second.status, EquipmentRental.Status.RESERVED)

    def test_adjacent_hours_can_be_booked_but_partial_or_zero_hours_cannot(self):
        first = self.apply()
        next_due = self.due + timedelta(hours=1)
        adjacent = self.period_data(self.due, next_due)
        catalog = self.staff_client.get(reverse("rental_catalog"), adjacent)
        self.assertFalse(any(item.unavailable for item in catalog.context["equipment"]))
        form = self.staff_client.get(reverse("rental_create"), {"equipment": self.projector.pk, **adjacent})
        self.assertEqual(form.context["form"]["start_at"].value(), self.due)
        second = self.apply(start=self.due, due=next_due)
        self.assertEqual(second.status, EquipmentRental.Status.RESERVED)
        self.assertContains(self.staff_client.post(reverse("rental_create"), self.application_data(start_at_1="09:30")), "請選擇整點")
        self.assertContains(self.staff_client.post(reverse("rental_create"), self.application_data(due=self.start)), "至少相隔一小時")
        with patch("django.utils.timezone.now", return_value=self.due):
            self.action(second, "checkout")
            self.action(first, "checkout")
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, EquipmentRental.Status.RESERVED)
        self.assertEqual(second.status, EquipmentRental.Status.BORROWED)

    def test_manager_can_check_out_before_and_after_the_reserved_window(self):
        future = self.apply(start=self.due, due=self.due + timedelta(hours=1))
        expired = self.apply(equipment=[self.screen.pk], start=self.start - timedelta(hours=1), due=self.start)
        reserved_url = reverse("rental_detail", args=[future.pk])
        self.assertContains(self.manager_client.get(reserved_url), "確認領用")
        self.assertNotContains(self.staff_client.get(reserved_url), "確認領用")
        self.action(future, "checkout")
        self.action(expired, "checkout")
        for rental in (future, expired):
            rental.refresh_from_db()
            self.assertEqual(rental.status, EquipmentRental.Status.BORROWED)
            self.assertEqual(rental.checkout_at, self.now)

        catalog = self.staff_client.get(reverse("rental_catalog"))
        self.assertTrue(all(item.unavailable for item in catalog.context["equipment"]))
        for equipment, status in ((self.projector, "borrowed"), (self.screen, "overdue")):
            response = self.staff_client.get(reverse("rental_list"), {"equipment": equipment.pk, "date": self.now.date()})
            grid = {row["label"]: row["cells"] for row in response.context["schedule"]["rows"]}
            self.assertEqual(grid["09:00"][1]["rentals"][0]["status"], status)

    def test_earlier_slots_can_be_queried_and_submitted(self):
        earlier_start = self.start - timedelta(days=1, hours=1)
        earlier_due = earlier_start + timedelta(hours=1)
        params = self.period_data(earlier_start, earlier_due)
        catalog = self.staff_client.get(reverse("rental_catalog"), params)
        self.assertFalse(catalog.context["period"].errors)
        form = self.staff_client.get(reverse("rental_create"), {"equipment": self.projector.pk, **params})
        self.assertEqual(form.context["form"]["start_at"].value(), earlier_start)
        rental = self.apply(start=earlier_start, due=earlier_due)
        self.assertEqual(rental.start_at, earlier_start)
        self.assertEqual(rental.due_at, earlier_due)
        self.assertEqual(rental.status, EquipmentRental.Status.RESERVED)
        rental.status = EquipmentRental.Status.RETURNED
        rental.checkout_at, rental.returned_at = earlier_start, earlier_due
        rental.save()
        blocked = self.staff_client.post(reverse("rental_create"), self.application_data(earlier_start, earlier_due))
        self.assertContains(blocked, "所選時段與以下設備的租借紀錄衝突")

    def test_application_accepts_opening_to_closing_and_defaults_to_next_opening(self):
        morning = self.start.replace(hour=8)
        evening = self.start.replace(hour=22)
        url = reverse("rental_create")
        early = self.staff_client.post(url, self.application_data(morning - timedelta(hours=1), evening))
        self.assertContains(early, "請選擇 08:00 至 21:00 之間的整點")
        late = self.staff_client.post(url, self.application_data(morning, evening + timedelta(hours=1)))
        self.assertContains(late, "請選擇 09:00 至 22:00 之間的整點")
        self.assertFalse(EquipmentRental.objects.exists())
        self.apply(start=morning, due=evening)
        with patch("django.utils.timezone.now", return_value=evening):
            form = self.staff_client.get(url).context["form"]
        self.assertEqual(form["start_at"].value(), morning + timedelta(days=1))
        self.assertEqual(form["due_at"].value(), morning + timedelta(days=1, hours=1))

    def test_overdue_equipment_blocks_checkout_of_later_booking(self):
        current = self.apply()
        previous = EquipmentRental.objects.create(
            applicant=self.other, borrower_name="前一筆租借人", start_at=self.start - timedelta(hours=1), due_at=self.start,
            checkout_at=self.start - timedelta(hours=1), status=EquipmentRental.Status.BORROWED,
        )
        previous.items.create(equipment=self.projector, equipment_label=str(self.projector))
        overdue = self.manager_client.get(reverse("rental_list"), {"status": "overdue"})
        self.assertContains(overdue, previous.number)
        self.assertNotContains(overdue, current.number)
        self.action(current, "checkout")
        response = self.manager_client.get(reverse("rental_detail", args=[current.pk]))
        self.assertContains(response, "有設備仍未歸還")
        current.refresh_from_db()
        self.assertEqual(current.status, EquipmentRental.Status.RESERVED)

    def test_weekly_schedule_shares_names_without_private_details(self):
        current = self.apply(borrower_name="本週使用者", purpose="私人用途")
        cancelled = self.apply(borrower_name="已取消使用者", start=self.due, due=self.due + timedelta(hours=1))
        self.action(cancelled, "cancel", {"cancellation_reason": "行程變更"}, client=self.staff_client)
        self.apply(borrower_name="另一設備使用者", equipment=[self.screen.pk])
        previous = EquipmentRental.objects.create(
            applicant=self.applicant, borrower_name="上週使用者", status=EquipmentRental.Status.RETURNED,
            start_at=self.start - timedelta(days=7), due_at=self.due - timedelta(days=7),
            checkout_at=self.start - timedelta(days=7), returned_at=self.due - timedelta(days=7),
        )
        previous.items.create(equipment=self.projector, equipment_label=str(self.projector))
        PermissionRule.objects.create(user=self.other, permission="assets.access", effect="deny")
        visitor = Client()
        visitor.force_login(self.other)
        url = reverse("rental_list")
        response = visitor.get(url, {"equipment": self.projector.pk, "date": timezone.localdate()})
        self.assertContains(response, "本週使用者")
        self.assertContains(response, "上週使用者")
        self.assertContains(response, 'data-slot="2026-12-01 09:00"')
        self.assertContains(response, '<time datetime="2026-12-01" aria-current="date">12/1(二)</time>', html=True)
        self.assertContains(response, "11/30(一)")
        self.assertContains(response, '<th scope="row">09:00</th>', html=True)
        self.assertContains(response, '<td data-slot="2026-12-01 10:00" class="rental-week-today"></td>', html=True)
        self.assertNotContains(response, "空檔")
        rows = {row["label"]: row["cells"] for row in response.context["schedule"]["rows"]}
        self.assertEqual(list(rows), [f"{hour:02}:00" for hour in range(8, 22)])
        self.assertTrue(all(len(cells) == 7 for cells in rows.values()))
        self.assertEqual(rows["09:00"][1]["rentals"][0]["borrower"], "本週使用者")
        self.assertFalse(rows["10:00"][1]["rentals"])
        for private in ("私人用途", "0912-000-000", "已取消使用者", "另一設備使用者", current.number):
            self.assertNotContains(response, private)
        self.assertNotContains(response, 'id="rental-records"')
        self.assertNotContains(response, reverse("rental_create"))
        self.assertEqual(visitor.get(reverse("rental_create")).status_code, 403)
        self.assertRedirects(
            visitor.get(reverse("rental_schedule"), {"equipment": self.projector.pk, "date": "2026-12-01"}),
            f"{url}?equipment={self.projector.pk}&date=2026-12-01#rental-schedule",
        )
        filtered = self.staff_client.get(url, {"status": "reserved", "q": "本週使用者"})
        self.assertIsNotNone(filtered.context["schedule"]["selected"])
        self.assertContains(filtered, 'name="status" value="reserved"')
        self.assertEqual(Client().get(url).status_code, 302)
        FeaturePanel.objects.filter(code="assets").update(status=FeaturePanel.Status.DEVELOPING)
        self.assertEqual(visitor.get(url).status_code, 403)

    def test_weekly_grid_shows_overnight_bookings_and_overdue_overlap(self):
        following_midnight = self.start.replace(hour=0) + timedelta(days=1)
        self.apply(
            borrower_name="跨日租借人", start=following_midnight - timedelta(hours=3),
            due=following_midnight + timedelta(hours=9),
        )
        self.apply()
        previous = EquipmentRental.objects.create(
            applicant=self.other, borrower_name="逾期租借人", status=EquipmentRental.Status.BORROWED,
            start_at=self.start - timedelta(hours=1), checkout_at=self.start - timedelta(minutes=45),
            due_at=self.start,
        )
        previous.items.create(equipment=self.projector, equipment_label=str(self.projector))
        response = self.staff_client.get(reverse("rental_list"), {"equipment": self.projector.pk, "date": timezone.localdate()})
        rows = {row["label"]: row["cells"] for row in response.context["schedule"]["rows"]}
        for hour, day_index in [("21:00", 1), ("08:00", 2)]:
            self.assertEqual(rows[hour][day_index]["rentals"][0]["borrower"], "跨日租借人")
        self.assertFalse(rows["09:00"][2]["rentals"])
        self.assertEqual({entry["status"] for entry in rows["09:00"][1]["rentals"]}, {"overdue", "reserved"})
        self.assertFalse(rows["10:00"][1]["rentals"])

    def test_schedule_fragment_updates_selected_equipment_and_week(self):
        following_week = self.start + timedelta(days=7)
        self.apply(
            start=following_week, due=following_week + timedelta(hours=1),
            equipment=[self.screen.pk], borrower_name="下週布幕租借人",
        )
        url = reverse("rental_list")
        headers = {"X-Requested-With": "XMLHttpRequest"}
        response = self.staff_client.get(url, {
            "equipment": self.screen.pk, "date": following_week.date(), "status": "reserved", "q": "布幕",
        }, headers=headers)
        self.assertTemplateUsed(response, "assets/_rental_schedule_results.html")
        self.assertContains(response, "下週布幕租借人")
        self.assertContains(response, 'data-slot="2026-12-08 09:00"')
        self.assertContains(response, "status=reserved")
        self.assertNotContains(response, 'id="rental-records"')
        self.assertNotContains(response, "0912-000-000")
        invalid = self.staff_client.get(url, {"equipment": self.screen.pk, "date": "invalid"}, headers=headers)
        self.assertContains(invalid, 'role="alert"', status_code=422)

    def test_access_and_equipment_management(self):
        rental = self.apply()
        detail = reverse("rental_detail", args=[rental.pk])
        self.assertEqual(self.action(rental, "approve").status_code, 404)
        self.assertEqual(self.action(rental, "checkout", client=self.staff_client).status_code, 403)
        self.assertEqual(self.staff_client.get(reverse("rental_equipment_create")).status_code, 403)
        outsider = Client()
        outsider.force_login(self.other)
        self.assertEqual(outsider.get(detail).status_code, 404)
        self.assertEqual(self.action(rental, "cancel", {"cancellation_reason": "取消"}, client=outsider).status_code, 404)
        self.assertNotContains(outsider.get(reverse("rental_list"), {"q": rental.number}), rental.number + "</code>")
        edit = reverse("rental_equipment_edit", args=[self.projector.pk])
        self.assertContains(self.manager_client.get(edit), "編輯可租借設備")
        self.assertRedirects(self.manager_client.post(edit, {"code": self.projector.code, "name": self.projector.name}), reverse("rental_catalog"))
        self.assertNotContains(self.staff_client.get(reverse("rental_catalog")), self.projector.code)
        rental.refresh_from_db()
        self.assertEqual(rental.status, EquipmentRental.Status.RESERVED)
        FeaturePanel.objects.filter(code="assets").update(status=FeaturePanel.Status.DEVELOPING)
        self.assertEqual(self.staff_client.get(reverse("rental_catalog")).status_code, 403)
        self.assertNotContains(self.staff_client.get(reverse("home")), reverse("rental_list"))

    def test_equipment_notes_and_code_order_in_catalog_and_selectors(self):
        create = self.manager_client.post(reverse("rental_equipment_create"), {
            "code": "AA-01", "name": "Z 相機", "active": "on", "notes": "取用前先確認電量。",
        })
        self.assertRedirects(create, reverse("rental_catalog"))
        unit = RentalEquipment.objects.get(code="AA-01")
        self.assertEqual(unit.notes, "取用前先確認電量。")
        edit_url = reverse("rental_equipment_edit", args=[unit.pk])
        self.assertContains(self.manager_client.get(edit_url), "取用前先確認電量。")
        self.assertRedirects(self.manager_client.post(edit_url, {
            "code": unit.code, "name": unit.name, "active": "on", "notes": "歸還時請附上充電器。",
        }), reverse("rental_catalog"))

        expected = ["AA-01", "PR-01", "SC-01"]
        catalog = self.staff_client.get(reverse("rental_catalog"))
        self.assertContains(catalog, "歸還時請附上充電器。")
        self.assertContains(catalog, "rental-catalog-apply")
        self.assertEqual([item.code for item in catalog.context["equipment"]], expected)
        form = self.staff_client.get(reverse("rental_create")).context["form"]
        self.assertEqual([item.code for item in form.fields["equipment"].queryset], expected)
        rentals = self.staff_client.get(reverse("rental_list"))
        self.assertContains(rentals, "rental-apply-button")
        schedule_form = rentals.context["schedule"]["form"]
        self.assertEqual([item.code for item in schedule_form.fields["equipment"].queryset], expected)
