from django.contrib import admin
from django.urls import path

admin.site.site_header = "Job apply pipeline"
admin.site.site_title = "Job apply pipeline"
admin.site.index_title = "Review console"

urlpatterns = [
    path("admin/", admin.site.urls),
]
