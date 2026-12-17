"""Line alignment, Markdown navigation and review anchors."""
from __future__ import annotations

import difflib
import hashlib
import html
import posixpath
import re
from collections import defaultdict
from urllib.parse import unquote

from markdown_it import MarkdownIt


def digest(value: str):
    return hashlib.sha256(value.encode()).hexdigest()


def align(columns: list[list[str] | None], base: int):
    """Return one-based source line numbers. Align insertions against each other in each base gap."""
    active = [i for i, col in enumerate(columns) if col]
    if not active:
        return []
    if base not in active:
        base = active[0]
    pivot = columns[base]
    slots = [[None] * len(columns) for _ in pivot]
    gaps = defaultdict(lambda: defaultdict(list))
    for i in active:
        for tag, a, b, c, d in difflib.SequenceMatcher(None, pivot, columns[i], autojunk=False).get_opcodes():
            for x, y in zip(range(a, b), range(c, d)):
                slots[x][i] = y + 1
            if d - c > b - a:
                gaps[b][i].extend(range(c + b - a + 1, d + 1))
    output = []
    for n in range(len(pivot) + 1):
        if inserts := gaps.get(n):
            if len(inserts) == 1:
                k = next(iter(inserts))
                for j in inserts[k]:
                    row = [None] * len(columns)
                    row[k] = j
                    output.append(row)
            else:
                pieces = [[columns[k][j - 1] for j in inserts.get(k, [])] for k in range(len(columns))]
                for sub in align(pieces, next(iter(inserts))):
                    output.append([inserts[k][j - 1] if j else None for k, j in enumerate(sub)])
        if n < len(pivot):
            output.append(slots[n])
    return output


def references(docs):
    result = defaultdict(list)
    skills = {p.split("/")[0]: p for p in docs if p.count("/") == 1 and p.endswith("/SKILL.md")}
    names = re.compile(r"(?<![\w.-])(?:[$/`]|[*][*])?([\w-]+)(?![\w-])")
    for path, text in docs.items():
        for line, value in enumerate(text.splitlines(), 1):
            links = {}
            for m in re.finditer(r"[\w./@%-]+\.md\b", value):
                dest = resolve(path, m[0], docs)
                if dest:
                    links[dest] = "link" if value[:m.start()].endswith("](") else "path"
            for m in names.finditer(value):
                if (m[0] != m[1] or "-" in m[1]) and m[1] in skills:
                    links.setdefault(skills[m[1]], "skill" if m[0].startswith("$") else "mention")
            for dest, kind in links.items():
                if dest != path:
                    result[dest].append([path, line, kind, value.strip()[:240]])
    return result


def resolve(path, href, docs):
    raw = unquote(href.partition("#")[0])
    for root in (posixpath.dirname(path), path.split("/")[0], ""):
        candidate = posixpath.normpath(posixpath.join(root, raw)).removeprefix("skills/")
        if candidate in docs:
            return candidate
    return None


def preview(text, annotate=False):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    md.renderer.rules["image"] = lambda tokens, idx, *_: html.escape(tokens[idx].content)
    prefix, offset = "", 0
    if text.startswith("---\n") and "\n---\n" in text[4:]:
        meta, text = text[4:].split("\n---\n", 1)
        offset = meta.count("\n") + 3
        attr = f' data-lines="1 {offset}"' if annotate else ""
        prefix = f"<details{attr}><summary>Frontmatter</summary><pre>" + html.escape(meta) + "</pre></details>"
    tokens = md.parse(text)
    if annotate:
        for token in tokens:
            if token.map and token.tag and not token.hidden and token.nesting != -1:
                start, end = token.map
                token.attrSet("data-lines", f"{offset + start + 1} {offset + end}")
    return prefix + md.renderer.render(tokens, md.options, {})


def anchor(comment, lines):
    text = comment.get("sr7_text")
    if text is None or not text.strip():
        return None, False
    n = comment.get("sr7_line") or 0
    if 0 < n <= len(lines) and lines[n - 1] == text:
        return n, False
    matches = [i for i, value in enumerate(lines, 1) if value == text]
    if len(matches) == 1:
        return matches[0], False
    return None, True


def compare(documents, target, base):
    results = {}
    for path in sorted(set().union(*documents)):
        texts = [docs.get(path) for docs in documents]
        columns = [None if t is None else t.splitlines() for t in texts]
        rows = align(columns, base)
        if len(columns) == 1:
            kind = "present"
        elif texts[target] is None:
            kind = "missing"
        elif all(t is None for k, t in enumerate(texts) if k != target):
            kind = "added"
        elif len(set(texts)) == 1:
            kind = "same"
        else:
            kind = "changed"
        changes = [n for n, row in enumerate(rows) if len({columns[i][ln-1] if ln else None
                                                          for i, ln in enumerate(row)}) > 1]
        fingerprint = digest(repr(texts))
        sides = ["base" if i == base else "missing" if col is None else "new" if columns[base] is None
                 else "same" if col == columns[base] else "changed" for i, col in enumerate(columns)]
        results[path] = dict(columns=columns, rows=rows, kind=kind, sides=sides, changes=changes, fingerprint=fingerprint)
    return results
