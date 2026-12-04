from django import forms
from django.contrib.auth import get_user_model

from .models import Project, ProjectMembership, Workflow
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


class ProjectForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ["name", "description"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }


class ProjectSettingsForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ["name", "description"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class InterstitialSettingsForm(forms.ModelForm):
    """The interstitial workflow's switch, the parts of its pipeline that may
    be switched off, and the defaults for new papers. All but the switch are
    kept in Project.interstitial_settings."""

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
        fields = ["interstitial_enabled"]
        labels = {"interstitial_enabled": "Allow interstitial sentences assignments"}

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
        self.fields["workflow"] = forms.ChoiceField(
            choices=[("", "The member's default")] + list(Workflow.choices),
            required=False,
            label="Workflow",
            help_text="Overrides the member's default for this document only.",
        )


class AddMemberForm(forms.Form):
    username = forms.CharField(max_length=150, label="Username")
    role = forms.ChoiceField(
        choices=ProjectMembership.ROLE_CHOICES,
        initial=ProjectMembership.ROLE_ANNOTATOR,
    )
    workflow = forms.ChoiceField(
        choices=Workflow.choices,
        initial=Workflow.MANUAL,
        help_text="How this member annotates the documents assigned to them.",
    )

    def clean_username(self):
        username = self.cleaned_data["username"]
        User = get_user_model()
        try:
            return User.objects.get(username=username)
        except User.DoesNotExist:
            raise forms.ValidationError(f'No user with username "{username}".')
