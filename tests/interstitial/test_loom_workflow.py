"""The interstitial workflow inside Loom: assignment, access, the page's API,
the job worker, audit, submission and review.

Models, terminology and parsing are the engine's own fakes (warp_fixtures), so
no test makes a network call. Jobs are run in the test's thread through the
worker's functions, as `process_interstitial_jobs` runs them.
"""

from __future__ import annotations

import json

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse

from apps.audit.models import AuditEvent
from apps.interstitial import services
from apps.interstitial.engine.review_service import ServiceError, load_models
from apps.interstitial.management.commands.interstitial import without_django_options
from apps.interstitial.models import InterstitialJob, InterstitialPaper
from apps.interstitial.store import DatabaseStore
from apps.projects.models import (
    Assignment,
    Document,
    Project,
    ProjectMembership,
    Workflow,
    WorkSession,
)
from apps.projects.services import (
    assign_document,
    set_project_workflow,
    workflow_locked,
)
from tests.interstitial import warp_fixtures as fx

PDF = b"%PDF-1.4\nfixture"


@pytest.fixture(scope="session")
def warp_engine(warp_release):
    from apps.interstitial.engine import warp_pipeline

    return warp_pipeline.WarpPipeline(warp_release)


@pytest.fixture
def service(settings, tmp_path, warp_engine):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    models = tmp_path / "models.yaml"
    models.write_text(fx.MODELS_YAML, encoding="utf-8")
    calls = []
    built = services.build_service(
        config=load_models(models),
        store=DatabaseStore(),
        engine=fx.FakeWebPipeline(),
        warp=warp_engine,
        caller_factory=lambda profile, step: fx.mock_caller(set(), calls),
        gateway_factory=lambda directory: fx.FakeGateway(False),
        parser_factory=fx.FixtureParser,
    )
    built.calls = calls
    services.set_service(built)
    yield built
    services.set_service(None)


@pytest.fixture
def people(db):
    User = get_user_model()
    return {
        name: User.objects.create_user(name, f"{name}@test.example", "pw", first_name=name.title())
        for name in ("owner", "writer", "grapher", "checker", "outsider")
    }


@pytest.fixture
def project(people):
    project = Project.objects.create(
        name="Grassland", created_by=people["owner"], workflow=Workflow.INTERSTITIAL,
        interstitial_settings={"predicate_group": "causal"},
    )
    for name, role in (
        ("owner", ProjectMembership.ROLE_ADMIN),
        ("writer", ProjectMembership.ROLE_ANNOTATOR),
        ("grapher", ProjectMembership.ROLE_ANNOTATOR),
        ("checker", ProjectMembership.ROLE_REVIEWER),
    ):
        ProjectMembership.objects.create(project=project, user=people[name], role=role)
    return project


@pytest.fixture
def document(project, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return Document.objects.create(
        project=project, source=Document.SOURCE_PDF_UPLOAD, title="Dune grazing",
        pdf_file=SimpleUploadedFile("dune.pdf", PDF, content_type="application/pdf"),
    )


@pytest.fixture
def assignment(project, document, people):
    return assign_document(project, document, people["writer"], people["owner"])


def api(assignment, paper, suffix=""):
    return f"/interstitial/assignments/{assignment.pk}/api/documents/{paper.identifier}{suffix}"


def run_jobs():
    while job := services.next_job():
        services.run_job(job)


def open_and_extract(client, people, assignment):
    client.force_login(people["writer"])
    page = client.get(reverse("interstitial-review", args=[assignment.pk]))
    assert page.status_code == 200
    paper = InterstitialPaper.objects.get(assignment=assignment)
    state = client.get(api(assignment, paper)).json()
    for step in ("convert", "extract"):
        started = client.post(api(assignment, paper, f"/{step}"),
                              {"version": state["version"]}, content_type="application/json")
        assert started.status_code == 202, started.json()
        run_jobs()
        state = client.get(api(assignment, paper)).json()
        assert not state["busy"] and not state["error"], state
    return paper, state


def verify_all(client, assignment, paper, state):
    edits = [{"finding_id": f["finding_id"], "review": "verified"} for f in state["findings"]]
    response = client.patch(api(assignment, paper),
                            json.dumps({"version": state["version"], "findings": edits}),
                            content_type="application/json")
    assert response.status_code == 200, response.json()
    return response.json()


# ── Assignment and access ────────────────────────────────────────────────────


def test_every_assignment_takes_the_projects_workflow(project, document, people):
    assert assign_document(project, document, people["writer"], people["owner"]).workflow == "interstitial"
    assert assign_document(project, document, people["grapher"], people["owner"]).workflow == "interstitial"


def test_interstitial_needs_a_pdf(project, people):
    bare = Document.objects.create(project=project, source=Document.SOURCE_RIS_IMPORT,
                                   title="Abstract only")
    with pytest.raises(ValueError, match="attach one"):
        assign_document(project, bare, people["writer"], people["owner"])


def test_each_workflows_views_refuse_the_others_assignments(client, project, document, people,
                                                            assignment, service):
    client.force_login(people["writer"])
    graph_view = client.get(reverse("annotate", kwargs={"pk": project.pk, "doc_pk": document.pk}))
    assert graph_view.status_code == 403
    # A manual assignment, as a project's started work keeps after projects.0006.
    grapher = Assignment.objects.create(project=project, document=document,
                                        annotator=people["grapher"], assigned_by=people["owner"],
                                        workflow=Workflow.MANUAL)
    client.force_login(people["grapher"])
    assert client.get(reverse("interstitial-review", args=[grapher.pk])).status_code == 403
    # Nor may anyone open another person's assignment.
    assert client.get(reverse("interstitial-review", args=[assignment.pk])).status_code == 403


def test_an_open_paper_locks_the_projects_workflow(client, project, people, assignment, service):
    assert not workflow_locked(project)
    client.force_login(people["writer"])
    assert client.get(reverse("interstitial-review", args=[assignment.pk])).status_code == 200
    assert workflow_locked(project)
    with pytest.raises(ValueError, match="can no longer change"):
        set_project_workflow(project, Workflow.MANUAL, people["owner"])


# ── The page and its API ─────────────────────────────────────────────────────


def test_opening_creates_the_paper_with_project_defaults_and_a_session(client, people,
                                                                       assignment, service):
    client.force_login(people["writer"])
    page = client.get(reverse("interstitial-review", args=[assignment.pk]))
    assert page.status_code == 200
    paper = InterstitialPaper.objects.get(assignment=assignment)
    assert paper.predicate_group == "causal" and paper.warp_commit
    assert paper.state["predicate_group"] == "causal"
    assert (paper.state["filename"]).endswith(".pdf")
    assignment.refresh_from_db()
    assert assignment.status == Assignment.STATUS_IN_PROGRESS
    assert WorkSession.objects.filter(assignment=assignment, ended_at__isnull=True).exists()
    assert AuditEvent.objects.filter(action="interstitial.paper.open",
                                     target_id=paper.identifier).exists()
    # Opening again reuses the paper.
    client.get(reverse("interstitial-review", args=[assignment.pk]))
    assert InterstitialPaper.objects.filter(assignment=assignment).count() == 1
    # The page's API answers for this paper and no other.
    listed = client.get(f"/interstitial/assignments/{assignment.pk}/api/documents").json()
    assert [entry["id"] for entry in listed] == [paper.identifier]
    other = "f" * 32
    assert client.get(f"/interstitial/assignments/{assignment.pk}/api/documents/{other}").status_code == 404
    config = client.get(f"/interstitial/assignments/{assignment.pk}/api/config").json()
    assert "causal" in config["groups"]


def test_jobs_run_on_the_worker_and_changes_are_audited(client, people, assignment, service):
    paper, state = open_and_extract(client, people, assignment)
    jobs = list(InterstitialJob.objects.filter(paper=paper).order_by("created_at"))
    assert [job.step for job in jobs] == ["convert", "extract"]
    assert all(job.status == "done" and job.requested_by == people["writer"] for job in jobs)
    assert AuditEvent.objects.filter(action="interstitial.job.done",
                                     target_id=paper.identifier).count() == 2
    assert state["findings"]

    state = verify_all(client, assignment, paper, state)
    finding = state["findings"][0]
    assert finding["review"] == "verified"
    assert finding["revisions"][-1]["by"] == "Writer"  # the person, not "local reviewer"
    assert AuditEvent.objects.filter(action="interstitial.update", actor=people["writer"]).exists()

    stale = client.patch(api(assignment, paper), json.dumps({"version": 0, "findings": []}),
                         content_type="application/json")
    assert stale.status_code == 409 and "changed" in stale.json()["error"].lower()


def test_a_reviewer_cannot_write_through_the_annotators_api(client, people, assignment, service):
    paper, state = open_and_extract(client, people, assignment)
    client.force_login(people["checker"])
    response = client.patch(api(assignment, paper), json.dumps({"version": state["version"]}),
                            content_type="application/json")
    assert response.status_code == 403 and response.json()["error"]


def test_a_stopped_worker_leaves_retryable_papers(client, people, assignment, service):
    client.force_login(people["writer"])
    client.get(reverse("interstitial-review", args=[assignment.pk]))
    paper = InterstitialPaper.objects.get(assignment=assignment)
    state = client.get(api(assignment, paper)).json()
    client.post(api(assignment, paper, "/convert"), {"version": state["version"]},
                content_type="application/json")
    job = services.next_job()  # the worker took it, then stopped
    assert job.status == "running"
    assert services.recover_interrupted() == 1
    job.refresh_from_db()
    paper.refresh_from_db()
    assert job.status == "failed" and not paper.busy
    assert "Interrupted" in paper.state["message"]


def test_the_worker_command_drains_the_queue(client, people, assignment, service):
    client.force_login(people["writer"])
    client.get(reverse("interstitial-review", args=[assignment.pk]))
    paper = InterstitialPaper.objects.get(assignment=assignment)
    state = client.get(api(assignment, paper)).json()
    client.post(api(assignment, paper, "/convert"), {"version": state["version"]},
                content_type="application/json")
    call_command("process_interstitial_jobs")
    assert InterstitialJob.objects.get(paper=paper).status == "done"


# ── Submission and review ────────────────────────────────────────────────────


def test_submission_waits_for_accepted_annotations(client, people, assignment, service):
    paper, state = open_and_extract(client, people, assignment)
    verify_all(client, assignment, paper, state)
    response = client.post(reverse("interstitial-submit", args=[assignment.pk]))
    assert response.status_code == 302
    assignment.refresh_from_db()
    assert assignment.status == Assignment.STATUS_IN_PROGRESS


def test_reviewer_page_downloads_and_decisions(client, people, assignment, service):
    paper, _ = open_and_extract(client, people, assignment)
    client.force_login(people["outsider"])
    assert client.get(reverse("interstitial-reviewer", args=[assignment.pk])).status_code == 403

    client.force_login(people["checker"])
    page = client.get(reverse("interstitial-reviewer", args=[assignment.pk]))
    assert page.status_code == 200 and page.context["findings"]
    download = client.get(api(assignment, paper, "/download") + "?variant=corpus")
    assert download.status_code == 200
    event = AuditEvent.objects.get(action="interstitial.export", actor=people["checker"])
    assert event.diff["sha256"] == download["X-Content-SHA256"]
    assert event.diff["warp_commit"] == paper.warp_commit and event.diff["exporter"]

    # Only submitted work can be reviewed or returned.
    client.post(reverse("interstitial-review-decision", args=[assignment.pk]),
                {"decision": "reviewed"})
    assignment.refresh_from_db()
    assert assignment.status == Assignment.STATUS_IN_PROGRESS
    assignment.status = Assignment.STATUS_SUBMITTED
    assignment.save()
    client.post(reverse("interstitial-review-decision", args=[assignment.pk]),
                {"decision": "returned", "note": "Check f2"})
    assignment.refresh_from_db()
    assert assignment.status == Assignment.STATUS_RETURNED
    assert AuditEvent.objects.filter(action="assignment.return",
                                     diff__note="Check f2").exists()


def test_submitted_work_is_read_only(client, people, assignment, service):
    paper, state = open_and_extract(client, people, assignment)
    assignment.status = Assignment.STATUS_SUBMITTED
    assignment.save()
    response = client.patch(api(assignment, paper), json.dumps({"version": state["version"]}),
                            content_type="application/json")
    assert response.status_code == 409 and "read-only" in response.json()["error"]


def test_a_returned_paper_shows_the_reviewers_note(client, people, assignment, service):
    open_and_extract(client, people, assignment)
    assignment.status = Assignment.STATUS_SUBMITTED
    assignment.save()
    client.force_login(people["checker"])
    client.post(reverse("interstitial-review-decision", args=[assignment.pk]),
                {"decision": "returned", "note": "Sentence f2 overstates the effect."})

    client.force_login(people["writer"])
    page = client.get(reverse("interstitial-review", args=[assignment.pk]))
    assert page.context["return_note"]["note"] == "Sentence f2 overstates the effect."
    assert b"Returned for more work" in page.content and b"by Checker" in page.content
    queue = client.get(reverse("my-queue"))
    assert b"Sentence f2 overstates the effect." in queue.content


def test_interstitial_page_exposes_editability_and_pdf_link(
    client, people, assignment, service
):
    pdf_url = reverse("document-pdf", args=[assignment.document.pk])
    window_attr = f'data-pdf-window="loom-pdf-{assignment.document.pk}"'

    client.force_login(people["writer"])
    editable_page = client.get(
        reverse("interstitial-review", args=[assignment.pk])
    ).content.decode()
    assert 'data-editable="true"' in editable_page
    assert 'id="status-notice"' in editable_page
    assert 'id="submit-form"' in editable_page
    assert pdf_url in editable_page
    assert window_attr in editable_page
    assert "Open PDF in window" in editable_page
    assert "js/pdf-window.js" in editable_page

    # The annotator can open the PDF inline, while non-members are refused.
    # Drain streaming_content (via getvalue) rather than calling .close()
    # directly so Django's ClientHandler closing wrapper disconnects
    # close_old_connections before firing request_finished on PostgreSQL.
    pdf_response = client.get(pdf_url)
    assert pdf_response.status_code == 200
    assert pdf_response["Content-Type"] == "application/pdf"
    assert pdf_response["Content-Disposition"].startswith("inline;")
    assert pdf_response.getvalue() == PDF

    client.force_login(people["outsider"])
    assert client.get(pdf_url).status_code == 403

    # Reviewers also get the separate-window PDF control.
    client.force_login(people["checker"])
    reviewer_page = client.get(
        reverse("interstitial-reviewer", args=[assignment.pk])
    ).content.decode()
    assert pdf_url in reviewer_page
    assert window_attr in reviewer_page
    assert "js/pdf-window.js" in reviewer_page

    client.force_login(people["writer"])
    assignment.status = Assignment.STATUS_SUBMITTED
    assignment.save(update_fields=["status"])
    readonly_page = client.get(
        reverse("interstitial-review", args=[assignment.pk])
    ).content.decode()
    assert 'data-editable="false"' in readonly_page
    assert 'id="submit-form"' not in readonly_page
    assert window_attr in readonly_page


def test_starting_again_keeps_the_old_paper(client, people, assignment, service):
    old, _ = open_and_extract(client, people, assignment)
    client.force_login(people["outsider"])
    assert client.post(reverse("interstitial-restart", args=[assignment.pk])).status_code == 403

    client.force_login(people["writer"])
    response = client.post(reverse("interstitial-restart", args=[assignment.pk]))
    assert response.status_code == 302
    fresh = InterstitialPaper.objects.get(assignment=assignment)
    old.refresh_from_db()
    assert fresh.identifier != old.identifier and old.assignment is None
    assert not service.document(fresh.identifier)["findings"]
    assert service.document(old.identifier)["findings"]  # the earlier work is kept
    event = AuditEvent.objects.get(action="interstitial.paper.restart")
    assert event.diff["previous"] == old.identifier and event.actor == people["writer"]
    assert fresh.predicate_group == "causal"  # the project's default again

    # Not while a job runs, and not once the work is submitted.
    InterstitialPaper.objects.filter(pk=fresh.pk).update(busy=True)
    client.post(reverse("interstitial-restart", args=[assignment.pk]))
    assert InterstitialPaper.objects.get(assignment=assignment).pk == fresh.pk
    InterstitialPaper.objects.filter(pk=fresh.pk).update(busy=False)
    assignment.status = Assignment.STATUS_SUBMITTED
    assignment.save()
    client.post(reverse("interstitial-restart", args=[assignment.pk]))
    assert InterstitialPaper.objects.get(assignment=assignment).pk == fresh.pk


def test_starting_again_needs_a_paper(people, assignment, service):
    with pytest.raises(ServiceError):
        services.restart_paper(assignment, people["writer"])


@pytest.mark.slow
def test_annotate_accept_submit_and_review(client, people, assignment, service):
    """End to end through WARP's own scripts (slow: the worker process)."""
    paper, state = open_and_extract(client, people, assignment)
    state = verify_all(client, assignment, paper, state)
    client.post(api(assignment, paper, "/annotate"), {"version": state["version"]},
                content_type="application/json")
    run_jobs()
    state = client.get(api(assignment, paper)).json()
    for finding in state["findings"]:
        response = client.post(api(assignment, paper, f"/findings/{finding['finding_id']}/review"),
                               {"version": state["version"], "decision": "accepted"},
                               content_type="application/json")
        if response.status_code == 200:
            state = response.json()
        else:  # an annotation the engine will not let anyone accept is ignored instead
            state = client.patch(api(assignment, paper), json.dumps({
                "version": state["version"],
                "findings": [{"finding_id": finding["finding_id"], "review": "ignored"}]}),
                content_type="application/json").json()
    client.post(reverse("interstitial-submit", args=[assignment.pk]))
    assignment.refresh_from_db()
    assert assignment.status == Assignment.STATUS_SUBMITTED
    client.force_login(people["checker"])
    client.post(reverse("interstitial-review-decision", args=[assignment.pk]),
                {"decision": "reviewed"})
    assignment.refresh_from_db()
    assert assignment.status == Assignment.STATUS_REVIEWED


# ── Admin surfaces ───────────────────────────────────────────────────────────


def test_time_report_says_which_workflow_the_time_was(client, project, people, assignment):
    WorkSession.objects.create(assignment=assignment, annotator=people["writer"],
                               active_seconds=120)
    client.force_login(people["owner"])
    report = client.get(reverse("project-time-report", args=[project.pk])).content.decode()
    header, row = report.splitlines()[:2]
    assert header.endswith(",workflow") and row.endswith(",interstitial")


def test_settings_store_interstitial_defaults(project):
    from apps.projects.forms import InterstitialSettingsForm

    form = InterstitialSettingsForm(instance=project)
    form.cleaned_data = {"predicate_group": "cost", "extract_model": "",
                         "annotate_model": "", "judge_model": "none",
                         "judge_enabled": True, "cnl_enabled": False}
    assert form.interstitial_settings() == {"predicate_group": "cost",
                                            "models": {"judge": "none"},
                                            "steps": {"judge": True, "cnl": False}}


def test_pipeline_parts_are_on_until_switched_off(project):
    assert services.pipeline_switches(project) == {"judge": True, "cnl": True}
    project.interstitial_settings = {"steps": {"judge": False}}
    assert services.pipeline_switches(project) == {"judge": False, "cnl": True}


def test_owner_switches_pipeline_parts_from_the_settings_page(client, project, people):
    url = reverse("project-interstitial-settings", args=[project.pk])
    client.force_login(people["writer"])
    assert client.get(url).status_code == 403
    client.force_login(people["owner"])
    page = client.get(url)
    assert page.status_code == 200
    assert b"LLM-as-a-judge" in page.content and b"Controlled natural language" in page.content
    detail = client.get(reverse("project-detail", args=[project.pk])).content.decode()
    assert url in detail

    response = client.post(url, {"predicate_group": "", "cnl_enabled": "on"})
    assert response.status_code == 302
    project.refresh_from_db()
    assert project.workflow == Workflow.INTERSTITIAL
    assert project.interstitial_settings["steps"] == {"judge": False, "cnl": True}
    event = AuditEvent.objects.get(action="project.interstitial_settings.update")
    assert event.diff["after"]["interstitial_settings"]["steps"]["judge"] is False


def test_switched_off_parts_do_not_run(client, project, people, assignment, service):
    project.interstitial_settings = {"predicate_group": "causal",
                                     "models": {"judge": "other"},
                                     "steps": {"judge": False, "cnl": False}}
    project.save(update_fields=["interstitial_settings"])
    paper, state = open_and_extract(client, people, assignment)
    assert "Controlled sentences are switched off" in state["message"]
    assert "LLM-as-a-judge is switched off" in state["message"]
    assert all(f.get("cnl") is None and f.get("judgement") is None for f in state["findings"])

    config = client.get(f"/interstitial/assignments/{assignment.pk}/api/config").json()
    assert config["switches"] == {"judge": False, "cnl": False}
    refused = client.post(api(assignment, paper, "/judge"), {"version": state["version"]},
                          content_type="application/json")
    assert refused.status_code == 400
    assert "switched off" in refused.json()["error"]


def test_controlled_sentences_are_written_while_switched_on(client, people, assignment, service):
    paper, state = open_and_extract(client, people, assignment)
    assert "Controlled sentences are switched off" not in state["message"]
    assert any(f.get("cnl") for f in state["findings"]), state["message"]


def test_manage_py_options_are_not_passed_to_tools():
    assert without_django_options(
        ["show", "--settings=x.y", "--pythonpath", "/tmp", "--config", "c.yaml"]
    ) == ["show", "--config", "c.yaml"]


def test_a_document_without_a_pdf_cannot_open(client, project, people, service):
    bare = Document.objects.create(project=project, source=Document.SOURCE_MANUAL, title="x")
    assignment = Assignment.objects.create(project=project, document=bare,
                                           annotator=people["writer"], assigned_by=people["owner"],
                                           workflow=Workflow.INTERSTITIAL)
    with pytest.raises(ServiceError):
        services.open_paper(assignment, people["writer"])


def test_a_paper_and_its_document_share_one_conversion(client, people, assignment, service):
    """The interstitial conversion becomes the document's text, which the manual
    workflow's spans index: both workflows' offsets point at the same characters."""
    from apps.documents import text as document_text
    from apps.interstitial.engine import corpus

    paper, state = open_and_extract(client, people, assignment)
    made = document_text.current(assignment.document)
    assert made is not None and made.conversion == state["converted_with"]
    directory = service.store.directory(paper.identifier)
    assert made.canonical_text == corpus.read_canonical(directory)


def test_a_paper_starts_from_its_documents_conversion(client, people, assignment, service,
                                                      monkeypatch):
    from apps.documents import text as document_text
    from apps.interstitial.engine.pipeline import conversion_cache

    document_text.record(assignment.document, "docling+font", "# Already converted\n\nText.\n")
    seen = {}
    convert = service.engine.convert

    def converting(directory, progress, conversion="docling+font"):
        cache = conversion_cache(directory, conversion)
        seen["cache"] = cache.read_text(encoding="utf-8") if cache.exists() else None
        return convert(directory, progress, conversion)

    monkeypatch.setattr(service.engine, "convert", converting)
    open_and_extract(client, people, assignment)
    assert seen["cache"] == "# Already converted\n\nText.\n"


def test_converting_a_pdf_upload_applies_its_crossref_record(
    client, people, assignment, service
):
    open_and_extract(client, people, assignment)
    document = Document.objects.get(pk=assignment.document_id)
    assert document.title == "Restoring a coastal dune (fixture)"
    assert document.doi == "10.9999/fixture.dune"
    assert document.journal == "Journal of Fixtures"
    event = AuditEvent.objects.get(action="document.bibliography")
    assert event.actor == people["writer"]
    assert event.diff["changes"]["title"]["from"] == "Dune grazing"


def test_split_and_design_requests_are_audited(client, people, assignment, service):
    paper, state = open_and_extract(client, people, assignment)
    response = client.post(api(assignment, paper, "/findings/f1/split"),
                           json.dumps({"version": state["version"],
                                       "sentences": ["One part.", "Another part."]}),
                           content_type="application/json")
    assert response.status_code == 200, response.json()
    state = response.json()
    assert [f["finding_id"] for f in state["findings"]][:3] == ["f1", "f1a", "f1b"]
    response = client.post(api(assignment, paper, "/design/review"),
                           json.dumps({"version": state["version"], "review": "verified"}),
                           content_type="application/json")
    assert response.status_code == 200, response.json()
    assert response.json()["design"]["review"] == "verified"
    actions = set(AuditEvent.objects.filter(target_id=paper.identifier)
                  .values_list("action", flat=True))
    assert {"interstitial.split_finding", "interstitial.review_design"} <= actions
    # Both are refused once the assignment is read-only, like every other change.
    client.force_login(people["outsider"])
    response = client.post(api(assignment, paper, "/design/review"),
                           json.dumps({"version": state["version"]}),
                           content_type="application/json")
    assert response.status_code in (403, 404)
