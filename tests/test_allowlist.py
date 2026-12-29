"""Allowlist behaviour: humans and bookkeeping must not be scored."""
import pytest
from arena import cli


class FakeGH:
    """Minimal GitHub stub returning one human, one bot and one app comment."""

    def get_pull(self, number):
        return {"user": {"login": "arena-author"}}

    def list_reviews(self, number):
        return [
            {"user": {"login": "human-maintainer"}, "state": "APPROVED", "body": "LGTM"},
            {"user": {"login": "bzoltan1"}, "state": "COMMENTED", "body": "reviewing"},
        ]

    def list_review_comments(self, number):
        return [{"user": {"login": "coderabbitai[bot]"}, "body": "inline note"}]

    def list_issue_comments(self, number):
        return [
            {"user": {"login": "arena-author"}, "body": "self comment"},
            {"user": {"login": "drive-by"}, "body": "me too"},
        ]


def test_no_allowlist_scores_every_non_author():
    got = cli._collect_reviewers(FakeGH(), 1)
    assert sorted(got) == ["bzoltan1", "coderabbitai[bot]", "drive-by", "human-maintainer"]


def test_allowlist_keeps_only_listed_accounts():
    got = cli._collect_reviewers(FakeGH(), 1, allow={"bzoltan1", "coderabbitai[bot]"})
    assert sorted(got) == ["bzoltan1", "coderabbitai[bot]"]
    assert got["bzoltan1"]["approved"] is False


def test_allowlist_is_case_insensitive():
    got = cli._collect_reviewers(FakeGH(), 1, allow={"BZOLTAN1"})
    assert sorted(got) == ["bzoltan1"]


def test_human_approval_is_dropped():
    got = cli._collect_reviewers(FakeGH(), 1, allow={"bzoltan1"})
    assert "human-maintainer" not in got


def test_skipped_commenters_lists_the_filtered():
    skipped = cli._skipped_commenters(
        FakeGH(), 1, lambda login: login.lower() in {"bzoltan1"}
    )
    assert skipped == {"human-maintainer", "coderabbitai[bot]", "drive-by"}


def test_normalise_and_bot_detection():
    assert cli._normalise_logins("@Bot-A, bot-b[bot]  bot-c") == {
        "bot-a",
        "bot-b[bot]",
        "bot-c",
    }
    assert cli._is_bot("coderabbitai[bot]")
    assert not cli._is_bot("os-autoinst-review")
