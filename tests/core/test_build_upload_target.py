"""``ada build upload`` / ``run-and-upload`` without an upload target is a usage error (exit 2),
naming the variables to set, rather than a skipped upload that passes as success."""

from __future__ import annotations

import argparse
import pathlib

import pytest

from ada.build import cli

_UPLOAD_VARS = ("ADAPY_API_BASE", "ADAPY_BASE_URL", "ADAPY_VIEWER_URL", "ADAPY_API_TOKEN", "ADAPY_VIEWER_TOKEN")


@pytest.fixture
def no_upload_env(monkeypatch):
    for name in _UPLOAD_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _args(tmp_path: pathlib.Path) -> argparse.Namespace:
    (tmp_path / "make.py").write_text("import pathlib\npathlib.Path('ran.txt').write_text('x')\n")
    cfg = tmp_path / "ada_config.toml"
    cfg.write_text(
        '[project]\nid = "demo"\n\n[[entrypoint]]\nname = "main"\nscript = "make.py"\nartefacts = ["ran.txt"]\n'
    )
    (tmp_path / ".ada-build").mkdir()
    return argparse.Namespace(
        config=str(cfg),
        entrypoint=None,
        output_dir=str(tmp_path / ".ada-build"),
        commit="1" * 40,
        branch="main",
        dirty=False,
    )


@pytest.mark.parametrize("command", [cli.cmd_upload, cli.cmd_run_and_upload])
def test_no_target_and_no_token_exits_2_naming_both(tmp_path, no_upload_env, capsys, command):
    assert command(_args(tmp_path)) == 2
    err = capsys.readouterr().err
    for name in _UPLOAD_VARS:
        assert name in err
    assert "skipping" not in err


@pytest.mark.parametrize("command", [cli.cmd_upload, cli.cmd_run_and_upload])
def test_a_missing_token_alone_is_named(tmp_path, no_upload_env, capsys, command):
    no_upload_env.setenv("ADAPY_API_BASE", "https://viewer.example.org")
    assert command(_args(tmp_path)) == 2
    err = capsys.readouterr().err
    assert "ADAPY_API_TOKEN" in err and "ADAPY_VIEWER_TOKEN" in err
    assert "ADAPY_API_BASE" not in err


def test_run_and_upload_fails_before_running_anything(tmp_path, no_upload_env):
    args = _args(tmp_path)
    assert cli.cmd_run_and_upload(args) == 2
    assert not (tmp_path / "ran.txt").exists()


@pytest.mark.parametrize(
    "url_var, token_var", [("ADAPY_API_BASE", "ADAPY_API_TOKEN"), ("ADAPY_VIEWER_URL", "ADAPY_VIEWER_TOKEN")]
)
def test_either_pair_of_names_uploads(tmp_path, no_upload_env, monkeypatch, url_var, token_var):
    no_upload_env.setenv(url_var, "https://viewer.example.org")
    no_upload_env.setenv(token_var, "t0ken")
    seen: list = []
    monkeypatch.setattr(cli._upload, "upload_output_dir", lambda root, project, cfg: seen.append(cfg) or 0)
    assert cli.cmd_upload(_args(tmp_path)) == 0
    assert seen[0].base_url == "https://viewer.example.org" and seen[0].token == "t0ken"


def _upload_help(parser) -> str:
    sub = next(a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction")
    if "build" in sub.choices:  # the `ada` CLI: the upload command is under `build`
        sub = next(a for a in sub.choices["build"]._actions if a.__class__.__name__ == "_SubParsersAction")
    return next(c.help for c in sub._choices_actions if c.dest == "upload")


def test_upload_help_names_the_current_variables_first(capsys):
    from ada_cli.main import _build_parser

    with pytest.raises(SystemExit):
        cli.main(["--help"])
    helps = [capsys.readouterr().out.replace("\n", " "), _upload_help(_build_parser())]
    for text in helps:
        text = " ".join(text.split())
        assert "ADAPY_API_BASE + ADAPY_API_TOKEN" in text
        assert text.index("ADAPY_API_BASE") < text.index("ADAPY_VIEWER_URL")
