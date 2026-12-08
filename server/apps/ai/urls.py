from django.urls import path

from .tailor.views import (
    TailorRunAnswersView,
    TailorRunContinueView,
    TailorRunDetailView,
    TailorRunStartView,
)
from .views import (
    AtsCheckView,
    CoverLetterView,
    GenerateSummaryView,
    ImproveBulletView,
    ParseResumeView,
    TailorJDView,
)

urlpatterns = [
    path("improve-bullet", ImproveBulletView.as_view(), name="improve-bullet"),
    path("generate-summary", GenerateSummaryView.as_view(), name="generate-summary"),
    path("tailor-jd", TailorJDView.as_view(), name="tailor-jd"),
    path("parse-resume", ParseResumeView.as_view(), name="parse-resume"),
    path("cover-letter", CoverLetterView.as_view(), name="cover-letter"),
    path("ats-check", AtsCheckView.as_view(), name="ats-check"),
    # The tailoring workflow (Server-Sent Events). `tailor-jd` above stays until the client moves to these.
    path("tailor-runs", TailorRunStartView.as_view(), name="tailor-run-start"),
    path("tailor-runs/<uuid:run_id>", TailorRunDetailView.as_view(), name="tailor-run-detail"),
    path("tailor-runs/<uuid:run_id>/answers", TailorRunAnswersView.as_view(), name="tailor-run-answers"),
    path("tailor-runs/<uuid:run_id>/continue", TailorRunContinueView.as_view(), name="tailor-run-continue"),
]
