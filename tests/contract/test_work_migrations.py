from alembic import command
from sqlalchemy import text

from envoy.persistence.migrations import migration_config


async def test_work_migrations_preserve_previous_inbox_jobs_and_stars(
    pg_engine, pg_session_factory
) -> None:
    async with pg_engine.begin() as connection:

        def seed_and_upgrade(db):
            config = migration_config(db)
            command.downgrade(config, "2b6e851a9fac")
            db.execute(
                text(
                    "INSERT INTO telegram_inbox (bot_id, update_id, payload) "
                    "VALUES (9, 17, decode('abcd', 'hex'))"
                )
            )
            db.execute(
                text(
                    "INSERT INTO scheduled_jobs (key, kind, session_id, run_at, payload, status) "
                    "VALUES ('old', 'commitment_reminder', gen_random_uuid(), "
                    "now(), '{}', 'paused')"
                )
            )
            db.execute(
                text(
                    "INSERT INTO stars_charges (id, payer, amount, state, telegram_charge_id) "
                    "VALUES ('old', 17, 200, 'paid', 'existing-charge')"
                )
            )
            command.upgrade(config, "head")
            assert db.execute(
                text("SELECT payload, attempts, terminal FROM telegram_inbox WHERE bot_id = 9")
            ).one() == (b"\xab\xcd", 0, False)
            assert db.execute(
                text("SELECT status, attempts, retry_at FROM scheduled_jobs WHERE key = 'old'")
            ).one() == ("paused", 0, None)
            assert db.execute(
                text(
                    "SELECT payer, amount, state, telegram_charge_id "
                    "FROM stars_charges WHERE id = 'old'"
                )
            ).one() == (17, 200, "paid", "existing-charge")

        await connection.run_sync(seed_and_upgrade)
