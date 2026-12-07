from django.urls import path

from . import views

entries = views.BankEntryViewSet.as_view({"get": "list", "post": "create"})
entry = views.BankEntryViewSet.as_view({"get": "retrieve", "patch": "partial_update", "delete": "destroy"})

urlpatterns = [
    path("entries", entries, name="bank-entries"),
    path("entries/<uuid:pk>", entry, name="bank-entry"),
    path("fill-from-resume", views.fill_from_resume, name="bank-fill-from-resume"),
    path("replace-from-resume", views.replace_from_resume, name="bank-replace-from-resume"),
]
