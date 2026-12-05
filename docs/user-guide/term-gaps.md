# Curating term gaps

Project admins and reviewers curate the phrases annotators (and the model)
could not find a term for. Open a project and choose **Term gaps**.

## The queue

Open flags are gathered into *clusters*: the same kind of slot (what it
takes: classes or individuals, from which ontologies) and the same wording
once lowercased, lemmatized and stripped of punctuation ("Grass-biomasses"
and "grass biomass" meet). Each cluster shows its phrase variants, the slot
type, how many distinct source documents it comes from and, inside, every
sentence with the phrase highlighted and the terms annotators were shown.

Filter by slot type, by who flagged it, by documents, and by *ready* or
*priority*. Tick clusters and **Merge** them when two wordings mean the same;
inside a cluster, tick flags and **Split** them out when they don't.

## The threshold

A cluster is **ready** when its flags come from at least
`ECOSKOS_MINT_THRESHOLD` source documents (default 2): one paper's odd phrase
is not yet a term. Set *Ready* yes or no to override, or tag **Priority** for
vertical-slice work, which counts as ready whatever the threshold.

## What to do with a cluster

Every action applies to every flagged slot in the cluster, is logged, and can
be undone from the cluster's **History**, unless someone changed a slot
since.

- **Map to an existing term**: the fastest. Click a term the annotators saw,
  or search. Use this whenever an ontology (or a prototype term) already
  says it.
- **Decompose**: the phrase names a node made of parts that each have a term
  ("nitrogen-limited grassland" is a grassland with a nitrogen limitation).
  Choose the node template, fill its parts once, preview each changed
  statement, then apply. **Decompose rather than request** when the parts
  exist: a new term should name one thing, not a combination.
- **Keep as text**: no term is wanted (site jargon, a one-off). Say why. The
  slot stays unresolved; exports write the phrase as text, or leave out a
  node definition that would hold it.
- **Request a term**: write the label and a definition in the form "A ___
  that ___.", pick the nearest upstream term and the target ontology
  (prefilled from the slot type), and keep the phrase variants as synonyms.

## Sending requests

**Term requests** lists them. With a GitHub token configured, **Open issues**
opens one issue per request in the ecoskos repository and records its
address. Without one, download the issues as Markdown and the commands as a
shell file; open the issues by hand, paste each address into the shell file
(or record it on the page) and run it in the ecoskos repository.

## After a release

When a release that mints a requested term is imported with `--activate`,
the cluster is grounded with the new term and marked *minted*. Then:

```bash
python manage.py ecoskos_sync                      # what the release changed
python manage.py ecoskos_sync --apply --user <you>  # replace retired terms
```

or use **Release changes** on the Term gaps page. Terms the release accepted
or deprecated are replaced by where their chain ends; slots holding a
*rejected* term become term gaps again (flagged "rejected prototype term")
rather than being changed to something else. A run can be undone.

Prototype terms chosen before the project's WARP release declared the
`ecoskos:` prefix sit in their slots as `TODO:ecoskos-NNNNNNN`. Once the
project is on a release that declares it, an admin can write them as
`ecoskos:` CURIEs:

```bash
python manage.py ecoskos_sync --curies                      # what would change, and why the rest stays
python manage.py ecoskos_sync --curies --apply --user <you>  # write them; --revert <run> undoes it
```

Statements keep their status: the term is the same, only its notation
changes.
