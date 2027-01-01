import pytest
from test_db import job, setup

from app import admin, config, db


async def test_cloud_limit(monkeypatch):
    monkeypatch.setattr(config, "upload_limit", 47)
    await db.change("file", 500)
    assert (await db.settings())["file"] == 47
    j = job(1)
    await db.reserve(j)
    assert j.reserved == 47 * db.MB
    with pytest.raises(db.Problem):
        admin.validate_value("file", 48)
    admin.validate_value("file", 47)


def test_no_admin(monkeypatch):
    monkeypatch.setattr(config, "admins", set())
    with pytest.raises(db.Problem):
        admin.check(1)
