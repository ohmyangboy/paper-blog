import datetime as dt
import json
import os
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from paper_runtime.core import (
    DEFAULT_ICON,
    LEGACY_DEFAULT_ICON_SVG,
    GitRemoteInfo,
    PaperConfig,
    _base_path,
    _compress_output_image,
    _github_url,
    _site_root,
    build_site,
    discover_posts,
    import_drafts,
    load_config,
    load_local_config,
    normalize_git_remote,
    parse_frontmatter,
    register_project,
    registered_projects,
    render_markdown,
    save_config,
    projects_registry_dir,
)
from paper_runtime.i18n import get_current_language, set_current_language


class PaperCoreTests(unittest.TestCase):
    def setUp(self):
        self._orig_lang = get_current_language()
        self._orig_paper_lang = os.environ.get("PAPER_LANG")
        os.environ["PAPER_LANG"] = "zh_CN"
        set_current_language("zh_CN")

    def tearDown(self):
        if self._orig_paper_lang is None:
            os.environ.pop("PAPER_LANG", None)
        else:
            os.environ["PAPER_LANG"] = self._orig_paper_lang
        set_current_language(self._orig_lang)

    def test_legacy_default_icon_migrates_to_official_zine_icon(self):
        with tempfile.TemporaryDirectory() as root:
            old_home = os.environ.get("PAPER_HOME")
            os.environ["PAPER_HOME"] = str(Path(root) / ".paper")
            config_file = Path(os.environ["PAPER_HOME"]) / "config.json"
            config_file.parent.mkdir(parents=True)
            config_file.write_text(json.dumps({"icon": LEGACY_DEFAULT_ICON_SVG}), encoding="utf-8")
            try:
                self.assertEqual(load_config().icon, DEFAULT_ICON)
            finally:
                if old_home is None:
                    os.environ.pop("PAPER_HOME", None)
                else:
                    os.environ["PAPER_HOME"] = old_home

    def test_frontmatter_without_published_is_a_draft(self):
        metadata, body = parse_frontmatter("---\ntitle: Private note\n---\n\nsecret")
        self.assertEqual(metadata["title"], "Private note")
        self.assertFalse(metadata["published"])
        self.assertEqual(body, "secret")

    def test_markdown_profile_supports_gfm_and_escapes_raw_html(self):
        rendered = render_markdown("- [x] shipped\n\n| A | B |\n| - | - |\n| 1 | 2 |\n\n<script>alert(1)</script>\n\n~~old~~")
        self.assertIn('type="checkbox"', rendered)
        self.assertIn("<table>", rendered)
        self.assertIn("<s>old</s>", rendered)
        self.assertNotIn("<script>", rendered)
        self.assertIn("&lt;script&gt;", rendered)

    def test_markdown_single_newline_renders_as_line_break(self):
        rendered = render_markdown("第一行\n第二行\n第三行")
        self.assertIn("<br>", rendered)
        self.assertEqual(rendered.count("<br>"), 2)
        self.assertIn("第一行<br>", rendered)

    def test_iframe_embed_preserves_portrait_layout_and_fullscreen(self):
        source = '<iframe\nsrc="https://player.bilibili.com/player.html?bvid=BV11VVw6EECG&autoplay=0"\n title="Lives Mobile 宣传视频"\n style="display:block;width:100%;max-width:315px;aspect-ratio:9/16;border:0;margin:auto;"\n allow="fullscreen"\n allowfullscreen\n></iframe>'
        rendered = render_markdown('前文\n\n' + source + '\n\n后文')
        self.assertIn('<iframe class="paper-iframe"', rendered)
        self.assertIn('max-width:315px;aspect-ratio:9/16', rendered)
        self.assertIn('allow="fullscreen" allowfullscreen', rendered)
        self.assertIn('sandbox="allow-scripts allow-same-origin allow-presentation"', rendered)
        self.assertIn('&amp;autoplay=0', rendered)
        self.assertNotIn('&lt;iframe', rendered)
        self.assertIn('<p>后文</p>', rendered)
        self.assertNotIn('<iframe class=', render_markdown('```html\n' + source + '\n```'))
        self.assertNotIn('<iframe class=', render_markdown('    <iframe src="https://example.com"></iframe>'))

    def test_iframe_embed_filters_active_attributes_and_invalid_sources(self):
        rendered = render_markdown('<iframe src="https://example.com/embed" srcdoc="secret" onload="alert(1)" style="position:fixed;width:100%;background:url(secret)" allow="camera; fullscreen" sandbox="allow-top-navigation"></iframe>')
        self.assertIn('<iframe class=', rendered)
        self.assertIn('style="width:100%"', rendered)
        self.assertIn('allow="fullscreen"', rendered)
        for value in ('srcdoc', 'onload', 'position:', 'background:', 'camera', 'allow-top-navigation'):
            self.assertNotIn(value, rendered)
        for src in ('javascript:alert(1)', 'data:text/html,secret', '/local', 'file:///secret'):
            self.assertNotIn('<iframe class=', render_markdown(f'<iframe src="{src}"></iframe>'))
        self.assertNotIn('<iframe class=', render_markdown('<iframe src="https://example.com">unexpected</iframe>'))
        sized = render_markdown('<iframe src="https://example.com/embed" width="640" height="360"></iframe>')
        self.assertIn('style="width:640px;height:360px"', sized)

    def test_markdown_inline_math_preserves_latex_and_renders_span(self):
        rendered = render_markdown("公式 $a^2 + b^2 = c^2$ 与带下划线上标 $X_{1, 2}^2$ 测试。")
        self.assertIn('<span class="math math-inline">$a^2 + b^2 = c^2$</span>', rendered)
        self.assertIn('<span class="math math-inline">$X_{1, 2}^2$</span>', rendered)
        self.assertNotIn("<em>", rendered)

    def test_markdown_block_math_preserves_multiline_latex(self):
        source = """
$$
\\int_{-\\infty}^{\\infty} e^{-x^2} dx = \\sqrt{\\pi}
$$
"""
        rendered = render_markdown(source)
        self.assertIn('<div class="math math-block">$$\n\\int_{-\\infty}^{\\infty} e^{-x^2} dx = \\sqrt{\\pi}\n$$</div>', rendered)

    def test_markdown_single_line_block_math(self):
        source = "$$E = mc^2$$"
        rendered = render_markdown(source)
        self.assertIn('<div class="math math-block">$$\nE = mc^2\n$$</div>', rendered)

    def test_markdown_currency_symbol_not_treated_as_math(self):
        rendered = render_markdown("It costs $5 and $10 for two items.")
        self.assertNotIn('<span class="math', rendered)
        self.assertIn("$5 and $10", rendered)

    def test_markdown_math_inside_table(self):
        source = """
| Theorem | Formula |
| --- | --- |
| Euler | $e^{i\\pi} + 1 = 0$ |
"""
        rendered = render_markdown(source)
        self.assertIn("<table>", rendered)
        self.assertIn('<span class="math math-inline">$e^{i\\pi} + 1 = 0$</span>', rendered)

    def test_markdown_blank_line_still_starts_a_paragraph(self):
        rendered = render_markdown("第一段\n\n第二段")
        self.assertNotIn("<br>", rendered)
        self.assertIn("<p>第一段</p>", rendered)
        self.assertIn("<p>第二段</p>", rendered)

    def test_markdown_preserves_at_most_two_source_blank_lines_as_visible_space(self):
        source = "# 标题\n\n第一段\n\n\n\n第二段"
        rendered = render_markdown(source)
        self.assertEqual(rendered.count('class="markdown-blank-line"'), 3)

    def test_markdown_preserves_blank_lines_after_lists_and_blocks(self):
        list_source = "- PaperRss\n- PaperBlog\n\n我还有好多想法"
        rendered = render_markdown(list_source)
        self.assertEqual(rendered.count('class="markdown-blank-line"'), 1)
        self.assertIn("</ul>\n<div class=\"markdown-blank-line\" aria-hidden=\"true\"></div>\n<p>我还有好多想法</p>", rendered)

        multiple_blanks = "- PaperRss\n- PaperBlog\n\n\n\n我还有好多想法"
        rendered_multi = render_markdown(multiple_blanks)
        self.assertEqual(rendered_multi.count('class="markdown-blank-line"'), 2)


    def test_markdown_images_avoid_hotlink_referrer_and_rewrite_local_assets(self):
        remote = render_markdown("![avatar](https://cdn.example.test/avatar.png)")
        local = render_markdown("![cover](assets/cover.png)", asset_base="/blog/assets/")
        self.assertIn('referrerpolicy="no-referrer"', remote)
        self.assertIn('loading="lazy"', remote)
        self.assertIn('src="/blog/assets/cover.png"', local)

    def test_markdown_imports_relative_local_image_into_assets(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "photos").mkdir()
            (posts / "photos" / "a.png").write_bytes(b"\x89PNG fake")
            rendered = render_markdown("![x](photos/a.png)", posts_dir=posts)
            self.assertIn('src="/assets/a.png"', rendered)
            self.assertTrue((posts / "assets" / "a.png").exists())

    def test_markdown_imports_obsidian_image_embed_with_spaces(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            image_name = "Pasted image 20260813131935.png"
            (posts / image_name).write_bytes(b"\x89PNG obsidian")
            rendered = render_markdown(f"![[{image_name}]]", posts_dir=posts)
            self.assertIn('<img src="/assets/Pasted image 20260813131935.png"', rendered)
            self.assertNotIn("![[", rendered)
            self.assertTrue((posts / "assets" / image_name).exists())

    def test_markdown_supports_obsidian_image_alias_and_dimensions(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "photo.png").write_bytes(b"\x89PNG dimensions")
            alias = render_markdown("![[photo.png|产品截图]]", posts_dir=posts)
            width = render_markdown("![[photo.png|300]]", posts_dir=posts)
            dimensions = render_markdown("![[photo.png|300x200]]", posts_dir=posts)
            self.assertIn('alt="产品截图"', alias)
            self.assertIn('width="300"', width)
            self.assertNotIn('height=', width)
            self.assertIn('width="300"', dimensions)
            self.assertIn('height="200"', dimensions)
            self.assertIn('style="aspect-ratio: 300 / 200"', dimensions)

    def test_markdown_supports_image_alignment(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "photo.png").write_bytes(b"\x89PNG align")

            # Obsidian alignment
            obs_left = render_markdown("![[photo.png|left]]", posts_dir=posts)
            obs_right = render_markdown("![[photo.png|right]]", posts_dir=posts)
            obs_combo1 = render_markdown("![[photo.png|200|left]]", posts_dir=posts)
            obs_combo2 = render_markdown("![[photo.png|right|300x200]]", posts_dir=posts)

            self.assertIn('data-align="left"', obs_left)
            self.assertIn('class="align-left"', obs_left)
            self.assertIn('data-align="right"', obs_right)
            self.assertIn('class="align-right"', obs_right)
            self.assertIn('width="200"', obs_combo1)
            self.assertIn('data-align="left"', obs_combo1)
            self.assertIn('width="300"', obs_combo2)
            self.assertIn('height="200"', obs_combo2)
            self.assertIn('data-align="right"', obs_combo2)

            # Standard markdown / Typora URL hash alignment
            std_left = render_markdown("![pic](photo.png#left)", posts_dir=posts)
            std_right = render_markdown("![pic](photo.png#align-right)", posts_dir=posts)
            std_center = render_markdown("![pic](photo.png#center)", posts_dir=posts)

            self.assertIn('data-align="left"', std_left)
            self.assertIn('class="align-left"', std_left)
            self.assertIn('data-align="right"', std_right)
            self.assertIn('class="align-right"', std_right)
            self.assertIn('data-align="center"', std_center)
            self.assertIn('class="align-center"', std_center)

    def test_markdown_supports_image_size_and_radius_hints(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "photo.png").write_bytes(b"\x89PNG hints")

            query = render_markdown("![pic](photo.png?w=600&h=400)", posts_dir=posts)
            width_only = render_markdown("![pic](photo.png?w=600)", posts_dir=posts)
            hash_hints = render_markdown("![pic](photo.png#w=600&r=16)", posts_dir=posts)
            alt_suffix = render_markdown("![pic|600x400|center](photo.png)", posts_dir=posts)
            alt_radius = render_markdown("![pic|r=24](photo.png)", posts_dir=posts)
            pill = render_markdown("![pic](photo.png?r=full)", posts_dir=posts)
            square = render_markdown("![pic](photo.png#r=0)", posts_dir=posts)
            obsidian = render_markdown("![[photo.png|300x200|r=20|right]]", posts_dir=posts)

            # 本地图片的 ?w=&h= 会被解析并从资源地址上移除
            self.assertIn('src="/assets/photo.png"', query)
            self.assertIn('width="600"', query)
            self.assertIn('height="400"', query)
            self.assertIn('style="aspect-ratio: 600 / 400"', query)
            self.assertNotIn("?", query)
            self.assertIn('width="600"', width_only)
            self.assertNotIn("height=", width_only)

            # 只给高度时用内联样式，否则 CSS 的 height:auto 会让高度属性失效
            height_only = render_markdown("![pic](photo.png?h=400)", posts_dir=posts)
            height_with_radius = render_markdown("![pic](photo.png?h=400&r=12)", posts_dir=posts)
            self.assertIn('style="height: 400px"', height_only)
            self.assertIn('style="height: 400px; border-radius: 12px"', height_with_radius)

            # # 片段同时支持尺寸、圆角与对齐
            self.assertIn('width="600"', hash_hints)
            self.assertIn('style="border-radius: 16px"', hash_hints)
            self.assertNotIn("w=600", hash_hints)

            # alt 后缀（Obsidian 风格）与圆角
            self.assertIn('width="600"', alt_suffix)
            self.assertIn('height="400"', alt_suffix)
            self.assertIn('data-align="center"', alt_suffix)
            self.assertNotIn("600x400", alt_suffix)
            self.assertIn('style="border-radius: 24px"', alt_radius)
            self.assertIn('style="border-radius: 9999px"', pill)
            self.assertIn('style="border-radius: 0px"', square)

            # Obsidian 嵌入的圆角与尺寸共存
            self.assertIn('style="aspect-ratio: 300 / 200; border-radius: 20px"', obsidian)
            self.assertIn('data-align="right"', obsidian)

            # 非尺寸后缀仍然是普通替代文本
            caption = render_markdown("![封面|第一张图](photo.png)", posts_dir=posts)
            self.assertIn('alt="封面|第一张图"', caption)

    def test_markdown_keeps_remote_query_and_reads_hash_hints_only(self):
        hotlink = render_markdown("![cover](https://cdn.example.test/a.png?w=1200&q=80)")
        sized = render_markdown("![cover](https://cdn.example.test/a.png#w=600&h=400)")
        aligned = render_markdown("![cover](https://cdn.example.test/a.png#left)")

        # 远程图片的查询串属于图片服务本身，必须原样保留
        self.assertIn('src="https://cdn.example.test/a.png?w=1200&amp;q=80"', hotlink)
        self.assertNotIn('width="1200"', hotlink)

        self.assertIn('src="https://cdn.example.test/a.png"', sized)
        self.assertIn('width="600"', sized)
        self.assertIn('height="400"', sized)
        self.assertIn('data-align="left"', aligned)
        self.assertIn('src="https://cdn.example.test/a.png"', aligned)

    def test_markdown_shows_placeholder_for_missing_obsidian_image(self):
        with tempfile.TemporaryDirectory() as root:
            rendered = render_markdown("前文\n\n![[missing image.png]]\n\n后文", posts_dir=Path(root))
            self.assertIn('class="missing-image"', rendered)
            self.assertIn("图片未找到：missing image.png", rendered)
            self.assertIn("前文", rendered)
            self.assertIn("后文", rendered)

    def test_markdown_shows_placeholder_for_missing_obsidian_assets_path(self):
        with tempfile.TemporaryDirectory() as root:
            rendered = render_markdown("![[assets/missing.png]]", posts_dir=Path(root))
            self.assertIn('class="missing-image"', rendered)
            self.assertIn("图片未找到：assets/missing.png", rendered)

    def test_markdown_finds_obsidian_image_that_only_exists_in_assets(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "assets").mkdir()
            (posts / "assets" / "only.png").write_bytes(b"asset")
            rendered = render_markdown("![[only.png]]", posts_dir=posts)
            self.assertIn('src="/assets/only.png"', rendered)

    def test_markdown_rejects_ambiguous_obsidian_image_name(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "a").mkdir()
            (posts / "b").mkdir()
            (posts / "a" / "same.png").write_bytes(b"A")
            (posts / "b" / "same.png").write_bytes(b"B")
            with self.assertRaisesRegex(ValueError, "图片名称不唯一"):
                render_markdown("![[same.png]]", posts_dir=posts)

    def test_markdown_rejects_ambiguous_root_and_nested_obsidian_image_name(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "nested").mkdir()
            (posts / "same.png").write_bytes(b"root")
            (posts / "nested" / "same.png").write_bytes(b"nested")
            with self.assertRaisesRegex(ValueError, "图片名称不唯一"):
                render_markdown("![[same.png]]", posts_dir=posts)

    def test_markdown_obsidian_image_cannot_escape_linked_posts_directory(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts = root_path / "posts"
            posts.mkdir()
            outside = root_path / "outside.png"
            outside.write_bytes(b"private")
            rendered = render_markdown("![[../outside.png]]", posts_dir=posts)
            self.assertIn('class="missing-image"', rendered)
            self.assertFalse((posts / "assets").exists())

    def test_markdown_obsidian_image_cannot_escape_through_symlinked_directory(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts = root_path / "posts"
            outside = root_path / "outside"
            posts.mkdir()
            outside.mkdir()
            (outside / "private.png").write_bytes(b"private")
            (posts / "linked").symlink_to(outside, target_is_directory=True)
            rendered = render_markdown("![[linked/private.png]]", posts_dir=posts)
            self.assertIn('class="missing-image"', rendered)
            self.assertFalse((posts / "assets").exists())

    def test_markdown_keeps_obsidian_note_and_code_embeds_as_text(self):
        rendered = render_markdown(
            "![[另一篇笔记]]\n\n`![[inline.png]]`\n\n```md\n![[block.png]]\n```"
        )
        self.assertIn("![[另一篇笔记]]", rendered)
        self.assertIn("<code>![[inline.png]]</code>", rendered)
        self.assertIn("![[block.png]]", rendered)
        self.assertNotIn("<img", rendered)

    def test_markdown_obsidian_explicit_path_wins_over_duplicate_filename(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "a").mkdir()
            (posts / "b").mkdir()
            (posts / "a" / "same.png").write_bytes(b"A")
            (posts / "b" / "same.png").write_bytes(b"B")
            rendered = render_markdown("![[a/same.png]]", posts_dir=posts)
            self.assertIn('src="/assets/same.png"', rendered)
            self.assertEqual((posts / "assets" / "same.png").read_bytes(), b"A")

    def test_markdown_imports_standard_image_with_spaces(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            image_name = "Pasted image 20260813131935.png"
            (posts / image_name).write_bytes(b"\x89PNG commonmark")
            rendered = render_markdown(f"![截图](<{image_name}>)", posts_dir=posts)
            self.assertIn(f'src="/assets/{image_name}"', rendered)
            self.assertTrue((posts / "assets" / image_name).exists())

    def test_markdown_finds_unique_obsidian_attachment_in_nested_posts_folder(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            attachments = posts / "attachments"
            attachments.mkdir()
            image_name = "Pasted image 20260813131935.png"
            (attachments / image_name).write_bytes(b"\x89PNG vault")
            rendered = render_markdown(f"![[{image_name}]]", posts_dir=posts)
            self.assertIn(f'src="/assets/{image_name}"', rendered)
            self.assertTrue((posts / "assets" / image_name).exists())

    def test_markdown_imports_absolute_local_image_into_assets(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root) / "posts"
            posts.mkdir()
            outside = Path(root) / "b.png"
            outside.write_bytes(b"\x89PNG abs")
            rendered = render_markdown(f"![x]({outside})", posts_dir=posts)
            self.assertIn('src="/assets/b.png"', rendered)
            self.assertTrue((posts / "assets" / "b.png").exists())

    def test_markdown_import_dedups_same_name_different_content(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "a").mkdir()
            (posts / "b").mkdir()
            (posts / "a" / "same.png").write_bytes(b"AAA")
            (posts / "b" / "same.png").write_bytes(b"BBB")
            first = render_markdown("![x](a/same.png)", posts_dir=posts)
            second = render_markdown("![x](b/same.png)", posts_dir=posts)
            names = sorted(path.name for path in (posts / "assets").iterdir())
            self.assertEqual(len(names), 2)
            self.assertIn("same.png", names)
            self.assertTrue(any(name.startswith("same-") for name in names))
            self.assertIn('src="/assets/same.png"', first)
            self.assertIn('src="/assets/same-', second)

    def test_markdown_leaves_remote_data_missing_and_direct_assets_untouched(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            source = (
                "![web](https://e.test/x.png)\n\n"
                "![data](data:image/png;base64,AAAA)\n\n"
                "![missing](../nope.png)\n\n"
                "![dir](assets/cover.png)"
            )
            rendered = render_markdown(source, posts_dir=posts)
            self.assertIn('src="https://e.test/x.png"', rendered)
            self.assertIn('src="data:image/png;base64,AAAA"', rendered)
            self.assertIn('src="../nope.png"', rendered)
            self.assertIn('src="/assets/cover.png"', rendered)
            self.assertFalse((posts / "assets").exists())

    def test_markdown_rejects_symlinked_image_import(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            outside = Path(root) / "secret.png"
            outside.write_bytes(b"secret")
            (posts / "leak.png").symlink_to(outside)
            rendered = render_markdown("![x](leak.png)", posts_dir=posts)
            self.assertIn('src="leak.png"', rendered)
            self.assertFalse((posts / "assets").exists())

    def test_discovery_defaults_to_draft_and_ignores_nested_markdown(self):
        with tempfile.TemporaryDirectory() as root:
            posts_dir = Path(root)
            (posts_dir / "private.md").write_text("# private", encoding="utf-8")
            (posts_dir / "nested").mkdir()
            (posts_dir / "nested" / "hidden.md").write_text("# hidden", encoding="utf-8")
            posts = discover_posts(posts_dir)
            self.assertEqual([post.slug for post in posts], ["private"])
            self.assertFalse(posts[0].published)

    def test_import_drafts_preserves_body_dates_permissions_and_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            note = root / "note.md"
            body = b"\n# Title  \n\nText\n\n"
            note.write_bytes(body)
            note.chmod(0o640)
            modified = dt.datetime(2020, 2, 29, 12).timestamp()
            os.utime(note, (modified, modified))
            before = note.stat()
            other = root / "other.md"
            content = b"\xef\xbb\xbf---\r\n# comment\r\ndate: 2001-03-04\r\ntags: [a, b]\r\n---\r\nBody"
            other.write_bytes(content)
            self.assertEqual(import_drafts(root), [])
            self.assertEqual(note.read_bytes(), b"---\ndate: 2020-02-29\npublished: false\n---\n\n" + body)
            self.assertEqual(note.stat().st_mtime_ns, before.st_mtime_ns)
            self.assertEqual(note.stat().st_mode, before.st_mode)
            self.assertEqual(other.read_bytes(), content.replace(b"---\r\n", b"---\r\npublished: false\r\n", 1))
            self.assertEqual([(p.slug, p.date, p.published) for p in discover_posts(root)], [
                ("other", "2001-03-04", False), ("note", "2020-02-29", False),
            ])
            after = note.stat()
            self.assertEqual(import_drafts(root), [])
            self.assertEqual(note.stat().st_ino, after.st_ino)
            self.assertEqual(discover_posts(root, include_drafts=False), [])

    def test_import_drafts_skips_homepages_existing_flags_and_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {
                "README.md": "Guidance",
                "index.md": "Homepage",
                "welcome.md": "---\ni18n: en\n---\nHome",
                "live.md": "---\npublished: true\n---\nLive",
                "draft.md": "---\npublished: false\n---\nDraft",
                "editing.md": "---\ntitle: unfinished",
                "external.txt": "Outside",
            }
            for name, text in files.items():
                (root / name).write_text(text, encoding="utf-8")
            linked = root / "linked.md"
            linked.symlink_to(root / "external.txt")
            self.assertEqual(import_drafts(root), [])
            self.assertTrue(linked.is_symlink())
            for name, text in files.items():
                self.assertEqual((root / name).read_text(encoding="utf-8"), text)

    def test_failed_draft_write_preserves_original_and_removes_temporary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.md"
            path.write_bytes(b"Original")
            with mock.patch.object(Path, "replace", side_effect=OSError("disk full")):
                errors = import_drafts(path.parent)
            self.assertEqual(errors[0][0], path)
            self.assertEqual(path.read_bytes(), b"Original")
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_discovery_sorts_by_file_modification_time_not_frontmatter_date(self):
        with tempfile.TemporaryDirectory() as root:
            posts_dir = Path(root)
            older = posts_dir / "older.md"
            newer = posts_dir / "newer.md"
            older.write_text("---\ntitle: Older\ndate: 2099-01-01\n---\n", encoding="utf-8")
            newer.write_text("---\ntitle: Newer\ndate: 2000-01-01\n---\n", encoding="utf-8")
            os.utime(older, (100, 100))
            os.utime(newer, (200, 200))
            posts = discover_posts(posts_dir)
            self.assertEqual([post.slug for post in posts], ["newer", "older"])
            self.assertGreater(posts[0].modified_time, posts[1].modified_time)

    def test_discovery_rejects_slug_collisions(self):
        with tempfile.TemporaryDirectory() as root:
            posts_dir = Path(root)
            (posts_dir / "hello world.md").write_text("# one", encoding="utf-8")
            (posts_dir / "hello-world.md").write_text("# two", encoding="utf-8")
            with self.assertRaises(ValueError):
                discover_posts(posts_dir)

    def test_build_site_outputs_published_posts_rss_sitemap_and_only_referenced_assets(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts_dir = root_path / "posts"
            site_dir = root_path / "site"
            posts_dir.mkdir()
            (posts_dir / "index.md").write_text("# Home\n\nWelcome", encoding="utf-8")
            (posts_dir / "public.md").write_text(
                "---\ntitle: Public\npublished: true\n---\n\n![Used](assets/used.png)",
                encoding="utf-8",
            )
            (posts_dir / "private.md").write_text("---\ntitle: Private\n---\n\nSecret", encoding="utf-8")
            (posts_dir / "assets").mkdir()
            (posts_dir / "assets" / "a.txt").write_text("asset", encoding="utf-8")
            (posts_dir / "assets" / "used.png").write_bytes(b"used")
            output = build_site(PaperConfig(posts_dir=posts_dir, site_dir=site_dir, site_url="https://example.test"))
            self.assertTrue((output / "index.html").exists())
            self.assertIn("Public", (output / "index.html").read_text(encoding="utf-8"))
            self.assertTrue((output / "posts" / "public" / "index.html").exists())
            article_html = (output / "posts" / "public" / "index.html").read_text(encoding="utf-8")
            self.assertIn('<body><div class="container">', article_html)
            self.assertFalse((output / "posts" / "private" / "index.html").exists())
            self.assertTrue((output / "assets" / "used.png").exists())
            self.assertFalse((output / "assets" / "a.txt").exists())
            self.assertIn("Public", (output / "rss.xml").read_text(encoding="utf-8"))
            self.assertIn("public", (output / "sitemap.xml").read_text(encoding="utf-8"))

    def test_build_site_publishes_obsidian_embedded_image(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts = root_path / "posts"
            posts.mkdir()
            image_name = "Pasted image.png"
            (posts / image_name).write_bytes(b"\x89PNG site")
            (posts / "article.md").write_text(
                f"---\ntitle: Article\npublished: true\n---\n\n![[{image_name}|320]]",
                encoding="utf-8",
            )
            output = build_site(PaperConfig(posts_dir=posts, site_dir=root_path / "site"))
            article = (output / "posts" / "article" / "index.html").read_text(encoding="utf-8")
            self.assertIn('src="/assets/Pasted image.png"', article)
            self.assertIn('width="320"', article)
            self.assertEqual((output / "assets" / image_name).read_bytes(), b"\x89PNG site")

    def test_build_site_removes_asset_after_article_stops_referencing_it(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts = root_path / "posts"
            posts.mkdir()
            article = posts / "article.md"
            image_name = "old.png"
            (posts / image_name).write_bytes(b"old")
            article.write_text(
                f"---\ntitle: Article\npublished: true\n---\n\n![[{image_name}]]",
                encoding="utf-8",
            )
            config = PaperConfig(posts_dir=posts, site_dir=root_path / "site")
            first_output = build_site(config)
            self.assertTrue((first_output / "assets" / image_name).exists())

            article.write_text(
                "---\ntitle: Article\npublished: true\n---\n\n图片已经删除。",
                encoding="utf-8",
            )
            second_output = build_site(config)
            self.assertFalse((second_output / "assets" / image_name).exists())
            self.assertTrue((posts / "assets" / image_name).exists())

    def test_build_site_keeps_configured_local_favicon_and_centers_images(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts = root_path / "posts"
            assets = posts / "assets"
            assets.mkdir(parents=True)
            (assets / "favicon.png").write_bytes(b"icon")
            output = build_site(
                PaperConfig(
                    posts_dir=posts,
                    site_dir=root_path / "site",
                    icon="assets/favicon.png",
                )
            )
            home = (output / "index.html").read_text(encoding="utf-8")
            self.assertTrue((output / "assets" / "favicon.png").exists())
            self.assertIn("letter-spacing: 0.02em", home)
            self.assertIn("line-height: 1.5", home)
            self.assertIn("cursor: pointer", home)
            self.assertIn("text-decoration-color: var(--link-underline)", home)
            self.assertIn('class="container home-container"', home)
            self.assertIn("@media (min-width: 48rem) { .home-container { margin-top: 4rem; } }", home)
            self.assertIn("margin-inline: auto", home)
            self.assertIn("border: 1px solid var(--border)", home)
            self.assertIn('class="image-lightbox"', home)
            self.assertIn("showModal", home)
            self.assertIn("cursor: zoom-in", home)
            self.assertIn("i.closest('a')", home)

    def test_output_image_compression_replaces_only_the_build_copy_when_smaller(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            source = root_path / "source.jpg"
            target = root_path / "out" / "source.jpg"
            source.write_bytes(b"original" * 40_000)
            target.parent.mkdir()
            target.write_bytes(source.read_bytes())

            def fake_sips(command: list[str], **_kwargs: object) -> SimpleNamespace:
                Path(command[-1]).write_bytes(b"compressed")
                return SimpleNamespace(returncode=0)

            with mock.patch("paper_runtime.core.shutil.which", return_value="/usr/bin/sips"), mock.patch(
                "paper_runtime.core.subprocess.run", side_effect=fake_sips
            ) as run:
                self.assertTrue(_compress_output_image(source, target))

            self.assertEqual(source.read_bytes(), b"original" * 40_000)
            self.assertEqual(target.read_bytes(), b"compressed")
            self.assertIn("-Z", run.call_args.args[0])
            self.assertIn("formatOptions", run.call_args.args[0])

    def test_build_site_only_includes_draft_assets_in_preview(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts = root_path / "posts"
            assets = posts / "assets"
            assets.mkdir(parents=True)
            (assets / "draft.png").write_bytes(b"draft")
            (posts / "draft.md").write_text(
                "---\ntitle: Draft\npublished: false\n---\n\n![Draft](assets/draft.png)",
                encoding="utf-8",
            )
            config = PaperConfig(posts_dir=posts, site_dir=root_path / "site")
            production = build_site(config)
            self.assertFalse((production / "assets" / "draft.png").exists())

            preview = build_site(config, include_drafts=True)
            self.assertTrue((preview / "assets" / "draft.png").exists())

    def test_site_url_base_path_is_not_repeated_in_feeds(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts_dir = root_path / "posts"
            posts_dir.mkdir()
            (posts_dir / "hello.md").write_text(
                "---\ntitle: Hello\npublished: true\n---\n\nBody", encoding="utf-8"
            )
            output = build_site(
                PaperConfig(
                    posts_dir=posts_dir,
                    site_dir=root_path / "site",
                    site_url="https://alice.github.io/blog",
                )
            )
            rss = (output / "rss.xml").read_text(encoding="utf-8")
            sitemap = (output / "sitemap.xml").read_text(encoding="utf-8")
            self.assertIn("<channel><title>Paper Blog</title>", rss)
            self.assertIn("https://alice.github.io/blog/posts/hello/", rss)
            self.assertNotIn("/blog/blog/", rss)
            self.assertIn("https://alice.github.io/blog/", sitemap)

    def test_rss_contains_full_content_absolute_images_author_and_public_icon(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts = root_path / "posts"
            assets = posts / "assets"
            assets.mkdir(parents=True)
            (assets / "cover.png").write_bytes(b"cover")
            (assets / "favicon.ico").write_bytes(b"icon")
            (posts / "你好-世界.md").write_text(
                "---\ntitle: 你好世界\ndate: '2026-08-13'\npublished: true\n---\n\n"
                "完整正文。\n\n![封面](assets/cover.png)",
                encoding="utf-8",
            )
            output = build_site(
                PaperConfig(
                    posts_dir=posts,
                    site_dir=root_path / "site",
                    git_remote="git@github.com:ohmyangboy/blog.git",
                    icon="assets/favicon.ico",
                )
            )

            feed = ET.parse(output / "rss.xml")
            channel = feed.getroot().find("channel")
            self.assertIsNotNone(channel)
            assert channel is not None
            self.assertEqual(channel.findtext("title"), "Paper Blog @ohmyangboy")
            self.assertEqual(channel.findtext("link"), "https://ohmyangboy.github.io/blog/")
            self.assertEqual(
                channel.findtext("description"),
                "Paper Blog @ohmyangboy 的最新文章",
            )
            self.assertEqual(
                channel.findtext("{http://purl.org/dc/elements/1.1/}creator"),
                "ohmyangboy",
            )
            self.assertEqual(
                channel.findtext("image/url"),
                "https://ohmyangboy.github.io/blog/assets/favicon.ico",
            )
            self.assertEqual(channel.findtext("image/title"), "Paper Blog @ohmyangboy")
            item = channel.find("item")
            self.assertIsNotNone(item)
            assert item is not None
            full_content = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or ""
            description = item.findtext("description") or ""
            absolute_image = 'src="https://ohmyangboy.github.io/blog/assets/cover.png"'
            self.assertIn("完整正文。", full_content)
            self.assertIn(absolute_image, full_content)
            self.assertIn(absolute_image, description)
            self.assertEqual(
                item.findtext("{http://purl.org/dc/elements/1.1/}creator"),
                "ohmyangboy",
            )
            self.assertEqual(
                item.findtext("guid"),
                "https://ohmyangboy.github.io/blog/posts/你好-世界/",
            )
            self.assertTrue((item.findtext("pubDate") or "").endswith("GMT"))
            self.assertTrue((output / "assets" / "cover.png").exists())
            self.assertTrue((output / "assets" / "favicon.ico").exists())

    def test_build_restores_legacy_footer_and_can_inject_live_reload(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts_dir = root_path / "posts"
            posts_dir.mkdir()
            output = build_site(
                PaperConfig(posts_dir=posts_dir, site_dir=root_path / "site"),
                live_reload=True,
            )
            home = (output / "index.html").read_text(encoding="utf-8")
            self.assertIn('class="footer-brand"', home)
            self.assertIn('<div class="writing-header"><h2>Writing</h2><a href="/rss.xml" class="footer-brand">RSS</a></div>', home)
            self.assertIn(
                'href="https://ohmyangboy.github.io/paper-blog/" target="_blank" '
                'rel="noopener noreferrer" class="footer-brand">Paper Blog</a>',
                home,
            )
            self.assertIn('class="footer-row"', home)
            self.assertIn('class="footer-theme"', home)
            self.assertIn('data-label-auto="跟随系统主题"', home)
            self.assertIn('font-family: Georgia, Cambria, Baskerville', home)
            self.assertIn('rel="icon"', home)
            self.assertIn('/assets/paper-blog-favicon.png', home)
            self.assertTrue((output / "assets" / "paper-blog-favicon.png").exists())
            self.assertIn('/.paper-revision', home)

    def test_build_site_links_back_home_and_ships_theme_controls(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts = root_path / "posts"
            posts.mkdir()
            (posts / "first-post.md").write_text(
                "---\ntitle: First\ndate: 2026-08-29\npublished: true\n---\n\nBody\n",
                encoding="utf-8",
            )
            output = build_site(
                PaperConfig(
                    posts_dir=posts,
                    site_dir=root_path / "site",
                    site_url="https://alice.github.io/blog",
                    image_radius=14,
                )
            )
            article = (output / "posts" / "first-post" / "index.html").read_text(encoding="utf-8")
            index = (output / "index.html").read_text(encoding="utf-8")

            # 二级页返回的是博客首页，而不是浏览器历史里的上一页
            self.assertIn('<a href="/blog/" class="back-icon"', article)
            self.assertIn('aria-label="返回首页"', article)
            self.assertNotIn("history.back()", article)

            # 主题切换：手动 light/dark 覆盖 + 未选择时跟随系统
            self.assertIn(':root[data-theme="dark"]', index)
            self.assertIn(":root:not([data-theme])", index)
            self.assertIn('class="footer-theme"', index)
            self.assertIn("paper-theme", index)
            self.assertIn('class="theme-icon theme-icon-light"', index)
            self.assertIn('class="theme-icon theme-icon-dark"', index)
            self.assertIn('class="theme-icon theme-icon-auto"', index)
            self.assertIn("prefers-color-scheme: dark", index)

            # 主题切换走 ease-in-out 过渡，且尊重「减少动态效果」
            self.assertIn(":root.theme-transition *", index)
            self.assertIn("transition: background-color 0.4s ease-in-out", index)
            self.assertIn("prefers-reduced-motion: reduce", index)
            self.assertIn("root.classList.add('theme-transition')", index)

            # 圆角配置进入 CSS 变量，供所有 Markdown 图片使用
            self.assertIn("--image-radius: 14px", index)
            self.assertIn("border-radius: var(--image-radius, 8px)", index)

    def test_presentation_enhances_only_articles_and_reuses_rendered_content(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root) / "posts"
            posts.mkdir()
            body = (
                "## First section\n\n[Read more](/posts/other/)\n\n---\n\n"
                "![Lake](assets/a.jpg) ![Cliff](assets/b.jpg)\n\n*Figure 1*\n\n"
                "```text\n---\n```\n"
            )
            (posts / "demo.md").write_text(
                "---\ntitle: A & B\npublished: true\n---\n\n" + body, encoding="utf-8",
            )
            output = build_site(PaperConfig(
                posts_dir=posts, site_dir=Path(root) / "site", site_url="https://example.org/blog",
                color="#3272C8",
            ))
            article = (output / "posts/demo/index.html").read_text(encoding="utf-8")
            self.assertIn('A &amp; B</h1><button type="button" class="pre-open"', article)
            self.assertIn('aria-haspopup="dialog" hidden', article)
            self.assertIn('<dialog class="presentation" aria-label="放映模式">', article)
            self.assertIn("root.requestFullscreen({navigationUI: 'hide'})", article)
            self.assertIn("document.addEventListener('fullscreenchange'", article)
            self.assertIn("document.exitFullscreen()", article)
            self.assertIn('aria-describedby="pre-position"', article)
            self.assertIn("--primary: #3272C8", article)
            self.assertIn("--pre-accent: var(--primary)", article)
            self.assertRegex(article, r"--pre-accent: color-mix\([^)]*var\(--primary\).*var\(--text\)")
            self.assertRegex(article, r"\.pre-close \.pre-progress\s*\{[^}]*stroke: var\(--pre-accent\)")
            self.assertIn(".pre-close svg { width: 1.95rem; height: 1.95rem; }", article)
            self.assertNotRegex(article, r"\.pre-close\s*\{[^}]*opacity:")
            self.assertIn(".pre-close path { opacity: 0;", article)
            self.assertIn('<span id="pre-position" role="status" aria-atomic="true">', article)
            self.assertRegex(article, r'class="pre-close"[^>]*><svg[^>]*><circle class="pre-track"[^>]*><circle class="pre-progress"')
            for label in ("上一页", "下一页", "退出放映"):
                self.assertIn(f'aria-label="{label}"', article)
            rendered = render_markdown(body, asset_base="/blog/assets/", base_path="/blog", posts_dir=posts)
            self.assertIn(f'<div class="markdown">{rendered}</div></article>', article)
            self.assertEqual(article.count("<em>Figure 1</em>"), 1)
            self.assertIn('href="/blog/posts/other/"', article)
            self.assertIn('src="/blog/assets/a.jpg"', article)
            for path in ("index.html", "404.html", "rss.xml"):
                page = (output / path).read_text(encoding="utf-8")
                self.assertNotIn('class="pre-open"', page)
                self.assertNotIn('class="presentation"', page)
                self.assertNotIn("pre-stage", page)

    def test_writing_rss_link_respects_site_base_path(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            output = build_site(
                PaperConfig(
                    posts_dir=root_path / "posts",
                    site_dir=root_path / "site",
                    site_url="https://alice.github.io/blog",
                )
            )
            home = (output / "index.html").read_text(encoding="utf-8")
            self.assertIn('href="/blog/rss.xml" class="footer-brand">RSS</a>', home)

    def test_build_rejects_symlinked_assets(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            posts_dir = root_path / "posts"
            site_dir = root_path / "site"
            posts_dir.mkdir()
            assets = posts_dir / "assets"
            assets.mkdir()
            outside = root_path / "outside.txt"
            outside.write_text("private", encoding="utf-8")
            (assets / "leak.txt").symlink_to(outside)
            with self.assertRaises(ValueError):
                build_site(PaperConfig(posts_dir=posts_dir, site_dir=site_dir))

    def test_corrupt_config_is_an_explicit_error(self):
        from paper_runtime.core import ConfigError, load_config

        with tempfile.TemporaryDirectory() as root:
            old_home = os.environ.get("PAPER_HOME")
            os.environ["PAPER_HOME"] = str(Path(root) / ".paper")
            try:
                config_file = Path(os.environ["PAPER_HOME"]) / "config.json"
                config_file.parent.mkdir(parents=True)
                config_file.write_text("{broken", encoding="utf-8")
                with self.assertRaises(ConfigError):
                    load_config()
            finally:
                if old_home is None:
                    os.environ.pop("PAPER_HOME", None)
                else:
                    os.environ["PAPER_HOME"] = old_home

    def test_existing_config_without_compress_defaults_to_enabled(self):
        from paper_runtime.core import load_config

        with tempfile.TemporaryDirectory() as root:
            old_home = os.environ.get("PAPER_HOME")
            os.environ["PAPER_HOME"] = str(Path(root) / ".paper")
            try:
                config_file = Path(os.environ["PAPER_HOME"]) / "config.json"
                config_file.parent.mkdir(parents=True)
                config_file.write_text(
                    json.dumps({"postsDir": str(Path(root) / "posts")}),
                    encoding="utf-8",
                )
                self.assertTrue(load_config().compress)
            finally:
                if old_home is None:
                    os.environ.pop("PAPER_HOME", None)
                else:
                    os.environ["PAPER_HOME"] = old_home

    def test_markdown_multi_image_in_same_paragraph_wraps_in_image_group(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "a.png").write_bytes(b"\x89PNG a")
            (posts / "b.png").write_bytes(b"\x89PNG b")
            rendered = render_markdown("![[a.png|200]] ![[b.png|200]]", posts_dir=posts)
            self.assertIn('<div class="image-group">', rendered)
            self.assertIn('<img src="/assets/a.png"', rendered)
            self.assertIn('<img src="/assets/b.png"', rendered)
            self.assertIn('</div>', rendered)
            self.assertNotIn('<p><img', rendered)

    def test_markdown_multi_image_across_lines_wraps_in_image_group(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "a.png").write_bytes(b"\x89PNG a")
            (posts / "b.png").write_bytes(b"\x89PNG b")
            (posts / "c.png").write_bytes(b"\x89PNG c")
            rendered = render_markdown("![[a.png|200]]\n![[b.png|200]]\n![[c.png|200]]", posts_dir=posts)
            self.assertIn('<div class="image-group">', rendered)
            self.assertEqual(rendered.count('<img '), 3)
            self.assertNotIn('<br>', rendered)

    def test_markdown_single_image_stays_in_paragraph(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "single.png").write_bytes(b"\x89PNG single")
            rendered = render_markdown("![[single.png|300]]", posts_dir=posts)
            self.assertNotIn('class="image-group"', rendered)
            self.assertIn('<p><img src="/assets/single.png"', rendered)

    def test_markdown_mixed_text_and_images_stays_in_paragraph(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "a.png").write_bytes(b"\x89PNG a")
            (posts / "b.png").write_bytes(b"\x89PNG b")
            rendered = render_markdown("前缀文字 ![[a.png]] ![[b.png]] 后缀文字", posts_dir=posts)
            self.assertNotIn('class="image-group"', rendered)
            self.assertIn('<p>前缀文字 <img', rendered)

    def test_markdown_linked_multi_images_wraps_in_image_group(self):
        rendered = render_markdown("[![a](https://example.com/a.png)](https://example.com/1) [![b](https://example.com/b.png)](https://example.com/2)")
        self.assertIn('<div class="image-group">', rendered)
        self.assertIn('<a href="https://example.com/1"', rendered)
        self.assertIn('<a href="https://example.com/2"', rendered)

    def test_markdown_inline_image_preserves_surrounding_text_and_size(self):
        rendered = render_markdown("你好 ![挥手](assets/wave.png?w=24&h=24&r=4)，我是 Yang。")
        self.assertIn('<p>你好 <img', rendered)
        self.assertIn('src="/assets/wave.png"', rendered)
        self.assertIn('width="24" height="24"', rendered)
        self.assertIn('border-radius: 4px', rendered)
        self.assertIn('class="inline-image"', rendered)
        self.assertIn('>，我是 Yang。</p>', rendered)
        self.assertNotIn('<br>', rendered)

    def test_markdown_inline_images_in_formatted_text_and_other_blocks(self):
        for source in (
            "# 你好 ![wave](assets/wave.png)",
            "- 你好 ![wave](assets/wave.png)",
            "> 你好 ![wave](assets/wave.png)",
            "**你好** [![wave](assets/wave.png)](https://example.test)",
            "![wave](assets/wave.png) `code`",
            "![wave](assets/wave.png) $x^2$",
            "| Hello | Icon |\n| --- | --- |\n| World | Hi ![wave](assets/wave.png) |",
        ):
            with self.subTest(source=source):
                self.assertIn('class="inline-image"', render_markdown(source))

    def test_markdown_standalone_images_keep_block_layout_even_beside_text_lines(self):
        for source in (
            "![wave](assets/wave.png)",
            "[![wave](assets/wave.png)](https://example.test)",
            "前文\n![wave](assets/wave.png)\n后文",
            "前文  \n![wave](assets/wave.png)  \n后文",
            "![[wave.png|24]]\n![[star.png|24]]",
            "| Icon |\n| --- |\n| ![wave](assets/wave.png) |",
        ):
            with self.subTest(source=source):
                self.assertNotIn('class="inline-image"', render_markdown(source))

    def test_markdown_inline_images_are_classified_per_line(self):
        rendered = render_markdown("你好 ![wave](assets/wave.png)\n![star](assets/star.png)\n再见 ![bye](assets/bye.png)")
        self.assertEqual(rendered.count('class="inline-image"'), 2)
        self.assertEqual(rendered.count('<br>'), 2)
        self.assertNotIn('class="image-group"', rendered)

    def test_markdown_obsidian_inline_image_imports_local_asset(self):
        with tempfile.TemporaryDirectory() as root:
            posts = Path(root)
            (posts / "wave.png").write_bytes(b"\x89PNG wave")
            rendered = render_markdown("你好 ![[wave.png|24]]，Paper。", posts_dir=posts)
            self.assertIn('class="inline-image"', rendered)
            self.assertIn('src="/assets/wave.png"', rendered)
            self.assertIn('width="24"', rendered)
            self.assertTrue((posts / "assets" / "wave.png").is_file())

    def test_build_site_copies_inline_svg_and_keeps_gallery_layout(self):
        with tempfile.TemporaryDirectory() as root:
            site = Path(root)
            posts = site / "posts"
            (posts / "assets").mkdir(parents=True)
            svg = '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24"></svg>'
            (posts / "assets" / "star.svg").write_text(svg)
            (posts / "index.md").write_text("你好 ![star](assets/star.svg)。\n\n![a](assets/star.svg) ![b](assets/star.svg)")
            output = build_site(PaperConfig(posts_dir=posts, site_dir=site, compress=False))
            page = (output / "index.html").read_text()
            self.assertIn('class="inline-image"', page)
            self.assertIn('<div class="image-group">', page)
            self.assertEqual((output / "assets" / "star.svg").read_text(), svg)

    def test_markdown_missing_images_in_multi_group(self):
        with tempfile.TemporaryDirectory() as root:
            rendered = render_markdown("![[missing1.png]]\n![[missing2.png]]", posts_dir=Path(root))
            self.assertIn('<div class="image-group">', rendered)
            self.assertIn('图片未找到：missing1.png', rendered)
            self.assertIn('图片未找到：missing2.png', rendered)

    def test_css_includes_image_group_120_percent_and_centering(self):
        from paper_runtime.core import _css
        css = _css(PaperConfig(posts_dir=Path("p"), site_dir=Path("s")))
        self.assertIn(".markdown .image-group { display: flex; flex-direction: row; flex-wrap: wrap; justify-content: center; align-items: center; gap: 1rem; width: 120%; max-width: 120%; margin-left: -10%; margin-right: -10%;", css)
        self.assertIn(".markdown .image-group img { display: block; max-width: 100%; height: auto; margin: 0; flex: 0 1 auto; }", css)
        self.assertIn(".markdown .image-group img:not([width]) { flex: 1 1 0; min-width: min(200px, 100%); max-width: 100%; }", css)
        self.assertIn(".markdown .image-group { width: 100%; max-width: 100%; margin-left: 0; margin-right: 0;", css)

    def test_markdown_internal_links_prefixed_with_base_path(self):
        rendered = render_markdown(
            "查看 [文章](/posts/hello/) 与 [主页](/) 以及 [外链](https://example.com)。",
            base_path="/paper-blog",
        )
        self.assertIn('href="/paper-blog/posts/hello/"', rendered)
        self.assertIn('href="/paper-blog/"', rendered)
        self.assertIn('href="https://example.com"', rendered)
        self.assertNotIn('href="/paper-blog/paper-blog/', rendered)

    def test_markdown_internal_links_inferred_from_asset_base(self):
        rendered = render_markdown(
            "查看 [文章](/posts/guide/)",
            asset_base="/paper-blog/assets/",
        )
        self.assertIn('href="/paper-blog/posts/guide/"', rendered)


class TestNormalizeGitRemote(unittest.TestCase):
    VALID = [
        # (input, ssh_url, owner, repo, is_user_pages, pages_url)
        ("git@github.com:o/r.git", "git@github.com:o/r.git", "o", "r", False, "https://o.github.io/r"),
        ("git@github.com:o/r", "git@github.com:o/r.git", "o", "r", False, "https://o.github.io/r"),
        ("ssh://git@github.com/o/r", "git@github.com:o/r.git", "o", "r", False, "https://o.github.io/r"),
        ("https://github.com/o/r", "git@github.com:o/r.git", "o", "r", False, "https://o.github.io/r"),
        ("https://github.com/o/r.git", "git@github.com:o/r.git", "o", "r", False, "https://o.github.io/r"),
        ("http://github.com/o/r", "git@github.com:o/r.git", "o", "r", False, "https://o.github.io/r"),
        ("github.com/o/r", "git@github.com:o/r.git", "o", "r", False, "https://o.github.io/r"),
        ("o/r", "git@github.com:o/r.git", "o", "r", False, "https://o.github.io/r"),
        ("o/r.git", "git@github.com:o/r.git", "o", "r", False, "https://o.github.io/r"),
        ("o/r/", "git@github.com:o/r.git", "o", "r", False, "https://o.github.io/r"),
        (
            "git@github.com:owner/owner.github.io.git",
            "git@github.com:owner/owner.github.io.git",
            "owner",
            "owner.github.io",
            True,
            "https://owner.github.io",
        ),
        (
            "Owner/Owner.github.io",
            "git@github.com:Owner/Owner.github.io.git",
            "Owner",
            "Owner.github.io",
            True,
            "https://Owner.github.io",
        ),
        (
            "OctoCat/Hello-World",
            "git@github.com:OctoCat/Hello-World.git",
            "OctoCat",
            "Hello-World",
            False,
            "https://OctoCat.github.io/Hello-World",
        ),
    ]

    INVALID = [
        "",
        "   ",
        "foo",
        "github.com/o/r/x",
        "www.github.com/o/r",
        "git@gitlab.com:o/r",
        "https://gitlab.com/o/r",
        "git://github.com/o/r",
        "https://github.com/",
        "git@github.com:",
        "o /r",
        "o/r tree",
        "git@github.com:o/r/tree/main",
        "https://github.com/o/r?foo=bar",
        "https://github.com/o/r#frag",
        "git@github.com:o/r?token=abc",
        "github.com/o/r?token=abc",
    ]

    def test_valid_forms_normalize_to_canonical_ssh(self):
        for raw, ssh_url, owner, repo, is_user_pages, pages_url in self.VALID:
            with self.subTest(raw=raw):
                info = normalize_git_remote(raw)
                self.assertIsInstance(info, GitRemoteInfo)
                self.assertEqual(info.ssh_url, ssh_url)
                self.assertEqual(info.owner, owner)
                self.assertEqual(info.repo, repo)
                self.assertEqual(info.is_user_pages, is_user_pages)
                self.assertEqual(info.pages_url, pages_url)

    def test_invalid_inputs_are_rejected(self):
        for raw in self.INVALID:
            with self.subTest(raw=raw):
                self.assertIsNone(normalize_git_remote(raw))


class TestGitRemoteUrlDerivation(unittest.TestCase):
    def test_equivalent_remote_forms_derive_identical_urls(self):
        configs = [
            PaperConfig(posts_dir=Path("p"), site_dir=Path("s"), git_remote="git@github.com:o/r.git"),
            PaperConfig(posts_dir=Path("p"), site_dir=Path("s"), git_remote="o/r"),
            PaperConfig(posts_dir=Path("p"), site_dir=Path("s"), git_remote="https://github.com/o/r"),
        ]
        for cfg in configs:
            with self.subTest(git_remote=cfg.git_remote):
                self.assertEqual(_base_path(cfg), "/r")
                self.assertEqual(_site_root(cfg), "https://o.github.io/r")
                self.assertEqual(_github_url(cfg), "https://github.com/o/r")

    def test_user_pages_have_no_base_path(self):
        cfg = PaperConfig(
            posts_dir=Path("p"), site_dir=Path("s"), git_remote="git@github.com:o/o.github.io.git"
        )
        self.assertEqual(_base_path(cfg), "")
        self.assertEqual(_site_root(cfg), "https://o.github.io")
        self.assertEqual(_github_url(cfg), "https://github.com/o/o.github.io")

    def test_site_url_takes_precedence_over_derivation(self):
        cfg = PaperConfig(
            posts_dir=Path("p"),
            site_dir=Path("s"),
            git_remote="git@github.com:o/r.git",
            site_url="https://example.test/blog",
        )
        self.assertEqual(_base_path(cfg), "/blog")
        self.assertEqual(_site_root(cfg), "https://example.test/blog")

    def test_malformed_remote_falls_back_safely(self):
        cfg = PaperConfig(posts_dir=Path("p"), site_dir=Path("s"), git_remote="git@gitlab.com:o/r")
        self.assertEqual(_base_path(cfg), "")
        self.assertEqual(_site_root(cfg), "")
        self.assertEqual(_github_url(cfg), "https://github.com")

    def test_pages_settings_url_derived_from_remote(self):
        info = normalize_git_remote("git@github.com:o/r.git")
        self.assertEqual(info.pages_settings_url, "https://github.com/o/r/settings/pages")
        user = normalize_git_remote("git@github.com:o/o.github.io.git")
        self.assertEqual(user.pages_settings_url, "https://github.com/o/o.github.io/settings/pages")


class TestProjectRegistry(unittest.TestCase):
    def setUp(self):
        self._orig_home = os.environ.get("PAPER_HOME")
        self.temp_dir = Path(tempfile.mkdtemp(prefix="paper-registry-"))
        os.environ["PAPER_HOME"] = str(self.temp_dir / ".paper")
        self.addCleanup(self._restore_home)
        self.addCleanup(shutil.rmtree, self.temp_dir, ignore_errors=True)

    def _restore_home(self):
        if self._orig_home is None:
            os.environ.pop("PAPER_HOME", None)
        else:
            os.environ["PAPER_HOME"] = self._orig_home

    def _make_project(self, name: str = "my-blog") -> Path:
        project = self.temp_dir / name
        (project / "posts").mkdir(parents=True)
        (project / "posts" / "hello.md").write_text("# Hello", encoding="utf-8")
        save_config(load_local_config(project))
        return project

    def test_register_project_symlinks_config_into_global_home(self):
        project = self._make_project()
        link = register_project(load_local_config(project))
        self.assertIsNotNone(link)
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.parent, projects_registry_dir())
        self.assertEqual(link.resolve(), (project / ".paper-config.json").resolve())

    def test_registered_projects_lists_live_projects(self):
        project = self._make_project()
        register_project(load_local_config(project))
        projects = registered_projects()
        self.assertEqual(len(projects), 1)
        self.assertEqual(projects[0].name, "my-blog")
        self.assertEqual(projects[0].path, project.resolve())
        self.assertEqual(projects[0].config.posts_dir, (project / "posts").resolve())

    def test_deleted_project_disappears_from_registry(self):
        project = self._make_project()
        register_project(load_local_config(project))
        shutil.rmtree(project)
        self.assertEqual(registered_projects(), [])

    def test_removed_config_disappears_from_registry(self):
        project = self._make_project()
        register_project(load_local_config(project))
        (project / ".paper-config.json").unlink()
        self.assertEqual(registered_projects(), [])

    def test_register_project_is_idempotent(self):
        project = self._make_project()
        first = register_project(load_local_config(project))
        second = register_project(load_local_config(project))
        self.assertEqual(first, second)
        self.assertEqual(len(list(projects_registry_dir().iterdir())), 1)
        self.assertEqual(len(registered_projects()), 1)


if __name__ == "__main__":
    unittest.main()
