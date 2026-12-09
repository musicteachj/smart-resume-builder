import logging

from django.apps import AppConfig
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db.models.signals import post_migrate

logger = logging.getLogger(__name__)


def check_configured_models() -> None:
    """Refuse to start if a model we would request has no pinned price: `AI_MODEL_SIMPLE`,
    `AI_MODEL_TAILOR`, `AI_MODEL_EVAL_JUDGE`, and every server-side fallback target. Run from `ready()`, so gunicorn
    won't boot with one (Django's system checks don't run under gunicorn)."""
    from .pricing import unpriced_models
    from .service import _FALLBACKS

    configured = [settings.AI_MODEL_SIMPLE, settings.AI_MODEL_TAILOR, settings.AI_MODEL_EVAL_JUDGE,
                  *_FALLBACKS.values()]
    missing = unpriced_models(configured)
    if missing:
        raise ImproperlyConfigured(
            f"No price is pinned in apps/ai/pricing.py for the configured AI model(s): {', '.join(missing)}. "
            "Add the price, or set AI_MODEL_SIMPLE / AI_MODEL_TAILOR / AI_MODEL_EVAL_JUDGE to a priced model."
        )


def setup_checkpoint_tables(using: str = "default", **kwargs) -> None:
    """`post_migrate` handler: run LangGraph's idempotent `PostgresSaver.setup()` after every migrate,
    so a LangGraph upgrade that changes its schema is applied. Default database only, PostgreSQL only.
    Errors are logged and re-raised so a failed setup fails `migrate`."""
    from django.db import connections

    if using != "default" or connections[using].vendor != "postgresql":
        return
    from .tailor import checkpoints

    try:
        with checkpoints.open_saver() as saver:
            saver.setup()
    except Exception:
        logger.exception("LangGraph checkpoint table setup failed")
        raise


class AiConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.ai"
    label = "ai"

    def ready(self) -> None:
        check_configured_models()
        from django.db.models.signals import post_delete

        from .models import TailorRun
        from .tailor.runs import delete_checkpoint_thread

        post_delete.connect(
            delete_checkpoint_thread, sender=TailorRun, dispatch_uid="ai.tailorrun.delete_checkpoint_thread"
        )
        post_migrate.connect(setup_checkpoint_tables, sender=self, dispatch_uid="ai_checkpoint_setup")
