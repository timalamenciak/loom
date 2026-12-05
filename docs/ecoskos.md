# ecoskos in Loom

ecoskos is EcoWeaver's vocabulary of prototype terms: terms an ontology does
not have yet. WARP's own register holds enumerations; ecoskos holds the
instances outside them. Loom imports ecoskos releases, offers their terms
where slots are grounded, records the phrases no term fits (gap flags), lets
curators turn those into requests for new terms, and follows a new release
back into the annotations. **Loom never mints a term or an IRI**: terms are
made in the ecoskos repository.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `ECOSKOS_VERSION` | (empty) | Pin the active release by version. Empty: the release imported with `--activate`. |
| `ECOSKOS_MINT_THRESHOLD` | `2` | Distinct source documents that make a gap cluster *ready* for a term. |
| `ECOSKOS_REPO` | (empty) | `owner/name` of the ecoskos repository term requests open issues in. |
| `ECOSKOS_GITHUB_TOKEN` | (empty) | A token that may open issues there (a secret: keep it in the environment). Without it, curators export the batch and open the issues by hand. |

The fields of a term-request issue are in `config/ecoskos/new-term.yaml`
(format `loom-ecoskos-issue/1`), which mirrors the repository's
`.github/ISSUE_TEMPLATE/new-term.yml` and the arguments of its
`scripts/ecoskos.py new`. Check it against them when they change.

## Commands

```bash
# Import a release (loom.json): validate, upsert by IRI, print what changed.
# With --activate it becomes the active release, and requested terms it
# mints are grounded at once.
python manage.py import_ecoskos --source <path-or-URL> --user <user> [--activate] [--dry-run]

# After a release: minted requests, and terms it accepted, deprecated or
# rejected. A dry run (a report) unless --apply.
python manage.py ecoskos_sync [--project <id>] [--minted | --replacements] [--apply --user <user>]
python manage.py ecoskos_sync --revert <run> --user <user>

# Values stored before gap flags existed (plain text, TODO:label) become flags.
python manage.py convert_legacy_gaps [--apply | --revert] [--user <user>]
```

## How values are stored

- A prototype term sits in a slot as `TODO:ecoskos-NNNNNNN`, a placeholder
  WARP accepts, with its IRI and the release it was chosen from recorded among
  the annotation's chosen terms. When WARP declares the `ecoskos:` prefix, a
  logged, reversible step will rewrite these as `ecoskos:` CURIEs.
- A flagged slot holds `TODO:gap-<key>`, pointing at its `GapFlag`. A
  statement holding one is *partially grounded*: a label, not a status; it
  can still be completed.

## Exports

A StatementSet export writes prototype terms as stored. WARP's StatementSet
has no prefix map or JSON-LD context, so the file starts with comment lines
giving the ecoskos release, the prefix
(`ecoskos: <https://w3id.org/ecoskos/ECOSKOS_>`) and each term's IRI; the
export's audit event records the same. Statements with unresolved term gaps
are left out and counted; `?unresolved=1` includes them with their
placeholders, for review. `?replacements=1` writes a term the release
accepted or deprecated as the end of its replacement chain, keeping the
original IRI in the header and the audit event. A gap a curator kept as text
is written as its phrase.

See also [Curating term gaps](user-guide/term-gaps.md).
