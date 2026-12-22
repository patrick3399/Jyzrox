"""
Native E-Hentai gallery downloader.

Replaces gallery-dl for EH sources. Uses EhClient's showpage API
for fast image URL resolution + parallel downloads (default 3 concurrent).
Reuses Redis cache from browsing proxy for instant cache hits.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Collection
from pathlib import Path

from core.config import settings
from core.redis_client import get_download_delay, get_redis
from services import cache
from services.eh_client import EhClient, Image509Error, _detect_media_type

logger = logging.getLogger(__name__)


async def download_eh_gallery(
    gid: int,
    token: str,
    cookies: dict,
    use_ex: bool,
    output_dir: Path,
    concurrency: int = 3,
    on_progress: Callable[[int, int], Awaitable[None]] | None = None,
    cancel_key: str | None = None,
    cancel_check: Callable[[], Awaitable[bool]] | None = None,
    pause_check: Callable[[], Awaitable[bool]] | None = None,
    on_file: Callable[[Path], Awaitable[None]] | None = None,
    skip_pages: Collection[int] | None = None,
) -> dict:
    """Download all images of an EH gallery using native EhClient.

    Args:
        gid: Gallery ID
        token: Gallery token (from URL)
        cookies: EH cookies dict
        use_ex: Whether to use ExHentai
        output_dir: Directory to save images
        concurrency: Number of parallel image downloads
        on_progress: Async callback(downloaded_count, total_pages)
        cancel_key: Redis key to check for cancellation (direct / legacy callers)
        cancel_check: Async callable that returns True when the download should
            be cancelled (plugin path; takes precedence over cancel_key)
        skip_pages: Page numbers already held in the database. These are not
            fetched and no file is written for them, but they still count toward
            `downloaded` because the gallery does hold that page — so a repair
            that recovers every gap still reports a complete download.

            This is what makes repairing a partial gallery incremental. The
            filesystem resume check below cannot help there: progressive import
            moves each file into CAS and finalize clears the staging dir, so a
            repair run always starts against an empty directory.

            Safe for E-Hentai specifically because a posted gallery is immutable
            — a revision is published under a new gid/token — so page N always
            holds the same image and never needs re-fetching.

    Returns:
        {"status": "done"|"partial"|"cancelled"|"failed", "downloaded": int,
         "fetched": int, "total": int, "failed_pages": list}

        `downloaded` counts pages the gallery holds once the run ends, including
        skipped ones. `fetched` counts only the pages this run actually obtained
        — the number to consult when asking whether the run made any progress.
    """
    skip_set = frozenset(skip_pages or ())
    output_dir.mkdir(parents=True, exist_ok=True)

    async with EhClient(cookies, use_ex=use_ex) as client:
        # 1. Fetch metadata (check cache first)
        meta = await cache.get_gallery_cache(gid)
        if not meta:
            meta = await client.get_gallery_metadata(gid, token)
            await cache.set_gallery_cache(gid, meta)

        total_pages = meta.get("pages", 0)
        if total_pages == 0:
            return {
                "status": "failed",
                "downloaded": 0,
                "fetched": 0,
                "total": 0,
                "failed_pages": [],
                "error": "Gallery has 0 pages",
            }

        # 2. Fetch pTokens (check cache first)
        cached_tokens = await cache.get_imagelist_cache(gid)
        if cached_tokens and len(cached_tokens) >= total_pages:
            # Cache stores {str(page_num): ptoken}
            token_map = {int(k): v for k, v in cached_tokens.items()}
        else:
            token_map, _ = await client.get_image_tokens(gid, token, total_pages)
            # Cache for future use
            await cache.set_imagelist_cache(gid, {str(k): v for k, v in token_map.items()})

        if not token_map:
            return {
                "status": "failed",
                "downloaded": 0,
                "fetched": 0,
                "total": total_pages,
                "failed_pages": list(range(1, total_pages + 1)),
                "error": "Failed to fetch image tokens",
            }

        # 3. Get showkey from first image page (one-time per gallery)
        first_page = min(token_map.keys())
        first_ptoken = token_map[first_page]
        showkey, _ = await client.get_showkey(gid, first_page, first_ptoken)

        # 4. Parallel download with semaphore
        sem = asyncio.Semaphore(concurrency)
        downloaded = 0
        # Pages whose bytes this run actually put in front of the importer, as
        # opposed to pages it merely confirmed the gallery already holds. Only
        # this count answers "did the run make progress".
        fetched = 0
        failed_pages: list[int] = []
        lock = asyncio.Lock()

        async def _check_cancel() -> bool:
            # Prefer the injected cancel_check callable (plugin path); fall back
            # to the Redis cancel_key (direct / legacy callers).
            if cancel_check is not None:
                try:
                    return await cancel_check()
                except Exception:
                    return False
            if not cancel_key:
                return False
            try:
                val = await get_redis().get(cancel_key)
                return val is not None
            except Exception:
                return False

        async def _download_one(page_num: int, ptoken: str) -> None:
            nonlocal downloaded, fetched

            # The slot covers the cancel/pause checks too. Every page task starts at
            # once and those checks hit Redis, whose pool is unbounded and never
            # shrinks: checking first opened one connection per page and left the
            # worker out of file descriptors. It also let every page pass the pause
            # check up front, so a pause requested mid-run had no effect.
            async with sem:
                # Check cancellation before doing any work
                if await _check_cancel():
                    raise asyncio.CancelledError()

                # Already held in the DB — count it as present and fetch nothing.
                # No on_file: there is no file to import, and the Image row exists.
                if page_num in skip_set:
                    async with lock:
                        downloaded += 1
                        if on_progress:
                            await on_progress(downloaded, total_pages)
                    return

                # Check if file already exists (resume support)
                existing = list(output_dir.glob(f"{page_num:04d}.*"))
                if existing:
                    if on_file is not None:
                        await on_file(existing[0])
                    async with lock:
                        downloaded += 1
                        # A resumed file is handed to the importer, so it is progress.
                        fetched += 1
                        if on_progress:
                            await on_progress(downloaded, total_pages)
                    return

                # Soft-pause: let in-flight downloads finish, block new ones
                while pause_check is not None and await pause_check():
                    if await _check_cancel():
                        raise asyncio.CancelledError()
                    await asyncio.sleep(0.5)

                # Check again: a cancel also ends the pause above
                if await _check_cancel():
                    raise asyncio.CancelledError()

                # Try cache first (image may have been proxied during browsing)
                cached_bytes = await cache.get_proxied_image(gid, page_num)
                if cached_bytes:
                    media_type = _detect_media_type(cached_bytes)
                    ext_map = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}
                    ext = ext_map.get(media_type, "jpg")
                    filepath = output_dir / f"{page_num:04d}.{ext}"
                    filepath.write_bytes(cached_bytes)
                    if on_file:
                        await on_file(filepath)
                    logger.debug("[eh_download] page %d: from cache (%d bytes)", page_num, len(cached_bytes))
                else:
                    # Download via showpage API
                    try:
                        data, _media_type, ext = await client.download_image_with_retry(
                            showkey,
                            gid,
                            page_num,
                            ptoken,
                            max_retries=settings.eh_download_max_retries,
                        )
                    except Image509Error:
                        logger.error("[eh_download] 509 limit reached at page %d, stopping download", page_num)
                        raise  # Propagate so gather captures it and we can detect it below
                    filepath = output_dir / f"{page_num:04d}.{ext}"
                    filepath.write_bytes(data)
                    if on_file:
                        await on_file(filepath)
                    logger.debug("[eh_download] page %d: downloaded (%d bytes)", page_num, len(data))

                async with lock:
                    downloaded += 1
                    fetched += 1
                    if on_progress:
                        await on_progress(downloaded, total_pages)

                delay = await get_download_delay("ehentai", 0)
                if delay > 0:
                    await asyncio.sleep(delay)

        # Launch all download tasks
        tasks = [_download_one(page_num, token_map[page_num]) for page_num in sorted(token_map.keys())]

        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            return {
                "status": "cancelled",
                "downloaded": downloaded,
                "fetched": fetched,
                "total": total_pages,
                "failed_pages": [],
            }

        # Process results
        sorted_pages = sorted(token_map.keys())
        for i, result in enumerate(results):
            page_num = sorted_pages[i]
            if isinstance(result, asyncio.CancelledError):
                return {
                    "status": "cancelled",
                    "downloaded": downloaded,
                    "fetched": fetched,
                    "total": total_pages,
                    "failed_pages": [],
                }
            if isinstance(result, Image509Error):
                return {
                    "status": "failed",
                    "downloaded": downloaded,
                    "fetched": fetched,
                    "total": total_pages,
                    "failed_pages": [],
                    "error": "E-Hentai image viewing limit reached (509). Try again later or use a different IP.",
                }
            if isinstance(result, Exception):
                logger.error("[eh_download] page %d failed: %s", page_num, result)
                failed_pages.append(page_num)

        # 5. Write metadata.json (compatible with import_job source detection)
        # "category" = gallery-dl extractor name convention (used by importer)
        # "gallery_category" = E-Hentai gallery type (Doujinshi, Artist CG, etc.)
        # "gallery_id" = numeric gid (used by importer source_id_fields lookup)
        metadata_out = {
            "category": "ehentai",
            "gallery_category": meta.get("category", ""),
            "title": meta.get("title", ""),
            "title_jpn": meta.get("title_jpn", ""),
            "uploader": meta.get("uploader", ""),
            "posted": meta.get("posted_at", 0),
            "tags": meta.get("tags", []),
            "gallery_id": gid,
            "gid": gid,
            "token": token,
        }
        (output_dir / "metadata.json").write_text(json.dumps(metadata_out, ensure_ascii=False, indent=2))

        # Terminal status follows the actual per-page outcome: a run that lost
        # pages is never "done". Callers must not have to re-derive this from
        # failed_pages to avoid recording a lossy download as a success.
        #
        # An empty failed_pages is not sufficient evidence of completeness. The
        # tasks above iterate token_map, but the gallery's size comes from the
        # metadata: get_image_tokens accumulates the map by scraping detail pages
        # and never asserts it resolved them all, so a short parse drops pages
        # that are then never attempted and never recorded as failures. Requiring
        # downloaded to cover total_pages closes that gap; ">=" rather than "=="
        # because a stale image-list cache can carry more entries than the
        # gallery has, which is not a loss.
        page_list_error: str | None = None
        if not failed_pages and downloaded >= total_pages:
            status = "done"
        elif len(failed_pages) == total_pages:
            status = "failed"
        else:
            status = "partial"
            if not failed_pages:
                page_list_error = (
                    f"Source page list incomplete: resolved {downloaded}/{total_pages} pages, "
                    "the rest were never attempted"
                )
                logger.warning("[eh_download] gid=%d %s", gid, page_list_error)
        return {
            "status": status,
            "downloaded": downloaded,
            "fetched": fetched,
            "total": total_pages,
            "failed_pages": failed_pages,
            **({"error": page_list_error} if page_list_error else {}),
        }
