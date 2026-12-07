"""URL -> gallery identity, for routers that must not import plugin internals."""


def artist_key_for_url(url: str) -> str | None:
    """The library artist key (``Gallery.artist_id``) of the account ``url`` names.

    It is ``{source}:{account}``, except that a Pixiv author is keyed by its
    numeric id (``pixiv:{id}``) while its account is ``user:{id}``.
    """
    from plugins.builtin.pixiv.source import PixivSourcePlugin

    pixiv_user = PixivSourcePlugin.user_match(url)
    if pixiv_user:
        return f"pixiv:{pixiv_user.group(1)}"
    key = account_gallery_key(url)
    return f"{key[0]}:{key[1]}" if key is not None else None


def account_gallery_key(url: str) -> tuple[str, str] | None:
    """``(source, source_id)`` of the account gallery ``url`` points at.

    Only account URLs name a gallery on their own (the gallery *is* the
    account). A work, search or tag URL has no stable gallery of its own, and
    an unparseable URL has none at all; both return ``None``. Mirrors the key
    the importer upserts on, so ``weibo.cn`` and ``weibo.com`` spellings of the
    same account resolve to the same gallery.

    A Pixiv author URL is handled by the native Pixiv plugin, not gallery-dl
    (ADR 0016), and its collection gallery is keyed ``user:{id}``.
    """
    from plugins.builtin.pixiv.source import PixivSourcePlugin, pixiv_account_source_id

    pixiv_user = PixivSourcePlugin.user_match(url)
    if pixiv_user:
        return "pixiv", pixiv_account_source_id(pixiv_user.group(1))

    from plugins.builtin.gallery_dl._identity import resolve_url_identity

    try:
        identity = resolve_url_identity(url)
    except Exception:
        return None
    if identity is None or not identity.is_account:
        return None
    return identity.source, identity.source_id
