from django.db import migrations


TABLES = (
    'django_migrations',
    'django_content_type',
    'auth_permission',
    'auth_group',
    'auth_group_permissions',
    'auth_user_groups',
    'auth_user_user_permissions',
    'django_admin_log',
    'auth_user',
    'boarding_inquiry',
    'boarding_pagevideo',
    'boarding_pageimage',
    'boarding_document',
    'boarding_sitepage',
    'boarding_sitesettings',
    'boarding_announcement',
    'boarding_schoolanthem',
    'boarding_historyimage',
    'boarding_gallerycategory',
    'boarding_leadership',
    'django_session',
)


def set_row_level_security(schema_editor, enabled):
    if schema_editor.connection.vendor != 'postgresql':
        return

    action = 'ENABLE' if enabled else 'DISABLE'
    quote_name = schema_editor.quote_name
    for table in TABLES:
        schema_editor.execute(
            f'ALTER TABLE {quote_name("public")}.{quote_name(table)} '
            f'{action} ROW LEVEL SECURITY'
        )


def enable_row_level_security(apps, schema_editor):
    set_row_level_security(schema_editor, enabled=True)


def disable_row_level_security(apps, schema_editor):
    set_row_level_security(schema_editor, enabled=False)


class Migration(migrations.Migration):

    dependencies = [
        ('boarding', '0031_alter_announcement_image_alter_historyimage_image_and_more'),
    ]

    operations = [
        migrations.RunPython(
            enable_row_level_security,
            reverse_code=disable_row_level_security,
        ),
    ]
