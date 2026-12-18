from django.conf import settings
from django.contrib import admin, messages
from django.db import DatabaseError, transaction
from django.shortcuts import redirect
from django.urls import path
from django.views.decorators.http import require_POST

from .audit import audit_context, record
from .department_sync import DepartmentSyncError, sync_departments
from .models import Department, DepartmentSyncState, MicrosoftIdentity, PermissionAudit, UserProfile

@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return not settings.M365_DEPARTMENT_SYNC_ENABLED and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return not settings.M365_DEPARTMENT_SYNC_ENABLED and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not settings.M365_DEPARTMENT_SYNC_ENABLED and super().has_delete_permission(request, obj)


@admin.register(DepartmentSyncState)
class DepartmentSyncStateAdmin(admin.ModelAdmin):
    change_list_template = "admin/platform_stub/departmentsyncstate/change_list.html"
    list_display = ["last_success", "next_attempt", "department_count", "employee_count", "last_error"]
    readonly_fields = ["last_success", "next_attempt", "department_count", "employee_count", "last_error", "lease_until"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        sync_view = transaction.non_atomic_requests(self.admin_site.admin_view(require_POST(self.sync_now)))
        return [path("sync-now/", sync_view, name="platform_stub_departmentsyncstate_sync_now"), *super().get_urls()]

    def sync_now(self, request):
        if not settings.M365_DEPARTMENT_SYNC_ENABLED:
            self.message_user(request, "M365 組織同步目前已停用。", messages.WARNING)
            return redirect("admin:platform_stub_departmentsyncstate_changelist")

        with audit_context(source="M365 手動組織同步", request=request):
            try:
                result = sync_departments(force=True)
            except (DepartmentSyncError, DatabaseError) as error:
                record("background", outcome="M365 同步失敗")
                message = str(error) if isinstance(error, DepartmentSyncError) else "資料庫暫時忙碌，請稍後再同步。"
                self.message_user(request, message, messages.ERROR)
            else:
                if result is None:
                    self.message_user(request, "人員同步正在執行，請稍後查看同步狀態。", messages.WARNING)
                else:
                    record("background", outcome="M365 同步成功")
                    self.message_user(
                        request, f"已同步 {result['departments']} 個部門與 {result['employees']} 位成員。",
                        messages.SUCCESS,
                    )
        return redirect("admin:platform_stub_departmentsyncstate_changelist")

admin.site.register(UserProfile)


@admin.register(MicrosoftIdentity)
class MicrosoftIdentityAdmin(admin.ModelAdmin):
    list_display = ["user", "tenant_id", "object_id", "department_name", "last_synced_at"]
    search_fields = ["user__username", "principal_name"]
    autocomplete_fields = ["user"]
    readonly_fields = ["principal_name", "department_name", "last_synced_at"]


@admin.register(PermissionAudit)
class PermissionAuditAdmin(admin.ModelAdmin):
    list_display = ["created_at", "actor_label", "target_type", "target_label"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser


from .models import OperationLog

@admin.register(OperationLog)
class OperationLogAdmin(admin.ModelAdmin):
    list_display = ['created_at','actor_label','action','model_label','object_id','outcome']
    list_filter = ['action','source']
    search_fields = ['actor_label','object_label','object_id','path']
    readonly_fields = [field.name for field in OperationLog._meta.fields]
    def has_add_permission(self, request): return False
    def has_change_permission(self, request, obj=None): return False
    def has_delete_permission(self, request, obj=None): return False
    def has_view_permission(self, request, obj=None): return request.user.is_superuser
    def get_queryset(self, request):
        from .audit import retention_cutoff
        return super().get_queryset(request).filter(created_at__gte=retention_cutoff())
