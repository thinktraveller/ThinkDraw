"""Write the offline review page for one provisional SI evidence snapshot."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from pathlib import Path
import re
from urllib.parse import quote


_ARTIFACT = re.compile(r"artifacts/[0-9a-f]{64}\.png")

_STRUCTURE = {
    "candidate": "已解析",
    "unresolved": "未解析",
    "stereo_review": "立体化学待核",
    "roundtrip_review": "InChI 往返转换待核",
}

_FORMULA = {
    "consistent": "与 HRMS 离子式一致",
    "conflict": "与 HRMS 离子式冲突",
    "unavailable": "暂无可比较的 HRMS 离子式",
    "neutral_only": "仅与中性分子式一致，需核对加合离子的写法",
}

_VISUAL = {
    "same_graph": "转录与名称解析结构一致",
    "graph_conflict": "转录与名称解析结构冲突",
    "image_review": "转录结构待核",
    "heading_unresolved": "名称未解析，暂无法比较",
}

_STYLE = """
:root {
  color-scheme: light;
  --ink: #20342e;
  --muted: #4e6259;
  --line: #ced7ce;
  --paper: #f4f5ed;
  --green: #235441;
  --orange: #823a17;
  --red: #942f36;
  font-family: "Microsoft YaHei UI", "PingFang SC", "Source Han Sans SC", sans-serif;
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin: 0; background: var(--paper); color: var(--ink); line-height: 1.5; }
a { color: var(--green); text-underline-offset: .25em; }
a:hover { text-decoration-thickness: .13em; }
:focus-visible { outline: 3px solid #287553; outline-offset: 3px; }
h1, h2, p { margin: 0; }
.wrap { width: min(calc(100% - 2rem), 86rem); margin-inline: auto; }
.masthead {
  padding-block: clamp(2rem, 5vw, 3.75rem) clamp(1.5rem, 4vw, 2.5rem);
  background: #163a31;
  border-bottom: 4px solid #a1bd87;
  color: #fafbef;
}
.masthead h1 {
  font: 700 clamp(2rem, 5vw, 3.5rem)/1.18 "Songti SC", SimSun, "Noto Serif CJK SC", serif;
  letter-spacing: .055em;
}
.masthead p { margin-top: .75rem; color: #dbe6d5; }
main { padding-block: 1.5rem 3rem; }
.filters {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: .9rem 1.4rem;
  padding: 0 0 1rem;
  border-bottom: 1px solid var(--line);
}
.search { flex: 1 1 18rem; min-width: 0; }
.search label, .states legend { font-weight: 700; font-size: .9rem; }
.search input {
  display: block;
  width: 100%;
  margin-top: .3rem;
  padding: .58rem .7rem;
  border: 1px solid #9cab9f;
  border-radius: .35rem;
  background: #fff;
  color: var(--ink);
  font: inherit;
}
.states { min-width: 0; margin: 0; padding: 0; border: 0; }
.states legend { padding: 0; margin-bottom: .3rem; }
.options { display: flex; flex-wrap: wrap; gap: .35rem; }
.option { position: relative; cursor: pointer; }
.option input { position: absolute; width: 1px; height: 1px; opacity: 0; }
.option span {
  display: block;
  padding: .47rem .65rem;
  border: 1px solid #9cab9f;
  border-radius: .35rem;
  background: #fff;
  font-size: .9rem;
}
.option small { margin-left: .25rem; font-size: .83em; font-variant-numeric: tabular-nums; }
.option input:checked + span { border-color: var(--green); background: var(--green); color: #fff; }
.option input:focus-visible + span { outline: 3px solid #287553; outline-offset: 3px; }
.result { margin-block: .75rem; color: var(--muted); font-variant-numeric: tabular-nums; }
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 21rem), 1fr));
  align-items: start;
  gap: 1rem;
}
.card {
  overflow-wrap: anywhere;
  background: #fff;
  border: 1px solid var(--line);
  border-radius: .55rem;
}
.card[data-conflict="true"] { border-top: 3px solid var(--red); }
.card-head { padding: 1rem 1rem .75rem; }
.card h2 { font-size: 1rem; line-height: 1.55; hyphens: manual; }
.tags { display: flex; flex-wrap: wrap; gap: .4rem; margin-bottom: .5rem; font-size: .78rem; }
.tag { padding: .11rem .45rem; border-radius: .2rem; background: #e9efe2; color: #31503e; }
.tag-priority { background: #fbecd8; color: var(--orange); }
.tag-conflict { background: #f9e8e8; color: var(--red); }
.preview {
  display: grid;
  gap: .4rem;
  justify-items: center;
  margin-inline: 1rem;
  padding: .55rem;
  border: 1px solid var(--line);
  border-radius: .35rem;
  font-size: .84rem;
}
.preview img { display: block; width: 100%; height: 10rem; object-fit: contain; }
.card-body { padding: .85rem 1rem 1rem; }
.fields { margin: 0; font-size: .84rem; }
.fields > div { display: grid; grid-template-columns: 6.75em minmax(0, 1fr); gap: .3rem; }
.fields > div + div { margin-top: .2rem; }
.fields dt { color: var(--muted); }
.fields dd { margin: 0; }
.source { margin-top: .75rem; padding-top: .65rem; border-top: 1px solid var(--line); font-size: .84rem; }
.source p { color: var(--muted); }
.source a { display: inline-block; margin-top: .2rem; }
details { margin-top: .65rem; font-size: .84rem; }
details summary { color: var(--green); cursor: pointer; }
details .fields { margin-top: .5rem; }
.empty { padding: 1.5rem 0; color: var(--muted); }
"""

_SCRIPT = r"""
const controls = document.querySelector("#filters");
const search = document.querySelector("#search");
const result = document.querySelector("#result");
const empty = document.querySelector("#no-matches");
const cards = [...document.querySelectorAll(".card")];

function filterCards() {
  const mode = controls.querySelector("input[name=state]:checked").value;
  const terms = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  let shown = 0;
  for (const card of cards) {
    const item = card.dataset;
    const matchesState = mode === "all" ||
      (mode === "priority" && item.priority === "true") ||
      (mode === "conflict" && item.conflict === "true") ||
      (mode === "pending" && item.conflict === "false");
    const matchesText = terms.every((term) => item.search.includes(term));
    card.hidden = !(matchesState && matchesText);
    shown += Number(!card.hidden);
  }
  result.textContent = `显示 ${shown.toLocaleString("zh-CN")} / ${cards.length.toLocaleString("zh-CN")} 幅`;
  empty.hidden = shown > 0;
}

if (cards.length) {
  search.addEventListener("input", filterCards);
  controls.addEventListener("change", filterCards);
  controls.hidden = false;
  filterCards();
}
"""


def _artifact_path(value):
    if not isinstance(value, str) or not _ARTIFACT.fullmatch(value):
        raise ValueError("review image path must be a content-addressed PNG in artifacts/")
    return value


def _csp_hash(content):
    digest = b64encode(sha256(content.encode("utf-8")).digest()).decode("ascii")
    return f"'sha256-{digest}'"


def _text(value, default="—"):
    return escape(str(value if value is not None and value != "" else default))


def _field(label, value, *, monospace=False):
    value = _text(value)
    if monospace:
        value = f"<code>{value}</code>"
    return f"<div><dt>{label}</dt><dd>{value}</dd></div>"


def _has_conflict(row):
    return (row.get("formula_check") == "conflict" or row.get("visual_check") == "graph_conflict"
            or "embedded_label_review" in row.get("flags", ""))


def _card(row, priority, conflict, page_prefix):
    crop = _artifact_path(row.get("crop"))
    preview = page_prefix + _artifact_path(row.get("page_preview"))
    label_type = {"section": "章节号", "compound": "化合物编号"}.get(row.get("label_origin"), "编号")
    tags = []
    if row.get("label"):
        tags.append(f'<span class="tag">{label_type} {_text(row["label"])}</span>')
    if priority:
        tags.append('<span class="tag tag-priority">优先复核</span>')
    if conflict:
        tags.append('<span class="tag tag-conflict">有冲突</span>')

    search_key = " ".join(str(row.get(key) or "") for key in (
        "name", "label", "heading", "parent", "attachment", "page_label", "record_id", "embedded_labels", "formula",
    ))
    page_label = row.get("page_label")
    page = _text(page_label) if page_label else f'页索引 {_text(row.get("page_index"))}'

    checks = "".join((
        _field("名称解析", _STRUCTURE.get(row.get("status"), "待核")),
        _field("分子式对照", _FORMULA.get(row.get("formula_check"), _FORMULA["unavailable"])),
        _field("图像对照", _VISUAL.get(row.get("visual_check"), "未录入图像转录")),
    ))
    warnings = {"multiple_labels_for_structure": "同一文献中多个编号解析为同一结构",
                "component_charge_review": "需核对组分、电荷与比例",
                "embedded_label_review": "图内编号与标题不符"}
    for flag in row.get("flags", "").split(","):
        if flag in warnings:
            checks += _field("复查提示", warnings[flag])
    ion = " ".join(str(row.get(key) or "") for key in ("ion_formula", "ion_adduct")).strip()
    details = "".join((
        _field("Zotero 条目", row.get("parent"), monospace=True),
        _field("页索引", row.get("page_index")),
        _field("对象索引", row.get("object_index")),
        _field("原文标题", row.get("heading")),
        _field("图内文字编号", row.get("embedded_labels")),
        _field("计算分子式", row.get("formula"), monospace=True),
        _field("HRMS 离子", ion, monospace=True),
        _field("解析 SMILES", row.get("graph"), monospace=True),
        _field("图像转录结构", row.get("visual_graph"), monospace=True),
        _field("计算 InChI", row.get("inchi"), monospace=True),
        _field("记录 ID", row.get("record_id"), monospace=True),
    ))
    return f"""
<article class="card" data-priority="{str(priority).lower()}" data-conflict="{str(conflict).lower()}"
         data-search="{escape(search_key.lower())}">
  <div class="card-head">
    <p class="tags">{"".join(tags)}</p>
    <h2>{_text(row.get("name"), "未命名候选图")}</h2>
  </div>
  <a class="preview" href="{crop}" target="_blank" rel="noopener noreferrer">
    <img src="{crop}" alt="" loading="lazy" decoding="async">
    <span>打开裁图 PNG <span aria-hidden="true">↗</span></span>
  </a>
  <div class="card-body">
    <dl class="fields">{checks}</dl>
    <div class="source">
      <p>附件 <code>{_text(row.get("attachment"))}</code> · {page}</p>
      <a href="{preview}" target="_blank" rel="noopener noreferrer">打开原页 PNG <span aria-hidden="true">↗</span></a>
    </div>
    <details>
      <summary>定位与解析详情</summary>
      <dl class="fields">{details}</dl>
    </details>
  </div>
</article>
"""


def _option(value, label, count):
    checked = " checked" if value == "all" else ""
    return (
        f'<label class="option"><input type="radio" name="state" value="{value}"{checked}>'
        f'<span>{label} <small>{count:,}</small></span></label>'
    )


def write_gallery(stage, index, figures, priority):
    """Write review.html; its production directory must be a sibling of the index."""
    index_name = Path(index).name
    if not index_name or index_name == "..":
        raise ValueError("review page needs a named sibling index directory")
    page_prefix = f"../{quote(index_name, safe='')}/"
    priority_ids = {row["record_id"] for row in priority}
    items = [(row, row["record_id"] in priority_ids, _has_conflict(row)) for row in figures]
    cards = "".join(_card(row, urgent, conflict, page_prefix) for row, urgent, conflict in items)
    count = len(items)
    conflicts = sum(conflict for _, _, conflict in items)
    options = "".join((
        _option("all", "全部", count),
        _option("priority", "优先", sum(urgent for _, urgent, _ in items)),
        _option("conflict", "冲突", conflicts),
        _option("pending", "待核（无冲突）", count - conflicts),
    ))
    policy = ("default-src 'none'; img-src file:; base-uri 'none'; form-action 'none'; "
              f"style-src {_csp_hash(_STYLE)}; script-src {_csp_hash(_SCRIPT)}")
    initial = f"共 {count:,} 幅候选图" if count else "本次索引没有候选图。"
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="referrer" content="no-referrer">
  <meta http-equiv="Content-Security-Policy" content="{policy}">
  <title>候选结构图审阅</title>
  <style>{_STYLE}</style>
</head>
<body>
  <header class="masthead">
    <div class="wrap">
      <h1>候选结构图审阅</h1>
      <p>所有候选图均待独立复核。</p>
    </div>
  </header>
  <main class="wrap">
    <section id="filters" class="filters" aria-label="筛选候选图" hidden>
      <div class="search">
        <label for="search">搜索名称、编号或来源</label>
        <input id="search" type="search" autocomplete="off">
      </div>
      <fieldset class="states">
        <legend>核对状态</legend>
        <div class="options">{options}</div>
      </fieldset>
    </section>
    <p id="result" class="result" role="status">{initial}</p>
    <p id="no-matches" class="empty" hidden>没有符合条件的候选图。</p>
    <div class="cards">{cards}</div>
  </main>
  <script>{_SCRIPT}</script>
</body>
</html>
"""
    path = Path(stage) / "review.html"
    path.write_text(page, encoding="utf-8", newline="\n")
    return path
