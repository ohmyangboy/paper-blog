"""Core content, Markdown, configuration, and static-site behaviour."""

from __future__ import annotations

import datetime as _dt
import hashlib
import html
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from email.utils import format_datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote, unquote, urlparse

from .i18n import override_language, resolve_language, set_current_language, t
from .embeds import iframe_block
from .domains import custom_domain
from .homepages import (
    HOMEPAGE_LANGUAGE_CSS,
    HomepageLink,
    homepage_alternates,
    homepage_language_bootstrap,
    homepage_language_label,
    homepage_language_menu,
    homepage_language_script,
    homepage_og_locale,
    normalize_homepage_language,
)
from .social import CARD_SIZE, SOCIAL_IMAGE_SUFFIXES, generate_card, page_description, social_metadata
from .video import VIDEO_SUFFIXES, is_video_reference, render_video, video_css, video_script

try:
    from markdown_it import MarkdownIt
    from markdown_it.token import Token
    from pygments import highlight as pygments_highlight
    from pygments.formatters import HtmlFormatter
    from pygments.lexers import get_lexer_by_name
    from pygments.util import ClassNotFound
except ImportError:  # pragma: no cover - exercised by doctor/packaging tests
    MarkdownIt = None
    Token = None
    pygments_highlight = None
    HtmlFormatter = None
    get_lexer_by_name = None

    class ClassNotFound(Exception):
        pass


CONFIG_SCHEMA_VERSION = 2
DEFAULT_SITE_NAME = "Paper Blog"
DEFAULT_COLOR = "#D97757"
DEFAULT_INDEX = "# Paper Blog\n\n写简单的文字，做干净的博客。\n"
PAPER_PROJECT_URL = "https://ohmyangboy.github.io/paper-blog/"
IMAGE_COMPRESSION_MIN_BYTES = 256 * 1024
DEFAULT_ICON = "paper:default"
DEFAULT_ICON_FILENAME = "paper-blog-favicon.png"
PROJECTS_DIRNAME = "projects"
DEFAULT_IMAGE_RADIUS = 8
MAX_IMAGE_RADIUS = 512
MAX_IMAGE_DIMENSION = 10000
THEME_STORAGE_KEY = "paper-theme"
THEME_TRANSITION_MS = 400
THEME_BACKGROUNDS = {"light": "#ffffff", "dark": "#09090b"}
LEGACY_DEFAULT_ICON_SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="32" height="32"><rect width="100" height="100" rx="22" fill="#F9F9FB"/><path d="M 32 25 L 56 25 C 68 25 74 33 74 44 C 74 55 68 63 56 63 L 44 63 L 44 75" fill="none" stroke="currentColor" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/><path d="M 44 37 L 55 37 C 62 37 65 40 65 44 C 65 48 62 51 55 51 Z" fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/><line x1="32" y1="25" x2="32" y2="75" stroke="currentColor" stroke-width="6" stroke-linecap="round"/></svg>'
_SAFE_SLUG = re.compile(r"[^\w\-\u4e00-\u9fff]+", re.UNICODE)
_BOOLS = {"true": True, "false": False, "yes": True, "no": False}


from .i18n import get_current_language, normalize_locale, resolve_language, set_current_language, t


class ConfigError(RuntimeError):
    """A configuration file exists but cannot safely be used."""


@dataclass
class PaperConfig:
    posts_dir: Path
    site_dir: Path
    git_remote: str = ""
    editor: str = "default"
    deploy: str = "auto"
    site_name: str = DEFAULT_SITE_NAME
    site_url: str = ""
    og_image: str = ""
    color: str = DEFAULT_COLOR
    icon: str = DEFAULT_ICON
    image_radius: int = DEFAULT_IMAGE_RADIUS
    compress: bool = True
    language: str = "auto"
    schema_version: int = CONFIG_SCHEMA_VERSION
    config_path: Path | None = field(default=None, repr=False, compare=False)

    @property
    def output_dir(self) -> Path:
        return self.site_dir / "out"

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("config_path", None)
        data["postsDir"] = str(data.pop("posts_dir"))
        data["siteDir"] = str(data.pop("site_dir"))
        data["gitRemote"] = data.pop("git_remote")
        data["siteName"] = data.pop("site_name")
        data["siteUrl"] = data.pop("site_url")
        data["ogImage"] = data.pop("og_image")
        data["imageRadius"] = data.pop("image_radius")
        data["language"] = self.language
        data["schemaVersion"] = data.pop("schema_version")
        return data


@dataclass(frozen=True)
class Post:
    slug: str
    title: str
    date: str
    published: bool
    description: str
    content: str
    source_path: Path
    modified_time: float
    modified_date: str
    og_image: str = ""
    i18n: str = ""


@dataclass(frozen=True)
class GitRemoteInfo:
    """Parsed GitHub repository identity stored in canonical SSH form."""

    ssh_url: str
    owner: str
    repo: str

    @property
    def is_user_pages(self) -> bool:
        return self.repo.lower() == f"{self.owner.lower()}.github.io"

    @property
    def pages_url(self) -> str:
        if self.is_user_pages:
            return f"https://{self.owner}.github.io"
        return f"https://{self.owner}.github.io/{self.repo}"

    @property
    def pages_settings_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}/settings/pages"


def paper_home() -> Path:
    return Path(os.environ.get("PAPER_HOME", Path.home() / ".paper")).expanduser()


def config_path() -> Path:
    return paper_home() / "config.json"


def _legacy_config_paths() -> Iterable[Path]:
    if "PAPER_HOME" in os.environ:
        return
    yield Path.home() / ".paper-config.json"
    yield Path.cwd() / ".paper-config.json"


def _default_config(posts_dir: Path | None = None) -> PaperConfig:
    return PaperConfig(
        posts_dir=(posts_dir or (Path.home() / "Documents" / "Paper" / "posts")).expanduser().resolve(),
        site_dir=(paper_home() / "site").resolve(),
        config_path=config_path(),
    )


def _path_value(value: Any, fallback: Path) -> Path:
    if not value:
        return fallback
    return Path(str(value)).expanduser().resolve()


def _bool_value(value: Any, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in _BOOLS:
        return _BOOLS[value.strip().lower()]
    return fallback


def image_radius_value(value: Any, fallback: int = DEFAULT_IMAGE_RADIUS) -> int:
    """Read a corner radius in pixels, ignoring anything outside the supported range."""

    if isinstance(value, bool):
        return fallback
    if isinstance(value, int | float):
        candidate = int(value)
    elif isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        candidate = int(value.strip())
    else:
        return fallback
    if 0 <= candidate <= MAX_IMAGE_RADIUS:
        return candidate
    return fallback


def load_config(*, create: bool = False) -> PaperConfig:
    """Load the single-site config, migrating the old flat config once."""

    target = config_path()
    source = target if target.exists() else next(
        (candidate for candidate in _legacy_config_paths() if candidate.exists()), None
    )
    loaded: dict[str, Any] = {}
    if source:
        try:
            loaded = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise ConfigError(f"Paper 配置无法读取或不是有效 JSON：{source}") from None

    defaults = _default_config()
    loaded_icon = str(loaded.get("icon") or DEFAULT_ICON)
    if loaded_icon == LEGACY_DEFAULT_ICON_SVG:
        loaded_icon = DEFAULT_ICON
    result = PaperConfig(
        posts_dir=_path_value(loaded.get("postsDir") or loaded.get("posts_dir"), defaults.posts_dir),
        site_dir=_path_value(loaded.get("siteDir") or loaded.get("repoDir") or loaded.get("site_dir"), defaults.site_dir),
        git_remote=str(loaded.get("gitRemote") or loaded.get("git_remote") or ""),
        editor=str(loaded.get("editor") or "default"),
        deploy=str(loaded.get("deploy") or "auto"),
        site_name=str(loaded.get("siteName") or loaded.get("site_name") or DEFAULT_SITE_NAME),
        site_url=str(loaded.get("siteUrl") or loaded.get("site_url") or ""),
        og_image=str(loaded.get("ogImage") or loaded.get("og_image") or ""),
        color=str(loaded.get("color") or DEFAULT_COLOR),
        icon=loaded_icon,
        image_radius=image_radius_value(loaded.get("imageRadius", loaded.get("image_radius"))),
        compress=_bool_value(loaded.get("compress"), True),
        language=str(loaded.get("language") or "auto"),
        schema_version=CONFIG_SCHEMA_VERSION,
        config_path=target,
    )
    if create and source and source != target:
        save_config(result)
        backup = source.with_suffix(source.suffix + ".bak")
        try:
            shutil.copy2(source, backup)
        except OSError:
            pass
    elif create and not target.exists():
        save_config(result)
    return result


def _detect_git_remote(dir_path: Path) -> str:
    """Read origin URL from .git/config without invoking external processes."""
    git_dir = dir_path / ".git"
    if git_dir.is_file():
        try:
            line = git_dir.read_text(encoding="utf-8").strip()
            if line.startswith("gitdir:"):
                git_dir = (dir_path / line.removeprefix("gitdir:").strip()).resolve()
        except OSError:
            pass
    config_file = git_dir / "config" if git_dir.is_dir() else None
    if not config_file or not config_file.is_file():
        return ""
    try:
        content = config_file.read_text(encoding="utf-8")
        in_remote_origin = False
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                in_remote_origin = (stripped.lower() == '[remote "origin"]')
            elif in_remote_origin and stripped.startswith("url ="):
                return stripped.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def _has_github_pages_actions(dir_path: Path) -> bool:
    """Check if repository has a GitHub Actions workflow deploying to Pages."""
    workflows_dir = dir_path / ".github" / "workflows"
    if not workflows_dir.is_dir():
        return False
    for wf in workflows_dir.glob("*.y*ml"):
        try:
            text = wf.read_text(encoding="utf-8")
            if "deploy-pages" in text or "upload-pages-artifact" in text:
                return True
        except OSError:
            pass
    return False


def load_local_config(target_dir: Path | str = ".") -> PaperConfig:
    """Load config for a specific directory, prioritizing local project files."""
    base_dir = Path(target_dir).expanduser().resolve()
    candidates = [
        base_dir / ".paper-config.json",
        base_dir / "paper-config.json",
        base_dir / "paper.config.json",
        base_dir / ".paper" / "config.json",
    ]
    cfg_file = next((c for c in candidates if c.is_file()), None)
    loaded: dict[str, Any] = {}
    if cfg_file:
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise ConfigError(f"Paper 本地配置无法读取或不是有效 JSON：{cfg_file}") from None

    posts_sub = base_dir / "posts"
    has_root_md = any(base_dir.glob("*.md")) if base_dir.is_dir() else False
    if posts_sub.is_dir():
        default_posts_dir = posts_sub
    elif has_root_md:
        default_posts_dir = base_dir
    else:
        default_posts_dir = posts_sub
    target_config_path = cfg_file or (base_dir / ".paper-config.json")

    loaded_icon = str(loaded.get("icon") or DEFAULT_ICON)
    if loaded_icon == LEGACY_DEFAULT_ICON_SVG:
        loaded_icon = DEFAULT_ICON

    raw_site_dir = loaded.get("siteDir") or loaded.get("site_dir")
    if raw_site_dir and not str(raw_site_dir).startswith(str(paper_home())):
        site_dir = _path_value(raw_site_dir, base_dir)
    else:
        site_dir = base_dir

    detected_remote = _detect_git_remote(base_dir)
    git_remote = str(loaded.get("gitRemote") or loaded.get("git_remote") or detected_remote)

    return PaperConfig(
        posts_dir=_path_value(loaded.get("postsDir") or loaded.get("posts_dir"), default_posts_dir),
        site_dir=site_dir,
        git_remote=git_remote,
        editor=str(loaded.get("editor") or "default"),
        deploy=str(loaded.get("deploy") or "auto"),
        site_name=str(loaded.get("siteName") or loaded.get("site_name") or DEFAULT_SITE_NAME),
        site_url=str(loaded.get("siteUrl") or loaded.get("site_url") or ""),
        og_image=str(loaded.get("ogImage") or loaded.get("og_image") or ""),
        color=str(loaded.get("color") or DEFAULT_COLOR),
        icon=loaded_icon,
        image_radius=image_radius_value(loaded.get("imageRadius", loaded.get("image_radius"))),
        compress=_bool_value(loaded.get("compress"), True),
        language=str(loaded.get("language") or "auto"),
        schema_version=CONFIG_SCHEMA_VERSION,
        config_path=target_config_path,
    )


def save_config(config: PaperConfig | None = None, **changes: Any) -> PaperConfig:
    current = config or load_config()
    target_path = current.config_path or config_path()
    values = {
        "posts_dir": current.posts_dir,
        "site_dir": current.site_dir,
        "git_remote": current.git_remote,
        "editor": current.editor,
        "deploy": current.deploy,
        "site_name": current.site_name,
        "site_url": current.site_url,
        "og_image": current.og_image,
        "color": current.color,
        "icon": current.icon,
        "image_radius": current.image_radius,
        "compress": current.compress,
        "language": current.language,
        "schema_version": CONFIG_SCHEMA_VERSION,
        "config_path": target_path,
    }
    aliases = {
        "postsDir": "posts_dir", "siteDir": "site_dir", "repoDir": "site_dir",
        "gitRemote": "git_remote", "siteName": "site_name", "siteUrl": "site_url",
        "ogImage": "og_image",
        "imageRadius": "image_radius",
        "language": "language", "lang": "language",
        "schemaVersion": "schema_version",
    }
    for key, value in changes.items():
        values[aliases.get(key, key)] = value
    result = PaperConfig(
        posts_dir=Path(values["posts_dir"]).expanduser().resolve(),
        site_dir=Path(values["site_dir"]).expanduser().resolve(),
        git_remote=str(values["git_remote"]),
        editor=str(values["editor"]),
        deploy=str(values["deploy"]),
        site_name=str(values["site_name"]),
        site_url=str(values["site_url"]),
        og_image=str(values["og_image"]),
        color=str(values["color"]),
        icon=str(values["icon"]),
        image_radius=image_radius_value(values["image_radius"]),
        compress=bool(values["compress"]),
        language=str(values["language"]),
        schema_version=CONFIG_SCHEMA_VERSION,
        config_path=target_path,
    )
    target = result.config_path
    assert target is not None
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result.to_json(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


@dataclass(frozen=True)
class RegisteredProject:
    """A local project whose config file is linked into the global Paper home."""

    name: str
    path: Path
    config_path: Path
    link_path: Path
    config: PaperConfig


def projects_registry_dir() -> Path:
    """Global directory that mirrors every registered local project config."""

    return paper_home() / PROJECTS_DIRNAME


def _project_link_name(base_dir: Path) -> str:
    digest = hashlib.sha1(str(base_dir).encode("utf-8")).hexdigest()[:8]
    safe_name = _SAFE_SLUG.sub("-", base_dir.name).strip("-") or "project"
    return f"{safe_name[:48]}-{digest}.json"


def _project_root_for_config(config_file: Path) -> Path:
    parent = config_file.parent
    return parent.parent if parent.name == ".paper" else parent


def register_project(config: PaperConfig) -> Path | None:
    """Symlink a local project's config into the global registry directory.

    The registry stores links instead of copies, so a project that is deleted
    or moved simply leaves a dangling link behind and drops out of
    :func:`registered_projects` without any extra bookkeeping.
    """

    config_file = config.config_path
    if config_file is None:
        return None
    config_file = Path(config_file).expanduser()
    if not config_file.is_file():
        try:
            save_config(config)
        except (OSError, ConfigError):
            return None
    try:
        resolved_config = config_file.resolve()
        base_dir = _project_root_for_config(resolved_config)
        registry = projects_registry_dir()
        registry.mkdir(parents=True, exist_ok=True)
        link_path = registry / _project_link_name(base_dir)
        if link_path.is_symlink():
            try:
                if Path(os.readlink(link_path)).expanduser().resolve() == resolved_config:
                    return link_path
            except (OSError, RuntimeError):
                pass
            link_path.unlink()
        elif link_path.exists():
            link_path.unlink()
        link_path.symlink_to(resolved_config)
    except (OSError, RuntimeError):
        return None
    return link_path


def registered_projects() -> list[RegisteredProject]:
    """List the live projects in the registry, ignoring dangling links."""

    registry = projects_registry_dir()
    if not registry.is_dir():
        return []
    try:
        links = sorted(registry.iterdir())
    except OSError:
        return []
    projects: list[RegisteredProject] = []
    seen: set[Path] = set()
    for link in links:
        if link.name.startswith("."):
            continue
        try:
            target = link.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if not target.is_file():
            continue
        base_dir = _project_root_for_config(target)
        if not base_dir.is_dir() or base_dir in seen:
            continue
        try:
            config = load_local_config(base_dir)
        except ConfigError:
            continue
        seen.add(base_dir)
        projects.append(
            RegisteredProject(
                name=base_dir.name,
                path=base_dir,
                config_path=config.config_path or target,
                link_path=link,
                config=config,
            )
        )
    projects.sort(key=lambda project: (project.name.lower(), str(project.path)))
    return projects


def _parse_scalar(value: str) -> Any:
    stripped = value.strip().strip('"\'')
    lower = stripped.lower()
    if lower in _BOOLS:
        return _BOOLS[lower]
    return stripped


def _frontmatter_end(lines: list[str]) -> int | None:
    if not lines or lines[0].strip() != "---":
        return None
    return next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)


def parse_frontmatter(source: str) -> tuple[dict[str, Any], str]:
    """Parse the deliberately small, documented Paper frontmatter profile."""

    source = source.removeprefix("\ufeff")
    if not source.startswith("---"):
        return {"published": False}, source.strip()
    lines = source.splitlines()
    closing = _frontmatter_end(lines)
    if closing is None:
        return {"published": False}, source.strip()
    metadata: dict[str, Any] = {"published": False}
    for line in lines[1:closing]:
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        metadata[key] = value.strip().strip('"\'') if key == "i18n" else _parse_scalar(value)
    body = "\n".join(lines[closing + 1:]).strip()
    return metadata, body


_formatter = HtmlFormatter(nowrap=True, style="default") if HtmlFormatter else None


def _highlight(code: str, language: str, _attrs: str) -> str:
    if not language or get_lexer_by_name is None or pygments_highlight is None or _formatter is None:
        return html.escape(code)
    try:
        lexer = get_lexer_by_name(language)
    except ClassNotFound:
        return html.escape(code)
    highlighted = pygments_highlight(code, lexer, _formatter)
    return f'<span class="syntax-highlight">{highlighted}</span>'


def _task_list_transform(rendered: str) -> str:
    pattern = re.compile(r"<li>\[([ xX])\]\s*")

    def replace(match: re.Match[str]) -> str:
        checked = " checked" if match.group(1).lower() == "x" else ""
        return f'<li class="task-list-item"><input type="checkbox" disabled{checked}> '

    return pattern.sub(replace, rendered)


def _preserve_top_level_blank_lines(state: Any) -> None:
    """Insert up to two visible spacer tokens between top-level source blocks."""

    if Token is None:
        return
    blocks = [
        (index, token)
        for index, token in enumerate(state.tokens)
        if token.level == 0 and token.map is not None and token.nesting != -1
    ]
    lines = state.src.splitlines()
    inserts: list[tuple[int, list[Any]]] = []
    for (_previous_index, _previous), (current_index, current) in zip(blocks, blocks[1:]):
        idx = current.map[0] - 1
        blank_lines = 0
        while idx >= 0 and not lines[idx].strip():
            blank_lines += 1
            idx -= 1
        spacers = []
        for _ in range(min(blank_lines, 2)):
            spacer = Token("html_block", "", 0)
            spacer.content = '<div class="markdown-blank-line" aria-hidden="true"></div>\n'
            spacers.append(spacer)
        if spacers:
            inserts.append((current_index, spacers))
    for index, spacers in reversed(inserts):
        state.tokens[index:index] = spacers


_IMAGE_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".bmp",
    ".avif",
    ".ico",
    ".tif",
    ".tiff",
}

# Paper image hints: `w=`/`width=`, `h=`/`height=`, `r=`/`radius=` plus bare `600x400`
# size tokens. They are read from a `?`/`#` token bag or an Obsidian-style alt suffix.
_IMAGE_HINT_KEYS = {
    "w": "width",
    "width": "width",
    "h": "height",
    "height": "height",
    "r": "radius",
    "radius": "radius",
}
_IMAGE_ALIGN_WORDS = {
    "left": "left",
    "align-left": "left",
    "right": "right",
    "align-right": "right",
    "center": "center",
    "align-center": "center",
}
_IMAGE_SIZE_TOKEN = re.compile(r"(\d{1,5})(?:[x×](\d{1,5}))?")
_IMAGE_FULL_RADIUS = "full"
_IMAGE_FULL_RADIUS_WORDS = {"full", "circle", "pill"}


def _parse_image_hint_tokens(tokens: Iterable[str]) -> tuple[dict[str, str], list[str], str | None]:
    """Read Paper image hints and alignment words out of one `&`/`,` separated token bag."""

    hints: dict[str, str] = {}
    remaining: list[str] = []
    align: str | None = None
    for raw in tokens:
        token = raw.strip()
        if not token:
            continue
        lowered = token.lower()
        if lowered in _IMAGE_ALIGN_WORDS:
            align = _IMAGE_ALIGN_WORDS[lowered]
            continue
        key, separator, value = token.partition("=")
        target = _IMAGE_HINT_KEYS.get(key.strip().lower()) if separator else "size"
        value = value.strip().lower()
        if target is None:
            remaining.append(token)
            continue
        if target == "size":
            size = _IMAGE_SIZE_TOKEN.fullmatch(lowered)
            if not size:
                remaining.append(token)
                continue
            width, height = size.group(1), size.group(2)
            if width and int(width) <= MAX_IMAGE_DIMENSION:
                hints.setdefault("width", str(int(width)))
            if height and int(height) <= MAX_IMAGE_DIMENSION:
                hints.setdefault("height", str(int(height)))
        elif target == "radius":
            if value in _IMAGE_FULL_RADIUS_WORDS:
                hints["radius"] = _IMAGE_FULL_RADIUS
            elif value.isdigit() and int(value) <= MAX_IMAGE_RADIUS:
                hints["radius"] = value
            else:
                remaining.append(token)
        elif value.isdigit() and 0 < int(value) <= MAX_IMAGE_DIMENSION:
            hints[target] = value
        else:
            remaining.append(token)
    return hints, remaining, align


def _split_image_reference(src: str) -> tuple[str, list[str], list[str]]:
    """Split an image reference into its path plus the raw `?`/`#` token bags."""

    head, _, fragment = src.partition("#")
    path, _, query = head.partition("?")
    return (
        path,
        [token for token in re.split(r"[&,;]", query)] if query else [],
        [token for token in re.split(r"[&,;]", fragment)] if fragment else [],
    )


def _extract_image_hints(src: str, *, remote: bool) -> tuple[dict[str, str], str | None, str]:
    """Return the hints carried by an image reference together with a cleaned src.

    Local files never need a query string or a fragment, so both are removed and every
    token may carry a hint. Remote references keep their query untouched because `?w=`
    often belongs to the image service; only `#` hints are read there.
    """

    path, query_tokens, fragment_tokens = _split_image_reference(src)
    if not remote:
        hints, _leftover, align = _parse_image_hint_tokens([*query_tokens, *fragment_tokens])
        return hints, align, path
    hints, remaining, align = _parse_image_hint_tokens(fragment_tokens)
    if not hints and align is None and remaining == fragment_tokens and not query_tokens:
        return hints, align, src
    cleaned = path
    if query_tokens:
        cleaned += "?" + "&".join(query_tokens)
    if remaining:
        cleaned += "#" + "&".join(remaining)
    return hints, align, cleaned


def _split_alt_hints(alt: str) -> tuple[str, dict[str, str], str | None]:
    """Read Obsidian-style trailing `|600x400` / `|r=16` hints from standard Markdown alt text."""

    hints: dict[str, str] = {}
    align: str | None = None
    parts = alt.split("|")
    while len(parts) > 1:
        parsed, remaining, token_align = _parse_image_hint_tokens([parts[-1]])
        if remaining or not (parsed or token_align):
            break
        for key, value in parsed.items():
            hints.setdefault(key, value)
        if token_align and align is None:
            align = token_align
        parts.pop()
    return "|".join(parts), hints, align


def _copy_local_image(source: Path, posts_dir: Path, *, suffixes: set[str] = _IMAGE_SUFFIXES) -> str | None:
    """Copy one validated image source into Paper's managed assets directory."""

    if source.is_symlink():
        return None
    source = source.resolve()
    if not source.is_file() or source.suffix.lower() not in suffixes:
        return None
    assets_dir = posts_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    target = assets_dir / source.name
    if target.exists():
        try:
            if target.resolve() == source:
                return target.name
            if suffixes == VIDEO_SUFFIXES:
                with source.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                with target.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() == digest:
                        return target.name
                digest = digest[:8]
            else:
                if target.read_bytes() == source.read_bytes():
                    return target.name
                digest = hashlib.sha256(source.read_bytes()).hexdigest()[:8]
        except OSError:
            return None
        target = assets_dir / f"{source.stem}-{digest}{source.suffix}"
    shutil.copy2(source, target)
    return target.name


def _import_local_image(src: str, posts_dir: Path, *, suffixes: set[str] = _IMAGE_SUFFIXES) -> str | None:
    """Copy a local image referenced in Markdown into posts/assets and return its new relative src.

    Returns None when the path is not a readable regular image file, so the original
    reference is left untouched rather than failing the whole build.
    """

    clean = unquote(src.split("?")[0].split("#")[0])
    if not clean:
        return None
    candidate = Path(clean)
    base = posts_dir.resolve()
    source = candidate if candidate.is_absolute() else base / candidate
    if suffixes == VIDEO_SUFFIXES and any(path.is_symlink() for path in (source, *source.parents)):
        return None
    return _copy_local_image(source, posts_dir, suffixes=suffixes)


def _import_obsidian_image(src: str, posts_dir: Path, *, suffixes: set[str] = _IMAGE_SUFFIXES) -> str | None:
    """Resolve an Obsidian attachment strictly within the linked posts directory."""

    clean = unquote(src.split("?", 1)[0].split("#", 1)[0])
    candidate = Path(clean)
    base = posts_dir.resolve()
    if not clean or candidate.is_absolute() or ".." in candidate.parts:
        return None
    if candidate.parent == Path("."):
        content_matches = [
            path for path in base.rglob(candidate.name)
            if "assets" not in path.relative_to(base).parts
        ]
        matches = content_matches
        if not matches:
            assets = base / "assets"
            matches = list(assets.rglob(candidate.name)) if assets.is_dir() else []
        if len(matches) > 1:
            locations = "、".join(str(path.relative_to(base)) for path in matches)
            kind = "视频" if suffixes == VIDEO_SUFFIXES else "图片"
            raise ValueError(f"Obsidian {kind}名称不唯一：{candidate.name}（{locations}）")
        if not matches:
            return None
        source = matches[0]
    else:
        source = base / candidate
    current = base
    for part in candidate.parts if candidate.parent != Path(".") else source.relative_to(base).parts:
        current = current / part
        if current.is_symlink():
            return None
    try:
        source.resolve().relative_to(base)
    except ValueError:
        return None
    return _copy_local_image(source, posts_dir, suffixes=suffixes)


def _obsidian_image_rule(state: Any, silent: bool) -> bool:
    """Parse Obsidian image embeds while leaving note embeds as plain text."""

    start = state.pos
    if not state.src.startswith("![[", start):
        return False
    end = state.src.find("]]", start + 3)
    if end < 0 or "\n" in state.src[start:end]:
        return False
    inner = state.src[start + 3:end]
    parts = [p.strip() for p in inner.split("|") if p.strip()]
    if not parts:
        return False
    target = parts[0]
    if Path(target.split("#", 1)[0]).suffix.lower() not in _IMAGE_SUFFIXES | VIDEO_SUFFIXES:
        return False
    if not silent:
        token = state.push("image", "img", 0)
        token.attrs = {"src": target, "alt": ""}
        modifiers = parts[1:]
        align = None
        label = Path(target).name

        for mod in modifiers:
            mod_lower = mod.lower()
            if mod_lower in {"left", "right", "center"}:
                align = mod_lower
            elif mod_lower in {"align-left", "align-right", "align-center"}:
                align = mod_lower.removeprefix("align-")
            elif is_video_reference(target) and (mod_lower in {"autoplay", "loop", "preload=none", "preload=metadata", "preload=auto"} or mod_lower.startswith("poster=")):
                continue
            else:
                hints, leftover, _token_align = _parse_image_hint_tokens([mod])
                if hints and not leftover:
                    if "width" in hints:
                        token.attrSet("width", hints["width"])
                    if "height" in hints:
                        token.attrSet("height", hints["height"])
                    if "radius" in hints:
                        token.meta["paper_image_radius"] = hints["radius"]
                else:
                    label = mod

        if align:
            token.attrSet("data-align", align)
            token.attrSet("class", f"align-{align}")
            token.meta["paper_image_align"] = align

        alt = Token("text", "", 0)
        alt.content = label
        token.children = [alt]
        token.content = label
        token.meta["paper_obsidian_image"] = True
        token.meta["paper_video_modifiers"] = modifiers
    state.pos = end + 2
    return True


def _math_inline_rule(state: Any, silent: bool) -> bool:
    pos = state.pos
    src = state.src
    if src[pos] != "$":
        return False
    if pos > 0 and src[pos - 1] == "\\":
        return False

    is_double = (pos + 1 < len(src) and src[pos + 1] == "$")
    marker = "$$" if is_double else "$"
    start = pos + len(marker)

    if start >= len(src) or src[start] in " \t\n":
        return False

    end = src.find(marker, start)
    while end != -1:
        if src[end - 1] != "\\":
            break
        end = src.find(marker, end + 1)
    if end == -1:
        return False

    if src[end - 1] in " \t\n":
        return False

    content = src[start:end]
    if "\n\n" in content:
        return False

    if not silent:
        token = state.push("math_inline", "span", 0)
        token.markup = marker
        token.content = content
    state.pos = end + len(marker)
    return True


def _math_block_rule(state: Any, startLine: int, endLine: int, silent: bool) -> bool:
    pos = state.bMarks[startLine] + state.tShift[startLine]
    max_pos = state.eMarks[startLine]
    line_text = state.src[pos:max_pos].strip()

    if not line_text.startswith("$$"):
        return False

    # Single-line block: $$ ... $$
    if len(line_text) >= 4 and line_text.endswith("$$") and line_text != "$$":
        if silent:
            return True
        content = line_text[2:-2].strip()
        state.line = startLine + 1
        token = state.push("math_block", "div", 0)
        token.block = True
        token.content = content
        token.map = [startLine, state.line]
        return True

    # Multi-line block: scan for closing $$
    next_line = startLine
    found = False
    while True:
        next_line += 1
        if next_line >= endLine:
            break
        p = state.bMarks[next_line] + state.tShift[next_line]
        m = state.eMarks[next_line]
        cur_line = state.src[p:m].strip()
        if cur_line == "$$" or cur_line.endswith("$$"):
            found = True
            break

    if not found:
        return False
    if silent:
        return True

    lines = []
    first_rest = line_text[2:].strip()
    if first_rest:
        lines.append(first_rest)
    for l in range(startLine + 1, next_line):
        p = state.bMarks[l] + state.tShift[l]
        m = state.eMarks[l]
        lines.append(state.src[p:m])
    last_line = state.src[state.bMarks[next_line] + state.tShift[next_line]:state.eMarks[next_line]].strip()
    last_rest = last_line[:-2].strip()
    if last_rest:
        lines.append(last_rest)

    content = "\n".join(lines)
    state.line = next_line + 1
    token = state.push("math_block", "div", 0)
    token.block = True
    token.content = content
    token.map = [startLine, state.line]
    return True


def _render_math_inline(
    _renderer: Any, tokens: list[Any], index: int, _options: Any, _env: Any
) -> str:
    content = html.escape(tokens[index].content)
    markup = tokens[index].markup
    cls = "math math-inline" if markup == "$" else "math math-display"
    return f'<span class="{cls}">{markup}{content}{markup}</span>'


def _render_math_block(
    _renderer: Any, tokens: list[Any], index: int, _options: Any, _env: Any
) -> str:
    content = html.escape(tokens[index].content)
    return f'<div class="math math-block">$$\n{content}\n$$</div>\n'


def _render_missing_image(
    _renderer: Any, tokens: list[Any], index: int, _options: Any, _env: Any
) -> str:
    filename = html.escape(tokens[index].content)
    text = t("image_not_found", filename=filename)
    return f'<span class="missing-image" role="img">{text}</span>'


def _is_pure_multi_image_paragraph(children: list[Any] | None) -> tuple[bool, list[Any]]:
    """Check if inline children consist only of 2+ images (or linked images) and optional whitespace/breaks."""
    if not children:
        return False, []

    image_count = 0
    cleaned: list[Any] = []
    in_link = False
    link_tokens: list[Any] = []
    has_image_in_current_link = False

    for child in children:
        if child.type in {"image", "paper_missing_image"}:
            image_count += 1
            if in_link:
                has_image_in_current_link = True
                link_tokens.append(child)
            else:
                cleaned.append(child)
        elif child.type == "link_open":
            if in_link:
                return False, children
            in_link = True
            link_tokens = [child]
            has_image_in_current_link = False
        elif child.type == "link_close":
            if not in_link or not has_image_in_current_link:
                return False, children
            link_tokens.append(child)
            cleaned.extend(link_tokens)
            in_link = False
            link_tokens = []
        elif child.type in {"softbreak", "hardbreak"}:
            continue
        elif child.type == "text":
            if not child.content.strip():
                continue
            return False, children
        else:
            return False, children

    if in_link or image_count < 2:
        return False, children

    return True, cleaned


def render_markdown(
    source: str,
    *,
    asset_base: str = "/assets/",
    base_path: str = "",
    posts_dir: Path | None = None,
) -> str:
    """Render the Paper Markdown Profile with only sanitized iframe HTML allowed.

    When posts_dir is given, local image references (absolute or relative paths)
    are copied into posts/assets so the built site can serve them.
    When base_path is provided (e.g. for GitHub Pages project sites), root-relative
    internal links in Markdown are prefixed automatically.
    """

    if MarkdownIt is None:
        raise RuntimeError("Paper 的 Markdown 运行依赖未安装；请重新安装 Paper，不要手动运行 pip。")
    parser = MarkdownIt("js-default", {"highlight": _highlight, "breaks": True})
    parser.enable(["table", "strikethrough"])
    parser.block.ruler.before("fence", "paper_iframe", iframe_block, {"alt": ["paragraph", "reference", "blockquote", "list"]})
    parser.inline.ruler.before("escape", "paper_math_inline", _math_inline_rule)
    parser.block.ruler.before("fence", "paper_math_block", _math_block_rule, {"alt": ["paragraph", "reference", "blockquote", "list"]})
    parser.core.ruler.after("block", "paper_blank_lines", _preserve_top_level_blank_lines)
    parser.inline.ruler.before("image", "paper_obsidian_image", _obsidian_image_rule)
    parser.add_render_rule("paper_missing_image", _render_missing_image)
    parser.add_render_rule("math_inline", _render_math_inline)
    parser.add_render_rule("math_block", _render_math_block)

    normalized_asset_base = "/" + asset_base.strip("/") + "/"
    inferred_base = base_path.rstrip("/")
    if not inferred_base and asset_base.strip("/") not in {"assets", ""}:
        inferred_base = "/" + asset_base.strip("/").removesuffix("/assets").removesuffix("assets").strip("/")
        if inferred_base == "/":
            inferred_base = ""

    import_dir = posts_dir.resolve() if posts_dir is not None else None

    def decorate_links(state: Any) -> None:
        for token in state.tokens:
            for child in token.children or []:
                if child.type == "image":
                    src = child.attrGet("src") or ""
                    if is_video_reference(src):
                        child.type = "paper_video"
                        child.content = render_video(
                            child, asset_base=normalized_asset_base, posts_dir=import_dir,
                            import_local=lambda ref: _import_local_image(ref, import_dir, suffixes=VIDEO_SUFFIXES),
                            import_obsidian=lambda ref: _import_obsidian_image(ref, import_dir, suffixes=VIDEO_SUFFIXES),
                            import_poster_local=lambda ref: _import_local_image(ref, import_dir),
                            import_poster_obsidian=lambda ref: _import_obsidian_image(ref, import_dir),
                        )
                        child.children = None
                        continue
                    local_src = src.removeprefix("./")
                    is_obsidian = bool(child.meta.get("paper_obsidian_image"))
                    remote = src.startswith(("http://", "https://", "//"))
                    hints: dict[str, str] = {}
                    align = child.meta.get("paper_image_align")
                    clean_src = src

                    # 尺寸与圆角提示：本地图片可用 ?w=600&h=400&r=16 或 #w=600，远程图片用 #。
                    if not src.startswith(("data:", "#")):
                        url_hints, url_align, clean_src = _extract_image_hints(src, remote=remote)
                        hints.update(url_hints)
                        align = align or url_align
                        local_src = clean_src.removeprefix("./")

                    if not is_obsidian:
                        raw_alt = child.content or ""
                        label, alt_hints, alt_align = _split_alt_hints(raw_alt)
                        for key, value in alt_hints.items():
                            hints.setdefault(key, value)
                        align = align or alt_align
                        if label != raw_alt:
                            child.content = label
                            text_token = Token("text", "", 0)
                            text_token.content = label
                            child.children = [text_token]

                    # Obsidian 嵌入已把尺寸写进属性，这里统一收拢成提示再重新输出。
                    for attribute in ("width", "height"):
                        existing = child.attrGet(attribute)
                        if existing and existing.isdigit() and 0 < int(existing) <= MAX_IMAGE_DIMENSION:
                            hints.setdefault(attribute, str(int(existing)))
                    if "radius" not in hints and child.meta.get("paper_image_radius"):
                        hints["radius"] = str(child.meta["paper_image_radius"])

                    if remote:
                        child.attrSet("referrerpolicy", "no-referrer")
                        if clean_src != src:
                            child.attrSet("src", clean_src)
                    elif is_obsidian and import_dir is not None:
                        imported = _import_obsidian_image(local_src, import_dir)
                        if imported:
                            child.attrSet("src", normalized_asset_base + imported)
                        else:
                            child.type = "paper_missing_image"
                            child.tag = "span"
                            child.content = unquote(local_src)
                            child.attrs = {}
                            child.children = None
                            continue
                    elif local_src.startswith("assets/"):
                        child.attrSet("src", normalized_asset_base + local_src.removeprefix("assets/"))
                    elif import_dir is not None and not src.startswith(("//", "data:")):
                        imported = _import_local_image(local_src, import_dir)
                        if imported:
                            child.attrSet("src", normalized_asset_base + imported)

                    # 对齐由 hash 片段提供（image.png#left / image.png#right），已在提示解析中收拢。
                    if align:
                        child.attrSet("data-align", align)
                        existing_class = child.attrGet("class") or ""
                        if f"align-{align}" not in existing_class:
                            child.attrSet("class", f"{existing_class} align-{align}".strip())

                    width, height, radius = hints.get("width"), hints.get("height"), hints.get("radius")
                    if width:
                        child.attrSet("width", width)
                    if height:
                        child.attrSet("height", height)
                    styles: list[str] = []
                    if width and height:
                        styles.append(f"aspect-ratio: {width} / {height}")
                    elif height:
                        # 只给高度时高度属性会被 CSS 的 `height: auto` 覆盖，用内联样式锁定。
                        styles.append(f"height: {height}px")
                    if radius:
                        rounded = "9999px" if radius == _IMAGE_FULL_RADIUS else f"{radius}px"
                        styles.append(f"border-radius: {rounded}")
                    if styles:
                        child.attrSet("style", "; ".join(styles))
                    elif isinstance(child.attrs, dict):
                        child.attrs.pop("style", None)

                    child.attrSet("loading", "lazy")
                    child.attrSet("decoding", "async")
                elif child.type == "link_open":
                    href = child.attrGet("href") or ""
                    if href.startswith(("http://", "https://", "mailto:", "tel:")):
                        child.attrSet("target", "_blank")
                        child.attrSet("rel", "noopener noreferrer")
                    elif href.startswith("/") and not href.startswith("//"):
                        if inferred_base and not (href == inferred_base or href.startswith(inferred_base + "/")):
                            child.attrSet("href", inferred_base + href)

    def mark_inline_images(state: Any) -> None:
        def mark_line(children: list[Any]) -> None:
            has_text = any(
                child.type in {"text", "code_inline", "math_inline", "html_inline"}
                and child.content.strip()
                for child in children
            )
            if has_text:
                for child in children:
                    if child.type == "image":
                        child.attrJoin("class", "inline-image")

        for token in state.tokens:
            if token.type != "inline":
                continue
            line: list[Any] = []
            for child in token.children or []:
                if child.type in {"softbreak", "hardbreak"}:
                    mark_line(line)
                    line = []
                else:
                    line.append(child)
            mark_line(line)

    def wrap_multi_image_groups(state: Any) -> None:
        tokens = state.tokens
        for i, token in enumerate(tokens):
            if token.type == "paragraph_open":
                if (
                    i + 2 < len(tokens)
                    and tokens[i + 1].type == "inline"
                    and tokens[i + 2].type == "paragraph_close"
                ):
                    inline_token = tokens[i + 1]
                    is_multi, cleaned = _is_pure_multi_image_paragraph(inline_token.children)
                    if is_multi:
                        token.tag = "div"
                        token.attrSet("class", "image-group")
                        inline_token.children = cleaned
                        tokens[i + 2].tag = "div"

    parser.core.ruler.after("inline", "paper_links_and_images", decorate_links)
    parser.add_render_rule("paper_video", lambda renderer, tokens, idx, options, env: tokens[idx].content)
    parser.core.ruler.after("paper_links_and_images", "paper_inline_images", mark_inline_images)
    parser.core.ruler.after("paper_inline_images", "paper_multi_image_groups", wrap_multi_image_groups)
    rendered = parser.render(source)
    return _task_list_transform(rendered)


def _normalize_date(value: Any, fallback: str) -> str:
    if isinstance(value, _dt.date):
        return value.isoformat()
    text = str(value or "")
    return text[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", text) else fallback


def _slug_for(path: Path) -> str:
    slug = _SAFE_SLUG.sub("-", path.stem.lower()).strip("-")
    return slug or "post"


def _post_paths(posts_dir: Path) -> Iterable[Path]:
    for path in sorted(posts_dir.glob("*.md")):
        if path.name.lower() not in {"index.md", "readme.md"} and path.is_file():
            yield path


def _import_draft(path: Path) -> None:
    """Add Paper fields without reserializing an author's metadata or body."""
    original = path.lstat()
    if not stat.S_ISREG(original.st_mode) or original.st_nlink != 1:
        return
    raw = path.read_bytes().decode("utf-8")
    source = raw.removeprefix("\ufeff")
    newline = "\r\n" if "\r\n" in source else "\n"
    date = _dt.date.fromtimestamp(original.st_mtime).isoformat()
    fields = [f"date: {date}", "published: false"]
    if source.split("\n", 1)[0].strip() == "---":
        lines = source.splitlines(keepends=True)
        end = _frontmatter_end(lines)
        if end is None:
            return  # An unfinished header may still be open in the editor.
        keys = {line.split(":", 1)[0].strip() for line in lines[1:end] if ":" in line}
        if "i18n" in keys or "published" in keys:
            return
        if "date" in keys:
            fields = ["published: false"]
        updated = lines[0] + newline.join(fields) + newline + "".join(lines[1:])
    else:
        updated = newline.join(["---", *fields, "---", "", source])
    if raw.startswith("\ufeff"):
        updated = "\ufeff" + updated

    # Write next to the original, retaining its permissions and sorting date.
    if not os.access(path, os.W_OK):
        raise PermissionError(path)
    handle = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".paper-", delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(updated.encode("utf-8"))
        shutil.copystat(path, temporary)
        current = path.lstat()
        if (current.st_ino, current.st_ctime_ns) != (original.st_ino, original.st_ctime_ns):
            return  # The author changed this file while we were preparing it.
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def import_drafts(posts_dir: Path) -> list[tuple[Path, OSError | UnicodeError]]:
    """Import only untagged articles, leaving homepages and existing posts alone."""
    errors = []
    for path in _post_paths(posts_dir):
        try:
            _import_draft(path)
        except (OSError, UnicodeError) as error:
            errors.append((path, error))
    return errors


def discover_posts(posts_dir: Path, *, include_drafts: bool = True) -> list[Post]:
    posts_dir = posts_dir.expanduser().resolve()
    if not posts_dir.exists():
        return []
    result: list[Post] = []
    seen_slugs: dict[str, Path] = {}
    for source_path in _post_paths(posts_dir):
        metadata, body = parse_frontmatter(source_path.read_text(encoding="utf-8"))
        if "i18n" in metadata:
            continue
        modified_time = source_path.stat().st_mtime
        modified_date = _dt.date.fromtimestamp(modified_time).isoformat()
        fallback_date = modified_date
        slug = _slug_for(source_path)
        if slug in seen_slugs:
            raise ValueError(
                f"文章 slug 冲突：{seen_slugs[slug].name} 与 {source_path.name} 都生成了 {slug}"
            )
        seen_slugs[slug] = source_path
        post = Post(
            slug=slug,
            title=str(metadata.get("title") or source_path.stem),
            date=_normalize_date(metadata.get("date"), fallback_date),
            published=bool(metadata.get("published", False)),
            description=str(metadata.get("description") or ""),
            content=body,
            source_path=source_path,
            modified_time=modified_time,
            modified_date=modified_date,
            og_image=str(metadata.get("og_image") or metadata.get("ogImage") or ""),
        )
        if include_drafts or post.published:
            result.append(post)
    return sorted(result, key=lambda post: (post.modified_time, post.slug), reverse=True)


def discover_homepages(posts_dir: Path) -> list[Post]:
    """Treat tagged Markdown pages as homepage variants, independent of draft flags."""

    result: list[Post] = []
    seen: dict[str, Path] = {}
    for path in sorted(posts_dir.expanduser().resolve().glob("*.md")):
        if path.name.lower() in {"index.md", "readme.md"}:
            continue
        metadata, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        if "i18n" not in metadata:
            continue
        try:
            language = normalize_homepage_language(metadata["i18n"])
        except ValueError as error:
            raise ValueError(f"{path.name}: {error}") from error
        if language in seen:
            raise ValueError(t("homepage_language_duplicate", language=language, first=seen[language].name, second=path.name))
        seen[language] = path
        modified_time = path.stat().st_mtime
        modified_date = _dt.date.fromtimestamp(modified_time).isoformat()
        result.append(Post(
            slug=f"__home__:{language}", title=str(metadata.get("title") or path.stem),
            date=modified_date, published=True, description=str(metadata.get("description") or ""),
            content=body, source_path=path, modified_time=modified_time, modified_date=modified_date,
            og_image=str(metadata.get("og_image") or metadata.get("ogImage") or ""), i18n=language,
        ))
    return result


def create_homepage(config: PaperConfig, language: str) -> Path:
    """Copy the default homepage, preserving its body and metadata, without overwriting."""

    language = normalize_homepage_language(language)
    index_path = config.posts_dir / "index.md"
    source = index_path.read_text(encoding="utf-8") if index_path.exists() else DEFAULT_INDEX
    metadata, _body = parse_frontmatter(source)
    existing = {page.i18n: page.source_path for page in discover_homepages(config.posts_dir)}
    if "i18n" in metadata:
        existing[normalize_homepage_language(metadata["i18n"])] = index_path
    target = config.posts_dir / f"index.{language}.md"
    if language in existing or target.exists():
        raise ValueError(t("homepage_language_exists", language=language, path=existing.get(language, target)))
    lines = source.splitlines(keepends=True)
    closing = _frontmatter_end(lines)
    if closing is not None:
        header = "".join(line for line in lines[1:closing] if not re.match(r"^\s*i18n\s*:", line))
        source = f"---\ni18n: {language}\n{header}" + "".join(lines[closing:])
    else:
        source = f"---\ni18n: {language}\n---\n\n{source}"
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as output:
        output.write(source)
    return target


def set_post_published(source_path: Path, published: bool) -> None:
    """Update only the documented published flag while preserving the body."""

    source = source_path.read_text(encoding="utf-8")
    metadata, body = parse_frontmatter(source)
    metadata["published"] = published
    lines = ["---"]
    for key, value in metadata.items():
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        else:
            rendered = str(value)
            if re.search(r"[:#\n]", rendered):
                rendered = json.dumps(rendered, ensure_ascii=False)
        lines.append(f"{key}: {rendered}")
    lines.extend(["---", "", body, ""])
    source_path.write_text("\n".join(lines), encoding="utf-8")


def normalize_git_remote(value: str) -> GitRemoteInfo | None:
    """Normalize common GitHub remote forms to one canonical SSH URL.

    Accepts SSH (git@github.com:owner/repo[.git]), HTTPS/HTTP
    (https://github.com/owner/repo[.git]), a bare github.com/owner/repo,
    or owner/repo shorthand. Returns None for anything that is not a plain
    GitHub repository address, so callers can reject it safely.
    """

    raw = (value or "").strip()
    if not raw:
        return None
    for prefix in (
        "git@github.com:",
        "ssh://git@github.com/",
        "https://github.com/",
        "http://github.com/",
        "github.com/",
    ):
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
            break
    else:
        if "://" in raw or "git@" in raw or ":" in raw:
            return None
    path = raw.removesuffix(".git").strip("/")
    if not path or any(char.isspace() for char in path):
        return None
    if "?" in path or "#" in path:
        return None
    parts = path.split("/")
    if len(parts) != 2 or not all(parts):
        return None
    owner, repo = parts
    return GitRemoteInfo(
        ssh_url=f"git@github.com:{owner}/{repo}.git",
        owner=owner,
        repo=repo,
    )


def _base_path(config: PaperConfig) -> str:
    raw = config.site_url.strip()
    if not raw and config.git_remote:
        info = normalize_git_remote(config.git_remote)
        if info:
            return "" if info.is_user_pages else f"/{info.repo}"
        return ""
    parsed = urlparse(raw)
    return parsed.path.rstrip("/") if parsed.scheme else raw.rstrip("/")


def _site_root(config: PaperConfig) -> str:
    """Return the absolute public origin plus GitHub Pages base path when known."""

    raw = config.site_url.strip().rstrip("/")
    if raw:
        parsed = urlparse(raw)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}"
        return ""
    remote = config.git_remote.strip()
    if remote:
        info = normalize_git_remote(remote)
        if info:
            return info.pages_url
    return ""


def _href(config: PaperConfig, path: str) -> str:
    return f"{_base_path(config)}{path}" or "/"


def _absolute_href(config: PaperConfig, path: str) -> str:
    root = _site_root(config)
    return f"{root}{path}" if root else _href(config, path)


def _absolute_url(config: PaperConfig, href: str) -> str:
    """Resolve a generated root-relative URL without repeating the Pages base path."""

    parsed_href = urlparse(href)
    if parsed_href.scheme:
        return href
    root = _site_root(config)
    parsed_root = urlparse(root)
    if parsed_root.scheme and parsed_root.netloc and href.startswith("/"):
        return f"{parsed_root.scheme}://{parsed_root.netloc}{href}"
    if root:
        return f"{root}/{href.lstrip('/')}"
    return href


def _absolute_document_urls(config: PaperConfig, rendered: str) -> str:
    """Make local links and images portable outside the website in RSS readers."""

    pattern = re.compile(r'(?P<attribute>\b(?:href|src|poster))="(?P<url>/[^"#]*)"')

    def replace(match: re.Match[str]) -> str:
        absolute = _absolute_url(config, html.unescape(match.group("url")))
        return f'{match.group("attribute")}="{html.escape(absolute, quote=True)}"'

    return pattern.sub(replace, rendered)


def _feed_author(config: PaperConfig) -> str:
    info = normalize_git_remote(config.git_remote)
    return info.owner if info else ""


def _rss_date(value: str) -> str:
    try:
        parsed = _dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_dt.timezone.utc)
    return format_datetime(parsed.astimezone(_dt.timezone.utc), usegmt=True)


def _feed_icon_url(config: PaperConfig) -> str:
    favicon = _favicon_href(config)
    if favicon.startswith("data:"):
        return ""
    return _absolute_url(config, favicon)


def _css(config: PaperConfig) -> str:
    color = config.color if re.match(r"^#[0-9a-fA-F]{6}$", config.color) else DEFAULT_COLOR
    radius = image_radius_value(config.image_radius)
    legacy_css = """
:root {
  --primary: __PAPER_COLOR__;
  --bg: __THEME_LIGHT_BG__;
  --text: #111827;
  --subtext: #6b7280;
  --link: #111827;
  --link-underline: #374151;
  --border: #e5e7eb;
  --code-bg: #f9fafb;
  --image-radius: __PAPER_RADIUS__px;
  color-scheme: light;
}
:root[data-theme="dark"] {
  --bg: __THEME_DARK_BG__;
  --text: #e4e4e7;
  --subtext: #71717a;
  --link: #e4e4e7;
  --link-underline: #d1d5db;
  --border: #27272a;
  --code-bg: #18181b;
  color-scheme: dark;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme]) {
    --bg: __THEME_DARK_BG__;
    --text: #e4e4e7;
    --subtext: #71717a;
    --link: #e4e4e7;
    --link-underline: #d1d5db;
    --border: #27272a;
    --code-bg: #18181b;
    color-scheme: dark;
  }
}
/* 只在切换主题的那一瞬间挂上 .theme-transition，避免影响 hover 等既有过渡。 */
:root.theme-transition *, :root.theme-transition *::before, :root.theme-transition *::after { transition: background-color __THEME_TRANSITION__s ease-in-out, color __THEME_TRANSITION__s ease-in-out, border-color __THEME_TRANSITION__s ease-in-out, fill __THEME_TRANSITION__s ease-in-out, stroke __THEME_TRANSITION__s ease-in-out !important; }
@media (prefers-reduced-motion: reduce) { :root.theme-transition *, :root.theme-transition *::before, :root.theme-transition *::after { transition: none !important; } }
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  background-color: var(--bg);
  color: var(--text);
  line-height: 1.7;
  letter-spacing: 0.02em;
  padding: 4rem 2rem;
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  -webkit-font-smoothing: antialiased;
}
.container { flex: 1; max-width: 60ch; margin: 0 auto; width: 100%; }
header { margin-bottom: 2.25rem; }
h1 { font-size: 1.5rem; font-weight: 500; letter-spacing: -0.02em; margin-bottom: 1.25rem; color: var(--text); line-height: 1.3; position: relative; }
h2 { font-size: 0.875rem; font-weight: 500; letter-spacing: 0.05em; text-transform: uppercase; margin-top: 2.25rem; margin-bottom: 1rem; color: var(--subtext); }
h3 { font-size: 1.1rem; font-weight: 500; margin-top: 1.75rem; margin-bottom: 0.75rem; color: var(--text); }
p { margin-top: 1.25rem; margin-bottom: 1.25rem; color: var(--text); }
a { color: var(--text); cursor: pointer; text-decoration: underline; text-decoration-color: var(--link-underline); text-underline-offset: 3px; transition: color 0.15s ease, text-decoration-color 0.15s ease; }
a:hover { color: var(--primary); text-decoration-color: var(--primary); }
ul, ol { margin-left: 1.25rem; margin-top: 1rem; margin-bottom: 1.25rem; }
li { margin-bottom: 0.4rem; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace; font-size: 0.875em; padding: 0.2em 0.4em; border-radius: 4px; background-color: var(--code-bg); }
pre { background-color: var(--code-bg); padding: 1rem; border-radius: 6px; overflow-x: auto; margin-top: 1.25rem; margin-bottom: 1.25rem; border: 1px solid var(--border); }
pre code { padding: 0; background-color: transparent; }
blockquote { border-left: 2px solid var(--primary); padding-left: 1rem; color: var(--subtext); font-style: italic; margin-top: 1.25rem; margin-bottom: 1.25rem; }
.post-list { display: flex; flex-direction: column; gap: 0.6rem; }
.post-item { display: flex; justify-content: space-between; align-items: baseline; }
.post-title { font-weight: 500; text-decoration: none; }
.post-item .post-date { font-size: 0.875rem; color: var(--subtext); font-variant-numeric: tabular-nums; margin-left: 1rem; }
.post-date { font-size: 0.875rem; color: var(--subtext); font-variant-numeric: tabular-nums; }
.writing-header { display: flex; align-items: baseline; justify-content: space-between; gap: 1rem; }
footer { margin-top: 4rem; text-align: center; }
.footer-brand { font-family: Georgia, Cambria, Baskerville, "Times New Roman", serif; font-style: italic; font-size: 0.725rem; letter-spacing: 0.04em; color: var(--text); text-decoration: none; opacity: 0.12; transition: opacity 0.2s ease, color 0.2s ease; }
.footer-brand:hover { opacity: 0.5; color: var(--primary); }
.footer-row { display: inline-flex; align-items: center; justify-content: center; gap: 0.55rem; }
.footer-theme, .pre-open { display: inline-flex; align-items: center; justify-content: center; width: 1.5rem; height: 1.5rem; padding: 0; border: 0; border-radius: 999px; background: none; color: var(--text); opacity: 0.12; cursor: pointer; transition: opacity 0.2s ease, color 0.2s ease; }
.footer-theme:hover, .pre-open:hover { opacity: 0.5; color: var(--primary); }
.footer-theme:focus-visible, .pre-open:focus-visible { opacity: 0.6; outline: 2px solid var(--primary); outline-offset: 2px; }
.footer-theme svg, .pre-open svg { width: 0.8rem; height: 0.8rem; }
.footer-theme svg, .pre-open[hidden] { display: none; }
.footer-theme .theme-icon-auto { display: block; }
:root[data-theme="light"] .footer-theme .theme-icon-auto, :root[data-theme="dark"] .footer-theme .theme-icon-auto { display: none; }
:root[data-theme="light"] .footer-theme .theme-icon-light { display: block; }
:root[data-theme="dark"] .footer-theme .theme-icon-dark { display: block; }
.back-icon { position: absolute; left: -2rem; top: 0.41rem; width: 18px; height: 18px; display: flex; align-items: center; justify-content: center; color: var(--subtext); text-decoration: none; }
.back-icon:hover { color: var(--primary); }

/* Markdown Profile additions: syntax support without changing the site shell. */
.markdown { font-size: 1rem; line-height: 1.5; }
.markdown > * + * { margin-top: 1.25rem; }
.markdown > .markdown-blank-line { height: 1.5em; margin-top: 0; }
.markdown > .markdown-blank-line + * { margin-top: 0; }
.markdown h1, .markdown h2, .markdown h3, .markdown h4, .markdown h5, .markdown h6 { font-weight: 650; line-height: 1.35; letter-spacing: -0.02em; color: var(--text); text-transform: none; }
.markdown h1 { font-size: 1.75rem; margin-top: 2.5rem; }
.markdown h2 { font-size: 1.375rem; margin-top: 2.75rem; }
.markdown h3 { font-size: 1.125rem; margin-top: 2rem; }
.markdown h4 { font-size: 1rem; font-weight: 600; }
.markdown h1:first-child, .markdown h2:first-child, .markdown h3:first-child, .markdown h4:first-child { margin-top: 0; }
.markdown p { margin: 0; }
.markdown strong { font-weight: 650; }
.markdown ul, .markdown ol { margin-top: 0; margin-bottom: 0; padding-left: 0.25rem; }
.markdown li { margin: 0.25rem 0; }
.markdown li > p { margin: 0; }
.markdown li > ul, .markdown li > ol { margin-top: 0.25rem; }
.markdown a { text-underline-offset: 0.2em; text-decoration-thickness: 1px; }
.markdown pre { position: relative; margin: 0; font-size: 0.875em; line-height: 1.7; }
.markdown pre code { display: block; padding: 0; background-color: transparent; font-size: inherit; }
.markdown blockquote { margin: 0; }
.markdown blockquote blockquote { border-left-color: var(--border); }
.markdown table { width: 100%; border-collapse: collapse; border: 1px solid var(--border); font-size: 0.875rem; }
.markdown th, .markdown td { border: 1px solid var(--border); padding: 0.5rem 0.75rem; text-align: left; vertical-align: top; }
.markdown th { background-color: var(--code-bg); font-weight: 600; color: var(--text); }
.markdown tbody tr:nth-child(even) td { background-color: var(--code-bg); }
.markdown hr { border: 0; border-top: 1px solid var(--border); margin: 2.5rem 0; }
.markdown :not(pre) > code { white-space: nowrap; }
.markdown img { display: block; max-width: 100%; height: auto; margin-inline: auto; border: 1px solid var(--border); border-radius: var(--image-radius, 8px); cursor: zoom-in; }
.markdown .paper-iframe { display: block; width: 100%; max-width: 100%; aspect-ratio: 16 / 9; border: 0; margin-inline: auto; }
.markdown img[data-align="left"], .markdown img.align-left { margin-left: 0; margin-right: auto; }
.markdown img[data-align="right"], .markdown img.align-right { margin-left: auto; margin-right: 0; }
.markdown img[data-align="center"], .markdown img.align-center { margin-inline: auto; }
.markdown img.inline-image { display: inline-block; margin: 0; vertical-align: middle; border: 0; border-radius: 0; }
.markdown .missing-image { display: inline-block; padding: 0.5rem 0.75rem; border: 1px dashed var(--border); border-radius: 6px; color: var(--subtext); background: var(--code-bg); font-size: 0.875rem; }
.markdown .image-group { display: flex; flex-direction: row; flex-wrap: wrap; justify-content: center; align-items: center; gap: 1rem; width: 120%; max-width: 120%; margin-left: -10%; margin-right: -10%; margin-top: 1.5rem; margin-bottom: 1.5rem; box-sizing: border-box; }
.markdown .image-group img { display: block; max-width: 100%; height: auto; margin: 0; flex: 0 1 auto; }
.markdown .image-group img:not([width]) { flex: 1 1 0; min-width: min(200px, 100%); max-width: 100%; }
.markdown .image-group a { display: inline-flex; justify-content: center; align-items: center; text-decoration: none; }
.markdown .image-group a img { margin: 0; }
.markdown .image-group .missing-image { margin: 0; flex: 0 1 auto; }
.image-lightbox { width: 100vw; max-width: none; height: 100vh; max-height: none; padding: 3rem; border: 0; background: transparent; overflow: hidden; }
.image-lightbox::backdrop { background: rgba(0, 0, 0, 0.82); backdrop-filter: blur(6px); }
.image-lightbox img { display: block; width: 100%; height: 100%; object-fit: contain; }
.image-lightbox-close { position: fixed; top: 1rem; right: 1rem; width: 2.5rem; height: 2.5rem; border: 0; border-radius: 999px; background: rgba(0, 0, 0, 0.62); color: white; font-size: 1.5rem; line-height: 1; cursor: pointer; }
.task-list-item { list-style: none; margin-left: -1.25rem; }
.task-list-item input { margin-right: 0.4rem; accent-color: var(--primary); }
.math-block { overflow-x: auto; overflow-y: hidden; text-align: center; margin: 1.5rem 0; padding: 0.5rem 0; }
.katex-display { overflow-x: auto; overflow-y: hidden; padding: 0.5rem 0; margin: 1.5rem 0 !important; }
.math-inline { font-family: inherit; }
@media (max-width: 640px) { body { padding: 2.5rem 1.5rem; } .post-item { align-items: flex-start; gap: 0.5rem; } .back-icon { left: -1.5rem; } .markdown .image-group { width: 100%; max-width: 100%; margin-left: 0; margin-right: 0; gap: 0.75rem; } }
@media (min-width: 48rem) { .home-container { margin-top: 4rem; } }
"""
    pygments_css = _formatter.get_style_defs(".syntax-highlight") if _formatter else ""
    pygments_css += "\n.syntax-highlight { background: transparent !important; }"
    themed = (
        legacy_css.replace("__PAPER_COLOR__", color)
        .replace("__PAPER_RADIUS__", str(radius))
        .replace("__THEME_LIGHT_BG__", THEME_BACKGROUNDS["light"])
        .replace("__THEME_DARK_BG__", THEME_BACKGROUNDS["dark"])
        .replace("__THEME_TRANSITION__", f"{THEME_TRANSITION_MS / 1000:g}")
    )
    return themed + "\n" + pygments_css + "\n" + video_css() + HOMEPAGE_LANGUAGE_CSS


def _github_url(config: PaperConfig) -> str:
    remote = config.git_remote.strip()
    if not remote:
        return "https://github.com"
    if remote.startswith(("http://", "https://")):
        return remote.removesuffix(".git")
    info = normalize_git_remote(remote)
    if info:
        return f"https://github.com/{info.owner}/{info.repo}"
    return "https://github.com"


def _favicon_href(config: PaperConfig) -> str:
    icon = config.icon.strip() or DEFAULT_ICON
    if icon == DEFAULT_ICON or icon == LEGACY_DEFAULT_ICON_SVG:
        return _href(config, f"/assets/{DEFAULT_ICON_FILENAME}")
    lowered = icon.lower()
    if "<svg" in lowered:
        return "data:image/svg+xml;utf8," + quote(icon)
    if lowered.startswith("data:image/"):
        return icon
    local_icon = icon.removeprefix("./")
    if local_icon.startswith("assets/"):
        return _href(config, "/assets/" + local_icon.removeprefix("assets/"))
    return icon


def _copy_default_icon(build_dir: Path, config: PaperConfig) -> None:
    """Ship the official Paper icon when the user has not chosen a custom one."""

    icon = config.icon.strip() or DEFAULT_ICON
    if icon not in {DEFAULT_ICON, LEGACY_DEFAULT_ICON_SVG}:
        return
    source = Path(__file__).with_name("assets") / DEFAULT_ICON_FILENAME
    if not source.is_file():
        raise FileNotFoundError(f"Paper 默认图标缺失：{source}")
    target = build_dir / "assets" / DEFAULT_ICON_FILENAME
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _live_reload_script() -> str:
    return """<script>(()=>{let v=null;setInterval(async()=>{try{const r=await fetch('/.paper-revision',{cache:'no-store'});const n=await r.text();if(v===null){v=n}else if(n!==v){location.reload()}}catch(_e){}},1000)})();</script>"""


def _theme_bootstrap_script() -> str:
    """Apply a stored theme choice before the first paint to avoid a flash."""

    return f"""<script>(()=>{{try{{const v=localStorage.getItem('{THEME_STORAGE_KEY}');if(v==='light'||v==='dark'){{document.documentElement.dataset.theme=v}}}}catch(_e){{}}}})();</script>"""


_THEME_ICONS = {
    "light": (
        '<circle cx="12" cy="12" r="4"/>'
        '<path d="M12 2v2"/><path d="M12 20v2"/><path d="M4.9 4.9l1.4 1.4"/>'
        '<path d="M17.7 17.7l1.4 1.4"/><path d="M2 12h2"/><path d="M20 12h2"/>'
        '<path d="M4.9 19.1l1.4-1.4"/><path d="M17.7 6.3l1.4-1.4"/>'
    ),
    "dark": '<path d="M20.5 14.8A8.5 8.5 0 1 1 9.2 3.5a7 7 0 0 0 11.3 11.3z"/>',
    "auto": '<rect x="2.5" y="4" width="19" height="13" rx="2.5"/><path d="M8.5 20.5h7"/>',
}


def _line_icon(paths: str, css_class: str = "") -> str:
    return (
        f'<svg class="{css_class}" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"'
        f' fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"'
        f' stroke-linejoin="round" aria-hidden="true">{paths}</svg>'
    )


def _presentation_button(action: str, paths: str, attrs: str = "") -> str:
    label = html.escape(t(f"presentation_{action}"), quote=True)
    title = f' title="{label}"' if action == "open" else ""
    return (
        f'<button type="button" class="pre-{action}" aria-label="{label}"{title}{attrs}>'
        f'{_line_icon(paths)}</button>'
    )


def _presentation_dialog() -> str:
    label = html.escape(t("presentation_open"), quote=True)
    close = _presentation_button(
        "close",
        '<circle class="pre-track" cx="12" cy="12" r="10"/>'
        '<circle class="pre-progress" cx="12" cy="12" r="10" transform="rotate(-90 12 12)" pathLength="100"/>'
        '<path d="m8.5 8.5 7 7m0-7-7 7"/>',
        ' aria-describedby="pre-position"',
    )
    previous = _presentation_button("previous", '<path d="m15 6-6 6 6 6"/>')
    next_page = _presentation_button("next", '<path d="m9 6 6 6-6 6"/>')
    script = (Path(__file__).parent / "assets" / "presentation.js").read_text(encoding="utf-8")
    return (
        f'<dialog class="presentation" aria-label="{label}">'
        '<div class="pre-stage" tabindex="-1" autofocus></div>'
        f'<div class="pre-navigation">{previous}<span id="pre-position" role="status" aria-atomic="true"></span>{next_page}</div>'
        f'{close}</dialog><script>{script}</script>'
    )


def _theme_toggle() -> str:
    """One quiet footer control that cycles light → dark → follow the system."""

    labels = {mode: html.escape(t(f"theme_{mode}"), quote=True) for mode in ("light", "dark", "auto")}
    icons = "".join(
        _line_icon(paths, f"theme-icon theme-icon-{mode}") for mode, paths in _THEME_ICONS.items()
    )
    return (
        f'<button type="button" class="footer-theme" aria-label="{labels["auto"]}" title="{labels["auto"]}"'
        f' data-label-light="{labels["light"]}" data-label-dark="{labels["dark"]}"'
        f' data-label-auto="{labels["auto"]}">{icons}</button>'
    )


def _theme_toggle_script() -> str:
    return f"""<script>(()=>{{const b=document.querySelector('.footer-theme');if(!b)return;const root=document.documentElement;const order=['light','dark','auto'];let current='auto',timer=0;try{{const stored=localStorage.getItem('{THEME_STORAGE_KEY}');if(stored==='light'||stored==='dark')current=stored}}catch(_e){{}}const apply=()=>{{if(current==='auto'){{root.removeAttribute('data-theme')}}else{{root.dataset.theme=current}}const label=b.dataset['label'+current[0].toUpperCase()+current.slice(1)]||b.dataset.labelAuto;b.setAttribute('aria-label',label);b.setAttribute('title',label)}};const paint=()=>{{if(matchMedia('(prefers-reduced-motion: reduce)').matches){{apply();return}}clearTimeout(timer);root.classList.add('theme-transition');apply();timer=setTimeout(()=>root.classList.remove('theme-transition'),{THEME_TRANSITION_MS + 20})}};b.addEventListener('click',()=>{{current=order[(order.indexOf(current)+1)%order.length];try{{localStorage.setItem('{THEME_STORAGE_KEY}',current)}}catch(_e){{}}paint()}});const media=matchMedia('(prefers-color-scheme: dark)');if(media.addEventListener)media.addEventListener('change',()=>{{if(current==='auto')paint()}});apply()}})();</script>"""


def _image_lightbox() -> str:
    preview_label = html.escape(t("lightbox_preview"), quote=True)
    close_label = html.escape(t("lightbox_close"), quote=True)
    return f"""<dialog class="image-lightbox" aria-label="{preview_label}"><button class="image-lightbox-close" type="button" aria-label="{close_label}">×</button><img alt=""></dialog><script>(()=>{{const d=document.querySelector('.image-lightbox');const v=d.querySelector('img');document.addEventListener('click',e=>{{const i=e.target.closest?.('.markdown img');if(!i||i.closest('a'))return;const s=i.currentSrc||i.src;if(typeof d.showModal!=='function'){{window.open(s,'_blank','noopener');return}}v.src=s;v.alt=i.alt||'';d.showModal()}});d.querySelector('.image-lightbox-close').addEventListener('click',()=>d.close());d.addEventListener('click',e=>{{if(e.target===d)d.close()}});d.addEventListener('close',()=>{{v.removeAttribute('src')}})}})();</script>"""


def social_image_href(config: PaperConfig, image: str) -> str:
    """Resolve a configured sharing image, importing only safe local attachments."""
    raw = image.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return raw
    if raw.startswith("//") and parsed.netloc:
        return "https:" + raw
    if parsed.scheme or Path(unquote(parsed.path)).suffix.lower() not in SOCIAL_IMAGE_SUFFIXES:
        raise ValueError(f"OG 图片须为 HTTP(S) 地址或文章目录中的 PNG/JPEG/WebP/GIF：{image}")
    imported = _import_obsidian_image(raw, config.posts_dir, suffixes=SOCIAL_IMAGE_SUFFIXES)
    if imported is None:
        raise ValueError(f"OG 图片不存在或无法安全读取：{image}")
    return _href(config, "/assets/" + quote(imported))


def _page_social_metadata(
    config: PaperConfig, build_dir: Path, *, title: str, rendered: str, path: str,
    description: str = "", image: str = "", default_image: str = "",
    page_type: str = "website", date: str = "", draft: bool = False,
    locale: str = "",
) -> str:
    description = page_description(rendered, description)
    url = _absolute_href(config, path)
    image_href = social_image_href(config, image) if image else default_image
    image_size = None
    if not image_href:
        relative = generate_card(
            build_dir, title=title, site_name=config.site_name, description=description,
            color=config.color, url=url, date=date,
        )
        image_href = _href(config, "/" + relative)
        image_size = CARD_SIZE
    return social_metadata(
        title=title, site_name=config.site_name, description=description, url=url,
        image=_absolute_url(config, image_href), image_size=image_size,
        page_type=page_type, locale=locale or resolve_language(config_lang=config.language), draft=draft,
    )


def _layout(config: PaperConfig, title: str, body: str, *, draft: bool = False, live_reload: bool = False, home: bool = False, metadata: str = "", homepage_links: list[HomepageLink] | None = None, homepage_choice: str = "", language: str = "", article: bool = False) -> str:
    marker = f'<p><strong>{t("draft_preview")}</strong></p>' if draft else ""
    script = _live_reload_script() if live_reload else ""
    favicon = html.escape(_favicon_href(config), quote=True)
    lightbox = _image_lightbox()
    presentation_css = (Path(__file__).parent / "assets" / "presentation.css").read_text(encoding="utf-8") if article else ""
    presentation = _presentation_dialog() if article else ""
    page_title = config.site_name if title == config.site_name else f"{title} | {config.site_name}"
    container_class = "container home-container" if home else "container"
    katex_head = '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css" crossorigin="anonymous">'
    katex_scripts = '<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js" crossorigin="anonymous"></script><script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js" crossorigin="anonymous" onload="renderMathInElement(document.body,{delimiters:[{left:\'$$\',right:\'$$\',display:true},{left:\'$\',right:\'$\',display:false},{left:\'\\\\(\',right:\'\\\\)\',display:false},{left:\'\\\\[\',right:\'\\\\]\',display:true}],throwOnError:false});"></script>'
    html_lang = language or t("html_lang_code")
    direction = ' dir="rtl"' if html_lang.split("-")[0] in {"ar", "fa", "he", "ur"} else ""
    theme_bootstrap = _theme_bootstrap_script()
    theme_toggle = _theme_toggle()
    theme_script = _theme_toggle_script()
    homepage_links = homepage_links or []
    language_bootstrap = homepage_language_bootstrap(homepage_links, base_path=_base_path(config), auto=home and homepage_choice == "default")
    language_menu = homepage_language_menu(homepage_links, homepage_choice)
    language_script = homepage_language_script() if language_menu else ""
    player_script = video_script() if 'class="paper-video"' in body else ""
    return f"""<!doctype html><html lang="{html_lang}"{direction}><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{theme_bootstrap}{language_bootstrap}<meta name="referrer" content="strict-origin-when-cross-origin"><meta name="theme-color" content="{html.escape(config.color, quote=True)}"><link rel="icon" href="{favicon}">{katex_head}<title>{html.escape(page_title)}</title>{metadata}<style>{_css(config)}{presentation_css}</style></head><body><div class="{container_class}">{marker}{body}</div><footer><span class="footer-row"><a href="{PAPER_PROJECT_URL}" target="_blank" rel="noopener noreferrer" class="footer-brand">Paper Blog</a>{language_menu}{theme_toggle}</span></footer>{presentation}{lightbox}{script}{theme_script}{language_script}{player_script}{katex_scripts}</body></html>"""


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _compress_output_image(source: Path, target: Path) -> bool:
    """Create a smaller macOS-optimized copy, preserving the source image."""

    suffix = source.suffix.lower()
    if (
        suffix not in {".jpg", ".jpeg", ".png"}
        or source.stat().st_size < IMAGE_COMPRESSION_MIN_BYTES
        or shutil.which("sips") is None
    ):
        return False
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".paper-compress-",
        suffix=suffix,
        dir=target.parent,
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    temporary.unlink(missing_ok=True)
    max_edge = "1000" if suffix == ".png" else "2000"
    command = ["sips", "-Z", max_edge]
    if suffix in {".jpg", ".jpeg"}:
        command.extend(["-s", "formatOptions", "82"])
    command.extend([str(source), "--out", str(temporary)])
    try:
        result = subprocess.run(
            command,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        if result.returncode != 0 or not temporary.is_file():
            return False
        if temporary.stat().st_size >= target.stat().st_size:
            return False
        os.replace(temporary, target)
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False
    finally:
        temporary.unlink(missing_ok=True)


def _copy_referenced_assets(
    build_dir: Path,
    posts_dir: Path,
    asset_base: str,
    *,
    compress: bool,
    absolute_asset_base: str = "",
) -> None:
    """Copy only assets referenced by generated HTML into the build output."""

    assets = posts_dir / "assets"
    if not assets.is_dir():
        return
    symlinks = [path for path in assets.rglob("*") if path.is_symlink()]
    if symlinks:
        raise ValueError(f"assets 不允许包含符号链接：{symlinks[0]}")
    prefixes = "|".join(re.escape(value) for value in {asset_base, absolute_asset_base} if value)
    pattern = re.compile(r'(?:src|href|content|poster)="(?:' + prefixes + r')([^"?#]+)')
    referenced: set[Path] = set()
    for page in build_dir.rglob("*.html"):
        rendered = page.read_text(encoding="utf-8")
        for match in pattern.finditer(rendered):
            relative = Path(unquote(html.unescape(match.group(1))))
            if relative.is_absolute() or ".." in relative.parts:
                continue
            referenced.add(relative)
    for relative in sorted(referenced, key=str):
        source = assets / relative
        if not source.is_file():
            continue
        target = build_dir / "assets" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if compress:
            _compress_output_image(source, target)


def build_site(config: PaperConfig, *, include_drafts: bool = False, live_reload: bool = False) -> Path:
    """Build into a temporary tree, then atomically replace only generated output."""
    effective_lang = resolve_language(config_lang=config.language)
    with override_language(effective_lang):
        config.site_dir.mkdir(parents=True, exist_ok=True)
        posts_dir = config.posts_dir
        posts_dir.mkdir(parents=True, exist_ok=True)
        posts = discover_posts(posts_dir, include_drafts=include_drafts)
        published = [post for post in posts if post.published]
        index_path = posts_dir / "index.md"
        index_source = index_path.read_text(encoding="utf-8") if index_path.exists() else DEFAULT_INDEX
        index_metadata, index_body = parse_frontmatter(index_source)
        homepages = discover_homepages(posts_dir)
        default_language = normalize_homepage_language(index_metadata["i18n"]) if "i18n" in index_metadata else ""
        if any(page.i18n == default_language for page in homepages):
            duplicate = next(page for page in homepages if page.i18n == default_language)
            raise ValueError(t("homepage_language_duplicate", language=default_language, first=index_path.name, second=duplicate.source_path.name))
        homepage_links = [HomepageLink("default", default_language, _href(config, "/"), t("homepage_default"))]
        homepage_links += [HomepageLink(page.i18n, page.i18n, _href(config, f"/{page.i18n}/"), homepage_language_label(page.i18n)) for page in homepages]
        alternate_links = [HomepageLink(link.choice, link.language, _absolute_url(config, link.href), link.label) for link in homepage_links]
        temp_parent = Path(tempfile.mkdtemp(prefix="paper-build-", dir=config.site_dir))
        try:
            rss_href = html.escape(_href(config, "/rss.xml"), quote=True)
            base_path = _base_path(config)
            asset_base = _href(config, "/assets/")
            default_image = social_image_href(config, config.og_image)
            variants = [("default", default_language or t("html_lang_code"), index_body, config.site_name,
                         str(index_metadata.get("description") or ""), str(index_metadata.get("og_image") or index_metadata.get("ogImage") or ""))]
            variants += [(page.i18n, page.i18n, page.content,
                          page.title if page.title != page.source_path.stem else config.site_name,
                          page.description, page.og_image) for page in homepages]
            for choice, language, content, title, description, image in variants:
                page_ui_language = "zh_CN" if language.split("-")[0] == "zh" else "en_US"
                with override_language(page_ui_language):
                    listing = [f'<main><div class="writing-header"><h2>Writing</h2><a href="{rss_href}" class="footer-brand">RSS</a></div><div class="post-list">']
                    for post in posts:
                        marker = t("draft_tag_paren") if not post.published else ""
                        listing.append(
                            f'<div class="post-item"><a class="post-title" href="{_href(config, f"/posts/{post.slug}/")}">'
                            f'{html.escape(post.title)}{marker}</a><time class="post-date">{html.escape(post.date)}</time></div>'
                        )
                    listing.append("</div></main>")
                    rendered_index = render_markdown(content, asset_base=asset_base, base_path=base_path, posts_dir=posts_dir)
                    index_html = f'<header><div class="markdown">{rendered_index}</div></header>' + "\n" + "\n".join(listing)
                    page_path = "/" if choice == "default" else f"/{language}/"
                    home_metadata = _page_social_metadata(
                        config, temp_parent, title=title, rendered=rendered_index, path=page_path,
                        description=description, image=image, default_image=default_image,
                        locale=homepage_og_locale(language),
                    )
                    if homepages:
                        home_metadata += homepage_alternates(alternate_links, _absolute_href(config, page_path))
                    menu_links = [HomepageLink("default", default_language, _href(config, "/"), t("homepage_default")), *homepage_links[1:]]
                    target = temp_parent / "index.html" if choice == "default" else temp_parent / language / "index.html"
                    _write(target, _layout(config, title, index_html, live_reload=live_reload, home=True, metadata=home_metadata,
                                           homepage_links=menu_links, homepage_choice=choice, language=language))
            _write(temp_parent / "404.html", _layout(config, t("not_found"), f"<main><h1>{t('not_found')}</h1></main>", live_reload=live_reload, homepage_links=homepage_links))
            rendered_posts: dict[str, str] = {}
            back_title = html.escape(t("back_to_home"), quote=True)
            back_href = html.escape(_href(config, "/"), quote=True)
            present = _presentation_button(
                "open", '<path d="M2 3h20M4 3v12h16V3M12 15v3m-4 3 4-3 4 3"/><path d="m10 7 4 2-4 2z"/>',
                ' aria-haspopup="dialog" hidden',
            )
            for post in posts:
                if not post.published and not include_drafts:
                    continue
                rendered_content = render_markdown(post.content, asset_base=asset_base, base_path=base_path, posts_dir=posts_dir)
                rendered_posts[post.slug] = rendered_content
                back_icon = f'<a href="{back_href}" class="back-icon" title="{back_title}" aria-label="{back_title}"><svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5"/><path d="M12 19l-7-7 7-7"/></svg></a>'
                article = (
                    f'<main><article><div class="post-heading"><h1>{back_icon}{html.escape(post.title)}</h1>{present}</div>'
                    f'<p class="post-date">{html.escape(post.date)}</p>'
                )
                article += f'<div class="markdown">{rendered_content}</div></article></main>'
                post_metadata = _page_social_metadata(
                    config, temp_parent, title=post.title, rendered=rendered_content,
                    path=f"/posts/{post.slug}/", description=post.description, image=post.og_image,
                    default_image=default_image, page_type="article", date=post.date, draft=not post.published,
                )
                _write(temp_parent / "posts" / post.slug / "index.html", _layout(config, post.title, article, draft=not post.published, live_reload=live_reload, metadata=post_metadata, homepage_links=homepage_links, article=True))

            _copy_default_icon(temp_parent, config)
            _copy_referenced_assets(temp_parent, posts_dir, asset_base, compress=config.compress, absolute_asset_base=_absolute_href(config, "/assets/"))

            author = _feed_author(config)
            feed_title = f"{config.site_name} @{author}" if author else config.site_name
            site_home = _absolute_href(config, "/")
            feed_url = _absolute_href(config, "/rss.xml")
            feed_icon = _feed_icon_url(config)
            rss_items: list[str] = []
            sitemap_urls = [_absolute_href(config, "/"), *[_absolute_href(config, f"/{page.i18n}/") for page in homepages]]
            for post in published:
                url = _absolute_href(config, f"/posts/{post.slug}/")
                full_content = _absolute_document_urls(config, rendered_posts[post.slug])
                creator = f"<dc:creator>{html.escape(author)}</dc:creator>" if author else ""
                rss_items.append(
                    f"<item><title>{html.escape(post.title)}</title>"
                    f"<link>{html.escape(url)}</link>"
                    f'<guid isPermaLink="true">{html.escape(url)}</guid>'
                    f"<pubDate>{html.escape(_rss_date(post.date))}</pubDate>"
                    f"{creator}"
                    f"<description>{html.escape(full_content)}</description>"
                    f"<content:encoded>{html.escape(full_content)}</content:encoded>"
                    "</item>"
                )
                sitemap_urls.append(url)
            channel_creator = f"<dc:creator>{html.escape(author)}</dc:creator>" if author else ""
            channel_image = ""
            if urlparse(feed_icon).scheme in {"http", "https"}:
                channel_image = (
                    f"<image><url>{html.escape(feed_icon)}</url>"
                    f"<title>{html.escape(feed_title)}</title>"
                    f"<link>{html.escape(site_home)}</link></image>"
                )
            rss_desc = html.escape(t("rss_description", site_name=feed_title))
            rss_lang = t("rss_lang_code")
            rss = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<rss version="2.0" '
                'xmlns:content="http://purl.org/rss/1.0/modules/content/" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" '
                'xmlns:atom="http://www.w3.org/2005/Atom">'
                f"<channel><title>{html.escape(feed_title)}</title>"
                f"<link>{html.escape(site_home)}</link>"
                f"<description>{rss_desc}</description>"
                f"<language>{rss_lang}</language><generator>Paper Blog</generator>"
                f'<atom:link href="{html.escape(feed_url, quote=True)}" rel="self" type="application/rss+xml" />'
                f"{channel_creator}{channel_image}{''.join(rss_items)}</channel></rss>"
            )
            _write(temp_parent / "rss.xml", rss)
            sitemap = "<?xml version=\"1.0\" encoding=\"UTF-8\"?><urlset xmlns=\"http://www.sitemaps.org/schemas/sitemap/0.9\">" + "".join(f"<url><loc>{html.escape(url)}</loc></url>" for url in sitemap_urls) + "</urlset>"
            _write(temp_parent / "sitemap.xml", sitemap)
            domain = custom_domain(config.site_url)
            if domain:
                _write(temp_parent / "CNAME", f"{domain}\n")
            output = config.output_dir
            backup = config.site_dir / ".paper-out-backup"
            if backup.exists():
                shutil.rmtree(backup)
            try:
                if output.exists():
                    output.rename(backup)
                temp_parent.rename(output)
                if backup.exists():
                    shutil.rmtree(backup)
                return output
            except Exception:
                if output.exists():
                    shutil.rmtree(output, ignore_errors=True)
                if backup.exists():
                    backup.rename(output)
                raise
        except Exception:
            shutil.rmtree(temp_parent, ignore_errors=True)
            raise
