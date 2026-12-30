from django.contrib import admin

from core.models import DatabaseBackupRun


@admin.register(DatabaseBackupRun)
class DatabaseBackupRunAdmin(admin.ModelAdmin):
    list_display = (
        'started_at',
        'finished_at',
        'status',
        'file_name',
        'bytes_written',
        'documents_file_name',
        'documents_bytes_written',
        'error_code',
    )
    list_filter = ('status',)
    readonly_fields = (
        'id',
        'status',
        'started_at',
        'finished_at',
        'file_name',
        'bytes_written',
        'documents_file_name',
        'documents_bytes_written',
        'error_code',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
