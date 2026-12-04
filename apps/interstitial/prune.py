"""List, and with --delete remove, paper directories no paper row owns.

    python manage.py interstitial prune_paper_dirs            (lists only)
    python manage.py interstitial prune_paper_dirs --delete

A paper's working files live in MEDIA_ROOT/interstitial/papers/<identifier>/.
Deleting a paper row (a removed assignment, or a CAMO-era paper dropped by the
WARP-only upgrade) leaves its directory behind; this finds those directories.
"""

import argparse
import shutil

from apps.interstitial.models import InterstitialPaper
from apps.interstitial.store import papers_root


def orphans():
    root = papers_root()
    if not root.is_dir():
        return []
    owned = set(InterstitialPaper.objects.values_list("identifier", flat=True))
    return sorted(
        path for path in root.iterdir() if path.is_dir() and path.name not in owned
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="prune_paper_dirs",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--delete", action="store_true", help="remove them (default: list only)"
    )
    args = parser.parse_args(argv)
    found = orphans()
    for path in found:
        print(path)
        if args.delete:
            shutil.rmtree(path)
    verb = "removed" if args.delete else "found (run with --delete to remove)"
    print(
        f"{len(found)} orphaned paper director{'y' if len(found) == 1 else 'ies'} {verb}"
    )
    return 0
