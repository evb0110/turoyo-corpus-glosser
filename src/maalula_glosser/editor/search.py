"""Full-text search across saved editor documents.

Documents are summarized once per file version via `SessionStore.summary`,
keeping only compact sentence-level text (~10-15 MB across the whole shelf)
instead of holding parsed JSON trees in memory. Queries support multi-word
AND matching, quoted exact phrases, field scoping, document filtering, and
Turoyo-friendly diacritic-insensitive folding with exact character span
mapping for highlighting.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from maalula_glosser.editor import session as S
from maalula_glosser.editor.store import SessionStore
from maalula_glosser.normalization.transcription import fold_allophones

SEARCH_SUMMARY_KIND = "search-doc"
VALID_FIELDS = ("all", "source", "morphemes", "glosses", "lemmas", "translation", "notes")
MAX_QUERY_TERMS = 12
_QUERY_TOKEN_RE = re.compile(r'"([^"]+)"|(\S+)')

# Field order used when reporting matches and scanning under field="all".
_FIELD_KEYS = ("source", "morphemes", "glosses", "lemmas", "translation", "notes")


def _is_cyrillic(ch: str) -> bool:
    return "\u0400" <= ch <= "\u052f"


def _fold_cluster(cluster: str, *, ignore_diacritics: bool) -> str:
    """Fold one NFC grapheme cluster (base character + combining marks)."""
    if not ignore_diacritics:
        folded = fold_allophones(cluster).casefold()
        return " " if folded == "‿" else folded

    folded = cluster.casefold()
    out: list[str] = []
    for ch in folded:
        if ch == "ё":
            out.append("е")
        elif ch in ("ə", "ǝ", "ә"):
            out.append("e")
        elif ch == "ı":
            out.append("i")
        elif ch == "‿":
            out.append(" ")
        elif _is_cyrillic(ch):
            # Keep Cyrillic letters intact (notably `й`), after folding `ё` above.
            out.append(ch)
        else:
            for piece in unicodedata.normalize("NFD", ch):
                if unicodedata.category(piece) != "Mn":
                    out.append(piece)
    return "".join(out)


def fold_with_spans(text: str, *, ignore_diacritics: bool = True
                    ) -> tuple[str, list[tuple[int, int]]]:
    """Return `(folded_text, spans)` mapping each folded char to `[start, end)`
    in `NFC(text)`, keeping combining marks attached to their base character."""
    src = S.nfc(text)
    if not src:
        return "", []
    n = len(src)
    folded_parts: list[str] = []
    spans: list[tuple[int, int]] = []
    i = 0
    while i < n:
        start = i
        i += 1
        while i < n and unicodedata.category(src[i]) == "Mn":
            i += 1
        piece = _fold_cluster(src[start:i], ignore_diacritics=ignore_diacritics)
        if piece:
            folded_parts.append(piece)
            for _ in piece:
                spans.append((start, i))
    return "".join(folded_parts), spans


def fold_text(text: str, *, ignore_diacritics: bool = True) -> str:
    """Fold `text` for substring search without allocating a span map."""
    src = S.nfc(text)
    if not src:
        return ""
    if not ignore_diacritics:
        return fold_allophones(src).casefold().replace("‿", " ")
    out: list[str] = []
    for ch in src.casefold():
        if ch == "ё":
            out.append("е")
        elif ch in ("ə", "ǝ", "ә"):
            out.append("e")
        elif ch == "ı":
            out.append("i")
        elif ch == "‿":
            out.append(" ")
        elif _is_cyrillic(ch):
            out.append(ch)
        else:
            for piece in unicodedata.normalize("NFD", ch):
                if unicodedata.category(piece) != "Mn":
                    out.append(piece)
    return "".join(out)


def parse_query(query: str) -> list[str]:
    """Split a user search string into deduplicated terms and quoted phrases."""
    raw = S.nfc(query).strip()
    if not raw:
        return []
    terms: list[str] = []
    seen: set[str] = set()
    for match in _QUERY_TOKEN_RE.finditer(raw):
        token = (match.group(1) if match.group(1) is not None else match.group(2) or "").strip()
        if not token:
            continue
        key = token.casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(token)
        if len(terms) >= MAX_QUERY_TERMS:
            break
    return terms


def find_highlight_spans(text: str, terms: list[str], *,
                         ignore_diacritics: bool = True) -> list[list[int]]:
    """Return merged `[start, end]` highlight offsets in `NFC(text)`."""
    if not text or not terms:
        return []
    folded, spans = fold_with_spans(text, ignore_diacritics=ignore_diacritics)
    if not folded:
        return []
    hits: list[tuple[int, int]] = []
    for term in terms:
        needle = fold_text(term, ignore_diacritics=ignore_diacritics)
        if not needle:
            continue
        start = 0
        while True:
            pos = folded.find(needle, start)
            if pos < 0:
                break
            end_idx = pos + len(needle) - 1
            if end_idx < len(spans):
                hits.append((spans[pos][0], spans[end_idx][1]))
            start = pos + max(1, len(needle))
    if not hits:
        return []
    hits.sort()
    merged: list[list[int]] = [[hits[0][0], hits[0][1]]]
    for s, e in hits[1:]:
        if s <= merged[-1][1]:
            if e > merged[-1][1]:
                merged[-1][1] = e
        else:
            merged.append([s, e])
    return merged


def _sentence_segnum(sentence: dict[str, Any]) -> str:
    locator = sentence.get("source_locator") or {}
    marker = S.nfc(locator.get("segment_marker") or "").strip()
    if marker:
        return marker
    timecode = S.nfc(locator.get("timecode") or "").strip()
    if timecode:
        return timecode
    flex = sentence.get("flextext") or {}
    return S.nfc(str(flex.get("segnum") or "")).strip()


def build_document_index(document: dict[str, Any]) -> dict[str, Any]:
    """Extract a compact, immutable search summary for one saved session."""
    sentences_out: list[tuple[Any, ...]] = []
    for index, sentence in enumerate(document.get("sentences") or [], start=1):
        source = S.nfc(sentence.get("source_line") or "")
        translation = S.nfc(sentence.get("translation") or "")

        morph_parts: list[str] = []
        gloss_parts: list[str] = []
        lemma_parts: list[str] = []
        for token in sentence.get("tokens") or []:
            morphemes = token.get("morphemes") or []
            seg = "".join(
                f"{m.get('sep') or ''}{m.get('form') or ''}" for m in morphemes
            )
            gls = "".join(
                f"{m.get('sep') or ''}{m.get('gloss') or m.get('suggested') or ''}"
                for m in morphemes
            )
            if seg:
                morph_parts.append(seg)
            if gls:
                gloss_parts.append(gls)
            seen_lem: set[str] = set()
            tok_lem = S.nfc(token.get("lemma") or "").strip()
            if tok_lem:
                seen_lem.add(tok_lem)
                lemma_parts.append(tok_lem)
            for m in morphemes:
                m_lem = S.nfc(m.get("lemma") or "").strip()
                if m_lem and m_lem not in seen_lem:
                    seen_lem.add(m_lem)
                    lemma_parts.append(m_lem)

        note_parts: list[str] = []
        for comment in sentence.get("comments") or []:
            txt = S.nfc(comment.get("text") or "").strip()
            if txt:
                note_parts.append(txt)
        for thread in sentence.get("discussions") or []:
            for message in thread.get("messages") or []:
                txt = S.nfc(message.get("text") or "").strip()
                if txt:
                    author = S.nfc(message.get("author") or "").strip()
                    note_parts.append(f"{author}: {txt}" if author else txt)

        morphemes_s = S.nfc(" ".join(morph_parts))
        glosses_s = S.nfc(" ".join(gloss_parts))
        lemmas_s = S.nfc(" ".join(lemma_parts))
        notes_s = S.nfc(" · ".join(note_parts))

        # Tuple layout:
        # 0: block_index, 1: sentence_id, 2: segnum,
        # 3: source, 4: morphemes, 5: glosses, 6: lemmas, 7: translation, 8: notes,
        # 9: f_source, 10: f_morphemes, 11: f_glosses, 12: f_lemmas, 13: f_translation, 14: f_notes
        sentences_out.append((
            index,
            sentence.get("sentence_id") or "",
            _sentence_segnum(sentence),
            source,
            morphemes_s,
            glosses_s,
            lemmas_s,
            translation,
            notes_s,
            fold_text(source, ignore_diacritics=True),
            fold_text(morphemes_s, ignore_diacritics=True),
            fold_text(glosses_s, ignore_diacritics=True),
            fold_text(lemmas_s, ignore_diacritics=True),
            fold_text(translation, ignore_diacritics=True),
            fold_text(notes_s, ignore_diacritics=True),
        ))

    title = S.nfc(document.get("title") or "").strip() or "(untitled)"
    return {
        "document_id": document.get("document_id") or "",
        "title": title,
        "updated": document.get("updated") or "",
        "sentences": tuple(sentences_out),
    }


def _selected_field_slots(field: str) -> tuple[tuple[str, int, int], ...]:
    """Return `(field_name, raw_tuple_index, folded_tuple_index)` entries."""
    mapping = {
        "source": (3, 9),
        "morphemes": (4, 10),
        "glosses": (5, 11),
        "lemmas": (6, 12),
        "translation": (7, 13),
        "notes": (8, 14),
    }
    if field in mapping:
        raw_i, fold_i = mapping[field]
        return ((field, raw_i, fold_i),)
    return tuple((name, mapping[name][0], mapping[name][1]) for name in _FIELD_KEYS)


def search_documents(
    store: SessionStore,
    query: str,
    *,
    field: str = "all",
    document_id: str | None = None,
    ignore_diacritics: bool = True,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Search across all saved documents (or one `document_id`)."""
    field_key = field if field in VALID_FIELDS else "all"
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    terms = parse_query(query)
    if not terms:
        return {
            "query": query,
            "terms": [],
            "field": field_key,
            "document_id": document_id or None,
            "ignore_diacritics": bool(ignore_diacritics),
            "total": 0,
            "documents_matched": 0,
            "documents": [],
            "offset": offset,
            "limit": limit,
            "hits": [],
        }

    folded_terms = [fold_text(t, ignore_diacritics=True) for t in terms]
    folded_terms = [t for t in folded_terms if t]
    exact_terms = [fold_text(t, ignore_diacritics=False) for t in terms]
    exact_terms = [t for t in exact_terms if t]
    if not folded_terms:
        return {
            "query": query,
            "terms": terms,
            "field": field_key,
            "document_id": document_id or None,
            "ignore_diacritics": bool(ignore_diacritics),
            "total": 0,
            "documents_matched": 0,
            "documents": [],
            "offset": offset,
            "limit": limit,
            "hits": [],
        }

    slots = _selected_field_slots(field_key)

    if document_id:
        if not store.exists(document_id):
            doc_ids = []
        else:
            doc_ids = [document_id]
    else:
        doc_ids = [row["document_id"] for row in store.list() if row.get("document_id")]

    matched_rows: list[tuple[int, str, int, dict[str, Any], tuple[Any, ...], list[str]]] = []
    doc_counts: list[dict[str, Any]] = []

    for did in doc_ids:
        try:
            doc_index = store.summary(did, SEARCH_SUMMARY_KIND, build_document_index)
        except FileNotFoundError:
            continue
        doc_title = doc_index["title"]
        doc_title_key = doc_title.casefold()
        doc_hit_count = 0

        for sent in doc_index["sentences"]:
            # Fast prefilter on diacritic-folded strings (superset of exact matches).
            if not all(
                any(ft in sent[fold_i] for _name, _raw_i, fold_i in slots)
                for ft in folded_terms
            ):
                continue

            if not ignore_diacritics:
                exact_haystacks = {
                    name: fold_text(sent[raw_i], ignore_diacritics=False)
                    for name, raw_i, _fold_i in slots
                }
                if not all(
                    any(et in exact_haystacks[name] for name, _raw_i, _fold_i in slots)
                    for et in exact_terms
                ):
                    continue
                matched_fields = [
                    name for name, _raw_i, _fold_i in slots
                    if any(et in exact_haystacks[name] for et in exact_terms)
                ]
                exact_rank = 0
            else:
                matched_fields = [
                    name for name, _raw_i, fold_i in slots
                    if any(ft in sent[fold_i] for ft in folded_terms)
                ]
                # Prefer exact-diacritic hits ahead of loose diacritic-folded ones.
                exact_ok = all(
                    any(et in fold_text(sent[raw_i], ignore_diacritics=False)
                        for _name, raw_i, _fold_i in slots)
                    for et in exact_terms
                )
                exact_rank = 0 if exact_ok else 1

            doc_hit_count += 1
            matched_rows.append((exact_rank, doc_title_key, sent[0], doc_index, sent, matched_fields))

        if doc_hit_count:
            doc_counts.append({
                "document_id": did,
                "title": doc_title,
                "hits": doc_hit_count,
            })

    matched_rows.sort(key=lambda item: (item[0], item[1], item[2]))
    doc_counts.sort(key=lambda row: (-row["hits"], row["title"].casefold()))

    total = len(matched_rows)
    page_rows = matched_rows[offset: offset + limit]

    hits: list[dict[str, Any]] = []
    for exact_rank, _title_key, _idx, doc_index, sent, matched_fields in page_rows:
        highlights: dict[str, list[list[int]]] = {}
        for name, raw_i, _fold_i in (
            ("source", 3, 9),
            ("morphemes", 4, 10),
            ("glosses", 5, 11),
            ("lemmas", 6, 12),
            ("translation", 7, 13),
            ("notes", 8, 14),
        ):
            if field_key != "all" and name != field_key:
                continue
            if name in matched_fields:
                spans = find_highlight_spans(
                    sent[raw_i], terms, ignore_diacritics=ignore_diacritics
                )
                if spans:
                    highlights[name] = spans

        hits.append({
            "document_id": doc_index["document_id"],
            "title": doc_index["title"],
            "block": sent[0],
            "sentence_id": sent[1],
            "segnum": sent[2],
            "source": sent[3],
            "morphemes": sent[4],
            "glosses": sent[5],
            "lemmas": sent[6],
            "translation": sent[7],
            "notes": sent[8],
            "matched_fields": matched_fields,
            "exact": exact_rank == 0,
            "highlights": highlights,
        })

    return {
        "query": query,
        "terms": terms,
        "field": field_key,
        "document_id": document_id or None,
        "ignore_diacritics": bool(ignore_diacritics),
        "total": total,
        "documents_matched": len(doc_counts),
        "documents": doc_counts,
        "offset": offset,
        "limit": limit,
        "hits": hits,
    }
