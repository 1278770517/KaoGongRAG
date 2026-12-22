"""Pair figure-reasoning PDF text layers and retain images with their source geometry."""

import hashlib
import json
import re
import tempfile
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from .assets import asset_path
from .categories import CATEGORY_CATALOG, FIGURE_SCOPE, CategoryScope, resolve_scope

NUMBER = re.compile(r"^(?:第\s*)?([0-9]{1,4})\s*(?:[.．、](?![0-9])|题)\s*")
OPTION = re.compile(r"^([A-DＡ-Ｄ])[.．、:：)）]\s*")
INLINE_OPTION = re.compile(r"(?<!\S)([A-DＡ-Ｄ])[.．、:：)）]\s*")
ANSWER = re.compile(
    r"^\s*(?:故\s*(?:正确)?\s*答案\s*(?:为|是)|【答案】|答案\s*[:：])\s*([A-ZＡ-Ｚ])\s*[。.!！]?\s*$"
)
SECTION = re.compile(
    r"^(第\s*[一二三四五六七八九十百0-9]+\s*[章节部分]|(?:试卷|套题|题组)\s*[一二三四五六七八九十百0-9]+)(?:\s*[:：、.．]?\s*(.*))$"
)
BOOKLET_TITLE = re.compile(r"^专项智能练习\(([^()]+)\)$")
BOOKLET_CATEGORIES = {
    child["name"]: CategoryScope(exam["id"], parent["id"], child["id"])
    for exam in CATEGORY_CATALOG["exams"]
    if exam["id"] == "xingce"
    for parent in exam["parents"]
    for child in parent["children"]
}
CHUNK_LIMIT = 7500


@dataclass(frozen=True)
class Block:
    page: int
    bbox: tuple[float, float, float, float]
    text: str | None
    order: int = 0

    def location(self) -> dict:
        return {"page": self.page, "bbox": list(self.bbox), "order": self.order}


@dataclass
class Entry:
    chapter: tuple[str, ...]
    headings: tuple[str, ...]
    number: int
    raw_number: str
    blocks: list[Block] = field(default_factory=list)
    uncertain_numbering: bool = False

    @property
    def key(self):
        return self.chapter, self.number


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _normalized(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def _footer(texts: list[Block]) -> set[int]:
    """Detect split page-count text using the assembled line at the page edge."""
    groups = defaultdict(list)
    for index, block in enumerate(texts):
        if block.bbox[1] >= 880:
            groups[round(block.bbox[1])].append((index, block.text))
    return {
        index
        for group in groups.values()
        if re.fullmatch(
            r"第\d+页[,，]?共\d+页", _normalized("".join(text for _, text in group))
        )
        for index, _ in group
    }


def _blocks(document, *, include_blanks=False):
    raw_pages = []
    footer_image_pages = defaultdict(set)
    for page in document:
        page.set_rotation(0)
        width, height = page.rect.width, page.rect.height
        text = [
            (line["bbox"], "".join(span["text"] for span in line["spans"]).strip())
            for block in page.get_text(
                "dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
            )["blocks"]
            for line in block["lines"]
        ]
        if include_blanks:
            # PDF exports can draw a blank underline without adding any glyphs.
            marks = []
            for drawing in page.get_drawings():
                rect = drawing["rect"]
                if not (15 <= rect.width <= 120 and rect.height <= 1.5):
                    continue
                for bounds, value in text:
                    if (
                        bounds[1] <= rect.y0 <= bounds[3] + 1
                        and abs(bounds[2] - rect.x0) <= 6
                        and value.strip()
                    ):
                        marks.append(((rect.x0, bounds[1], rect.x1, bounds[3]), "____"))
                        break
            text.extend(marks)
        images = page.get_image_info(hashes=True)
        for image in images:
            x1, y1, x2, y2 = image["bbox"]
            if (
                y1 >= height * 0.94
                and y2 - y1 < height * 0.05
                and x2 - x1 < width * 0.35
            ):
                footer_image_pages[image["digest"]].add(page.number)
        raw_pages.append((width, height, text, images))

    for page_number, (width, height, text, images) in enumerate(raw_pages, 1):

        def make_block(
            rect, value, width=width, height=height, page_number=page_number
        ):
            x1, y1, x2, y2 = rect
            coordinates = (x1 / width, y1 / height, x2 / width, y2 / height)
            bbox = tuple(round(min(1, max(0, v)) * 1000, 4) for v in coordinates)
            return Block(page_number, bbox, value)

        # PDF generators often output separately positioned labels and question
        # text in stream order. Use geometric order, grouping like baselines.
        texts = sorted(
            (make_block(rect, value) for rect, value in text if value),
            key=lambda b: (round(b.bbox[1]), b.bbox[0]),
        )
        footer = _footer(texts)
        blocks = [b for i, b in enumerate(texts) if i not in footer]
        for image in images:
            x1, y1, x2, y2 = image["bbox"]
            if x1 >= width or x2 <= 0 or y1 >= height or y2 <= 0:
                continue
            if x1 <= 1 and x2 >= width - 1 and y2 - y1 >= height * 0.98:
                continue  # Page-sized backdrop, including clipped backdrop tiles.
            if len(footer_image_pages[image["digest"]]) > 1:
                continue
            blocks.append(make_block(image["bbox"], None))
        for order, b in enumerate(
            sorted(blocks, key=lambda b: (round(b.bbox[1]), b.bbox[0]))
        ):
            yield Block(b.page, b.bbox, b.text, order)


def _entries(blocks, role, scope):
    entries, issues = [], []
    headings, chapter = (), ()
    series = ""
    current = None
    for block in blocks:
        text = block.text or ""
        booklet = BOOKLET_TITLE.fullmatch(_normalized(text))
        if booklet:
            title = booklet[1]
            subject = title.rstrip("0123456789")
            category = BOOKLET_CATEGORIES.get(subject)
            if category is not None and not scope.contains(category.as_dict()):
                raise ValueError(
                    f"category_scope_mismatch: PDF 标题为「{subject}」，请选择对应分类"
                )
            # Retain the original figure-series key for existing question IDs.
            series_key = (
                title[len(subject) :]
                if subject == "图形推理"
                else title
                if title != subject
                else ""
            )
            if series_key:
                if series and series_key != series:
                    current = None
                    headings, chapter = (), ()
                series = series_key
            continue
        heading = SECTION.fullmatch(text)
        if heading:
            # Preserve subsection paths and repeated question numbers under
            # explicitly named sections and groups.
            kind = (
                "group" if text.startswith(("试卷", "套题", "题组")) else heading[1][-1]
            )
            levels = {"组": 0, "group": 0, "分": 1, "章": 2, "节": 3}
            current_level = levels[kind]
            chapter = tuple(
                p for p in chapter if levels[p.split(":", 1)[0]] < current_level
            )
            headings = headings[: len(chapter)] + (text,)
            chapter += (
                f"{kind}:{_normalized(heading[1])}:{_normalized(heading[2] or '')}",
            )
            current = None
            continue
        number = NUMBER.match(text)
        if number:
            # A number-like line inside a paragraph is not a new answer heading.
            # The answer format separates headings with whitespace or a terminal marker.
            uncertain = False
            if role == "answer" and current and current.blocks:
                previous = next(
                    (p for p in reversed(current.blocks) if p.text), current.blocks[-1]
                )
                has_answer = any(
                    ANSWER.fullmatch(
                        NUMBER.sub("", p.text or "", count=1)
                        if i == 0
                        else p.text or ""
                    )
                    for i, p in enumerate(current.blocks)
                )
                separated = (
                    block.page == previous.page
                    and block.bbox[1] - previous.bbox[3] > 15
                ) or has_answer
                # The PDF can wrap a numbered list inside the explanation onto
                # the next line (e.g. "5、？，故…"). It is still part of this answer.
                if not separated and "、" in number[0]:
                    current.blocks.append(block)
                    continue
                if not separated:
                    current.uncertain_numbering = uncertain = True
            key_chapter = ((f"series:{series}",) if series else ()) + chapter
            current = Entry(key_chapter, headings, int(number[1]), number[1])
            current.uncertain_numbering = uncertain
            entries.append(current)
        if current is not None:
            current.blocks.append(block)
        elif role == "answer" and ANSWER.fullmatch(text):
            issues.append(
                {
                    "code": "answer_without_question_number",
                    "answer_blocks": [block.location()],
                }
            )
    if not entries:
        issues.append({"code": "no_numbered_records", "source_role": role})
    return entries, issues


def _source(entry, document_id, role):
    return {
        "document_id": document_id,
        "sha256": document_id,
        "role": role,
        "chapter_path": list(entry.headings),
        "chapter_ids": list(entry.chapter),
        "original_number": entry.raw_number,
        "pages": list(dict.fromkeys(b.page for b in entry.blocks)),
        "blocks": [
            {
                **b.location(),
                "type": "image" if b.text is None else "text",
                "text": b.text,
            }
            for b in entry.blocks
        ],
    }


def _crop(document, block, root):
    page = document[block.page - 1]
    x1, y1, x2, y2 = block.bbox
    rect = pymupdf.Rect(
        x1 * page.rect.width / 1000,
        y1 * page.rect.height / 1000,
        x2 * page.rect.width / 1000,
        y2 * page.rect.height / 1000,
    )
    png = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=rect).tobytes("png")
    asset_id = hashlib.sha256(png).hexdigest()
    path = asset_path(root, asset_id)
    if not path.exists():
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=root, suffix=".tmp", delete=False
        ) as temporary:
            temporary.write(png)
        temporary_path = Path(temporary.name)
        try:
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)
    return asset_id


def _option_markers(text):
    first = OPTION.match(text)
    if not first:
        return []
    inline = list(INLINE_OPTION.finditer(text))
    if len(inline) > 1:
        return [
            (unicodedata.normalize("NFKC", part[1]), text[part.end() : end].strip())
            for part, end in zip(
                inline, [p.start() for p in inline[1:]] + [len(text)], strict=True
            )
        ]
    return [(unicodedata.normalize("NFKC", first[1]), text[first.end() :].strip())]


def _option_owner(image, anchors):
    """Use an explicit same-row label or an unambiguous single-column option span."""
    on_page = [(label, b) for label, b in anchors if b.page == image.page]
    left, top, right, bottom = image.bbox
    same_row = sorted(
        [
            (label, b)
            for label, b in on_page
            if min(b.bbox[3], bottom) > max(b.bbox[1], top)
        ],
        key=lambda item: item[1].bbox[0],
    )
    candidates = [
        label
        for index, (label, b) in enumerate(same_row)
        if left >= b.bbox[2]
        and (index + 1 == len(same_row) or right <= same_row[index + 1][1].bbox[0])
    ]
    if same_row:
        return candidates[0] if len(candidates) == 1 else None

    previous = [(label, b) for label, b in on_page if b.bbox[3] <= top]
    if not previous or len({round(b.bbox[0] / 10) for _, b in on_page}) != 1:
        return None
    label, b = previous[-1]
    if sum(p.bbox == b.bbox for _, p in previous) != 1:
        return None
    return label if left >= b.bbox[0] - 3 else None


def _question_parts(entry, add_asset):
    stem, anchors, option_items = [], [], {}
    duplicate_options = False
    continuation_blocks = []
    for index, block in enumerate(entry.blocks):
        if block.text is None:
            continue
        text = NUMBER.sub("", block.text, count=1) if index == 0 else block.text
        if not text:
            continue
        labels = _option_markers(text)
        if labels:
            for option_id, value in labels:
                duplicate_options |= option_id in option_items
                item = option_items.setdefault(
                    option_id,
                    {"option_id": option_id, "label": option_id, "blocks": []},
                )
                anchors.append((option_id, block))
                if (
                    value and value != option_id
                ):  # PDF export repeats image-only labels as A.A, etc.
                    item["blocks"].append((block, {"type": "text", "text": value}))
        elif anchors:
            continuation_blocks.append(block)
        else:
            stem.append(text)
    ambiguous = duplicate_options
    for block in continuation_blocks:
        owner = _option_owner(block, anchors)
        if owner is None:
            ambiguous = True
        else:
            option_items[owner]["blocks"].append(
                (block, {"type": "text", "text": block.text})
            )
    return _bind_images(entry, add_asset, stem, anchors, option_items, ambiguous)


def _bind_images(entry, add_asset, stem, anchors, option_items, ambiguous_options):
    option_ids = list(option_items)
    grouped, stem_ids, public_ids = [], [], []
    images = [b for b in entry.blocks if b.text is None]
    owners = [None if ambiguous_options else _option_owner(b, anchors) for b in images]
    placeholder_ids = [
        label
        for label, item in option_items.items()
        if not item["blocks"] and label not in owners
    ]
    for b, owner in zip(images, owners, strict=True):
        before_options = bool(anchors) and (b.page, b.order) < (
            anchors[0][1].page,
            anchors[0][1].order,
        )
        if owner:
            asset_id = add_asset(b, "option", owner)
            option_items[owner]["blocks"].append(
                (b, {"type": "image", "asset_id": asset_id})
            )
        elif before_options and not placeholder_ids and not ambiguous_options:
            asset_id = add_asset(b, "stem")
            stem_ids.append(asset_id)
        else:
            asset_id = add_asset(b, "grouped")
            grouped.append(
                {
                    **b.location(),
                    "image_asset_ids": [asset_id],
                    "candidate_option_ids": (placeholder_ids or option_ids)
                    if before_options
                    else option_ids,
                    "includes_stem": before_options or not anchors,
                }
            )
        public_ids.append(asset_id)

    options, refs = [], []
    for item in option_items.values():
        blocks = [
            value
            for _, value in sorted(
                item["blocks"], key=lambda row: (row[0].page, row[0].order)
            )
        ]
        options.append(
            {
                **item,
                "blocks": blocks,
                "text": "\n".join(b["text"] for b in blocks if b["type"] == "text"),
            }
        )
        images = [b["asset_id"] for b in blocks if b["type"] == "image"]
        if images:
            refs.append({"option_id": item["option_id"], "image_asset_ids": images})

    codes = []
    if ambiguous_options:
        codes.append("ambiguous_option_layout")
    if grouped:
        codes.append("ambiguous_image_binding")
    if set(option_ids) != set("ABCD") or any(
        not item["blocks"]
        and not any(item["option_id"] in ref["candidate_option_ids"] for ref in grouped)
        for item in options
    ):
        codes.append("missing_options")
    return {
        "stem": "\n".join(stem),
        "option_items": options,
        "options": {item["option_id"]: item["text"] for item in options},
        "stem_image_asset_ids": stem_ids,
        "option_image_refs": refs,
        "grouped_option_image_refs": grouped,
        "image_asset_ids": public_ids,
    }, codes


def _answer_parts(entry):
    choices, explanation = [], []
    for index, b in enumerate(entry.blocks):
        if b.text is None:
            continue
        value = NUMBER.sub("", b.text, count=1) if index == 0 else b.text
        marker = ANSWER.fullmatch(value)
        if marker:
            choices.append(unicodedata.normalize("NFKC", marker[1]))
        elif index == 0 and re.fullmatch(r"[A-DＡ-Ｄ]", value):
            choices.append(unicodedata.normalize("NFKC", value))
        elif value:
            explanation.append(value)
    if entry.uncertain_numbering:
        return None, "\n".join(explanation), "ambiguous_answer_boundary"
    if len(choices) != 1:
        return (
            None,
            "\n".join(explanation),
            "ambiguous_answer" if choices else "missing_answer",
        )
    return choices[0], "\n".join(explanation), None


def _chunks(parent):
    question = parent["question_text"]
    views = [("question", question)]
    if parent["answer"] and parent["explanation"]:
        prefix = f"题干上下文：{question}\n参考答案：{parent['answer']}\n解析依据："
        lines = parent["explanation"].splitlines(keepends=True)
        piece = ""
        for line in lines:
            if piece and len((prefix + piece + line).encode()) > CHUNK_LIMIT:
                views.append(("evidence", prefix + piece.strip()))
                piece = ""
            piece += line
        if piece:
            views.append(("evidence", prefix + piece.strip()))
    chunks = []
    for ordinal, (view, content) in enumerate(views):
        if not content or len(content.encode()) > CHUNK_LIMIT:
            continue
        evidence = view == "evidence"
        explanation_ids = parent["explanation_image_asset_ids"] if evidence else []
        public_assets = parent["image_asset_ids"]
        has_image = bool(public_assets or explanation_ids)
        chunks.append(
            {
                "chunk_id": _digest(
                    f"{parent['question_id']}:{parent['question_version']}:{ordinal}:{content}"
                ),
                "question_id": parent["question_id"],
                "question_version": parent["question_version"],
                "view_type": view,
                "chunk_ordinal": ordinal,
                "source_document_id": parent["question_source"]["document_id"],
                "source_pages": parent["source_pages"],
                "question_source_pages": parent["source_pages"],
                "answer_source_pages": parent["answer_source_pages"]
                if evidence
                else [],
                "content_hash": _digest(content),
                "index_generation": "service_v1",
                "status": parent["status"],
                "visibility": "test_only",
                "tenant_id": "shared",
                "question_type": "choice",
                "exam_category": parent["exam_category"],
                "category_parent_id": parent["category_parent_id"],
                "category_child_id": parent["category_child_id"],
                "image_asset_ids": public_assets,
                "stem_image_asset_ids": parent["stem_image_asset_ids"],
                "option_image_refs": parent["option_image_refs"],
                "grouped_option_image_refs": parent["grouped_option_image_refs"],
                "explanation_image_asset_ids": explanation_ids,
                "has_image": has_image,
                "image_context_missing": has_image,
                "image_description_status": "missing"
                if has_image
                else "not_applicable",
                "retrieval_text": content,
            }
        )
    return chunks


def _document_id(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _by_key(entries):
    groups = defaultdict(list)
    series = {
        entry.chapter[0]
        for entry in entries
        if entry.chapter and entry.chapter[0].startswith("series:")
    }
    for entry in entries:
        chapter, number = entry.key
        if len(series) == 1 and chapter and chapter[0] in series:
            chapter = chapter[
                1:
            ]  # A lone exercise title identifies the booklet, not a chapter.
        groups[(chapter, number)].append(entry)
    return groups, series


def prepare_paired(question_pdf, answer_pdf, asset_root, *, scope=FIGURE_SCOPE):
    """Return parents, index views, cropped asset records and review diagnostics."""
    if scope.exam_category != "xingce":
        raise ValueError("invalid_category_scope")
    scope = resolve_scope(
        scope.exam_category, scope.category_parent_id, scope.category_child_id
    )
    classification = scope.as_dict()
    parent_rows, chunks, assets, issues = [], [], [], []
    question_doc_id, answer_doc_id = map(_document_id, (question_pdf, answer_pdf))
    pair_id = _digest(f"{question_doc_id}:{answer_doc_id}")
    asset_root = Path(asset_root)

    with (
        pymupdf.open(question_pdf) as question_doc,
        pymupdf.open(answer_pdf) as answer_doc,
    ):
        if any(not doc.is_pdf or doc.needs_pass for doc in (question_doc, answer_doc)):
            raise ValueError("Both inputs must be readable, unencrypted PDFs")
        question_entries, question_issues = _entries(
            _blocks(
                question_doc,
                include_blanks=scope.category_parent_id == "verbal"
                and scope.category_child_id in (None, "logical_cloze"),
            ),
            "question",
            scope,
        )
        answer_entries, answer_issues = _entries(_blocks(answer_doc), "answer", scope)
        issues.extend(question_issues + answer_issues)
        question_by_key, question_series = _by_key(question_entries)
        answer_by_key, answer_series = _by_key(answer_entries)
        if (
            question_series
            and answer_series
            and question_series.isdisjoint(answer_series)
        ):
            issues.append(
                {
                    "code": "mismatched_booklet_titles",
                    "question_titles": sorted(question_series),
                    "answer_titles": sorted(answer_series),
                }
            )
            answer_by_key = {}

        for key, entries in answer_by_key.items():
            if key not in question_by_key:
                issues.append(
                    {
                        "code": "answer_without_matching_question",
                        "number": key[1],
                        "answer_sources": [
                            _source(entry, answer_doc_id, "answer") for entry in entries
                        ],
                    }
                )

        for key, questions in question_by_key.items():
            answers = answer_by_key.get(key, [])
            for index, question in enumerate(questions):
                question_id = _digest(f"{pair_id}:{json.dumps(key)}:{index}")
                question_source = _source(question, question_doc_id, "question")
                answer_sources = [
                    _source(entry, answer_doc_id, "answer") for entry in answers
                ]
                question_assets = []

                def add_asset(
                    block,
                    role,
                    option_id=None,
                    question_assets=question_assets,
                    question_id=question_id,
                ):
                    explanation = role == "explanation"
                    asset_id = _crop(
                        answer_doc if explanation else question_doc, block, asset_root
                    )
                    question_assets.append(
                        {
                            **block.location(),
                            "asset_id": asset_id,
                            "question_id": question_id,
                            "role": role,
                            "option_id": option_id,
                            "source_role": "answer" if explanation else "question",
                            "source_document_id": answer_doc_id
                            if explanation
                            else question_doc_id,
                        }
                    )
                    return asset_id

                parts, codes = _question_parts(question, add_asset)
                answer = explanation = None
                explanation_ids = []
                if len(questions) > 1:
                    codes.append("duplicate_question_key")
                if not answers:
                    codes.append("missing_matching_answer")
                elif len(answers) > 1:
                    codes.append("duplicate_answer_key")
                elif len(questions) == 1:
                    answer, explanation, answer_issue = _answer_parts(answers[0])
                    if answer_issue:
                        codes.append(answer_issue)
                    if not explanation:
                        codes.append("missing_explanation")
                    if answer and answer not in parts["options"]:
                        codes.append("answer_option_missing")
                        answer = None
                    explanation_ids = [
                        add_asset(b, "explanation")
                        for b in answers[0].blocks
                        if b.text is None
                    ]

                question_text = "\n".join(
                    [parts["stem"]]
                    + [
                        f"{label}. {value}".rstrip()
                        for label, value in parts["options"].items()
                    ]
                ).strip()
                if not parts["stem"]:
                    codes.append("missing_stem")
                if len(question_text.encode()) > CHUNK_LIMIT:
                    codes.append("question_text_exceeds_index_limit")
                    answer = None
                if (
                    answer
                    and explanation
                    and any(
                        len(
                            f"题干上下文：{question_text}\n参考答案：{answer}\n解析依据：{line}".encode()
                        )
                        > CHUNK_LIMIT
                        for line in explanation.splitlines()
                    )
                ):
                    codes.append("explanation_exceeds_index_limit")

                source_pages = question_source["pages"]
                answer_pages = list(
                    dict.fromkeys(
                        p for source in answer_sources for p in source["pages"]
                    )
                )
                if codes:
                    issues.append(
                        {
                            "number": question.number,
                            "question_id": question_id,
                            "codes": list(dict.fromkeys(codes)),
                            "question_source": question_source,
                            "answer_sources": answer_sources,
                            "grouped_option_image_refs": parts[
                                "grouped_option_image_refs"
                            ],
                        }
                    )
                parent = {
                    "question_id": question_id,
                    "number": question.number,
                    **parts,
                    **classification,
                    "status": "needs_review" if codes else "unreviewed",
                    "question_type": "choice",
                    "question_text": question_text,
                    "raw_text": "\n".join(b.text for b in question.blocks if b.text),
                    "answer": answer,
                    "explanation": explanation,
                    "source_pages": source_pages,
                    "answer_source_pages": answer_pages,
                    "pair_id": pair_id,
                    "question_source": question_source,
                    "answer_source": answer_sources[0]
                    if len(answers) == len(questions) == 1
                    else None,
                    "images": question_assets,
                    "explanation_image_asset_ids": explanation_ids,
                    "image_context_missing": bool(
                        parts["image_asset_ids"] or explanation_ids
                    ),
                    "material_id": None,
                }
                parent["question_version"] = int(
                    _digest(json.dumps(parent, sort_keys=True, ensure_ascii=False))[
                        :15
                    ],
                    16,
                )
                for asset in question_assets:
                    assets.append(
                        {**asset, "question_version": parent["question_version"]}
                    )
                parent_rows.append(parent)
                chunks.extend(_chunks(parent))
    return parent_rows, chunks, assets, issues
