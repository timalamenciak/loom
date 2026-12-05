"""Term requests leave Loom as issues in the ecoskos repository.

With ECOSKOS_GITHUB_TOKEN and ECOSKOS_REPO set, `send` opens one issue per
request through the GitHub API and stores its URL. Without a token, `export`
writes the batch as Markdown (the issues' text) and a shell file of
`scripts/ecoskos.py new ... --issue <url>` commands, which a curator runs in
the ecoskos repository once the issues are open. Either way the term is made
there: Loom never mints a term or an IRI.

The issue's fields come from config/ecoskos/new-term.yaml, which mirrors the
repository's new-term issue form.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable

import yaml
from django.conf import settings
from django.utils import timezone

from apps.audit.services import emit

from .models import TermRequest

FORMAT = "loom-ecoskos-issue/1"
CONFIG = Path(settings.BASE_DIR) / "config" / "ecoskos" / "new-term.yaml"
API = "https://api.github.com"
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SOURCES = (
    "label",
    "definition",
    "target_ontology",
    "nearest_upstream",
    "synonyms",
    "evidence",
    "orcid",
)
EVIDENCE_SENTENCES = 5
TIMEOUT = 20


class SendError(RuntimeError):
    pass


def config(path: Path | None = None) -> dict[str, Any]:
    data = yaml.safe_load((path or CONFIG).read_text(encoding="utf-8")) or {}
    if data.get("format") != FORMAT:
        raise ValueError(f"{path or CONFIG}: expected format {FORMAT}")
    for field in data.get("fields") or []:
        if field.get("from") not in SOURCES:
            raise ValueError(f"{path or CONFIG}: unknown source {field.get('from')!r}")
    return data


def evidence(request: TermRequest) -> str:
    """The flagged sentences behind a request, as the issue shows them."""
    flags = list(request.cluster.flags.all())
    documents = {f.document_id for f in flags}
    lines = [f"{len(flags)} flagged slots in {len(documents)} source documents."]
    seen: list[str] = []
    for flag in flags:
        if flag.sentence and flag.sentence not in seen:
            seen.append(flag.sentence)
    lines += [f"- {s}" for s in seen[:EVIDENCE_SENTENCES]]
    return "\n".join(lines)


def values(request: TermRequest) -> dict[str, Any]:
    return {
        "label": request.label,
        "definition": request.definition,
        "target_ontology": request.target_ontology,
        "nearest_upstream": request.nearest_upstream,
        "synonyms": list(request.synonyms),
        "evidence": evidence(request),
        "orcid": (
            f"https://orcid.org/{request.requested_by.orcid}"
            if getattr(request.requested_by, "orcid", None)
            else ""
        ),
    }


def payload(request: TermRequest, conf: dict[str, Any] | None = None) -> dict[str, Any]:
    """The issue: {title, body, labels}, its body as GitHub renders the form."""
    conf = conf or config()
    found = values(request)
    sections = []
    for field in conf["fields"]:
        value = found[field["from"]]
        if isinstance(value, list):
            value = ", ".join(value)  # the form asks for a comma-separated list
        sections.append(f"### {field['label']}\n\n{value or '_No response_'}")
    return {
        "title": conf["title"].format(label=request.label),
        "body": "\n\n".join(sections) + "\n",
        "labels": list(conf.get("labels") or []),
    }


def pending(project) -> list[TermRequest]:
    return list(
        TermRequest.objects.filter(cluster__project=project, issue_url="")
        .select_related("cluster")
        .order_by("requested_at")
    )


def _post(repo: str, token: str, body: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{API}/repos/{repo}/issues",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "loom-ecoskos",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise SendError(f"GitHub refused the issue ({exc.code})") from None
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise SendError(
            f"GitHub could not be reached ({exc.__class__.__name__})"
        ) from None


def can_send() -> bool:
    return bool(
        settings.ECOSKOS_GITHUB_TOKEN and REPO.match(settings.ECOSKOS_REPO or "")
    )


def send(requests: Iterable[TermRequest], user) -> list[dict[str, Any]]:
    """Open one issue per request not sent yet. Returns, per request, the URL
    or why it was not sent; a failure does not stop the others."""
    if not can_send():
        raise SendError("set ECOSKOS_REPO and ECOSKOS_GITHUB_TOKEN to open issues")
    conf, results = config(), []
    for request in requests:
        if request.issue_url:
            results.append(
                {"request": request, "url": request.issue_url, "error": None}
            )
            continue
        body = payload(request, conf)
        try:
            made = _post(settings.ECOSKOS_REPO, settings.ECOSKOS_GITHUB_TOKEN, body)
            url = str(made.get("html_url") or "")
            if not url.startswith("https://"):
                raise SendError("GitHub did not return the issue's address")
        except SendError as exc:
            results.append({"request": request, "url": "", "error": str(exc)})
            continue
        request.issue_url, request.sent_at, request.payload = url, timezone.now(), body
        request.save()
        emit(
            user,
            "ecoskos.request.send",
            "TermRequest",
            request.pk,
            {"issue": url, "repo": settings.ECOSKOS_REPO, "title": body["title"]},
        )
        results.append({"request": request, "url": url, "error": None})
    return results


def record_issue(request: TermRequest, url: str, user) -> None:
    """The URL of an issue a curator opened by hand (the export's path)."""
    url = (url or "").strip()
    repo = settings.ECOSKOS_REPO
    prefix = (
        f"https://github.com/{repo}/issues/" if REPO.match(repo or "") else "https://"
    )
    if not re.match(re.escape(prefix) + r"\S+$", url) or not url.startswith("https://"):
        raise ValueError(f"give the issue's address ({prefix}…)")
    request.issue_url, request.sent_at = url, timezone.now()
    request.payload = request.payload or payload(request)
    request.save()
    emit(user, "ecoskos.request.issue", "TermRequest", request.pk, {"issue": url})


def export(requests: Iterable[TermRequest], user) -> dict[str, Any]:
    """The batch for a curator to send by hand: {markdown, shell, sha256}."""
    conf = config()
    requests = list(requests)
    stamp = timezone.now().strftime("%Y-%m-%d %H:%M UTC")
    markdown = [f"# ecoskos term requests from Loom ({stamp})", ""]
    shell = [
        "#!/bin/sh",
        f"# ecoskos term requests from Loom ({stamp}).",
        "# Open each issue with the text in the Markdown file, paste its URL",
        "# below, then run this file from the ecoskos repository.",
        "set -eu",
        "",
    ]
    cli = conf["cli"]
    required = set(cli.get("required") or ())
    command = " ".join(shlex.quote(part) for part in cli["command"])
    for request in requests:
        issue = payload(request, conf)
        markdown += [
            f"## {issue['title']}",
            "",
            f"Labels: {', '.join(issue['labels']) or '(none)'}",
            "",
            issue["body"],
        ]
        shell.append(f'ISSUE_{request.pk}=""  # {issue["title"]}'.replace("\n", " "))
    shell.append("")
    for request in requests:
        shell.append(
            f'[ -n "$ISSUE_{request.pk}" ] || {{ echo "ISSUE_{request.pk} is empty" >&2; exit 1; }}'
        )
    shell.append("")
    for request in requests:
        found = values(request)
        args = []
        for source, option in cli["options"].items():
            value = found[source]
            for item in value if isinstance(value, list) else [value]:
                if item:
                    args.append(f"{option} {shlex.quote(str(item))}")
            if not value and source in required:
                name = f"ECOSKOS_{source.upper()}"
                args.append(f'{option} "${{{name}:?set {name} ({option})}}"')
        args.append(f'{cli["issue"]} "$ISSUE_{request.pk}"')
        shell.append(command + " \\\n    " + " \\\n    ".join(args))
    files = {"markdown": "\n".join(markdown) + "\n", "shell": "\n".join(shell) + "\n"}
    digests = {
        k: hashlib.sha256(v.encode("utf-8")).hexdigest() for k, v in files.items()
    }
    if user is not None and requests:
        emit(
            user,
            "ecoskos.request.export",
            "TermRequest",
            requests[0].pk,
            {"requests": [r.pk for r in requests], "sha256": digests},
        )
    return {**files, "sha256": digests}
