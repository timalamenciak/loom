"""LLM endpoints kept in Django admin, as the interstitial workflow uses them."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

from apps.interstitial import endpoints, services
from apps.interstitial.admin import LLMEndpointForm
from apps.interstitial.choices import model_profiles
from apps.interstitial.engine.review_service import NO_JUDGE
from apps.interstitial.models import LLMEndpoint

pytestmark = pytest.mark.django_db


def endpoint(key, **values):
    values = {
        "label": key.title(),
        "backend": LLMEndpoint.BACKEND_OLLAMA,
        "model": f"{key}:1b",
        "base_url": "http://localhost:11434/v1",
        **values,
    }
    return LLMEndpoint.objects.create(key=key, **values)


def test_enabled_endpoints_become_the_engine_config():
    endpoint("alpha", temperature=0.2)
    endpoint(
        "beta",
        backend=LLMEndpoint.BACKEND_ANTHROPIC,
        base_url="",
        api_key="sk-secret",
        default_annotate=True,
        default_judge=True,
    )
    endpoint("gamma", enabled=False)

    config = endpoints.model_config()

    assert set(config["models"]) == {"alpha", "beta"}
    assert config["defaults"] == {
        "extract": "alpha",
        "annotate": "beta",
        "judge": "beta",
    }
    assert config["models"]["alpha"]["temperature"] == 0.2
    assert config["models"]["beta"]["endpoint"] == "beta"
    assert "sk-secret" not in repr(config)
    assert ("beta", "Beta") in model_profiles()


def test_no_judge_unless_one_is_marked():
    endpoint("alpha")
    assert endpoints.model_config()["defaults"]["judge"] == NO_JUDGE


def test_marking_a_default_unmarks_the_previous_one():
    first = endpoint("alpha", default_extract=True)
    endpoint("beta", default_extract=True)
    first.refresh_from_db()
    assert not first.default_extract


def test_without_endpoints_the_yaml_file_is_used(settings, tmp_path, monkeypatch):
    monkeypatch.setenv("INTERSTITIAL_CONFIG_DIR", str(tmp_path))
    assert endpoints.model_config()["models"] == {}
    (tmp_path / "web_models.yaml").write_text(
        "defaults: {extract: m, annotate: m}\n"
        "models: {m: {model: x, backend: ollama, base_url: http://h/v1}}\n",
        encoding="utf-8",
    )
    assert list(endpoints.model_config()["models"]) == ["m"]


def test_caller_gets_the_current_key(monkeypatch):
    seen = {}

    def fake(profile, step, api_key=None):
        seen["key"] = api_key
        return "caller"

    monkeypatch.setattr("apps.interstitial.engine.pipeline.make_caller", fake)
    row = endpoint("beta", api_key="old")
    profile = row.profile()
    row.api_key = "rotated"
    row.save()
    assert endpoints.make_caller(profile, "extract") == "caller"
    assert seen["key"] == "rotated"

    row.delete()
    with pytest.raises(ValueError, match="no longer exists"):
        endpoints.make_caller(profile, "extract")


def test_extraction_uses_the_callers_key_not_a_keyless_one(monkeypatch, tmp_path):
    """Generating sentences once built its own caller from the profile, which
    carries no key, so a keyed OpenAI-compatible endpoint (LiteLLM) was sent
    the placeholder key and refused it. The service's caller must be used."""
    from apps.interstitial.engine import pipeline, warp_extract

    def keyless(profile, step, api_key=None):
        raise AssertionError("extraction built a caller without the stored key")

    seen = {}

    def run(caller, *args, **kwargs):
        seen["caller"] = caller
        return {"extraction": {}}

    monkeypatch.setattr(pipeline, "make_caller", keyless)
    monkeypatch.setattr(pipeline, "convert_pdf", lambda *a, **k: "# Title\n\nText.\n")
    monkeypatch.setattr(pipeline, "lookup_source", lambda *a: {"record": {}})
    monkeypatch.setattr(warp_extract, "run", run)
    profile = endpoint("keyed", backend=LLMEndpoint.BACKEND_OPENAI).profile()
    result = pipeline.Pipeline().extract_warp(
        tmp_path,
        profile,
        lambda message: None,
        predicate_group="g",
        caller="keyed-caller",
    )
    assert seen["caller"] == "keyed-caller"
    assert result["extraction"]["model"] == profile


def test_api_key_falls_back_to_the_named_variable(monkeypatch):
    monkeypatch.setenv("LOOM_TEST_KEY", "from-env")
    row = endpoint("beta", api_key_env="LOOM_TEST_KEY")
    assert row.api_key_value() == "from-env"
    assert row.profile()["api_key_env"] == "LOOM_TEST_KEY"


def test_admin_form_keeps_clears_and_never_shows_the_key():
    row = endpoint("beta", api_key="sk-secret")
    data = {
        "key": "beta",
        "label": "Beta",
        "enabled": "on",
        "backend": "ollama",
        "model": "m",
        "base_url": "http://h/v1",
        "structured": "on",
        "api_key": "",
    }
    form = LLMEndpointForm(instance=row)
    assert "sk-secret" not in str(form["api_key"])
    form = LLMEndpointForm(data, instance=row)
    assert form.is_valid(), form.errors
    assert form.save().api_key == "sk-secret"
    form = LLMEndpointForm({**data, "clear_api_key": "on"}, instance=row)
    assert form.is_valid(), form.errors
    assert form.save().api_key == ""


def test_base_url_required_except_for_anthropic():
    row = LLMEndpoint(key="x", label="X", backend="openai", model="m")
    with pytest.raises(Exception, match="base_url"):
        row.full_clean()
    row.backend = "anthropic"
    row.full_clean()


def test_admin_changes_reach_the_running_service(monkeypatch):
    built = services.build_service(engine=object(), warp=None)
    services.set_service(built)
    try:
        endpoint("alpha")
        assert "alpha" in services.get_service().config["models"]
        LLMEndpoint.objects.filter(key="alpha").update(enabled=False)
        endpoint("beta")
        assert set(services.get_service().config["models"]) == {"beta"}
    finally:
        services.set_service(None)


def test_import_command_copies_the_yaml(tmp_path, monkeypatch):
    monkeypatch.setenv("INTERSTITIAL_CONFIG_DIR", str(tmp_path))
    (tmp_path / "web_models.yaml").write_text(
        "defaults: {extract: m, annotate: m, judge: c}\n"
        "models:\n"
        "  m: {label: M, model: x, backend: ollama, base_url: http://h/v1,"
        " timeout: 60}\n"
        "  c: {model: claude, backend: anthropic, api_key_env: SOME_KEY}\n",
        encoding="utf-8",
    )
    call_command("import_llm_endpoints")
    m, c = LLMEndpoint.objects.get(key="m"), LLMEndpoint.objects.get(key="c")
    assert (m.label, m.timeout, m.default_extract, m.default_judge) == (
        "M",
        60,
        True,
        False,
    )
    assert c.default_judge and c.api_key_env == "SOME_KEY" and not c.api_key


def test_admin_changelist_renders(client):
    admin = get_user_model().objects.create_superuser("root", "r@example.org", "pw")
    client.force_login(admin)
    endpoint("alpha", api_key="sk-secret")
    page = client.get("/admin/interstitial/llmendpoint/")
    assert page.status_code == 200 and b"Alpha" in page.content
    page = client.get(f"/admin/interstitial/llmendpoint/{LLMEndpoint.objects.get().pk}/change/")
    assert page.status_code == 200 and b"sk-secret" not in page.content


def test_openai_compatible_calls_stream_and_assemble_the_reply():
    """A long extraction sent as one blocking request outlived Brine's gateway
    and came back as a 504. The request is streamed and its pieces joined."""
    from types import SimpleNamespace as NS

    from apps.interstitial.engine.model_support import OpenAICompatCaller

    def chunk(content=None, finish=None, usage=None, choices=True):
        delta = NS(content=content, reasoning_content=None)
        return NS(
            choices=[NS(delta=delta, finish_reason=finish)] if choices else [],
            usage=usage,
        )

    sent = {}

    def create(**kwargs):
        sent.update(kwargs)
        return iter(
            [
                chunk('{"a": '),
                chunk("1}"),
                chunk(finish="stop"),
                chunk(choices=False, usage=NS(prompt_tokens=7, completion_tokens=3)),
            ]
        )

    client = NS(chat=NS(completions=NS(create=create)))
    caller = OpenAICompatCaller(client, model="m", max_tokens=100, verbose=False)
    response = caller._stream(caller._kwargs("system", "user"))
    assert sent["stream"] is True
    assert sent["stream_options"] == {"include_usage": True}
    assert response.content[0].text == '{"a": 1}'
    assert response.stop_reason == "end_turn"
    assert (response.usage.input_tokens, response.usage.output_tokens) == (7, 3)
