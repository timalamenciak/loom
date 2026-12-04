"""The annotation app's schema as of the WARP-only release, replacing the CAMO-era
migrations. A database that applied all of those is treated as having applied
this; a new database runs it. CAMO data is dropped by projects.0002.
"""

from django.db import migrations


class Migration(migrations.Migration):

    initial = True

    replaces = [
        ("annotation", "0001_initial"),
        ("annotation", "0002_graph_ontology_snapshot"),
        ("annotation", "0003_session_integrity"),
        ("annotation", "0004_causalgraph_source_document"),
        ("annotation", "0005_move_worksession"),
    ]

    dependencies = []

    operations = []
