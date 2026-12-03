"""Condense the CAMO schema into a digest for the schema-test fitting prompt.

Usage:
    python manage.py interstitial camo_digest causalmosaic.yaml > camo_digest.txt

Importable: build_digest(path) returns the same text, for the schema-test mode.

The digest covers CausalNode, CausalEdge and every class and enum reachable
from them. For each slot it gives the range, whether it is required or a list,
and the first sentence of its description. A class's LinkML `rules` are emitted
after its slots: CAMO 0.10.0 added rules to CausalEdge constraining which
causal_language values each predicate may carry, and a digest that leaves them
out lets the model violate an invariant it was never shown. Slots of range
string are marked [free text], because the fitting prompt treats them as
residue. Slots that
are deprecated, that loom fills itself (auto_generated, calculated,
hidden), or that the tool fills (source spans, annotator fields) are left
out, so the model doesn't use them. annotation_notes is left out on purpose:
otherwise the model can hide residue in it.
"""

import re
import sys

import yaml

ROOTS = ["CausalNode", "CausalEdge"]
SKIP_ROLES = {"auto_generated", "calculated", "hidden"}
KEEP_SLOTS = {"id"}  # needed to link edges to nodes
# Filled by the tool, not by fitting; annotation_notes is left out so the
# model can't use it as a catch-all for residue.
SKIP_SLOTS = {
    "source_document", "source_spans", "original_sentence", "annotator",
    "annotation_timestamp", "annotation_confidence", "annotation_notes",
}


def skipped(slot_name, slot):
    if slot_name in KEEP_SLOTS:
        return False
    role = (slot.get("annotations") or {}).get("loom_role")
    return slot_name in SKIP_SLOTS or bool(slot.get("deprecated")) or role in SKIP_ROLES


def first_sentence(text, limit=160):
    if not text:
        return ""
    text = " ".join(str(text).split())
    text = text.replace("e.g.", "e\u2024g\u2024").replace("i.e.", "i\u2024e\u2024")
    match = re.match(r"(.+?[.!?])(\s|$)", text)
    sentence = match.group(1) if match else text
    sentence = sentence.replace("\u2024", ".")
    return sentence if len(sentence) <= limit else sentence[: limit - 3] + "..."


def slot_ranges(slot):
    if "range" in slot:
        return [slot["range"]]
    return [alt["range"] for alt in slot.get("any_of", []) if "range" in alt]


def condense(text, limit=300):
    """Whole description on one line. Used for rules, where the condition is
    the point and the first sentence alone can drop it."""
    if not text:
        return ""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def class_attributes(classes, name, trail=()):
    """Include inherited attributes (CAMO's EntityReference subclasses use these)."""
    if name in trail:
        raise ValueError(f"Cyclic class inheritance: {' -> '.join((*trail, name))}")
    cls = classes.get(name) or {}
    attributes = {}
    parents = ([cls['is_a']] if cls.get('is_a') else []) + list(cls.get('mixins') or [])
    for parent in parents:
        attributes.update(class_attributes(classes, parent, (*trail, name)))
    for slot_name, slot in (cls.get('attributes') or {}).items():
        attributes[slot_name] = {**attributes.get(slot_name, {}), **slot}
    return attributes


def build_digest(path):
    """Return the digest text for the schema at `path`."""
    with open(path, encoding="utf-8") as stream:
        schema = yaml.safe_load(stream)
    classes = schema.get("classes", {})
    enums = schema.get("enums", {})

    todo, seen_classes, seen_enums = list(ROOTS), [], []
    while todo:
        name = todo.pop(0)
        if name in seen_classes or name not in classes:
            continue
        seen_classes.append(name)
        for slot_name, slot in class_attributes(classes, name).items():
            if skipped(slot_name, slot):
                continue
            for rng in slot_ranges(slot):
                if rng in classes and rng not in seen_classes:
                    todo.append(rng)
                if rng in enums and rng not in seen_enums:
                    seen_enums.append(rng)

    out = [f"CAMO digest, schema version {schema.get('version', '?')}", ""]
    out.append("CLASSES")
    for name in seen_classes:
        cls = classes[name]
        out.append("")
        out.append(f"{name}: {first_sentence(cls.get('description'))}")
        for slot_name, slot in class_attributes(classes, name).items():
            if skipped(slot_name, slot):
                continue
            ranges = slot_ranges(slot) or [schema.get("default_range", "string")]
            flags = []
            if slot.get("required"):
                flags.append("required")
            if slot.get("multivalued"):
                flags.append("list")
            if ranges == ["string"]:
                flags.append("free text")
            flag_text = f" [{', '.join(flags)}]" if flags else ""
            out.append(
                f"  - {slot_name}: {' | '.join(ranges)}{flag_text}"
                f" -- {first_sentence(slot.get('description'))}"
            )
        # Invariants the model must not break. A record that violates one does
        # not validate, so these belong in the digest with the slots.
        for rule in cls.get("rules") or []:
            text = condense(rule.get("description"))
            if text:
                out.append(f"  ! rule: {text}")

    out.append("")
    out.append("ENUMS")
    for name in seen_enums:
        values = list((enums[name].get("permissible_values") or {}).keys())
        out.append("")
        out.append(f"{name}: {first_sentence(enums[name].get('description'))}")
        out.append("  " + ", ".join(values))

    return "\n".join(out)


def main(path):
    print(build_digest(path))


if __name__ == "__main__":
    main(sys.argv[1])
