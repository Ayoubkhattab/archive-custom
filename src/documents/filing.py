"""
Which correspondent, type, storage path and tags a document gets when its place
says more than its text.

Whoever files "contracts/2024/maintenance.pdf" has already said that it is a
contract. Its text says much less: somewhere in a book of 400 pages nearly
every matching rule finds its word. So a document is classified by, in order:

1. its file name, then the folder it is in, then the folders above that;
2. the matching rules on its text, as ever. Only when several apply, the one
   that applies nearest to the beginning of the document is taken, and none when
   they all only apply somewhere deep inside.

Nothing is created here: a folder named like no existing type, correspondent or
tag is simply a folder.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING
from typing import TypeVar

from django.conf import settings

from documents import matching
from documents.models import Folder
from documents.models import MatchingModel
from documents.models import Tag
from documents.permissions import get_objects_for_user_owner_aware
from documents.text_normalization import normalize_for_search

if TYPE_CHECKING:
    from collections.abc import Iterable

    from documents.models import Document

    M = TypeVar("M", bound=MatchingModel)

logger = logging.getLogger("paperless.matching")

# How much of the text counts as its beginning, tried one after the other: the
# heading, the first lines, the first page or two.
_OPENINGS = (300, 1000, 3000)
_YEAR = re.compile(r"^(19|20)\d{2}$")


def _words(text: str) -> list[str]:
    """Words for comparing names: no diacritics, letter variants or article."""
    text = normalize_for_search(text).lower().replace("_", " ")
    return [
        word[2:] if word.startswith("ال") and len(word) > 4 else word
        for word in re.findall(r"\w+", text)
    ]


def _name_variants(model: MatchingModel) -> list[list[str]]:
    """"Contract / عقد" is one entry under two names."""
    variants = (_words(part) for part in re.split(r"[/|]", model.name))
    return [words for words in variants if len("".join(words)) >= 3]


def _name_position(model: MatchingModel, text: str) -> int | None:
    """Where the entry's own name stands in the text, as a word index."""
    words = _words(text)
    for name in _name_variants(model):
        for i in range(len(words) - len(name) + 1):
            if words[i : i + len(name)] == name:
                return i
    return None


def _best_in(models: Iterable[M], text: str) -> M | None:
    """
    The entry the text is about, if any: one named in it, else one whose rule
    applies. Of several the first in the text: an Arabic name starts with what
    the thing is ("تقارير مالية" are reports, not financial papers).
    """
    named = []
    ruled = []
    for order, model in enumerate(models):
        position = _name_position(model, text)
        if position is not None:
            named.append((position, order, model))
            continue
        position = matching.match_position(model, text)
        if position is not None:
            ruled.append((position, order, model))
    ranked = named or ruled
    return min(ranked, key=lambda r: r[:2])[2] if ranked else None


def folder_names(document: Document) -> list[str]:
    """The folder the document is in, then the ones above it."""
    names: list[str] = []
    folder_id = document.folder_id
    while folder_id is not None and len(names) < Folder.MAX_NESTING_DEPTH:
        row = Folder.objects.filter(pk=folder_id).values("name", "parent_id").first()
        if row is None:
            break
        names.append(row["name"])
        folder_id = row["parent_id"]
    return names


def _visible(document: Document, model_class: type[M]) -> list[M]:
    if document.owner is None:
        return list(model_class.objects.all())
    return list(
        get_objects_for_user_owner_aware(
            document.owner,
            f"documents.view_{model_class._meta.model_name}",
            model_class,
        ),
    )


def by_place(
    document: Document,
    model_class: type[M],
    hints: Iterable[str] = (),
) -> M | None:
    """
    The entry the document's place stands for. `hints` are texts that count more
    than the place, such as the document's type when looking for its storage path.
    """
    if not settings.FILE_BY_PLACE:
        return None
    levels = [
        *hints,
        Path(document.original_filename or document.title or "").stem,
        *folder_names(document),
    ]
    levels = [level for level in levels if level]
    if not levels:
        return None
    models = _visible(document, model_class)
    for level in levels:
        if found := _best_in(models, level):
            logger.debug(
                f"{model_class.__name__} {found} matched on document {document} "
                f"because of its place «{level}»",
            )
            return found
    return None


def by_opening(document: Document, candidates: list[M]) -> M | None:
    """Of several entries whose rules apply, the one the document opens with."""
    # Learned from the user's own documents rather than from one word.
    for model in candidates:
        if model.matching_algorithm == MatchingModel.MATCH_AUTO:
            return model
    content = document.content or ""
    for length in _OPENINGS:
        positions = [
            (position, order)
            for order, model in enumerate(candidates)
            if (position := matching.match_position(model, content[:length]))
            is not None
        ]
        if positions:
            return candidates[min(positions)[1]]
    return None


def tags_by_place(document: Document) -> list[Tag]:
    """
    Tags named exactly like one of the document's folders, and the year when a
    folder name contains one. Not merely similar: a tag such as "public" or
    "approved" makes a statement nobody made by using the word in a name.
    """
    if not settings.FILE_BY_PLACE:
        return []
    names = [_words(name) for name in folder_names(document)]
    if not names:
        return []
    years = {word for name in names for word in name if _YEAR.match(word)}
    return [
        tag
        for tag in _visible(document, Tag)
        if not tag.is_inbox_tag
        and any(
            variant in names or (len(variant) == 1 and variant[0] in years)
            for variant in _name_variants(tag)
        )
    ]
