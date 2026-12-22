from django.contrib import admin
from django.urls import path
from django.views.generic import RedirectView

from core.views import apply_queue, dashboard

admin.site.site_header = "Job apply pipeline"
admin.site.site_title = "Job apply pipeline"
admin.site.index_title = "Review console"
admin.site.site_url = "/admin/dashboard/"  # the header's "View site" link opens the dashboard

urlpatterns = [
    path("", RedirectView.as_view(url="/admin/dashboard/", permanent=False)),
    path("admin/dashboard/", dashboard, name="dashboard"),
    path("admin/apply/", apply_queue, name="apply_queue"),
    path("admin/", admin.site.urls),
]
