"""Grant the new read-only ``floorsheet`` feature to existing roles.

Additive: ``get_or_create`` per role leaves any admin-edited matrix untouched.
"""
from django.db import migrations

ROLES = ('admin', 'manager', 'user')
FEATURE = 'floorsheet'


def grant_feature(apps, schema_editor):
    RoleFeatureAccess = apps.get_model('accounts', 'RoleFeatureAccess')
    for role in ROLES:
        RoleFeatureAccess.objects.get_or_create(
            role=role,
            feature=FEATURE,
            defaults={'allowed': True},
        )


def revoke_feature(apps, schema_editor):
    RoleFeatureAccess = apps.get_model('accounts', 'RoleFeatureAccess')
    RoleFeatureAccess.objects.filter(feature=FEATURE).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0004_seed_role_feature_access'),
    ]

    operations = [
        migrations.RunPython(grant_feature, revoke_feature),
    ]
