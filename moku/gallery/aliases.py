"""Reviewed, local-only aliases for common anime / game fandom tags.

This file contains no user configuration or account data.  Aliases are deliberately
narrow: they describe the same character, title, or franchise spelling rather than
broadly related concepts.  Search still matches Pixiv tag fields only.
"""

from __future__ import annotations

from moku.pixiv_adapter import normalize_tag_for_match as normalize_alias_key


# Every spelling in a shared group can start the same search.
_SHARED_GROUPS = (
    ("miku", "初音未来", "初音ミク", "hatsune miku"),
    ("saber", "セイバー", "阿尔托莉雅", "artoria pendragon"),
    ("rem", "蕾姆", "レム"),
    ("asuna", "亚丝娜", "結城明日奈", "结城明日奈"),
    ("blue archive", "碧蓝档案", "ブルーアーカイブ"),
)

# Some spellings only expand in one direction. Keep the reviewed query keys explicit.
_STAR_RAIL = ("honkai star rail", "崩坏：星穹铁道", "崩坏星穹铁道", "崩壊：スターレイル")
ANIME_TAG_ALIASES = {
    **{name: group for group in _SHARED_GROUPS for name in group},
    "genshin": ("genshin", "原神", "原神イラスト"),
    "原神": ("原神",),
    "honkai star rail": _STAR_RAIL,
    "崩坏:星穹铁道": _STAR_RAIL,
    "崩坏星穹铁道": _STAR_RAIL,
}


def aliases_for(value: str) -> tuple[str, ...]:
    clean = str(value or "").strip()
    key = normalize_alias_key(clean)
    group = ANIME_TAG_ALIASES.get(key)
    if not group:
        return (clean,)
    # Keep the requested spelling first and the other reviewed spellings in order.
    return (clean, *(alias for alias in group if normalize_alias_key(alias) != key))
