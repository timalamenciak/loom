"""Functions run inside a snapshot's worker process (warp_worker.py).

Only the worker imports this module: it runs with the snapshot's `scripts/`
first on `sys.path`, so `import render_statements` is that release's renderer
and its schema defaults point into the snapshot. Each task returns plain JSON.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def render(files: list[str]) -> dict[str, Any]:
    """WARP's own readback (render_statements, its config) for every statement
    in the given sets: the sentence, the record line, values shown beside the
    sentence (quoted, elsewhere), unlabelled references, unrendered values, and
    the propositions' own text, kept separate from the statements'."""
    import render_statements as rs

    renderer = rs.Renderer()
    datas = [yaml.safe_load(Path(f).read_text(encoding="utf-8")) or {} for f in files]
    renderer.add_files(datas)
    problems = rs.check_config(renderer)
    statements, propositions = {}, {}
    for data in datas:
        for group, cls, statement in rs.statement_sets(renderer, "", data):
            result = renderer.render_statement(statement, cls)
            statements[statement.get("id", "?")] = {
                "class": cls,
                "group": group["group"],
                "sentence": result["sentence"],
                "record": result["record"],
                "aside": [
                    {"path": path, "reason": reason, "value": value}
                    for path, (reason, value) in result["aside"].items()
                    if value is not None and path.split(".")[-1] not in ("id", "type")
                ],
                "unlabelled": result["unlabelled"],
                "missing": result["missing"],
                "evidence_items": list(rs.evidence_items(renderer, statement)),
            }
        for group in renderer.groups.values():
            for proposition in data.get(group["propositions_slot"]) or []:
                propositions[proposition["id"]] = {
                    "text": proposition.get("propositionText"),
                    "status": proposition.get("status"),
                    "group": group["group"],
                }
    return {
        "rule": rs.RULE_VERSION,
        "config_problems": problems,
        "statements": statements,
        "propositions": propositions,
    }
