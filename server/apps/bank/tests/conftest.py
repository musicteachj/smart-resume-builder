import pytest
from django.contrib.auth import get_user_model

from apps.bank.models import BankEntry


@pytest.fixture
def other_user(db):
    return get_user_model().objects.create_user(email="rival@example.com", name="Rival", password="sup3rSecret!")


@pytest.fixture
def make_entry(db):
    def make(user, **kw):
        kw.setdefault("kind", "role")
        kw.setdefault("title", "Engineer")
        return BankEntry.objects.create(user=user, **kw)

    return make
