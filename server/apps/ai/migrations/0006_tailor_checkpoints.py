from django.db import migrations


def create_checkpoint_tables(apps, schema_editor):
    from apps.ai.tailor import checkpoints

    with checkpoints.open_saver() as saver:
        saver.setup()


class Migration(migrations.Migration):

    # LangGraph's setup uses CREATE INDEX CONCURRENTLY, which cannot run inside a transaction.
    atomic = False

    dependencies = [
        ('ai', '0005_widen_stop_reason'),
    ]

    operations = [
        migrations.RunPython(create_checkpoint_tables, migrations.RunPython.noop),
    ]
