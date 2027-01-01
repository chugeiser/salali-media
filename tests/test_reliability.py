import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app import admin, db, main, media, worker


async def test_samples(monkeypatch):
    run = AsyncMock()
    monkeypatch.setattr(media, "execute", run)
    await media.verify_samples("file", 30, True, True)
    assert run.await_count == 2 and "29.000" in run.await_args.args
    run.side_effect = media.Problem("bad")
    with pytest.raises(media.Problem):
        await media.verify_samples("file", 1, False, True)


async def test_grace(monkeypatch):
    a = asyncio.create_task(asyncio.sleep(0))
    b = asyncio.create_task(asyncio.sleep(20))
    bg = asyncio.create_task(asyncio.sleep(20))
    monkeypatch.setattr(worker, "running", dict(a=a, b=b))
    await main.drain([bg], 0.05)
    assert not a.cancelled() and b.cancelled() and bg.cancelled()


def test_config_snapshot(tmp_path):
    p = tmp_path / "backups" / "settings.json"
    admin.save_settings(p, db.defaults | {"secret": "not saved"})
    assert json.loads(p.read_text("utf8")) == db.defaults
