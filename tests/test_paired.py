from collections import Counter
from pathlib import Path

import pymupdf
import pytest

from rag_service.paired import prepare_paired


def write_pdf(path, pages):
    with pymupdf.open() as doc:
        for elements in pages:
            page = doc.new_page()
            for x, y, text in elements:
                if isinstance(text, bytes):
                    page.insert_image(pymupdf.Rect(x, y, x + 25, y + 20), stream=text)
                else:
                    page.insert_text((x, y), text, fontname="china-s", fontsize=12)
        doc.save(path)


def create_image(color):
    with pymupdf.open() as doc:
        page = doc.new_page(width=25, height=20)
        page.draw_rect(page.rect, fill=color)
        return page.get_pixmap().tobytes("png")


def test_assigns_separate_images_to_ordered_option_blocks(tmp_path):
    question, answer = tmp_path / "q.pdf", tmp_path / "a.pdf"
    write_pdf(
        question,
        [
            [
                (40, 45, "1. 选出正确的图案"),
                (45, 58, create_image((1, 0, 0))),
                (45, 100, "A. 左图"),
                (70, 115, create_image((0, 1, 0))),
                (45, 155, "B."),
                (70, 165, create_image((0, 0, 1))),
                (45, 205, "C. 文字"),
                (45, 225, "D. 文字"),
            ]
        ],
    )
    write_pdf(
        answer,
        [
            [
                (45, 45, "1. 只有乙项符合。"),
                (45, 61, create_image((1, 1, 0))),
                (45, 100, "故正确答案为B。"),
            ]
        ],
    )
    parents, chunks, assets, issues = prepare_paired(
        question, answer, tmp_path / "assets"
    )
    assert not issues
    assert len(parents) == 1
    parent = parents[0]
    assert parent["answer"] == "B"
    assert parent["status"] == "unreviewed"
    assert parent["options"] == {"A": "左图", "B": "", "C": "文字", "D": "文字"}
    asset_by_role = {r["option_id"] or r["role"]: r for r in assets}
    a = asset_by_role["A"]["asset_id"]
    b = asset_by_role["B"]["asset_id"]
    assert parent["option_items"][0]["blocks"] == [
        {"type": "text", "text": "左图"},
        {"type": "image", "asset_id": a},
    ]
    assert parent["option_items"][1]["blocks"] == [{"type": "image", "asset_id": b}]
    assert parent["option_image_refs"] == [
        {"option_id": "A", "image_asset_ids": [a]},
        {"option_id": "B", "image_asset_ids": [b]},
    ]
    assert parent["stem_image_asset_ids"] == [asset_by_role["stem"]["asset_id"]]
    private = asset_by_role["explanation"]
    assert private["source_role"] == "answer"
    assert private["asset_id"] not in parent["image_asset_ids"]
    assert private["question_version"] == parent["question_version"]
    assert all(
        (tmp_path / "assets" / f"{asset['asset_id']}.png").is_file() for asset in assets
    )
    public, evidence = chunks
    assert public["view_type"] == "question"
    assert not public["explanation_image_asset_ids"]
    assert "只有乙项符合" not in public["retrieval_text"]
    assert evidence["explanation_image_asset_ids"] == [private["asset_id"]]
    assert "只有乙项符合" in evidence["retrieval_text"]


def test_duplicate_keys_and_invalid_matches_are_flagged_without_evidence(tmp_path):
    question, answer = tmp_path / "q.pdf", tmp_path / "a.pdf"

    def question_page(heading, number):
        return [
            (40, 30, heading),
            (40, 60, f"{number}. 选择正确选项"),
            (40, 80, "A. 一 B. 二 C. 三 D. 四"),
        ]

    write_pdf(
        question,
        [
            question_page("第一章 第一单元", 1),
            question_page("第一章 第一单元", 1),
            question_page("第二章 第二单元", 1),
            question_page("第三章 第三单元", 1),
            question_page("第三章 第三单元", 2),
        ],
    )
    write_pdf(
        answer,
        [
            [
                (40, 30, "第三章 第三单元"),
                (40, 60, "2. 答案内容。"),
                (40, 85, "故正确答案为E。"),
                (40, 200, "1. B"),
            ],
            [
                (40, 30, "第一章 第一单元"),
                (40, 60, "1. 正确选项是一。"),
                (40, 85, "故正确答案为A。"),
            ],
            [
                (40, 30, "第二章 异名"),
                (40, 60, "1. 正确选项是二。"),
                (40, 85, "故正确答案为B。"),
            ],
        ],
    )
    parents, chunks, _, issues = prepare_paired(question, answer, tmp_path / "assets")
    assert len(parents) == len({p["question_id"] for p in parents}) == 5
    by_id = {p["question_id"]: p for p in issues if "question_id" in p}
    assert all(p["status"] == "needs_review" for p in parents)
    assert [s["view_type"] for s in chunks] == ["question"] * 5
    assert [by_id[p["question_id"]]["codes"] for p in parents] == [
        ["duplicate_question_key"],
        ["duplicate_question_key"],
        ["missing_matching_answer"],
        ["missing_explanation"],
        ["answer_option_missing"],
    ]
    assert parents[3]["answer"] == "B"
    assert any(
        issue.get("code") == "answer_without_matching_question" for issue in issues
    )


QUESTION_SAMPLE = Path.home() / "Downloads" / "图形推理.pdf"
ANSWER_SAMPLE = Path.home() / "Downloads" / "图形推理_答案.pdf"


def test_paired_booklet_uses_selected_category(tmp_path):
    from rag_service.categories import resolve_scope

    questions = tmp_path / "questions.pdf"
    answers = tmp_path / "answers.pdf"
    assets = tmp_path / "assets"
    write_pdf(
        questions,
        [[(40, 30, "专项智能练习（逻辑填空1）"), (40, 55, "1. 选择正确选项")]],
    )
    write_pdf(answers, [[(40, 55, "1. B")]])
    with pytest.raises(ValueError, match="category_scope_mismatch"):
        prepare_paired(questions, answers, assets)
    assert not assets.exists()
    scope = resolve_scope("xingce", "verbal", "logical_cloze")
    parents, chunks, _, _ = prepare_paired(questions, answers, assets, scope=scope)
    assert parents and chunks
    assert all(scope.contains(record) for record in parents + chunks)


@pytest.mark.skipif(
    not (QUESTION_SAMPLE.is_file() and ANSWER_SAMPLE.is_file()),
    reason="Local sample PDFs unavailable",
)
def test_sample_pairs_all_30_and_preserves_composites(tmp_path):
    results = prepare_paired(QUESTION_SAMPLE, ANSWER_SAMPLE, tmp_path / "assets")
    parents, chunks, assets, issues = results
    assert [p["number"] for p in parents] == list(range(1, 31))
    assert "".join(p["answer"] for p in parents) == "DDCDADBACABBCAAADCDAAACACCBBAD"
    assert Counter(c["view_type"] for c in chunks) == {"question": 30, "evidence": 30}
    assert Counter(a["role"] for a in assets) == {
        "grouped": 25,
        "stem": 5,
        "explanation": 6,
    }
    assert len(issues) == 25
    assert all(issue["codes"] == ["ambiguous_image_binding"] for issue in issues)
    fourth = parents[3]
    assert fourth["source_pages"] == fourth["answer_source_pages"] == [1, 2]
    assert fourth["option_image_refs"] == []
    [composite] = fourth["grouped_option_image_refs"]
    assert composite["page"] == 2
    assert composite["candidate_option_ids"] == list("ABCD")
    assert composite["includes_stem"]
    assert "注：" in fourth["explanation"]
    assert all("base64" not in c["retrieval_text"] for c in chunks)
    assert results == prepare_paired(
        QUESTION_SAMPLE, ANSWER_SAMPLE, tmp_path / "assets"
    )
