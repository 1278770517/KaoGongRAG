"""Stable category IDs and validation shared by classified retrieval endpoints."""

from dataclasses import asdict, dataclass


def _node(id_, name):
    return {"id": id_, "name": name}


def _parent(id_, name, *children):
    return dict(_node(id_, name), children=[_node(*child) for child in children])


CATEGORY_CATALOG = {
    "exams": [
        dict(_node("gk", "公基常识"), parents=[_parent("gk", "公基常识")]),
        dict(
            _node("xingce", "行测"),
            parents=[
                _parent(
                    "judgment",
                    "判断",
                    ("definition_judgment", "定义判断"),
                    ("scientific_reasoning", "科学推理"),
                    ("analogy_reasoning", "类比推理"),
                    ("logical_judgment", "逻辑判断"),
                    ("figure_reasoning", "图形推理"),
                ),
                _parent(
                    "quantitative",
                    "数量",
                    ("math_operations", "数学运算"),
                    ("number_reasoning", "数字推理"),
                ),
                _parent(
                    "verbal",
                    "言语",
                    ("logical_cloze", "逻辑填空"),
                    ("passage_reading", "篇章阅读"),
                    ("sentence_expression", "语句表达"),
                    ("reading_comprehension", "阅读理解"),
                ),
                _parent("data_analysis", "资料"),
            ],
        ),
    ]
}

_CHILDREN = {
    (exam["id"], parent["id"]): {child["id"] for child in parent["children"]}
    for exam in CATEGORY_CATALOG["exams"]
    for parent in exam["parents"]
}


@dataclass(frozen=True)
class CategoryScope:
    exam_category: str
    category_parent_id: str | None
    category_child_id: str | None = None

    def as_dict(self):
        return asdict(self)

    def contains(self, parent):
        actual = parent_category(parent)
        return (
            self.exam_category == actual.exam_category
            and self.category_parent_id == actual.category_parent_id
            and (
                (self.exam_category != "gk" and self.category_child_id is None)
                or self.category_child_id == actual.category_child_id
            )
        )


GK_SCOPE = CategoryScope("gk", "gk")
FIGURE_SCOPE = CategoryScope("xingce", "judgment", "figure_reasoning")


def parent_category(parent):
    exam = parent.get("exam_category")
    if exam in (None, "公基常识", "gk"):
        return CategoryScope(
            "gk",
            parent.get("category_parent_id") or "gk",
            parent.get("category_child_id"),
        )
    return CategoryScope(
        exam, parent.get("category_parent_id"), parent.get("category_child_id")
    )


def resolve_scope(exam=None, parent=None, child=None):
    exam = "gk" if exam is None else exam
    if exam == "gk" and parent is None:
        parent = "gk"
    children = _CHILDREN.get((exam, parent))
    if children is None or (child is not None and child not in children):
        raise ValueError("invalid_category_scope")
    return CategoryScope(exam, parent, child)
