"""WARP, Loom's schema: everything about it that no workflow owns.

The pinned release (`warp_snapshot`), the schema as Loom reads it
(`warp_adapter`), annotation fragments (`warp_fragment`), identifiers and the
term register (`warp_identifiers`, `warp_terms`, `vocab_sources`), assembly
into a StatementSet (`warp_assemble`), validation and rendering with WARP's own
scripts (`warp_validate`, `worker/`).

Framework-free: nothing here imports Django or a workflow app
(tests/warp/test_boundaries.py).
"""
