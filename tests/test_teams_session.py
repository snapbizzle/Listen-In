import json
import os
import stat

import pytest

from app import config, teams_session

ACCOUNT = {"homeAccountId": "uid.tid", "environment": "login.windows.net",
           "username": "bryce@example.com", "name": "Bryce Marquardt"}


def state(with_account=True):
    items = [{"name": "msal.token.keys.x", "value": json.dumps({"accessToken": []})}]
    if with_account:
        items.append({"name": "uid.tid-login.windows.net-tid", "value": json.dumps(ACCOUNT)})
    return {"cookies": [{"name": "ESTSAUTH", "value": "x", "domain": ".login.microsoftonline.com"}],
            "origins": [{"origin": "https://teams.microsoft.com", "localStorage": items}]}


def test_account_is_read_from_msal_storage():
    assert teams_session.account(state()) == {"username": "bryce@example.com", "name": "Bryce Marquardt"}
    assert teams_session.account(state(with_account=False)) is None


@pytest.mark.parametrize("bad", [{}, {"cookies": []}, {"cookies": "x", "origins": []}, state(False), "nope"])
def test_validate_rejects_non_sessions(bad):
    with pytest.raises(teams_session.InvalidSession):
        teams_session.validate(bad)


def test_save_is_private_and_info_reports_account(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "TEAMS_SESSION_PATH", tmp_path / "secrets" / "teams-session.json")
    assert teams_session.info() == {"present": False}
    teams_session.save(teams_session.validate(state()))
    if os.name == "posix":
        assert stat.S_IMODE(config.TEAMS_SESSION_PATH.stat().st_mode) == 0o600
    info = teams_session.info()
    assert info["present"] and info["account"]["username"] == "bryce@example.com"
    teams_session.remove()
    assert not teams_session.available()
