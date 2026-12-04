"""Dropping CAMO-era interstitial papers, and pruning the directories left behind."""

import importlib

import pytest
from django.apps import apps as django_apps
from django.test import override_settings

from apps.interstitial import prune
from apps.interstitial.models import InterstitialPaper

migration = importlib.import_module(
    "apps.interstitial.migrations.0004_drop_camo_era_papers"
)


def _papers():
    InterstitialPaper.objects.create(identifier="a" * 32, state={"filename": "old.pdf"})
    InterstitialPaper.objects.create(
        identifier="b" * 32, state={"format": "interstitial-review-state/2"}
    )


@pytest.mark.django_db
def test_camo_era_papers_are_refused_until_archived(monkeypatch):
    _papers()
    monkeypatch.delenv("LOOM_CAMO_DATA_ARCHIVED", raising=False)
    with pytest.raises(RuntimeError, match="1 interstitial paper"):
        migration.drop_camo_era_papers(django_apps, None)
    assert InterstitialPaper.objects.count() == 2


@pytest.mark.django_db
def test_archived_camo_era_papers_are_deleted_and_warp_papers_kept(monkeypatch):
    _papers()
    monkeypatch.setenv("LOOM_CAMO_DATA_ARCHIVED", "1")
    migration.drop_camo_era_papers(django_apps, None)
    assert list(InterstitialPaper.objects.values_list("identifier", flat=True)) == [
        "b" * 32
    ]


@pytest.mark.django_db
def test_no_camo_era_papers_needs_no_confirmation(monkeypatch):
    InterstitialPaper.objects.create(
        identifier="b" * 32, state={"format": "interstitial-review-state/2"}
    )
    monkeypatch.delenv("LOOM_CAMO_DATA_ARCHIVED", raising=False)
    migration.drop_camo_era_papers(django_apps, None)
    assert InterstitialPaper.objects.count() == 1


@pytest.mark.django_db
def test_prune_lists_then_removes_only_unowned_directories(tmp_path, capsys):
    InterstitialPaper.objects.create(identifier="b" * 32, state={})
    root = tmp_path / "interstitial" / "papers"
    for name in ("a" * 32, "b" * 32):
        (root / name).mkdir(parents=True)
    with override_settings(MEDIA_ROOT=tmp_path):
        assert prune.main([]) == 0
        assert (root / ("a" * 32)).is_dir()
        assert "1 orphaned paper directory found" in capsys.readouterr().out
        assert prune.main(["--delete"]) == 0
    assert not (root / ("a" * 32)).exists() and (root / ("b" * 32)).is_dir()
