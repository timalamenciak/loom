# Vocabulary helper verification

Verified November 1, 2026 (America/Toronto).

Pipeline integration follow-up:

- Added `schema_test.py run --with-vocab` and the standalone `vocab` stage.
- 11 pipeline/Ollama integration tests passed, alongside the 23 helper tests.
- A live `gemma4:31b` reconciliation through the pipeline's shared Ollama
  transport returned the existing `ecoskos:0000001` ID and passed the helper's
  decision guard. It reused the already-recorded transplanting synonym.
  The response is saved in `spark_pipeline_smoke.json`.
- The supplied full-run command parses, finds nine PDFs, and uses a fresh
  `gemma_goldset` directory. The full corpus was not started during setup.

- 23 offline regression tests passed. These exercise real TSV reading,
  vocabulary validation, RDF generation/parsing, HTML generation, previews,
  publication, rollback, ID allocation, repeated apply, synonym enrichment,
  draft dependencies, source-change detection and lifecycle mappings.
- The full saved-findings -> concepts -> review -> apply path passed with
  simulated model and ontology responses. The PDF adapter passed with simulated
  PDF conversion/model output and real section/source-span verification.
- Live ontology retrieval for transplanting/translocation returned 33 candidates
  with zero lookup errors, including ecoskos:0000001, elmo:3621055 (transplanting
  process) and elmo:3620650 (translocation process). Responses and query metadata
  are saved in vocab_lookup_smoke/.
- CAMO's three required checks passed with LinkML 1.11.1: metamodel validation,
  lint and ci.py (14 passed, 1 pre-existing renderer-manifest skip).

## Limits of this verification

The initial real model-driven Murphy2005 pilot and existing-vocabulary audit
could not complete. Anthropic returned insufficient-credit errors; the
Qwen3.8-27B endpoint at brine.sharcnet.ca returned HTTP 502. The subsequent
single Gemma reconciliation succeeded as described above, but this does not
establish full-paper extraction accuracy or completion of a full corpus run.
The documented Spark/Gemma command can now run the full pipeline.

The existing canonical TSV was not modified. Its four pre-existing missing
parents (ecoskos:0000002 through ecoskos:0000005) still fail build_vocab.py
--check. The audit workflow can propose repairs, but these require verified
parents and reviewed decisions before the combined vocabulary can be published.
The tool deliberately refuses to bypass those validation errors.
