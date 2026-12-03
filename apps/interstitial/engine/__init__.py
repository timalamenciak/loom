"""The interstitial sentences workflow: PDF to sections, sentences, and WARP
statements an annotator reviews.

Framework-free on purpose. Nothing in this package imports Django, so the
workflow keeps one definition whether a Loom view, the worker or a management
command drives it; `review_service.ReviewService` is the entry point, and
`paths` says where its settings and runtime state live. `research/` holds the
command-line and research tools (corpus rules, evaluation, migrations) that
the annotation workflow itself does not use.
"""
