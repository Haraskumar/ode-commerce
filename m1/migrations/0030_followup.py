from pathlib import Path

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("m1", "0029_site_intake")]
    operations = [migrations.RunSQL(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))]
