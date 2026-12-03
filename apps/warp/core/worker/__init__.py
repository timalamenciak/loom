"""WARP's own scripts, run in a child process per snapshot.

Kept in its own package so that the child, which runs `warp_worker.py` as a
script, finds only these two modules beside it on `sys.path`.
"""
