import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_research_api import provision
from test_workspace_documents import api_client, register

from app.db.models import Report, ResearchRun
from app.main import app

pytestmark = pytest.mark.postgres


def test_history_filters_before_paginating_and_checks_ownership(auth_env):
    async def check():
        async with api_client() as client:
            _, owner = await register(client)
            _, foreign = await register(client)
            workspace, root = await provision(client, owner)
            now = datetime.now(UTC)
            history = f"{root}/research"
            visible = uuid4()
            queued, hidden, failed = uuid4(), uuid4(), uuid4()

            async with app.state.session_factory() as db, db.begin():
                for run_id, status, pairs, seconds in (
                    (failed, "failed", [], 0),
                    (visible, "completed", [["AAPL", 2024]], 1),
                    (queued, "queued", [], 2),
                    (hidden, "completed", [["AAPL", 2024], ["MSFT", 2022]], 3),
                ):
                    created = now + timedelta(seconds=seconds)
                    db.add(
                        ResearchRun(
                            id=run_id,
                            workspace_id=workspace,
                            query="Private prompt",
                            status=status,
                            authorized_pairs=pairs,
                            created_at=created,
                            completed_at=created if status == "completed" else None,
                            finished_at=created if status != "queued" else None,
                            next_attempt_at=created if status == "queued" else None,
                            outcome="complete" if status == "completed" else None,
                            error_code="run_expired" if status == "failed" else None,
                        )
                    )
                    await db.flush()
                    if status == "completed":
                        db.add(
                            Report(
                                research_run_id=run_id,
                                schema_version=1,
                                structured_content={
                                    "schema_version": 1,
                                    "title": "Saved report",
                                    "sections": [],
                                    "targets": [],
                                    "facts": [],
                                    "calculations": [],
                                    "comparison": [],
                                    "chart_series": [],
                                    "excerpts": [],
                                    "gaps": [],
                                },
                            )
                        )

            response = await client.patch(
                root, headers=owner, json={"fiscal_years": [2024]}
            )
            assert response.status_code == 200, response.text
            assert (await client.get(history, headers=foreign)).status_code == 404
            assert (
                await client.get(history, headers=owner, params={"limit": 101})
            ).status_code == 422
            page = await client.get(history, headers=owner, params={"limit": 1})
            assert page.status_code == 200, page.text
            assert page.headers["Cache-Control"] == "no-store"
            assert page.json()["has_more"]
            assert page.json()["items"][0]["run_id"] == str(queued)
            reports = await client.get(
                history, headers=owner, params={"view": "reports", "limit": 1}
            )
            assert reports.status_code == 200, reports.text
            assert [row["run_id"] for row in reports.json()["items"]] == [str(visible)]
            assert not reports.json()["has_more"]
            assert "Private prompt" not in reports.text
            assert (
                await client.get(f"/api/v1/research/{hidden}", headers=owner)
            ).status_code == 404

    asyncio.run(check())
