# Upgrading to WARP-only Loom

*Technical documentation, for whoever runs an instance that predates
WARP-only Loom. A new instance does not need it.*

Loom is moving from the Causal Mosaic (CAMO) schema to WARP as its only
schema. The WARP-only release **drops all CAMO-era data**:

- causal graphs, nodes and edges, with their text spans;
- the schema registry (`SchemaVersion`, UI configs, update checks);
- the local ontology index;
- LLM proposals and few-shot examples;
- interstitial papers saved in the legacy CAMO format.

Interstitial papers in the WARP format are kept, as are projects, documents,
PDFs, memberships, the audit log and the time-on-task records (`WorkSession`).
LLM endpoints move to the interstitial app with their settings intact.

Graph-annotation assignments are kept, renamed to the *manual* workflow, and
set back to *assigned*. Their previous status is written to the audit log.

Nothing is converted from CAMO to WARP. Archive everything first, as below.

## 1. On the last CAMO release

Run every step on the release tagged `camo-final`, before deploying anything
newer. The examples use the Compose deployment; outside Docker, drop the
`docker compose exec -T web` prefix.

### 1.1 Check that the database is fully migrated

The WARP-only release squashes the old migrations. Django can only apply the
squash to a database that has every old migration applied.

```bash
docker compose exec -T web python manage.py migrate
docker compose exec -T web python manage.py showmigrations | grep '\[ \]'
```

The second command must print nothing. If it lists a migration, stop and
investigate before going further.

### 1.2 Back up the database and media

This is the real safety net: it restores the old deployment exactly.

```bash
docker compose exec -T db sh -c \
  'pg_dump --format=custom --no-owner --file=/tmp/loom-camo-final.dump \
  --username="$POSTGRES_USER" "$POSTGRES_DB"'
docker compose cp db:/tmp/loom-camo-final.dump ./loom-camo-final.dump
docker compose cp web:/opt/loom/media ./loom-camo-final-media
sha256sum loom-camo-final.dump > loom-camo-final.sha256
```

### 1.3 Dump the CAMO-era tables as JSON

`dumpdata` gives a database-independent copy of the rows. The `llm` dump
includes LLM endpoint API keys: store the file as a secret.

```bash
docker compose exec -T web python manage.py dumpdata \
  annotation schemas llm documents projects audit interstitial \
  --natural-foreign --natural-primary --indent 2 -o /tmp/loom-data.json
docker compose exec -T web python manage.py dumpdata ontology \
  --exclude ontology.OntologyTerm --indent 2 -o /tmp/loom-ontology.json
docker compose cp web:/tmp/loom-data.json ./camo-archive-json/loom-data.json
docker compose cp web:/tmp/loom-ontology.json ./camo-archive-json/loom-ontology.json
```

`ontology.OntologyTerm` is left out: the term index is large and can be
regenerated from the ontology sources.

### 1.4 Write the readable archive

`dump_camo_archive` exists only on `camo-final`: the WARP-only release removed
it with the rest of CAMO. It writes every graph as CAMO YAML, every schema version, and
every legacy interstitial paper with its working files. It does not validate:
a graph that no longer fits its schema is archived as it is. `export_graph`
can't be used for this, because it refuses invalid graphs.

```bash
docker compose exec -T web python manage.py dump_camo_archive /tmp/camo-archive
docker compose cp web:/tmp/camo-archive ./camo-archive
```

The archive has this layout:

| Path | Contents |
|---|---|
| `graphs/<project>/graph-<pk>.yaml` | The graph as `export_graph` would write it, without provenance, plus a `_loom` block: annotator, document, schema version, each edge's status and origin. |
| `schemas/camo-<version>-<pk>.yaml` | The LinkML text of every loaded schema version. |
| `interstitial-legacy/<id>/state.json` | A legacy CAMO interstitial paper's stored review state. |
| `interstitial-legacy/<id>/files/` | The paper's working directory: PDF copy, conversions, caches. |
| `errors.json` | Anything that could not be archived, and why. |
| `manifest.json` | Counts, the Loom version, and the SHA-256 of every file. |

Check `errors.json` and the counts in `manifest.json` before you continue. Use
`--skip-media` to leave out the working files.

If `dump_camo_archive` is unavailable, this loop writes the graphs alone:

```bash
docker compose exec -T web python manage.py shell -c "
import os, yaml
from apps.annotation.models import CausalGraph
from apps.export.serializer import serialize_graph
os.makedirs('/tmp/camo-graphs', exist_ok=True)
for g in CausalGraph.objects.select_related('document', 'annotator', 'schema_version'):
    try:
        d = serialize_graph(g)
        d['_loom'] = {'graph_pk': g.pk, 'document': g.document.title,
                      'annotator': g.annotator.username,
                      'schema': g.schema_version.version}
        with open(f'/tmp/camo-graphs/graph-{g.pk}.yaml', 'w') as f:
            f.write(yaml.safe_dump(d, allow_unicode=True, sort_keys=False))
    except Exception as e:
        print('FAILED', g.pk, e)
"
docker compose cp web:/tmp/camo-graphs ./camo-graphs
```

## 2. Deploy the WARP-only release

The release replaces each app's old migrations with one squashed migration.
If the database stopped partway through the old ones, `migrate` stops with
error `projects.E001`, naming the migrations it lacks: go back to step 1.1.

The migrations that drop CAMO data refuse to run while CAMO tables still hold
rows, unless you confirm that the data is archived:

```bash
docker compose exec -T web env LOOM_CAMO_DATA_ARCHIVED=1 python manage.py migrate
docker compose exec -T web python manage.py remove_stale_contenttypes --include-stale-apps
```

Then:

1. Acquire and approve the WARP release the deployment will use; see
   [site administration](admin-guide.md#warp-releases).
2. Check that `/health/ready/` succeeds.
3. Check that a WARP interstitial paper still opens.
4. Check that former graph assignments now show as *manual* and *assigned*.
   Opening one starts a new WARP annotation of the document once its docling
   conversion is done (`python manage.py convert_documents --project <id>`
   queues the project's documents).

The Compose files no longer define the `ontology-worker` service. A container
left from the old deployment is removed by
`docker compose up -d --remove-orphans`.

## Rolling back

The drop is irreversible. To go back, restore the `camo-final` database dump
and media directory together into a deployment running `camo-final`; see
[Operations](operations.md#restore-drill).
