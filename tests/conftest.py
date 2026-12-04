import pytest


@pytest.fixture
def superuser(db):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    return User.objects.create_superuser("admin", "admin@test.example", "password123")


@pytest.fixture(autouse=True)
def crossref_offline(monkeypatch):
    """No test reaches Crossref: converting a PDF upload looks it up there, and
    an offline lookup is a warning, never an answer. A test that wants one
    patches `source_lookup.bibliographic` or `source_lookup.Crossref`."""
    from apps.interstitial.engine import source_lookup
    from apps.warp.core.vocab_sources import HttpCache

    class OfflineCrossref(source_lookup.Crossref):
        def __init__(self, directory):
            self.http = HttpCache(directory, offline=True)

    monkeypatch.setattr(source_lookup, "Crossref", OfflineCrossref)
