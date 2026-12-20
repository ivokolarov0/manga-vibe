"""Another person's own settings (Plugin API 83, #490): personal_setting, set_personal_setting, ctx.user_settings."""

import pytest

from app import users
from app.db import SessionLocal, get_setting, set_setting
from app.models import Setting
from app.plugins import Context, Plugin
from app.plugins.sdk import personal_setting, set_personal_setting

KID = 4242


class Sync(Plugin):
    id = "sync-test"


@pytest.fixture
def clean(client):
    yield
    with SessionLocal() as db:
        db.query(Setting).filter(Setting.key.like(f"user:{KID}:%")).delete(synchronize_session=False)
        db.query(Setting).filter(Setting.key.in_(["sync-test:lang", "plugin-personal:sync-test"])).delete()
        db.commit()


def test_someone_elses_setting_outside_a_request(clean):
    with SessionLocal() as db:
        assert users.personal_key_for(KID, "theme") == f"user:{KID}:theme"
        assert users.personal_key_for(users.OWNER.id, "theme") == "theme"
        # the app's own: theirs, else the shared one (the owner's), else the default
        shared = personal_setting(db, users.OWNER.id, "theme")
        assert personal_setting(db, KID, "theme") == shared
        set_setting(db, f"user:{KID}:theme", "sepia")
        assert personal_setting(db, KID, "theme") == "sepia" and personal_setting(db, users.OWNER.id, "theme") == shared
        assert users.current_id() == users.OWNER.id  # asked as them only for the call

        # the plugin's own keys
        assert personal_setting(db, KID, "sync-test:lang", "en") == "en"
        set_personal_setting(db, KID, "sync-test:lang", "bg")
        assert personal_setting(db, KID, "sync-test:lang") == "bg"
        assert personal_setting(db, users.OWNER.id, "sync-test:lang") is None
        set_personal_setting(db, KID, "sync-test:lang", None)
        assert personal_setting(db, KID, "sync-test:lang", "en") == "en"
        for bad in ("theme", "plugin:accounts", "plugin-personal:sync-test", "plugin_github_token", "user:1:x", "x"):
            with pytest.raises(ValueError):
                set_personal_setting(db, users.OWNER.id, bad, "x")  # the app's: never through here
        # one of the app's that isn't personal: everyone's, for anyone asked
        assert personal_setting(db, KID, "title_language") == personal_setting(db, users.OWNER.id, "title_language")
        assert personal_setting(db, KID, "title_language") is not None
        # an id from a path is the same person
        assert users.personal_key_for("1", "theme") == "theme"
        db.commit()


def test_each_persons_own_plugin_values(clean):
    with SessionLocal() as db:
        ctx = Context(Sync(), db)
        ctx.save_user_settings({"token": "kid-token"}, KID)
        ctx.save_user_settings({"token": "owner-token"})  # the current user: the owner
        assert ctx.user_settings(KID) == {"token": "kid-token"} and ctx.user_settings() == {"token": "owner-token"}
        assert ctx.settings == {}  # not the plugin's settings for everyone
        db.commit()
        users.forget(db, KID)  # gone with the account
        db.commit()
        assert ctx.user_settings(KID) == {}
        assert get_setting(db, "plugin-personal:sync-test") == {"token": "owner-token"}
        set_setting(db, f"user:{KID}:plugin-personal:sync-test", "not a dict")
        assert ctx.user_settings(KID) == {}
