# Vocabulary helper

## WARP proposals

For WARP annotations the helper works from what annotation already found;
it does not extract or call a model. Three things are named separately: the
**schema source** (the pinned WARP snapshot, read-only, whose local term
register `vocab/local/` proposals are checked against), the **terminology
sources** (each annotation's grounding audit; TS4NFDI again only through
`lookup`, with its cache), and the **proposal destination** (a WARP working
copy, given only when applying).

```powershell
python manage.py interstitial warp_vocab collect web_data/<paper id> papers/<paper id> exports/x.warp.review.yaml --workspace vocab_review
```

```powershell
python manage.py interstitial warp_vocab lookup --workspace vocab_review
```

```powershell
python manage.py interstitial warp_vocab apply --workspace vocab_review --destination C:/path/to/warp-working-copy
```

`collect` sources are web or CLI paper directories, review bundles and
StatementSets. It writes `vocab_review/proposals.yaml`
(`warp-vocab-proposals/1`) and `vocab_review/review.tsv`, where each row is
one of: `local_class` / `local_concept` (a draft WARP register entry with
label, definition, broader record, kind, upstream status and every
occurrence; proposals for the same term from several papers are merged),
`reuse` (WARP's register already has it), `lookup_incomplete` (the search
failed or was partial — not evidence of absence), `no_match` (a complete
search found nothing and the target takes no local term), `deprecated_in_use`
(a retired or obsolete term, with its replacement) and `placeholder` (a
`TODO:` term whose lookup was never done). Running `collect` again keeps your
edits on every proposal whose content did not change.

Set `decision` to `approve` (and edit the id, label, definition, broader and
upstream columns as needed). `apply` is a dry run that lists what would be
written and every problem; `--write` appends approved entries to
`<destination>/vocab/local/<scheme>.yaml`. It refuses what WARP's register
refuses: a prefix that is not `term:`, `concept:` or `place:`; a concept
written as a class or the reverse (a SKOS concept is never promoted by
changing its prefix); a duplicate IRI; a missing label or definition; an
upstream status without what it needs (`to_request` needs a target,
`not_appropriate` a reason, ...). It never writes into the snapshot. After a
real apply, review and commit the change in the WARP working copy, run its
`make vocab` and checks, then pin the new commit here with
`python manage.py warp acquire --revision <commit> --pin`; annotation keeps
using the old snapshot until then.
