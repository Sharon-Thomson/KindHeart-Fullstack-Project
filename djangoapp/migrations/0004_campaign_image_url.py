from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("djangoapp", "0003_volunteerapplication_unique_volunteer_application_donor_campaign")]
    operations = [migrations.AddField(model_name="campaign", name="image_url", field=models.URLField(blank=True))]
