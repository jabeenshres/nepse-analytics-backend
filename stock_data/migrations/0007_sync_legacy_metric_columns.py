"""
Reconcile legacy columns that are present in the model state but missing from
some deployed databases.

`0001_initial` declares the LSTM/RF metric fields on ``Stock`` and the
prediction/market-cap fields on ``StockData``. Databases created before those
fields were added, but whose ``django_migrations`` row for ``0001_initial`` is
already recorded, never received the columns. ``migrate`` then reports "no
migrations to apply" while every ``Stock.objects.get(...)`` fails with
``UndefinedColumn``.

This migration introspects the live tables and adds only the missing columns.
It is a no-op on databases that already have them, and it performs no state
changes, so fresh databases and the migration graph stay consistent.
"""
from django.db import migrations

COLUMN_TYPES = {
    'stock_data_stock': [
        ('LSTM_Mean_Absolute_Error', 'numeric(10, 5)'),
        ('Overall_LSTM_Mean_Absolute_Error', 'numeric(10, 5)'),
        ('LSTM_R_Square', 'numeric(10, 5)'),
        ('Overall_LSTM_R_Square', 'numeric(10, 5)'),
        ('RF_Mean_Absolute_Error', 'numeric(10, 5)'),
        ('Overall_RF_Mean_Absolute_Error', 'numeric(10, 5)'),
        ('RF_R_Square', 'numeric(10, 5)'),
        ('Overall_RF_R_Square', 'numeric(10, 5)'),
    ],
    'stock_data_stockdata': [
        ('market_capitalization', 'numeric(15, 2)'),
        ('LSTM_predicted_close_price', 'numeric(10, 2)'),
        ('RF_predicted_close_price', 'numeric(10, 2)'),
    ],
}


def add_missing_columns(apps, schema_editor):
    connection = schema_editor.connection

    for table, columns in COLUMN_TYPES.items():
        with connection.cursor() as cursor:
            try:
                existing = {
                    column.name
                    for column in connection.introspection.get_table_description(
                        cursor, table
                    )
                }
            except Exception:
                # Table does not exist yet; normal migrations created it.
                continue

        for name, db_type in columns:
            if name in existing:
                continue
            schema_editor.execute(
                f'ALTER TABLE "{table}" ADD COLUMN "{name}" {db_type} NULL'
            )


class Migration(migrations.Migration):

    dependencies = [
        ('stock_data', '0006_remove_stockanalyticscache_stock_data__stock_i_f4f592_idx_and_more'),
    ]

    operations = [
        migrations.RunPython(add_missing_columns, migrations.RunPython.noop),
    ]
