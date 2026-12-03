"""A test-only stand-in for the HTTP layer the tool's Flask app provided.

The tool's web tests drive the review workflow through its JSON routes. The
Flask app is gone (Loom's own views take its place), but those tests are the
best record of what the workflow does, so this keeps them running: the same
routes, mapped onto `ReviewService` the way `web_app.py` mapped them, with a
client that answers like Flask's test client (`status_code`, `json`,
`get_json()`, `data`, `headers`). It has no CSRF or host checks; in Loom those
belong to Django.
"""

from __future__ import annotations

import http
import json as jsonlib
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from apps.interstitial.engine import paths
from apps.interstitial.engine.paper_store import FileStore as Store  # noqa: F401
from apps.interstitial.engine.review_service import (  # noqa: F401
    ReviewService,
    ServiceError,
    load_models,
)
from apps.interstitial.engine.web_pipeline import Pipeline

ROOT = Path(__file__).resolve().parent
TOKEN = "harness-token"


class Response:
    def __init__(self, status, payload=None, data=b"", headers=None):
        self.status_code = status
        self._payload = payload
        self.data = data if payload is None else jsonlib.dumps(payload).encode("utf-8")
        self.headers = headers or {}

    @property
    def json(self):
        return self._payload

    def get_json(self):
        return self._payload

    def get_data(self, as_text=False):
        return self.data.decode("utf-8") if as_text else self.data


class App:
    def __init__(self, service, store, executor):
        self.service = service
        self.extensions = {
            "review_store": store,
            "review_executor": executor,
            "review_service": service,
        }

    def test_client(self):
        return Client(self)


class Client:
    def __init__(self, app):
        self.app = app

    def get(self, path, headers=None, **_):
        return self.request("GET", path)

    def post(self, path, headers=None, json=None, data=None, **_):
        return self.request("POST", path, json, data)

    def patch(self, path, headers=None, json=None, data=None, **_):
        return self.request("PATCH", path, json, data)

    def request(self, method, path, body=None, data=None):
        url = urlsplit(path)
        query = {key: values[-1] for key, values in parse_qs(url.query).items()}
        try:
            return route(self.app.service, method, url.path, query, body or {}, data)
        except ServiceError as error:
            message = error.message or http.HTTPStatus(error.status).phrase
            return Response(error.status, {"error": message})


def route(service, method, path, query, body, data):
    """The routes of the former web_app.create_app, in the same order."""
    if path == "/" and method == "GET":
        page = f'<meta name="csrf-token" content="{TOKEN}">'
        return Response(200, data=page.encode("utf-8"))
    parts = path.strip("/").split("/")
    if parts[:2] != ["api", "documents"] and parts != ["api", "config"]:
        return not_found()
    if parts == ["api", "config"] and method == "GET":
        return Response(200, service.settings())
    rest = parts[2:]
    if not rest:
        if method == "GET":
            return Response(200, service.documents())
        if method == "POST":
            return upload(service, data or {})
        return not_found()
    identifier, rest = rest[0], rest[1:]
    if not rest:
        if method == "GET":
            return Response(200, service.document(identifier))
        if method == "PATCH":
            return Response(200, service.update(identifier, body))
        return not_found()
    if rest == ["coverage"]:
        if method == "GET":
            return Response(200, service.coverage(identifier, query.get("status")))
        return Response(200, service.confirm_coverage(identifier, body))
    if rest == ["download"] and method == "GET":
        download = service.download(
            identifier,
            query.get("variant", "full"),
            text=query.get("text", "1") != "0",
            drafts=query.get("drafts") == "1",
        )
        return Response(
            200,
            data=download.data,
            headers={
                "Content-Type": download.mimetype,
                "Content-Disposition": f"attachment; filename={download.filename}",
            },
        )
    if len(rest) >= 3 and rest[0] == "findings":
        finding, action = rest[1], rest[2:]
        if action == ["review"] and method == "POST":
            return Response(200, service.review_annotation(identifier, finding, body))
        if action == ["correct"] and method == "POST":
            return Response(200, service.correct_annotation(identifier, finding, body))
        if action == ["alignments"] and method == "GET":
            return Response(200, service.alignments(identifier, finding))
        if action == ["alignments", "review"] and method == "POST":
            return Response(200, service.review_alignments(identifier, finding, body))
        if action == ["judgement", "review"] and method == "POST":
            return Response(200, service.review_judgement(identifier, finding, body))
        return not_found()
    if len(rest) == 1 and method == "POST":
        return Response(202, service.start(identifier, rest[0], body))
    return not_found()


def upload(service, data):
    service.require_schema()
    file = data.get("pdf")
    if not file or not str(file[1]).lower().endswith(".pdf"):
        raise ServiceError(400, "Choose a PDF file.")
    stream, filename = file[0], file[1]
    return Response(201, service.upload(Path(filename).name, stream.read()))


def not_found():
    return Response(404, {"error": http.HTTPStatus(404).phrase})


def create_app(
    data_dir=None,
    model_path=None,
    camo=None,
    pipeline=None,
    warp=None,
    caller_factory=None,
    gateway_factory=None,
    parser_factory=None,
    reviewer=None,
):
    """Same arguments as the former `web_app.create_app`."""
    store = Store(Path(data_dir) if data_dir else paths.default_data_dir())
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="annotation")
    service = ReviewService(
        config=load_models(Path(model_path or paths.models_config())),
        store=store,
        engine=pipeline or Pipeline(),
        warp=warp,
        camo=camo,
        submit=lambda identifier, step, profile: executor.submit(
            service.work, identifier, step, profile
        ),
        caller_factory=caller_factory,
        gateway_factory=gateway_factory,
        parser_factory=parser_factory,
        reviewer=reviewer,
        logger=logging.getLogger("interstitial.harness"),
    )
    return App(service, store, executor)
