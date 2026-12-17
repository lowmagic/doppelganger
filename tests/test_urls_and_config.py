from dataclasses import replace

import pytest

from doppelganger.config import eligible, load_config
from doppelganger.models import ConfigError, NamingStrategy, Upstream
from doppelganger.urls import normalize_repo_url, parse_go_duration_seconds, redact


@pytest.mark.parametrize(
    "url",
    [
        "https://user:fake%20secret@GitHub.com/Example/Project.git/",
        "ssh://git@github.com:22/example/project.git",
        "git@github.com:example/project.git",
        "github.com/example/project",
    ],
)
def test_normalizes_protocol_and_removes_credentials(url):
    assert normalize_repo_url(url) == "github.com/example/project"
    assert "fake" not in redact(url, ("fake secret",))


@pytest.mark.parametrize(("raw", "seconds"), [("", 0), ("0", 0), ("0s", 0), ("1h0m0s", 3600), ("2m5s", 125)])
def test_parse_go_duration(raw, seconds):
    assert parse_go_duration_seconds(raw) == seconds


@pytest.mark.parametrize("raw", ["1d", "1s1m", "-1h", "1.5h"])
def test_rejects_bad_duration(raw):
    with pytest.raises(ValueError, match="duration"):
        parse_go_duration_seconds(raw)


@pytest.mark.parametrize(
    ("strategy", "expected"),
    [
        (NamingStrategy.ORG_PREFIX, ("dotfiles", "example-org--dotfiles")),
        (NamingStrategy.OWNER_PREFIX, ("example--dotfiles", "example-org--dotfiles")),
        (NamingStrategy.FLAT, ("dotfiles", "dotfiles")),
    ],
)
def test_consolidation(config, strategy, expected):
    config = replace(
        config, forgejo=replace(config.forgejo, owner="example-mirrors", naming_strategy=strategy)
    )
    upstreams = [
        Upstream(owner, "dotfiles", f"https://github.com/{owner}/dotfiles.git", False)
        for owner in config.github.owners
    ]
    assert tuple(config.target(repo).name for repo in upstreams) == expected
    assert config.managed_owners == ("example-mirrors",)


def test_mapping_and_filters(config_path):
    text = config_path.read_text(encoding="utf-8")
    config_path.write_text(
        text.replace(
            "[forgejo]",
            'exclude = ["EXAMPLE-ORG/scratch-*"]\n[forgejo]\nowner_map = { "EXAMPLE-ORG" = "team" }',
        ),
        encoding="utf-8",
    )
    config = load_config(config_path)
    repo = Upstream("Example-Org", "Dotfiles", "https://github.com/example-org/dotfiles.git", True)
    assert config.target(repo).full_name == "team/Dotfiles"
    assert config.managed_owners == ("example", "team")
    assert eligible(config.github, repo, only="EXAMPLE-ORG/DOTFILES")
    assert not eligible(config.github, replace(repo, name="Scratch-test"))
    assert not eligible(config.github, replace(repo, fork=True))


@pytest.mark.parametrize(
    "setting",
    ['url = "http://git.example.com"', 'mirror_interval = "bogus"', "private = 1", 'owner = "../escape"'],
)
def test_invalid_config(config_path, setting):
    contents = config_path.read_text(encoding="utf-8")
    if setting.startswith("url"):
        contents = contents.replace('url = "https://git.example.com"', setting)
    else:
        contents = contents.replace("[forgejo]", f"[forgejo]\n{setting}")
    config_path.write_text(contents, encoding="utf-8")
    with pytest.raises(ConfigError, match="config"):
        load_config(config_path)
