"""LinkedIn autopost: one retry on transient errors, clear error lines,
and no member URN in the (public) Actions log. HTTP is mocked."""

import httpx
import pytest

import x_automation.linkedin.autopost as autopost
from x_automation.linkedin.autopost import (
    is_safe_to_repost,
    is_transient,
    run_autopost,
)
from tests.test_linkedin_autopost import NOW, FakeClient, _generate, _item, _write_config


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(autopost, "_sleep", sleeps.append)
    return sleeps


def _fetch(url, _limit):
    if "fedramp" in url:
        return [_item(url, "f1", "FedRAMP 20x")]
    return []


def _run(tmp_path, client, generate, fetch=_fetch):
    feeds = tmp_path / "feeds.yaml"
    _write_config(feeds)
    return run_autopost(
        feeds_path=feeds,
        state_path=tmp_path / "state.json",
        client=client,
        now=NOW,
        fetch_items=fetch,
        generate_post=generate,
    )


def test_generation_timeout_is_retried_once(tmp_path, _no_sleep):
    calls = []

    def flaky(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ReadTimeout("The read operation timed out")
        return _generate(**kwargs)

    client = FakeClient()
    result = _run(tmp_path, client, flaky)
    assert result.posted == 1
    assert result.errors == 0
    assert len(calls) == 2
    assert _no_sleep == [autopost.RETRY_DELAY_SECONDS]


def test_second_failure_is_recorded_with_step_and_type(tmp_path, capsys):
    def always_times_out(**_kwargs):
        raise httpx.ReadTimeout("The read operation timed out")

    result = _run(tmp_path, FakeClient(), always_times_out)
    assert result.posted == 0
    assert result.errors == 1
    detail = result.error_details[0]
    assert detail.startswith("[generate] https://example.com/fedramp.xml::f1: ")
    assert "ReadTimeout: The read operation timed out" in detail
    assert "[error] [generate]" in capsys.readouterr().out


def test_non_transient_generation_error_is_not_retried(tmp_path):
    calls = []

    def bad(**_kwargs):
        calls.append(1)
        raise ValueError("Unknown grok_style 'x'")

    result = _run(tmp_path, FakeClient(), bad)
    assert result.errors == 1
    assert len(calls) == 1
    assert "[generate]" in result.error_details[0]
    assert "ValueError: Unknown grok_style 'x'" in result.error_details[0]


class _FlakyPublishClient(FakeClient):
    def __init__(self, first_error):
        super().__init__()
        self.first_error = first_error
        self.attempts = 0

    def create_post(self, commentary, image_urn=None, alt_text=None):
        self.attempts += 1
        if self.attempts == 1:
            raise self.first_error
        return super().create_post(commentary, image_urn=image_urn, alt_text=alt_text)


def test_rate_limited_publish_is_retried(tmp_path):
    client = _FlakyPublishClient(
        RuntimeError("LinkedIn POST https://api.linkedin.com/rest/posts failed (429): slow down")
    )
    result = _run(tmp_path, client, _generate)
    assert result.posted == 1
    assert client.attempts == 2


def test_publish_read_timeout_is_not_retried(tmp_path):
    # The post may already exist on LinkedIn; a retry could double-post.
    client = _FlakyPublishClient(httpx.ReadTimeout("timed out"))
    result = _run(tmp_path, client, _generate)
    assert result.posted == 0
    assert result.errors == 1
    assert client.attempts == 1
    assert result.error_details[0].startswith("[publish] ")


def test_feed_timeout_is_retried(tmp_path):
    calls = []

    def flaky_fetch(url, limit):
        if "fedramp" in url:
            calls.append(1)
            if len(calls) == 1:
                raise httpx.ConnectTimeout("connect timed out")
        return _fetch(url, limit)

    result = _run(tmp_path, FakeClient(), _generate, fetch=flaky_fetch)
    assert result.feed_errors == 0
    assert result.posted == 1


def test_member_urn_is_not_printed(tmp_path, capsys):
    _run(tmp_path, FakeClient(), _generate)
    out = capsys.readouterr().out
    assert "Publishing as Test Member" in out
    assert "urn:li:person" not in out
    assert "abc" not in out


@pytest.mark.parametrize(
    ("exc", "transient", "repost"),
    [
        (httpx.ReadTimeout("t"), True, False),
        (httpx.ConnectError("c"), True, True),
        (RuntimeError("xAI chat completions failed (HTTP 503): busy"), True, False),
        (RuntimeError("xAI chat completions failed (HTTP 429)"), True, False),
        (RuntimeError("xAI chat completions failed (HTTP 400): bad"), False, False),
        (RuntimeError("LinkedIn POST u failed (429): x"), True, True),
        (RuntimeError("LinkedIn POST u failed (500): x"), True, False),
        (ValueError("nope"), False, False),
    ],
)
def test_error_classification(exc, transient, repost):
    assert is_transient(exc) is transient
    assert is_safe_to_repost(exc) is repost
