import typing

import peewee
import peewee_migrate
import playhouse.sqlite_ext


def migrate(migrator: peewee_migrate.Migrator, _database: peewee.Database, **_kwargs: typing.Any) -> None:
    @migrator.create_model
    class User(peewee.Model):
        rowid = playhouse.sqlite_ext.RowIDField()

        created_at = peewee.DateTimeField()
        updated_at = peewee.DateTimeField()

        id = peewee.TextField(unique=True)
        telegram_id = peewee.BigIntegerField(unique=True)
        telegram_username = peewee.TextField()

        class Meta:
            table_name = 'user'
