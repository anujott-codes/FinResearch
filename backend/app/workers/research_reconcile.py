import argparse
import asyncio

from sqlalchemy import select

from app.core.telemetry import enable_local_logging, record
from app.db.models import ResearchRun, Workspace
from app.db.session import standalone_sessions
from app.services.research_runs import LostClaim, clock, needs_reconcile, reconcile_run
from app.workers.research_publishing import dispatch


async def reconcile(limit: int = 100) -> int:
    async with standalone_sessions() as sessions, sessions() as db:
        async with asyncio.timeout(10):
            now = await clock(db)
            ids = list(
                await db.scalars(
                    select(ResearchRun.id)
                    .join(Workspace)
                    .where(
                        Workspace.deletion_started_at.is_(None),
                        needs_reconcile(now),
                    )
                    .order_by(ResearchRun.created_at, ResearchRun.id)
                    .limit(limit)
                )
            )
            await db.rollback()
        publish_available = True
        for run_id in ids:
            try:
                async with asyncio.timeout(10):
                    delivery = await reconcile_run(db, run_id)
                if delivery is not None and publish_available:
                    publish_available = await dispatch(db, delivery)
            except LostClaim:
                continue
            except Exception:  # noqa: BLE001
                await db.rollback()
                record("research_reconcile_row_unavailable", run_id=str(run_id))
        return len(ids)


async def watch() -> None:
    while True:
        try:
            await reconcile()
        except Exception:  # noqa: BLE001
            record("research_reconcile_unavailable")
        await asyncio.sleep(30)


def main() -> None:
    parser = argparse.ArgumentParser(description="Recover FinResearch research runs")
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    enable_local_logging()
    if args.watch:
        asyncio.run(watch())
    else:
        print(f"Examined {asyncio.run(reconcile())} research runs.")


if __name__ == "__main__":
    main()
