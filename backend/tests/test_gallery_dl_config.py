"""Tests for gallery-dl config generation and fragment detection."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from plugins.builtin.gallery_dl._config_fragments import _is_fragment


@pytest.fixture(autouse=True)
def mock_site_config_service():
    """Prevent _build_gallery_dl_config from querying the real DB or Redis."""
    from tests.helpers import make_mock_site_config_svc

    svc = make_mock_site_config_svc()
    mock_pipeline = MagicMock()
    mock_pipeline.get = MagicMock()
    mock_pipeline.execute = AsyncMock(return_value=[])
    mock_redis = MagicMock()
    mock_redis.pipeline = MagicMock(return_value=mock_pipeline)
    mock_redis.get = AsyncMock(return_value=None)
    with (
        patch("core.site_config.site_config_service", svc),
        patch("core.redis_client.get_redis", return_value=mock_redis),
    ):
        yield svc


# ── _is_fragment tests ──


def test_is_fragment_rejects_legacy_cookie_dict():
    """Legacy EH cookies: {"ipb_member_id": "1"} -> no fragment keys -> False."""
    assert _is_fragment('{"ipb_member_id": "1", "ipb_pass_hash": "x"}') is False


def test_is_fragment_rejects_plain_string():
    assert _is_fragment("plain_token") is False


def test_is_fragment_rejects_generic_cookie_dict():
    """Existing generic cookies like {"session": "abc"} -> no fragment keys -> False."""
    assert _is_fragment('{"session": "abc"}') is False


def test_is_fragment_accepts_cookies_fragment():
    assert _is_fragment('{"cookies": {"auth_token": "abc"}}') is True


def test_is_fragment_accepts_username_fragment():
    assert _is_fragment('{"username": "user1", "password": "pass1"}') is True


def test_is_fragment_accepts_refresh_token_fragment():
    assert _is_fragment('{"refresh-token": "token123"}') is True


def test_is_fragment_accepts_api_key_fragment():
    assert _is_fragment('{"api-key": "key123"}') is True


def test_is_fragment_rejects_empty_string():
    assert _is_fragment("") is False


def test_is_fragment_rejects_none():
    assert _is_fragment(None) is False


# ── _build_gallery_dl_config tests ──


@pytest.fixture
def mock_config_path(tmp_path):
    """Mock settings.gallery_dl_config to a temp file."""
    config_file = tmp_path / "gallery-dl.json"
    with patch("plugins.builtin.gallery_dl._config.settings") as mock_settings:
        mock_settings.data_gallery_path = "/data/download_temp"
        mock_settings.gallery_dl_config = str(config_file)
        mock_settings.gdl_archive_dsn = "postgresql://test:test@localhost:5432/test"
        yield config_file


@pytest.mark.asyncio
async def test_legacy_cookie_format(mock_config_path):
    """EH cookies in legacy format should be injected as-is."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    credentials = {"ehentai": '{"ipb_member_id": "1", "ipb_pass_hash": "x"}'}
    await _build_gallery_dl_config(credentials)

    config = json.loads(mock_config_path.read_text())
    assert config["extractor"]["exhentai"]["cookies"] == {"ipb_member_id": "1", "ipb_pass_hash": "x"}
    assert config["extractor"]["e-hentai"]["cookies"] == {"ipb_member_id": "1", "ipb_pass_hash": "x"}
    # The source id is not a gallery-dl category; nothing reads a section by that name.
    assert "ehentai" not in config["extractor"]


@pytest.mark.asyncio
async def test_legacy_refresh_token(mock_config_path):
    """Pixiv refresh token in legacy format."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    credentials = {"pixiv": "my_token"}
    await _build_gallery_dl_config(credentials)

    config = json.loads(mock_config_path.read_text())
    assert config["extractor"]["pixiv"]["refresh-token"] == "my_token"


@pytest.mark.asyncio
async def test_new_fragment_cookies(mock_config_path):
    """New fragment format with cookies."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    credentials = {"twitter": '{"cookies": {"auth_token": "abc", "ct0": "xyz"}}'}
    await _build_gallery_dl_config(credentials)

    config = json.loads(mock_config_path.read_text())
    assert config["extractor"]["twitter"]["cookies"] == {"auth_token": "abc", "ct0": "xyz"}


@pytest.mark.asyncio
async def test_new_fragment_username_password(mock_config_path):
    """New fragment format with username/password."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    credentials = {"danbooru": '{"username": "user1", "password": "pass1"}'}
    await _build_gallery_dl_config(credentials)

    config = json.loads(mock_config_path.read_text())
    assert config["extractor"]["danbooru"]["username"] == "user1"
    assert config["extractor"]["danbooru"]["password"] == "pass1"


@pytest.mark.asyncio
async def test_fragment_propagates_to_extra_extractors(mock_config_path):
    """Fragment cookies should propagate to extra_extractors (e.g., exhentai, e-hentai)."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    credentials = {"ehentai": '{"cookies": {"ipb": "1"}}'}
    await _build_gallery_dl_config(credentials)

    config = json.loads(mock_config_path.read_text())
    assert config["extractor"]["exhentai"]["cookies"] == {"ipb": "1"}
    assert config["extractor"]["e-hentai"]["cookies"] == {"ipb": "1"}


@pytest.mark.asyncio
async def test_empty_value_skipped(mock_config_path):
    """Empty credential values should be skipped."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    credentials = {"twitter": ""}
    await _build_gallery_dl_config(credentials)

    config = json.loads(mock_config_path.read_text())
    assert "twitter" not in config["extractor"]


# ── v3.0 config tests ──


@pytest.mark.asyncio
async def test_v3_config_has_pg_archive(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    assert "archive" in config["extractor"]
    assert config["extractor"]["archive"].startswith("postgresql://")
    assert config["extractor"]["archive-table"] == "{category}"


@pytest.mark.asyncio
async def test_v3_config_has_native_rate_limiting(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    assert "sleep-429" in config["extractor"]
    assert "sleep-retries" in config["extractor"]


@pytest.mark.asyncio
async def test_v3_sleep_429_uses_exponential_backoff_not_fixed(mock_config_path):
    """Regression: fixed sleep-429=60 / sleep-retries=10 re-hit rate-limited
    sites at a constant interval. Use gallery-dl's exp duration syntax
    (exp:BASE:START:MAX=VALUE -> min(START + VALUE*BASE^(n-1), MAX)).
    """
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    assert config["extractor"]["sleep-429"] == "exp:2:0:300=30"
    assert config["extractor"]["sleep-retries"] == "exp:2:0:120=5"


@pytest.mark.asyncio
async def test_v3_eh_has_conservative_backoff_override(mock_config_path):
    """EH 429s are ban-adjacent — back off harder than the global default.
    gallery-dl runs both EH domains under the 'exhentai' category.
    """
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    for cat in ("exhentai", "e-hentai"):
        assert config["extractor"][cat]["sleep-429"] == "exp:2:0:600=60"
        assert config["extractor"][cat]["sleep-retries"] == "exp:2:0:300=10"


@pytest.mark.asyncio
async def test_eh_site_settings_reach_the_category_gallery_dl_reads(mock_config_path, mock_site_config_service):
    """EH request pacing and proxy went to an "ehentai" section, which gallery-dl never reads."""
    from core.site_config import DownloadParams
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    mock_site_config_service.get_all_download_params.return_value = {
        "ehentai": DownloadParams(sleep_request=(2.0, 4.0), proxy_url="http://proxy:3128"),
    }
    await _build_gallery_dl_config({"ehentai": '{"ipb_member_id": "1"}'})
    config = json.loads(mock_config_path.read_text())

    eh = config["extractor"]["exhentai"]
    assert eh["sleep-request"] == [2.0, 4.0]
    assert eh["proxy"] == "http://proxy:3128"
    # Merged into the backoff and cookies set for the same category, not replacing them.
    assert eh["sleep-429"] == "exp:2:0:600=60"
    assert eh["cookies"] == {"ipb_member_id": "1"}
    assert "ehentai" not in config["extractor"]


@pytest.mark.asyncio
async def test_v3_config_has_file_unique(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    assert config["extractor"]["file-unique"] is True


@pytest.mark.asyncio
async def test_subscription_archive_is_written_per_file_not_buffered_in_memory(mock_config_path):
    """Memory mode only flushes on an error-free exit, so one failed file or a
    killed process would drop every archive entry of the run."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({}, job_context="subscription")
    config = json.loads(mock_config_path.read_text())
    assert "archive-mode" not in config["extractor"]
    assert config["extractor"]["archive"].startswith("postgresql://")


@pytest.mark.asyncio
async def test_v3_manual_no_archive_mode_memory(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    assert "archive-mode" not in config["extractor"]


@pytest.mark.asyncio
async def test_v3_config_has_postprocessors(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    pp_names = [pp["name"] for pp in config["extractor"]["postprocessors"]]
    assert "hash" in pp_names
    assert "mtime" in pp_names


@pytest.mark.asyncio
async def test_v3_metadata_pp_with_include_filter(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    meta_pps = [pp for pp in config["extractor"]["postprocessors"] if pp["name"] == "metadata"]
    assert len(meta_pps) == 1
    assert "include" in meta_pps[0]
    assert "title" in meta_pps[0]["include"]
    assert "tags" in meta_pps[0]["include"]


@pytest.mark.asyncio
async def test_v3_config_has_content_integrity(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    assert config["extractor"]["filesize-min"] == "1k"
    assert config["downloader"]["adjust-extensions"] is True


@pytest.mark.asyncio
async def test_v3_subscription_context_has_abort_and_date(mock_config_path):
    from datetime import UTC, datetime

    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    last = datetime(2026, 3, 15, 8, 0, 0, tzinfo=UTC)
    await _build_gallery_dl_config({}, job_context="subscription", last_completed_at=last)
    config = json.loads(mock_config_path.read_text())
    assert config["extractor"]["skip"] == "abort:10"
    # date-after should be 1 day before last_completed_at (buffer for timezone edge cases)
    assert config["extractor"]["date-after"] == "2026-03-14T08:00:00"


@pytest.mark.asyncio
async def test_v3_manual_context_no_abort(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    assert "skip" not in config["extractor"]


@pytest.mark.asyncio
async def test_v3_pixiv_has_ugoira_pp(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({"pixiv": "token123"})
    config = json.loads(mock_config_path.read_text())
    pp_names = [pp["name"] for pp in config["extractor"]["postprocessors"]]
    assert "ugoira" in pp_names


@pytest.mark.asyncio
async def test_v3_non_pixiv_no_ugoira(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({"ehentai": '{"ipb_member_id": "1", "ipb_pass_hash": "x"}'})
    config = json.loads(mock_config_path.read_text())
    pp_names = [pp["name"] for pp in config["extractor"]["postprocessors"]]
    assert "ugoira" not in pp_names


@pytest.mark.asyncio
async def test_v3_archive_format_not_overridden(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    assert "archive-format" not in config["extractor"]
    assert config["extractor"]["archive-table"] == "{category}"


@pytest.mark.asyncio
async def test_v3_cookie_update_is_writeback_path_not_true(mock_config_path):
    """cookies-update must be the file path the worker's cookie writeback reads.

    Regression: config wrote cookies-update=True, which gallery-dl treats as
    "rewrite the input cookies file" — a no-op when cookies are passed inline
    as a dict. Meanwhile _writeback_cookies() waited for
    /tmp/gdl-cookies-{job}-{src}.txt that nothing wrote, so refreshed session
    cookies were never persisted back to the DB.
    """
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    path = await _build_gallery_dl_config(
        {"ehentai": '{"ipb_member_id": "1", "ipb_pass_hash": "x"}'}, config_id="job-123"
    )
    config = json.loads(path.read_text())
    expected = "/tmp/gdl-cookies-job-123-ehentai.txt"
    # EH downloads run under the exhentai category ('e-hentai' kept in sync).
    assert config["extractor"]["exhentai"]["cookies-update"] == expected
    assert config["extractor"]["e-hentai"]["cookies-update"] == expected


@pytest.mark.asyncio
async def test_v3_cookie_update_fragment_format_gets_path(mock_config_path):
    """Fragment-format cookie credentials get the same writeback path."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    path = await _build_gallery_dl_config({"twitter": '{"cookies": {"auth_token": "abc"}}'}, config_id="job-456")
    config = json.loads(path.read_text())
    assert config["extractor"]["twitter"]["cookies-update"] == "/tmp/gdl-cookies-job-456-twitter.txt"


@pytest.mark.asyncio
async def test_v3_cookie_update_omitted_without_config_id(mock_config_path):
    """Without a job-scoped config_id there is no writeback reader — omit the option."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({"ehentai": '{"ipb_member_id": "1", "ipb_pass_hash": "x"}'})
    config = json.loads(mock_config_path.read_text())
    assert "cookies-update" not in config["extractor"]["exhentai"]
    assert "cookies-update" not in config["extractor"]["e-hentai"]


@pytest.mark.asyncio
async def test_v3_rate_limit_of_other_site_does_not_leak_into_job(mock_config_path, mock_site_config_service):
    """Regression: any site's rate_limit was written into the global
    downloader.rate (last-wins over GDL_SITES order), so e.g. a pixiv
    bandwidth cap silently throttled ehentai downloads too.
    """
    from core.site_config import DownloadParams
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    mock_site_config_service.get_all_download_params.return_value = {
        "pixiv": DownloadParams(rate_limit="500k"),
    }
    await _build_gallery_dl_config({}, target_source_id="ehentai")
    config = json.loads(mock_config_path.read_text())
    assert "rate" not in config.get("downloader", {})


@pytest.mark.asyncio
async def test_v3_rate_limit_applies_when_site_is_target(mock_config_path, mock_site_config_service):
    from core.site_config import DownloadParams
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    mock_site_config_service.get_all_download_params.return_value = {
        "pixiv": DownloadParams(rate_limit="500k"),
    }
    await _build_gallery_dl_config({}, target_source_id="pixiv")
    config = json.loads(mock_config_path.read_text())
    assert config["downloader"]["rate"] == "500k"


@pytest.mark.asyncio
async def test_v3_no_rate_limit_without_target_site(mock_config_path, mock_site_config_service):
    """Without a resolved target site no bandwidth cap should be applied."""
    from core.site_config import DownloadParams
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    mock_site_config_service.get_all_download_params.return_value = {
        "pixiv": DownloadParams(rate_limit="500k"),
    }
    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    assert "rate" not in config.get("downloader", {})


@pytest.mark.asyncio
async def test_v3_cookie_update_path_matches_worker_writeback_path(mock_config_path):
    """The config-side path helper and the worker reader must agree on the path."""
    from plugins.builtin.gallery_dl._sites import cookie_writeback_path

    assert str(cookie_writeback_path("j1", "ehentai")) == "/tmp/gdl-cookies-j1-ehentai.txt"


@pytest.mark.asyncio
async def test_v3_full_config_integration(mock_config_path):
    """Verify complete v3.0 config output with all features enabled."""
    from datetime import UTC, datetime

    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    last = datetime(2026, 3, 15, 8, 0, 0, tzinfo=UTC)
    credentials = {
        "ehentai": '{"cookies": {"ipb_member_id": "1"}}',
        "pixiv": "refresh_token_123",
    }
    config_path = await _build_gallery_dl_config(
        credentials,
        config_id="test-job-123",
        job_context="subscription",
        last_completed_at=last,
    )

    config = json.loads(config_path.read_text())

    # N1: PostgreSQL archive (CASCADE tables, no format override)
    assert config["extractor"]["archive"].startswith("postgresql://")
    assert config["extractor"]["archive-table"] == "{category}"
    assert "archive-format" not in config["extractor"]

    # Subscription archive entries are written per file (no memory buffering)
    assert "archive-mode" not in config["extractor"]

    # N10b: file-unique
    assert config["extractor"]["file-unique"] is True

    # N2: subscription optimization
    assert config["extractor"]["skip"] == "abort:10"
    assert "date-after" in config["extractor"]

    # N3: native rate limiting
    assert "sleep-429" in config["extractor"]
    assert "sleep-retries" in config["extractor"]

    # N4: content integrity
    assert config["extractor"]["filesize-min"] == "1k"
    assert config["downloader"]["adjust-extensions"] is True

    # N5: postprocessors
    pp_names = [pp["name"] for pp in config["extractor"]["postprocessors"]]
    assert "hash" in pp_names
    assert "mtime" in pp_names

    # N10d: metadata PP with include filter (replaces --write-metadata)
    assert "metadata" in pp_names
    meta_pp = next(pp for pp in config["extractor"]["postprocessors"] if pp["name"] == "metadata")
    assert "include" in meta_pp
    assert "title" in meta_pp["include"]
    assert "tags" in meta_pp["include"]

    # N6: ugoira (pixiv present in credentials)
    assert "ugoira" in pp_names

    # N8: cookies-update for EH (cookie-based auth) — job-scoped writeback path
    assert config["extractor"]["exhentai"].get("cookies-update") == "/tmp/gdl-cookies-test-job-123-ehentai.txt"

    # Credentials merged correctly
    assert config["extractor"]["exhentai"]["cookies"] == {"ipb_member_id": "1"}
    assert config["extractor"]["pixiv"]["refresh-token"] == "refresh_token_123"


@pytest.mark.asyncio
async def test_postprocessors_live_under_extractor_so_cli_print_cannot_replace_them(mock_config_path):
    """gallery-dl's --Print does config.set((), "postprocessors", [...]), replacing a
    root-level list wholesale. Only extractor-level entries survive (and run first)."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())

    assert "postprocessors" not in config
    names = [pp["name"] for pp in config["extractor"]["postprocessors"]]
    assert names[:3] == ["hash", "mtime", "metadata"]


@pytest.mark.asyncio
async def test_hash_postprocessor_requests_sha256_with_the_option_gallery_dl_reads(mock_config_path):
    """HashPP reads "hashes"/"mode"; the old "algorithm" key was ignored (md5+sha1)."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    hash_pp = config["extractor"]["postprocessors"][0]
    assert hash_pp == {"name": "hash", "hashes": "sha256"}


@pytest.mark.asyncio
async def test_metadata_include_keeps_the_fields_artist_extraction_reads(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())
    include = next(pp for pp in config["extractor"]["postprocessors"] if pp["name"] == "metadata")["include"]
    assert {"author", "username", "user_id", "user", "content"} <= set(include)


# ── archive rows record their job ──


@pytest.mark.asyncio
async def test_archive_dsn_without_job_id_would_leave_rows_ownerless(mock_config_path, tmp_path):
    """Each job's archive connection carries its id; the column default reads it."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    job_id = "0199e0a1-7c3e-7b1a-9d2f-3c5b8a4e6f70"
    path = await _build_gallery_dl_config({}, config_id=job_id)
    archive = json.loads(path.read_text())["extractor"]["archive"]

    assert archive == (f"postgresql://test:test@localhost:5432/test?options=-c%20jyzrox.archive_job_id%3D{job_id}")


def test_archive_dsn_keeps_existing_query_parameters_and_options():
    from plugins.builtin.gallery_dl._archive import archive_dsn_for_job

    job_id = "0199e0a1-7c3e-7b1a-9d2f-3c5b8a4e6f70"
    dsn = archive_dsn_for_job("postgresql://u:p%40ss@db:5432/jyzrox?sslmode=require&options=-c%20a.b%3D1", job_id)

    assert dsn == (
        "postgresql://u:p%40ss@db:5432/jyzrox?sslmode=require"
        f"&options=-c%20a.b%3D1%20-c%20jyzrox.archive_job_id%3D{job_id}"
    )


@pytest.mark.parametrize("job_id", [None, "", "local_test", "1; DROP TABLE twitter"])
def test_archive_dsn_is_unchanged_when_job_id_is_not_a_uuid(job_id):
    """A value the uuid cast rejects would fail every archive insert of the run."""
    from plugins.builtin.gallery_dl._archive import archive_dsn_for_job

    dsn = "postgresql://test:test@localhost:5432/test"
    assert archive_dsn_for_job(dsn, job_id) == dsn


# ── Unregistered gallery-dl categories ──
#
# Regression: a credential saved for a category that is not in GDL_SITES
# resolved through get_site_config() to _DEFAULT_CONFIG and was written under
# config["extractor"]["gallery_dl"], a section gallery-dl never reads. The
# cookies never reached the site, every such category shared (and overwrote)
# that one section, and the cookies-update export landed there too, so the
# worker's _writeback_cookies() never received refreshed cookies.


@pytest.mark.asyncio
async def test_unregistered_category_cookies_are_keyed_by_the_raw_category_not_gallery_dl(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    path = await _build_gallery_dl_config({"newsite": '{"sessionid": "abc"}'}, config_id="job-789")
    config = json.loads(path.read_text())

    assert config["extractor"]["newsite"]["cookies"] == {"sessionid": "abc"}
    assert config["extractor"]["newsite"]["cookies-update"] == "/tmp/gdl-cookies-job-789-newsite.txt"
    assert "gallery_dl" not in config["extractor"]


@pytest.mark.asyncio
async def test_unregistered_category_login_fragment_is_keyed_by_the_raw_category_not_gallery_dl(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({"newsite": '{"username": "user1", "password": "pass1"}'})
    config = json.loads(mock_config_path.read_text())

    assert config["extractor"]["newsite"]["username"] == "user1"
    assert config["extractor"]["newsite"]["password"] == "pass1"
    assert "gallery_dl" not in config["extractor"]


@pytest.mark.asyncio
async def test_two_unregistered_categories_do_not_overwrite_each_others_credentials(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({"newsite": '{"sid": "a"}', "othersite": '{"sid": "b"}'})
    config = json.loads(mock_config_path.read_text())

    assert config["extractor"]["newsite"]["cookies"] == {"sid": "a"}
    assert config["extractor"]["othersite"]["cookies"] == {"sid": "b"}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("newsite", "newsite"),  # unregistered: its own gallery-dl category
        ("e-hentai", "e-hentai"),  # unregistered alias spelling stays raw
        ("ehentai", "exhentai"),  # both EH domains run as gallery-dl's "exhentai"
        ("exhentai", "exhentai"),  # _ALIASES
        ("pixiv", "pixiv"),
        ("sankaku", "sankakucomplex"),  # explicit extractor override
    ],
)
def test_gdl_extractor_name_returns_raw_category_only_when_unregistered(source, expected):
    from plugins.builtin.gallery_dl._sites import gdl_extractor_name

    assert gdl_extractor_name(source) == expected


# ── per-job media policy (options.media) ──

_MEDIA_KEYS = ("file-range", "file-filter", "videos")


@pytest.mark.asyncio
async def test_media_policy_max_files_sets_file_range(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config
    from services.download_policy import MediaPolicy

    await _build_gallery_dl_config({}, media=MediaPolicy(max_files=200))
    config = json.loads(mock_config_path.read_text())

    assert config["extractor"]["file-range"] == "1-200"
    # Videos stay included: no video filter or 'videos' switch may appear.
    assert "file-filter" not in config["extractor"]
    assert "videos" not in config["extractor"]


@pytest.mark.asyncio
async def test_media_policy_exclude_videos_sets_videos_false_and_filter(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config
    from services.download_policy import MediaPolicy

    await _build_gallery_dl_config({}, media=MediaPolicy(include_videos=False))
    config = json.loads(mock_config_path.read_text())

    assert config["extractor"]["videos"] is False
    assert config["extractor"]["file-filter"] == "extension not in ('mov', 'mp4', 'webm')"
    # No count cap requested: no file-range.
    assert "file-range" not in config["extractor"]


@pytest.mark.asyncio
async def test_media_policy_both_fields_set_range_and_video_filter(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config
    from services.download_policy import MediaPolicy

    await _build_gallery_dl_config({}, media=MediaPolicy(max_files=20, include_videos=False))
    config = json.loads(mock_config_path.read_text())

    assert config["extractor"]["file-range"] == "1-20"
    assert config["extractor"]["videos"] is False
    assert config["extractor"]["file-filter"] == "extension not in ('mov', 'mp4', 'webm')"


@pytest.mark.asyncio
async def test_no_media_policy_leaves_config_without_range_or_filter(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())

    for key in _MEDIA_KEYS:
        assert key not in config["extractor"]


@pytest.mark.asyncio
async def test_no_media_policy_config_is_identical_to_omitting_the_argument(mock_config_path):
    """A job without media must get the exact config it got before the feature."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    await _build_gallery_dl_config({})
    without_arg = mock_config_path.read_text()
    await _build_gallery_dl_config({}, media=None)

    assert mock_config_path.read_text() == without_arg


@pytest.mark.asyncio
async def test_media_policy_does_not_leak_into_next_jobs_config(mock_config_path):
    """Media keys live in one job's config; a later job without media must not inherit them."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config
    from services.download_policy import MediaPolicy

    await _build_gallery_dl_config({}, media=MediaPolicy(max_files=5, include_videos=False))
    await _build_gallery_dl_config({})
    config = json.loads(mock_config_path.read_text())

    for key in _MEDIA_KEYS:
        assert key not in config["extractor"]


@pytest.mark.asyncio
async def test_media_policy_applies_under_force_full_scan(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config
    from services.download_policy import MediaPolicy

    await _build_gallery_dl_config(
        {},
        job_context="subscription",
        force_full_scan=True,
        media=MediaPolicy(max_files=200, include_videos=False),
    )
    config = json.loads(mock_config_path.read_text())

    assert config["extractor"]["file-range"] == "1-200"
    assert config["extractor"]["videos"] is False
    assert config["extractor"]["file-filter"] == "extension not in ('mov', 'mp4', 'webm')"
    # The force path still drops the archive; media must not bring it back.
    assert "archive" not in config["extractor"]


@pytest.mark.asyncio
async def test_media_policy_applies_under_incremental_subscription(mock_config_path):
    from datetime import UTC, datetime

    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config
    from services.download_policy import MediaPolicy

    last = datetime(2026, 3, 15, 8, 0, 0, tzinfo=UTC)
    await _build_gallery_dl_config(
        {},
        job_context="subscription",
        last_completed_at=last,
        media=MediaPolicy(max_files=200, include_videos=False),
    )
    config = json.loads(mock_config_path.read_text())

    assert config["extractor"]["file-range"] == "1-200"
    assert config["extractor"]["videos"] is False
    assert config["extractor"]["file-filter"] == "extension not in ('mov', 'mp4', 'webm')"
    # Incremental boundary is preserved alongside the policy.
    assert config["extractor"]["skip"] == "abort:10"
    assert config["extractor"]["date-after"] == "2026-03-14T08:00:00"


@pytest.mark.asyncio
async def test_download_with_invalid_media_options_fails_without_running_gallery_dl(tmp_path):
    """A stored policy that no longer validates must fail the job, not download everything."""
    from plugins.builtin.gallery_dl.source import GalleryDlPlugin

    with (
        patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as spawn,
        patch(
            "plugins.builtin.gallery_dl.source._ensure_job_archive_table",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "plugins.builtin.gallery_dl.source._build_gallery_dl_config",
            new_callable=AsyncMock,
        ) as build_config,
    ):
        result = await GalleryDlPlugin().download(
            url="https://example.com/gallery/1",
            dest_dir=tmp_path,
            credentials={},
            options={"media": {"max_files": 0}},
        )

    assert result.status == "failed"
    assert result.error is not None and result.error.startswith("Invalid media options:")
    assert result.downloaded == 0
    spawn.assert_not_called()
    build_config.assert_not_called()


@pytest.mark.asyncio
async def test_download_passes_valid_media_policy_to_config_builder(tmp_path):
    """The call site must parse options.media and hand the policy to the config builder."""
    from pathlib import Path

    from plugins.builtin.gallery_dl.source import GalleryDlPlugin
    from services.download_policy import MediaPolicy

    class _StopHere(Exception):
        pass

    with (
        patch(
            "plugins.builtin.gallery_dl.source._ensure_job_archive_table",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "plugins.builtin.gallery_dl.source._build_gallery_dl_config",
            new_callable=AsyncMock,
            side_effect=_StopHere,
        ) as build_config,
        patch("pathlib.Path.mkdir"),
    ):
        with pytest.raises(_StopHere):
            await GalleryDlPlugin().download(
                url="https://example.com/gallery/1",
                dest_dir=Path(tmp_path),
                credentials={},
                options={"media": {"max_files": 20, "include_videos": False}},
            )

    assert build_config.call_args.kwargs["media"] == MediaPolicy(max_files=20, include_videos=False)


# ── Egress persona network identity (ADR 0022) ──


@pytest.mark.asyncio
async def test_persona_config_routes_whole_job_through_persona_proxy_and_identity(
    mock_config_path, mock_site_config_service
):
    from core.site_config import DownloadParams
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    # A per-site proxy/browser from site config must not survive in a persona job.
    mock_site_config_service.get_all_download_params.return_value = {
        "twitter": DownloadParams(proxy_url="http://site-proxy:1", browser_profile="chrome")
    }
    path = await _build_gallery_dl_config(
        {"twitter": '{"auth_token": "b"}'},
        config_id="job-1",
        target_source_id="twitter",
        persona={"proxy_url": "http://egress-12:8888", "user_agent": None, "browser_profile": "firefox"},
    )
    config = json.loads(path.read_text())

    assert config["extractor"]["proxy"] == "http://egress-12:8888"
    assert config["extractor"]["browser"] == "firefox"
    assert "user-agent" not in config["extractor"]
    assert config["downloader"]["proxy"] == "http://egress-12:8888"
    for name, entry in config["extractor"].items():
        if isinstance(entry, dict):
            assert not {"proxy", "browser", "user-agent"} & entry.keys(), name


@pytest.mark.asyncio
async def test_persona_overrides_proxy_and_user_agent_from_credential_fragment(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    fragment = '{"cookies": {"auth_token": "b"}, "user-agent": "FragmentUA", "proxy": "http://frag:1"}'
    path = await _build_gallery_dl_config(
        {"twitter": fragment},
        config_id="job-3",
        target_source_id="twitter",
        persona={"proxy_url": "http://egress-13:8888", "user_agent": None, "browser_profile": "chrome"},
    )
    config = json.loads(path.read_text())

    assert config["extractor"]["twitter"]["cookies"] == {"auth_token": "b"}
    assert "user-agent" not in config["extractor"]["twitter"]
    assert "proxy" not in config["extractor"]["twitter"]
    assert config["extractor"]["proxy"] == "http://egress-13:8888"


@pytest.mark.asyncio
async def test_persona_with_user_agent_sets_root_user_agent_only(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    ua = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
    path = await _build_gallery_dl_config(
        {},
        config_id="job-2",
        target_source_id="danbooru",
        persona={"proxy_url": None, "user_agent": ua, "browser_profile": None},
    )
    config = json.loads(path.read_text())

    assert config["extractor"]["user-agent"] == ua
    assert "proxy" not in config["extractor"]
    assert "proxy" not in config["downloader"]


@pytest.mark.asyncio
async def test_config_without_persona_is_unchanged(mock_config_path):
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    a = json.loads((await _build_gallery_dl_config({}, config_id="j", target_source_id="twitter")).read_text())
    b = json.loads(
        (await _build_gallery_dl_config({}, config_id="j", target_source_id="twitter", persona=None)).read_text()
    )
    assert a == b
    assert "proxy" not in a["extractor"] and "proxy" not in a["downloader"]


def test_sync_diagnostic_reports_throttle_signals_sorted():
    from plugins.builtin.gallery_dl._process_state import _DownloadState, _sync_diagnostic

    state = _DownloadState()
    state.throttle_signals.update({"http_429", "http_403"})
    ctx: dict = {}
    _sync_diagnostic(state, ctx)
    assert ctx["throttle_signals"] == ["http_403", "http_429"]


@pytest.mark.asyncio
async def test_fanbox_linked_session_never_reaches_gallery_dl_config(mock_config_path):
    """The linked Fanbox session blob carries a private key and is not a cookie jar:
    a gallery-dl fanbox fallback must not receive it as extractor cookies."""
    from plugins.builtin.gallery_dl._config import _build_gallery_dl_config

    blob = json.dumps(
        {
            "sessid": "authed-sessid",
            "key_pem": "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n",
            "minted_at": 1,
        }
    )
    await _build_gallery_dl_config({"fanbox": blob})

    raw = mock_config_path.read_text()
    assert "key_pem" not in raw
    assert "PRIVATE KEY" not in raw
    assert "authed-sessid" not in raw
    fanbox = json.loads(raw).get("extractor", {}).get("fanbox", {})
    assert "cookies" not in fanbox
    assert "cookies-update" not in fanbox
