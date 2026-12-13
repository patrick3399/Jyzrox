# ruff: noqa: F811
"""Novel repo gap fixes (plan 2026-12-06): script folders, chapter titles,
illustration assets and read-only `.txt` reference material. Fictional names only."""

import os

import pytest

from services import novel_fs
from services.novel_fs import (
    NovelPathError,
    classify_path,
    count_work_files,
    keyword_scan,
    list_chapters,
    list_work_files,
    list_works,
    safe_asset_path,
    safe_repo_path,
)
from tests.test_novels_router import (  # noqa: F401  (fixtures)
    _run,
    admin_client,
    member_client,
    novel_repo,
    viewer_client,
)


def _w(root, rel, text="x"):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


# ── G1 ──────────────────────────────────────────────────────────────────────


def test_list_works_skips_folder_without_markdown(tmp_path):
    _w(tmp_path, "tools/run.py", "print(1)")
    _w(tmp_path, "作品A/01.md", "# 一")
    assert [w["name"] for w in list_works(tmp_path)] == ["作品A"]


def test_list_works_counts_folder_with_nested_markdown_only(tmp_path):
    _w(tmp_path, "作品C/Setting/設定-甲v1.md", "# 甲")
    _w(tmp_path, "作品D/.hidden/x.md", "# 隱")
    assert [w["name"] for w in list_works(tmp_path)] == ["作品C"]


# ── G2 ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("第3章：起點\n\n正文", "第3章：起點"),
        ("---\nsummary: s\n---\n\n\n第十二章:終點 \n正文", "第十二章:終點"),
        ("第1章\n正文", "第1章"),
        ("第一季：起點\n\n正文", "第一季：起點"),
        ("**第一季：起點**\n\n正文", None),
        ("### 第一章：起點\n\n正文", None),
        ("**第一章：起點**\n\n正文", None),
        ("# 第一章\n正文", None),
        ("正文先行\n第1章：後面", None),
        ("", None),
    ],
)
def test_list_chapters_title_only_for_plain_first_prose_line(tmp_path, text, expected):
    _w(tmp_path, "作品A/01.md", text)
    assert list_chapters(tmp_path, "作品A")[0]["title"] == expected


# ── G3 ──────────────────────────────────────────────────────────────────────


def test_safe_asset_path_accepts_image_inside_images_dir(tmp_path):
    _w(tmp_path, "作品A/images/p.PNG")
    assert safe_asset_path(tmp_path, "作品A/images/p.PNG") == (tmp_path / "作品A/images/p.PNG").resolve()


@pytest.mark.parametrize(
    "bad",
    [
        "作品A/images/../../secret.png",
        "作品A/images/../01.png",
        "作品A/Setting/p.png",
        "作品A/p.png",
        "images/p.png",
        "作品A/images/x.svg",
        "作品A/images/x.md",
        "/etc/passwd",
        "",
        "作品A/images/a\x00.png",
        "作品A/images/.hid/p.png",
    ],
)
def test_safe_asset_path_rejects_outside_images_or_non_image(tmp_path, bad):
    _w(tmp_path, "作品A/images/x.svg")
    _w(tmp_path, "作品A/images/x.md")
    with pytest.raises(NovelPathError):
        safe_asset_path(tmp_path, bad)


def test_safe_asset_path_rejects_symlink_out_of_images_dir(tmp_path):
    _w(tmp_path, "作品A/Setting/secret.png")
    (tmp_path / "作品A/images").mkdir(parents=True)
    os.symlink(tmp_path / "作品A/Setting/secret.png", tmp_path / "作品A/images/link.png")
    with pytest.raises(NovelPathError):
        safe_asset_path(tmp_path, "作品A/images/link.png")


async def test_asset_endpoint_serves_png_inside_images_dir(viewer_client, novel_repo):
    (novel_repo["work"] / "作品A" / "images").mkdir()
    (novel_repo["work"] / "作品A" / "images" / "p.png").write_bytes(b"\x89PNG\r\n\x1a\nxx")
    r = await viewer_client.get("/api/novels/asset", params={"path": "作品A/images/p.png"})
    assert r.status_code == 200
    assert r.content.startswith(b"\x89PNG")
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "private, max-age=3600"


@pytest.mark.parametrize(
    "bad",
    ["作品A/images/../../x.png", "作品A/第01章.md", "作品A/images/v.svg", "作品A/Old/p.png", "/etc/passwd"],
)
async def test_asset_endpoint_rejects_forbidden_path_with_400(viewer_client, novel_repo, bad):
    (novel_repo["work"] / "作品A" / "images").mkdir()
    (novel_repo["work"] / "作品A" / "images" / "v.svg").write_text("<svg/>")
    r = await viewer_client.get("/api/novels/asset", params={"path": bad})
    assert r.status_code == 400


async def test_asset_endpoint_missing_image_is_404(viewer_client, novel_repo):
    r = await viewer_client.get("/api/novels/asset", params={"path": "作品A/images/none.png"})
    assert r.status_code == 404


def test_asset_endpoint_requires_auth_and_novel_enabled_gate():
    from core.auth import require_auth
    from routers.novels import _require_novel_enabled, router

    route = next(r for r in router.routes if getattr(r, "path", "") == "/asset")
    assert require_auth in {d.call for d in route.dependant.dependencies}
    assert _require_novel_enabled in {d.dependency for d in router.dependencies}


# ── G4 ──────────────────────────────────────────────────────────────────────


def test_safe_repo_path_txt_only_when_read_suffixes_given(tmp_path):
    _w(tmp_path, "作品A/參考/t.txt")
    with pytest.raises(NovelPathError):
        safe_repo_path(tmp_path, "作品A/參考/t.txt")
    assert safe_repo_path(tmp_path, "作品A/參考/t.txt", suffixes=novel_fs.READ_SUFFIXES).name == "t.txt"


@pytest.mark.parametrize(
    ("rel", "expected"),
    [
        ("作品A/01.txt", "reference"),
        ("作品A/setting.txt", "reference"),
        ("作品A/Setting/設定-甲v1.txt", "reference"),
        ("作品A/草稿/a.txt", "draft"),
        ("作品A/番外/a.txt", "extra"),
        ("作品A/Old/a.txt", "scrap"),
        ("作品A/參考/a.txt", "reference"),
    ],
)
def test_classify_path_txt_never_main_or_setting(rel, expected):
    assert classify_path(rel) == expected


def test_txt_listed_counted_and_searched_but_not_a_chapter(tmp_path):
    _w(tmp_path, "作品A/01.md", "# 一")
    _w(tmp_path, "作品A/01.txt", "針")
    _w(tmp_path, "作品A/草稿/d.txt", "針草")
    assert [c["path"] for c in list_chapters(tmp_path, "作品A")] == ["作品A/01.md"]
    assert [f["path"] for f in list_work_files(tmp_path, "作品A", "draft")] == ["作品A/草稿/d.txt"]
    assert [f["path"] for f in list_work_files(tmp_path, "作品A", "reference")] == ["作品A/01.txt"]
    assert count_work_files(tmp_path, "作品A")["draft"] == 1
    hits = {(h["path"], h["category"]) for h in keyword_scan(tmp_path, "針")}
    assert hits == {("作品A/01.txt", "reference"), ("作品A/草稿/d.txt", "draft")}


async def test_read_file_txt_is_not_editable_and_has_no_acts(viewer_client, novel_repo):
    work = novel_repo["work"]
    _w(work, "作品A/參考/t.txt", "### 幕\n[[張三]]\n")
    _run(work, "add", ".")
    _run(work, "commit", "-m", "txt")
    r = await viewer_client.get("/api/novels/file", params={"path": "作品A/參考/t.txt"})
    assert r.status_code == 200
    body = r.json()
    assert body["editable"] is False
    assert body["acts"] == [] and body["backlinks"] == []
    assert "[[張三]]" in body["content"]
    md = await viewer_client.get("/api/novels/file", params={"path": "作品A/第01章.md"})
    assert md.json()["editable"] is True


async def test_history_and_diff_accept_txt(viewer_client, novel_repo):
    work = novel_repo["work"]
    _w(work, "作品A/參考/t.txt", "a")
    _run(work, "add", ".")
    _run(work, "commit", "-m", "txt")
    r = await viewer_client.get("/api/novels/file/history", params={"path": "作品A/參考/t.txt"})
    assert r.status_code == 200
    assert len(r.json()["commits"]) == 1


async def test_write_lint_fix_summary_revert_on_txt_are_400(member_client, novel_repo):
    work = novel_repo["work"]
    _w(work, "作品A/參考/t.txt", "a")
    _run(work, "add", ".")
    _run(work, "commit", "-m", "txt")
    p = "作品A/參考/t.txt"
    assert (
        await member_client.put("/api/novels/file", json={"path": p, "content": "z", "base_sha": "x"})
    ).status_code == 400
    assert (await member_client.get("/api/novels/file/lint", params={"path": p})).status_code == 400
    assert (await member_client.post("/api/novels/file/fix", json={"path": p, "base_sha": "x"})).status_code == 400
    assert (
        await member_client.put("/api/novels/file/summary", json={"path": p, "summary": "s", "base_sha": "x"})
    ).status_code == 400
    assert (
        await member_client.post("/api/novels/file/revert", json={"path": p, "rev": "HEAD", "base_sha": "x"})
    ).status_code == 400


async def test_files_endpoint_and_chapters_counts_include_txt(viewer_client, novel_repo):
    work = novel_repo["work"]
    _w(work, "作品A/草稿/d.txt", "針")
    _run(work, "add", ".")
    _run(work, "commit", "-m", "txt")
    r = await viewer_client.get("/api/novels/works/作品A/files", params={"category": "draft"})
    assert [f["path"] for f in r.json()["files"]] == ["作品A/草稿/d.txt"]
    ch = await viewer_client.get("/api/novels/works/作品A/chapters")
    assert ch.json()["categories"]["draft"] == 1
    assert ch.json()["chapters"][0]["title"] is None
    s = await viewer_client.get("/api/novels/search", params={"q": "針"})
    assert [h["path"] for h in s.json()["hits"]] == ["作品A/草稿/d.txt"]


def test_index_notes_ignore_txt_setting_material(tmp_path):
    _w(tmp_path, "作品A/Setting/設定-甲v1.txt", "# 甲")
    assert novel_fs.list_notes(tmp_path) == []
