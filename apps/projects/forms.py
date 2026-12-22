from django import forms
from django.contrib.auth import get_user_model

from .models import AnnotationPass, Project, ProjectMembership, Workflow
from .upload_validation import (
    UploadValidationError,
    validate_bundle_upload,
    validate_pdf_upload,
    validate_ris_upload,
)


def _validated_upload(upload, validator):
    if not upload:
        return upload
    try:
        validator(upload)
    except UploadValidationError as exc:
        raise forms.ValidationError(str(exc)) from exc
    return upload


WORKFLOW_HELP = (
    "How every document in this project is annotated. Interstitial sentences "
    "is model-assisted and reads each paper's PDF. The workflow can change "
    "only until work starts."
)
PASS_HELP = (
    "Pass 1 builds a study catalogue (EcoStudy metadata and Level 0 design facts) "
    "with one human check per study. Switch to Pass 1 + Pass 2 at any time when "
    "there is capacity for full statements."
)


class ProjectForm(forms.ModelForm):
    annotation_pass = forms.ChoiceField(
        choices=AnnotationPass.choices,
        required=False,
        initial=AnnotationPass.PASS2_STATEMENTS,
        label="Annotation pass",
        help_text=PASS_HELP,
    )

    class Meta:
        model = Project
        fields = ["name", "description", "workflow", "annotation_pass"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }
        help_texts = {"workflow": WORKFLOW_HELP}

    def clean_annotation_pass(self):
        return (
            self.cleaned_data.get("annotation_pass") or AnnotationPass.PASS2_STATEMENTS
        )


class ProjectSettingsForm(forms.ModelForm):
    """Name, description, workflow and annotation pass. The workflow is not
    saved by the form: the view moves it through services.set_project_workflow,
    and it is disabled once work has started. Annotation pass stays reversible."""

    workflow = forms.ChoiceField(
        choices=Workflow.choices, label="Workflow", help_text=WORKFLOW_HELP
    )
    annotation_pass = forms.ChoiceField(
        choices=AnnotationPass.choices,
        required=False,
        label="Annotation pass",
        help_text=PASS_HELP,
    )

    class Meta:
        model = Project
        fields = ["name", "description", "annotation_pass"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, workflow_locked=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.setdefault("workflow", self.instance.workflow)
        self.initial.setdefault("annotation_pass", self.instance.annotation_pass)
        if workflow_locked:
            self.fields["workflow"].disabled = True
            self.fields["workflow"].help_text = (
                "Work has started in this project, so its workflow can no "
                "longer change."
            )

    def clean_annotation_pass(self):
        return (
            self.cleaned_data.get("annotation_pass")
            or self.instance.annotation_pass
            or AnnotationPass.PASS2_STATEMENTS
        )


class InterstitialSettingsForm(forms.ModelForm):
    """The parts of the interstitial pipeline that may be switched off, and
    the defaults for new papers, kept in Project.interstitial_settings. The
    workflow itself is chosen in the project settings."""

    judge_enabled = forms.BooleanField(
        required=False,
        label="LLM-as-a-judge",
        help_text="A second model reads each sentence against its passage, and "
        "each annotation against its sentence, and gives advice the annotator "
        "may accept or set aside.",
    )
    cnl_enabled = forms.BooleanField(
        required=False,
        label="Controlled natural language",
        help_text="The extraction model also writes each sentence in the "
        "controlled grammar, for the parallel corpus.",
    )
    predicate_group = forms.ChoiceField(required=False, label="Default predicate group")
    extract_model = forms.ChoiceField(required=False, label="Sentence generation model")
    annotate_model = forms.ChoiceField(required=False, label="Annotation model")
    judge_model = forms.ChoiceField(required=False, label="Judge model")

    STEP_FIELDS = {"judge": "judge_enabled", "cnl": "cnl_enabled"}
    MODEL_FIELDS = {
        "extract": "extract_model",
        "annotate": "annotate_model",
        "judge": "judge_model",
    }

    class Meta:
        model = Project
        fields: list[str] = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from apps.interstitial.choices import defaults_choices
        from apps.interstitial.services import pipeline_switches

        groups, models, judges = defaults_choices(self.instance)
        self.fields["predicate_group"].choices = groups
        self.fields["extract_model"].choices = models
        self.fields["annotate_model"].choices = models
        self.fields["judge_model"].choices = judges
        chosen = self.instance.interstitial_settings or {}
        self.initial.setdefault("predicate_group", chosen.get("predicate_group", ""))
        for step, name in self.MODEL_FIELDS.items():
            self.initial.setdefault(name, (chosen.get("models") or {}).get(step, ""))
        for part, on in pipeline_switches(self.instance).items():
            self.initial.setdefault(self.STEP_FIELDS[part], on)

    def interstitial_settings(self) -> dict:
        """The chosen settings, as Project.interstitial_settings keeps them."""
        cleaned = self.cleaned_data
        settings = {
            "steps": {
                part: bool(cleaned.get(name)) for part, name in self.STEP_FIELDS.items()
            }
        }
        if cleaned.get("predicate_group"):
            settings["predicate_group"] = cleaned["predicate_group"]
        models = {
            step: cleaned[name]
            for step, name in self.MODEL_FIELDS.items()
            if cleaned.get(name)
        }
        if models:
            settings["models"] = models
        return settings

    def save(self, commit=True):
        self.instance.interstitial_settings = self.interstitial_settings()
        return super().save(commit=commit)


class ProjectDeleteForm(forms.Form):
    confirmation = forms.CharField(label="Type the project name to confirm")

    def __init__(self, *args, project, **kwargs):
        self.project = project
        super().__init__(*args, **kwargs)

    def clean_confirmation(self):
        value = self.cleaned_data["confirmation"]
        if value != self.project.name:
            raise forms.ValidationError("Project name does not match.")
        return value


class RISImportForm(forms.Form):
    ris_file = forms.FileField(
        label="RIS file (.ris)",
        help_text="Export from Zotero, Mendeley, PubMed, Web of Science, etc.",
    )

    def clean_ris_file(self):
        return _validated_upload(self.cleaned_data.get("ris_file"), validate_ris_upload)


class RISBundleImportForm(forms.Form):
    bundle_file = forms.FileField(
        label="RIS + PDF ZIP file",
        help_text=(
            "Upload a .zip file containing exactly one .ris file and the article PDFs. "
            "PDFs are matched by RIS attachment filename, DOI, or title. "
            "Full text is extracted when a document is first opened for annotation."
        ),
        widget=forms.ClearableFileInput(attrs={"accept": ".zip,application/zip"}),
    )

    def clean_bundle_file(self):
        return _validated_upload(
            self.cleaned_data.get("bundle_file"), validate_bundle_upload
        )


class PDFUploadForm(forms.Form):
    title = forms.CharField(
        max_length=500,
        required=False,
        help_text=(
            "Leave blank to use the filename. Replaced by the article's Crossref "
            "record once its text is converted, if Crossref recognises it."
        ),
    )
    pdf_file = forms.FileField(
        label="PDF file",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf"}),
    )

    def clean_pdf_file(self):
        return _validated_upload(self.cleaned_data.get("pdf_file"), validate_pdf_upload)


class AttachPDFForm(forms.Form):
    pdf_file = forms.FileField(
        label="PDF file",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf"}),
    )

    def clean_pdf_file(self):
        return _validated_upload(self.cleaned_data.get("pdf_file"), validate_pdf_upload)


class AssignmentForm(forms.Form):
    """Pick one or more project members to annotate a document.

    Members already assigned to ``document`` are left out, so re-submitting
    the form can never reset someone's existing work back to "assigned".
    """

    def __init__(self, *args, project=None, document=None, **kwargs):
        super().__init__(*args, **kwargs)
        User = get_user_model()
        member_ids = (
            ProjectMembership.objects.filter(project=project).values_list(
                "user_id", flat=True
            )
            if project
            else []
        )
        queryset = User.objects.filter(pk__in=member_ids).order_by("username")
        if document is not None:
            queryset = queryset.exclude(assignments__document=document)
        self.fields["annotators"] = forms.ModelMultipleChoiceField(
            queryset=queryset,
            label="Assign to",
            widget=forms.CheckboxSelectMultiple,
            error_messages={"required": "Choose at least one person."},
        )


class DocumentBibliographyForm(forms.Form):
    """Editable bibliographic fields for a Document, plus optional Crossref pull."""

    doi = forms.CharField(max_length=512, required=False, label="DOI")
    title = forms.CharField(max_length=2000, required=True, label="Title")
    authors = forms.CharField(
        required=False,
        label="Authors (one per line)",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    year = forms.IntegerField(
        required=False, min_value=1400, max_value=2100, label="Year"
    )
    journal = forms.CharField(max_length=512, required=False, label="Journal")
    pmid = forms.CharField(max_length=64, required=False, label="PubMed ID")

    def clean_doi(self):
        raw = (self.cleaned_data.get("doi") or "").strip()
        if not raw:
            return None
        from apps.interstitial.engine import source_lookup

        try:
            return source_lookup.normalize_doi(raw)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_authors(self):
        raw = self.cleaned_data.get("authors") or ""
        return [line.strip() for line in raw.splitlines() if line.strip()]

    @classmethod
    def for_document(cls, document) -> "DocumentBibliographyForm":
        return cls(
            initial={
                "doi": document.doi or "",
                "title": document.title or "",
                "authors": "\n".join(document.authors or []),
                "year": document.year,
                "journal": document.journal or "",
                "pmid": document.pmid or "",
            }
        )


class AddMemberForm(forms.Form):
    username = forms.CharField(max_length=150, label="Username")
    role = forms.ChoiceField(
        choices=ProjectMembership.ROLE_CHOICES,
        initial=ProjectMembership.ROLE_ANNOTATOR,
    )

    def clean_username(self):
        username = self.cleaned_data["username"]
        User = get_user_model()
        try:
            return User.objects.get(username=username)
        except User.DoesNotExist:
            raise forms.ValidationError(f'No user with username "{username}".')
