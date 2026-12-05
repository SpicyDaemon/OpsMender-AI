"""The printable configuration holds no secret (M1-188).

Every setting of ``AppConfig`` gets its own planted value, and the test
decides by its own, broader rule which settings must not show: a setting
added later whose name looks secret fails here until it is masked or
listed below as safe to show, with the reason.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import re
import types
import typing

import pytest

from backend import config_loader
from backend.config_loader import AppConfig, mask_url, masked_settings

# Broader than the masking rule on purpose.
_LOOKS_SECRET = re.compile(
    r"secret|passw|pwd|token|key|credential|cert|private|signing|salt|cookie"
    r"|auth|dsn|^env$",
    re.I,
)
# Settings whose name looks secret but whose value is not one.
_SAFE_TO_SHOW = {
    "anthropic_api_key_env_var": "the name of a variable, not its value",
    "openai_api_key_env_var": "the name of a variable, not its value",
    "azure_openai_api_key_env_var": "the name of a variable, not its value",
    "openai_compatible_api_key_env_var": "the name of a variable, not its value",
    "sp_cert": "a public certificate; its private key is masked",
}
# Validated choices, not free text.
_CHOICES = {"transport": "http"}

_counter = itertools.count(1)


def _is_url_setting(name: str) -> bool:
    return name.endswith(("url", "endpoint"))


def _plant(hint, name: str, planted: list[tuple[str, str]]):
    if name in _CHOICES:
        return _CHOICES[name]
    if dataclasses.is_dataclass(hint):
        return _planted(hint, planted)
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if origin in (typing.Union, types.UnionType):
        return _plant(next(a for a in args if a is not type(None)), name, planted)
    if origin is list and args[0] is str:
        # A command line: a flag's value shows unless the flag looks secret.
        return [
            "--port",
            _plant(str, name, planted),
            "--token",
            _plant(str, "--token", planted),
            "--api-key=" + _plant(str, "--api-key", planted),
        ]
    if origin is list:
        return [_plant(args[0], name, planted)]
    if origin is dict:
        return {"SOME_SETTING": _plant(args[1], name, planted)}
    if hint is bool:
        return True
    if hint is int:
        return 4096
    n = next(_counter)
    if _is_url_setting(name):
        value = f"https://user-{n}x:pass-{n}x@host-{n}x.test:8443/path-{n}x?q=v-{n}x"
    else:
        value = f"value-{n}x"
    planted.append((name, value))
    return value


def _planted(cls, planted: list[tuple[str, str]]):
    hints = typing.get_type_hints(cls, vars(config_loader))
    return cls(
        **{
            field.name: _plant(hints[field.name], field.name, planted)
            for field in dataclasses.fields(cls)
        }
    )


def test_every_setting_that_looks_secret_is_masked_and_the_rest_show():
    planted: list[tuple[str, str]] = []
    config = _planted(AppConfig, planted)
    printed = json.dumps(masked_settings(config))

    assert len(planted) > 30  # every string setting, nested ones included
    for name, value in planted:
        if _is_url_setting(name):
            n = re.search(r"host-(\d+x)", value)[1]
            assert f"user-{n}" not in printed, name
            assert f"pass-{n}" not in printed, name
            assert f"v-{n}" not in printed, name
            assert f"[masked]@host-{n}.test:8443/path-{n}?[masked]" in printed, name
        elif _LOOKS_SECRET.search(name) and name not in _SAFE_TO_SHOW:
            assert value not in printed, f"{name} is printed"
        else:
            assert value in printed, f"{name} is masked but is no secret"


def test_shape_is_kept_and_an_unset_secret_stays_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("OPSMENDER_SMTP_PASSWORD", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("")
    config = AppConfig.load(env_file)
    data = masked_settings(config)
    assert data.keys() == dataclasses.asdict(config).keys()
    assert data["smtp"]["password"] is None
    assert data["auth"]["jwt_secret"] == "[masked]"  # the default is still set


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        (
            "postgresql+asyncpg://user:pw@db.test:5432/ops",
            "postgresql+asyncpg://[masked]@db.test:5432/ops",
        ),
        # A token as the user name, and a password with "@", "/" and "?".
        ("https://tok123@git.test/repo", "https://[masked]@git.test/repo"),
        ("postgresql://u:a@b/c?d@db.test/ops", "postgresql://[masked]@db.test/ops"),
        ("https://api.test/v1?key=abc&x=1", "https://api.test/v1?[masked]"),
        ("http://localhost:11434", "http://localhost:11434"),
        ("sqlite+aiosqlite:///./local.db", "sqlite+aiosqlite:///./local.db"),
        ("not a url", "not a url"),
    ],
)
def test_mask_url(url, shown):
    assert mask_url(url) == shown
