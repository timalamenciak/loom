"""Export an interstitial run's new candidate terms and added synonyms as an
ecoskos-compliant SKOS Turtle file (`.ecoskos.ttl`).

Follows the exact namespace, prefix bindings, ConceptScheme, and predicate
conventions of `timalamenciak/ecoskos` (`scripts/ecoskos.py` and
`vocab/ecoskos.ttl`), while strictly preserving Loom's non-negotiable invariant:
**Loom never mints `ecoskos:NNNNNNN` IRIs.**

- Unminted candidate concepts (from unresolved / flagged `GapFlag`s in the run)
  receive deterministic provisional candidate URIs (`urn:loom:candidate:<key>`)
  with `dct:identifier "TODO:gap-<key>"`, `skos:inScheme <https://w3id.org/ecoskos/scheme>`,
  `adms:status ecoskos-meta:proposed`, `ecoskos-meta:targetOntology`, and full
  source provenance (`dct:source`, `skos:scopeNote`). No blank nodes are emitted.
- Added synonyms (`SynonymRecord`) attach `skos:altLabel "..."@en` directly to
  the authoritative existing `ecoskos:` or upstream ontology IRI with paper
  provenance (`dct:source`).
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, OWL, RDF, RDFS, SKOS, XSD

from apps.warp.core.vocab_sources import normalize

from . import contract
from .models import GapFlag, SynonymRecord
from .services import active_release

BASE = "https://w3id.org/ecoskos/"
ECOSKOS = Namespace(contract.NAMESPACE)
META_NS = Namespace(BASE + "meta#")
ADMS = Namespace("http://www.w3.org/ns/adms#")
SCHEME = URIRef(BASE + "scheme")
CANDIDATE_PREFIX = "urn:loom:candidate:"

_OBO_CURIE_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*):([A-Za-z0-9_.-]+)$")


def bind_ecoskos_namespaces(g: Graph) -> None:
    """Bind the exact prefix set used by `timalamenciak/ecoskos`."""
    for prefix, ns in (
        ("ecoskos", ECOSKOS),
        ("ecoskos-meta", META_NS),
        ("skos", SKOS),
        ("dct", DCTERMS),
        ("adms", ADMS),
        ("owl", OWL),
        ("rdfs", RDFS),
        ("xsd", XSD),
    ):
        g.bind(prefix, ns, override=True)


def expand_term_iri(
    value: str, prefix_map: dict[str, str] | None = None
) -> URIRef | None:
    """Expand a full IRI, `ecoskos:NNNNNNN`, or OBO/registered CURIE into a URIRef."""
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.startswith(("http://", "https://", "urn:")):
        return URIRef(raw)
    if contract.CURIE.match(raw):
        return URIRef(contract.expand(raw))
    if prefix_map and ":" in raw:
        pfx, local = raw.split(":", 1)
        ns = prefix_map.get(pfx)
        if ns:
            return URIRef(ns + local)
    match = _OBO_CURIE_RE.match(raw)
    if match:
        pfx, local = match.groups()
        if pfx == "wd":
            return URIRef(f"http://www.wikidata.org/entity/{local}")
        return URIRef(f"http://purl.obolibrary.org/obo/{pfx}_{local}")
    return None


def _infer_target_ontology(slot_type: dict[str, Any] | None) -> str | None:
    allowed = [
        str(p)
        for p in (slot_type or {}).get("allowed_prefixes") or []
        if str(p).lower() not in ("ecoskos", "todo", "node", "term", "concept", "place")
    ]
    return allowed[0] if allowed else None


def _serialize_canonical_turtle(g: Graph, header_comments: list[str]) -> bytes:
    """Canonical per-subject sorted Turtle matching `ecoskos.py:save()`."""
    subjects = sorted(set(g.subjects()), key=lambda s: (s != SCHEME, str(s)))
    prefix_block = g.serialize(format="turtle").split("\n\n", 1)[0].strip()
    blocks: list[str] = []
    if header_comments:
        blocks.append("\n".join(f"# {line}" for line in header_comments))
    if prefix_block:
        blocks.append(prefix_block)
    for subject in subjects:
        sub = Graph()
        bind_ecoskos_namespaces(sub)
        for triple in g.triples((subject, None, None)):
            sub.add(triple)
        parts = sub.serialize(format="turtle").split("\n\n", 1)
        if len(parts) > 1 and parts[1].strip():
            blocks.append(parts[1].strip())
    text = "\n\n".join(blocks) + "\n"
    # Round-trip validation: guarantee syntactically valid Turtle before serving.
    check = Graph()
    check.parse(data=text, format="turtle")
    return text.encode("utf-8")


def _creator_iri(user) -> URIRef | None:
    orcid = getattr(user, "orcid", None) if user is not None else None
    if not orcid:
        return None
    orcid = str(orcid).strip()
    if orcid.startswith(("http://", "https://")):
        return URIRef(orcid)
    return URIRef(f"https://orcid.org/{orcid}")


def collect_paper_candidates(
    paper,
    state: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[SynonymRecord]]:
    """Gather deduplicated candidate concepts (open/requested GapFlags +
    unresolved grounding gaps) and added SynonymRecords for one paper."""
    flags = list(
        GapFlag.objects.filter(
            paper=paper,
            status__in=(GapFlag.STATUS_OPEN, "requested"),
        )
        .select_related("created_by", "cluster__request")
        .order_by("created_at")
    )
    grouped: dict[tuple[str, str], dict[str, Any]] = {}

    def _register(
        *,
        key: str,
        phrase: str,
        slot_path: str,
        slot_type: dict[str, Any],
        sentence: str,
        note: str,
        candidates: list[dict[str, Any]],
        created_date: dt.date,
        creator=None,
        request_obj=None,
    ) -> None:
        norm = normalize(phrase)
        if not norm:
            return
        target_ont = (
            (getattr(request_obj, "target_ontology", "") if request_obj else "")
            or _infer_target_ontology(slot_type)
            or ""
        )
        gkey = (norm, target_ont or slot_path)
        entry = grouped.get(gkey)
        if entry is None:
            pref = (
                getattr(request_obj, "label", "") if request_obj else ""
            ) or phrase.strip()
            defn = (getattr(request_obj, "definition", "") if request_obj else "") or ""
            alts = (
                list(getattr(request_obj, "synonyms", None) or [])
                if request_obj
                else []
            )
            if (
                phrase.strip()
                and phrase.strip().lower() != pref.lower()
                and phrase.strip() not in alts
            ):
                alts.append(phrase.strip())
            broad_matches: list[str] = []
            if request_obj and getattr(request_obj, "nearest_upstream", ""):
                broad_matches.append(request_obj.nearest_upstream)
            else:
                # Include highest-scoring eligible near-miss candidate as close/broad context if very close.
                for cand in candidates[:1]:
                    if cand.get("id") and not cand.get("ineligible"):
                        broad_matches.append(str(cand["id"]))
            grouped[gkey] = {
                "key": key,
                "label": pref,
                "alt_labels": alts,
                "definition": defn,
                "notes": [note] if note else [],
                "slot_paths": [slot_path] if slot_path else [],
                "sentences": [sentence] if sentence else [],
                "target_ontology": target_ont or None,
                "broad_matches": broad_matches,
                "created": created_date,
                "creator": creator,
            }
        else:
            if phrase.strip() and phrase.strip().lower() != entry["label"].lower():
                if phrase.strip() not in entry["alt_labels"]:
                    entry["alt_labels"].append(phrase.strip())
            if slot_path and slot_path not in entry["slot_paths"]:
                entry["slot_paths"].append(slot_path)
            if sentence and sentence not in entry["sentences"]:
                entry["sentences"].append(sentence)
            if note and note not in entry["notes"]:
                entry["notes"].append(note)

    seen_flag_keys: set[str] = set()
    for flag in flags:
        seen_flag_keys.add(flag.key)
        req = None
        if flag.cluster is not None and hasattr(flag.cluster, "request"):
            try:
                req = flag.cluster.request
            except Exception:
                req = None
        _register(
            key=flag.key,
            phrase=flag.phrase,
            slot_path=flag.slot_path,
            slot_type=flag.slot_type or {},
            sentence=flag.sentence or "",
            note=flag.note or "",
            candidates=flag.candidates or [],
            created_date=flag.created_at.date(),
            creator=flag.created_by,
            request_obj=req,
        )

    # Also collect any grounding gaps in state that haven't been synced to GapFlag yet.
    today = dt.date.today()
    for finding in state.get("findings") or []:
        env = finding.get("annotation")
        if not isinstance(env, dict):
            continue
        records_str = str((env.get("fragment") or {}).get("records") or "")
        for g in (env.get("grounding") or {}).get("gaps") or []:
            gkey = str(g.get("key") or "")
            if not gkey or gkey in seen_flag_keys:
                continue
            # Only include gaps still referenced in the annotation's current records.
            if f"TODO:gap-{gkey}" not in records_str:
                continue
            target = g.get("target") or {}
            _register(
                key=gkey,
                phrase=str(g.get("label") or ""),
                slot_path=str(target.get("path") or ""),
                slot_type=target,
                sentence=str(finding.get("sentence") or ""),
                note="",
                candidates=g.get("candidates") or [],
                created_date=today,
            )

    synonym_rows = list(
        SynonymRecord.objects.filter(paper=paper).select_related("created_by")
    )
    return list(grouped.values()), synonym_rows


def export_paper_skos(
    paper,
    state: dict[str, Any],
    *,
    prefix_map: dict[str, str] | None = None,
    user=None,
) -> tuple[bytes, dict[str, Any]]:
    """Build an ecoskos-compliant SKOS Turtle file for one interstitial paper.

    Returns `(turtle_bytes, summary_dict)`.
    """
    candidates, synonym_rows = collect_paper_candidates(paper, state)
    release = active_release()
    source_rec = (state.get("source_document") or {}).get("record") or {}
    source_str = (
        f"doi:{source_rec['doi']}"
        if source_rec.get("doi")
        else (
            state.get("citation") or state.get("filename") or f"paper:{state.get('id')}"
        )
    )

    g = Graph()
    bind_ecoskos_namespaces(g)

    # ConceptScheme declaration matching ecoskos/vocab/ecoskos.ttl
    g.add((SCHEME, RDF.type, SKOS.ConceptScheme))
    g.add((SCHEME, SKOS.prefLabel, Literal("ecoskos", lang="en")))
    g.add(
        (
            SCHEME,
            DCTERMS.title,
            Literal("ecoskos: EcoWeaver prototype vocabulary", lang="en"),
        )
    )
    g.add(
        (
            SCHEME,
            DCTERMS.description,
            Literal(
                "Candidate prototype terms and added synonyms exported from a Loom "
                "interstitial annotation run. Candidate URIs (urn:loom:candidate:*) "
                "await curator minting in the ecoskos repository.",
                lang="en",
            ),
        )
    )
    g.add(
        (
            SCHEME,
            DCTERMS.license,
            URIRef("https://creativecommons.org/publicdomain/zero/1.0/"),
        )
    )
    if release:
        g.add((SCHEME, OWL.versionInfo, Literal(release.version)))

    fallback_creator = _creator_iri(user)

    for cand in sorted(candidates, key=lambda c: c["label"].lower()):
        subj = URIRef(f"{CANDIDATE_PREFIX}{cand['key']}")
        g.add((subj, RDF.type, SKOS.Concept))
        g.add((subj, SKOS.inScheme, SCHEME))
        g.add((subj, SKOS.prefLabel, Literal(cand["label"], lang="en")))
        for alt in sorted(set(cand["alt_labels"])):
            g.add((subj, SKOS.altLabel, Literal(alt, lang="en")))
        if cand["definition"]:
            g.add((subj, SKOS.definition, Literal(cand["definition"], lang="en")))
        scope_parts = []
        if cand["slot_paths"]:
            scope_parts.append(f"Slots: {', '.join(cand['slot_paths'][:3])}")
        if cand["notes"]:
            scope_parts.append(f"Reviewer note: {' | '.join(cand['notes'][:2])}")
        if cand["sentences"]:
            scope_parts.append(f"Context: {cand['sentences'][0][:280]}")
        if scope_parts:
            g.add((subj, SKOS.scopeNote, Literal(" ; ".join(scope_parts), lang="en")))
        g.add((subj, DCTERMS.identifier, Literal(f"TODO:gap-{cand['key']}")))
        g.add(
            (
                subj,
                DCTERMS.created,
                Literal(cand["created"].isoformat(), datatype=XSD.date),
            )
        )
        creator_iri = _creator_iri(cand.get("creator")) or fallback_creator
        if creator_iri is not None:
            g.add((subj, DCTERMS.creator, creator_iri))
        g.add((subj, DCTERMS.source, Literal(source_str)))
        g.add((subj, ADMS.status, META_NS.proposed))
        if cand["target_ontology"]:
            g.add((subj, META_NS.targetOntology, Literal(cand["target_ontology"])))
        for match_id in cand["broad_matches"]:
            iri = expand_term_iri(match_id, prefix_map)
            if iri is not None:
                g.add((subj, SKOS.closeMatch, iri))

    # Added synonyms onto existing ecoskos or upstream ontology IRIs
    for row in synonym_rows:
        target_iri = expand_term_iri(row.target_iri or row.target_curie, prefix_map)
        if target_iri is None:
            continue
        g.add(
            (target_iri, SKOS.altLabel, Literal(row.synonym_label.strip(), lang="en"))
        )
        if row.target_label:
            g.add(
                (
                    target_iri,
                    SKOS.prefLabel,
                    Literal(row.target_label.strip(), lang="en"),
                )
            )
        g.add((target_iri, DCTERMS.source, Literal(source_str)))

    header_comments = [
        f"Loom Stage 5 ecoskos SKOS export for {state.get('filename') or state.get('id')}",
        f"Source: {source_str}",
        f"Active ecoskos release: {release.version if release else 'none'}",
        f"Candidate concepts (unminted): {len(candidates)} | Added synonyms: {len(synonym_rows)}",
        "Loom never mints ecoskos:NNNNNNN IRIs; mint approved candidates via `scripts/ecoskos.py new`.",
    ]
    data = _serialize_canonical_turtle(g, header_comments)
    summary = {
        "candidate_concepts": len(candidates),
        "added_synonyms": len(synonym_rows),
        "ecoskos_version": release.version if release else "",
        "source": source_str,
    }
    return data, summary
