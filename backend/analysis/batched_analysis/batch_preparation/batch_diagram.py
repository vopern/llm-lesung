"""A batch manifest as one self-contained HTML page: per document the structure
as bands and the batches as lanes over it, an outline × batches table, one card
per batch, and a grid of batches × existing §§. Needs only the manifest."""

import html
import re
from collections import defaultdict

WIDTH = 1100  # px of the document bar
GUTTER = 170  # px for lane labels
BAND = 16
LANE = 14
DEPTH = 3

CSS = """
:root { --bg:#fbfaf8; --fg:#1d1d1f; --muted:#6b6b70; --line:#dedcd6; --band-a:#e9e6df; --band-b:#d9d5cb;
  --gap:#d23c3c; --overlap:#e08a1e; --ok:#2f7d4f; --card:#fff; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --bg:#17171a; --fg:#ececef;
  --muted:#9a9aa2; --line:#33333a; --band-a:#2a2a30; --band-b:#383840; --card:#1f1f24; } }
body { background:var(--bg); color:var(--fg); font:13px/1.45 system-ui, sans-serif; margin:0; padding:16px 24px; }
h1 { font-size:18px; margin:0 0 4px; } h2 { font-size:16px; margin:28px 0 8px; } h3 { font-size:14px; margin:18px 0 6px; }
.muted { color:var(--muted); } .bad { color:var(--gap); font-weight:600; } .good { color:var(--ok); font-weight:600; }
.badges { display:flex; flex-wrap:wrap; gap:8px; margin:12px 0; }
.badge { background:var(--card); border:1px solid var(--line); border-radius:6px; padding:6px 10px; }
.badge b { display:block; font-size:16px; }
.scroll { overflow-x:auto; background:var(--card); border:1px solid var(--line); border-radius:6px; padding:8px; }
svg text { fill:var(--fg); font:11px system-ui, sans-serif; }
svg .lbl { fill:var(--muted); }
.band0 { fill:var(--band-a); } .band1 { fill:var(--band-b); }
svg rect.band0, svg rect.band1 { stroke:var(--bg); stroke-width:.5; }
table { border-collapse:collapse; background:var(--card); }
td, th { border:1px solid var(--line); padding:3px 6px; text-align:right; white-space:nowrap; }
th { font-weight:600; } td.l, th.l { text-align:left; }
.bar { display:inline-block; height:8px; background:var(--muted); vertical-align:middle; }
.bar.over { background:var(--gap); }
.grid td { text-align:center; min-width:16px; } .grid td.l { text-align:left; } tr.unassigned td.l { color:var(--gap); }
.legend span { margin-right:14px; } .sw { display:inline-block; width:12px; height:10px; vertical-align:middle; margin-right:4px; }
table.outline td, table.outline th { padding:2px 6px; } table.outline td.c { text-align:center; min-width:22px; }
table.outline td.f { color:var(--fg); } table.outline td.p { color:var(--overlap); } table.outline td.x { color:var(--muted); }
table.outline tr.doc td { background:var(--band-a); } th.col { cursor:pointer; min-width:22px; text-align:center; }
.tg { display:inline-block; width:14px; cursor:pointer; color:var(--muted); }
.hl { outline:2px solid var(--overlap); outline-offset:-2px; }
.cards { display:grid; grid-template-columns:repeat(auto-fill, minmax(340px, 1fr)); gap:10px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:6px; padding:10px 12px; cursor:pointer; }
.card h4 { margin:8px 0 2px; font-size:12px; } .card ul { margin:0; padding-left:18px; } .card p { margin:2px 0; }
.stack { display:flex; height:10px; margin:6px 0 2px; border:1px solid var(--line); border-radius:3px; overflow:hidden; }
.stack.over { border-color:var(--gap); } .stack span { display:block; height:100%; }
.small { font-size:12px; }
"""


def _e(s) -> str:
    return html.escape(str(s), quote=True)


def _hue(i: int) -> str:
    return f"hsl({(i * 137.5) % 360:.0f},58%,52%)"


def _walk(nodes, depth=0):
    for n in nodes:
        yield n, depth
        yield from _walk(n["children"], depth + 1)


def _doc_svg(doc: dict, batches: list[dict], colors: dict[str, str], check: dict, depth: int) -> str:
    total = max(1, doc["chars"])
    x = lambda pos: GUTTER + pos * WIDTH / total
    w = lambda a, b: max(0.6, (b - a) * WIDTH / total)
    parts, y = [], 0
    # structure bands
    rows = defaultdict(list)
    for node, d in _walk(doc["entries"]):
        if d < depth:
            rows[d].append(node)
    for d in range(depth):
        if not rows[d]:
            continue
        parts.append(f'<text class="lbl" x="4" y="{y + 12}">Gliederung {d + 1}</text>')
        for i, n in enumerate(rows[d]):
            width = w(n["start"], n["end"])
            parts.append(f'<rect class="band{i % 2}" x="{x(n["start"]):.1f}" y="{y}" width="{width:.1f}" '
                         f'height="{BAND - 2}"><title>{_e(n["id"])} — {_e(n["label"])} '
                         f'({n["end"] - n["start"]:,} Z.)</title></rect>')
            short = n["id"].rsplit("/", 1)[-1]
            if width > 7 * len(short) + 4:
                parts.append(f'<text x="{x(n["start"]) + 3:.1f}" y="{y + 11}" pointer-events="none">'
                             f'{_e(short)}</text>')
        y += BAND
    # coverage: gaps red, focus read twice orange
    y += 4
    parts.append(f'<text class="lbl" x="4" y="{y + 11}">Abdeckung</text>'
                 f'<rect x="{GUTTER}" y="{y}" width="{WIDTH}" height="{LANE - 2}" fill="var(--ok)" opacity=".35"/>')
    for a, b in check["uncovered"].get(doc["id"], []):
        parts.append(f'<rect x="{x(a):.1f}" y="{y}" width="{max(2, w(a, b)):.1f}" height="{LANE - 2}" '
                     f'fill="var(--gap)"><title>in keinem Batch: {a:,}–{b:,} ({b - a:,} Z.)</title></rect>')
    for a, b, keys in check["focus_overlaps"].get(doc["id"], []):
        parts.append(f'<rect x="{x(a):.1f}" y="{y}" width="{w(a, b):.1f}" height="{LANE - 2}" '
                     f'fill="var(--overlap)"><title>Fokus in {_e(", ".join(keys))}: {a:,}–{b:,} '
                     f'({b - a:,} Z.)</title></rect>')
    y += LANE + 4
    # one lane per batch with spans in this document
    for it in batches:
        spans = [sp for sp in it["spans"] if sp["doc"] == doc["id"]]
        if not spans:
            continue
        c = colors[it["key"]]
        parts.append(f'<text x="4" y="{y + 10}"><title>{_e(it["key"])}</title>{_e(it["key"][:26])}</text>')
        parts.append(f'<line x1="{GUTTER}" x2="{GUTTER + WIDTH}" y1="{y + LANE / 2 - 1}" y2="{y + LANE / 2 - 1}" '
                     f'stroke="var(--line)"/>')
        for sp in sorted(spans, key=lambda s: s["focus"]):
            style = (f'fill="{c}"' if sp["focus"] else
                     f'fill="{c}" fill-opacity=".25" stroke="{c}" stroke-width=".8"')
            role = "Fokus" if sp["focus"] else "Kontext"
            parts.append(f'<rect x="{x(sp["start"]):.1f}" y="{y + 1}" width="{w(sp["start"], sp["end"]):.1f}" '
                         f'height="{LANE - 4}" {style}><title>{_e(it["key"])} · {role} · '
                         f'{sp["start"]:,}–{sp["end"]:,} ({sp["end"] - sp["start"]:,} Z.)</title></rect>')
        y += LANE
    # character scale
    y += 4
    for k in range(6):
        pos = total * k / 5
        parts.append(f'<line x1="{x(pos):.1f}" x2="{x(pos):.1f}" y1="{y}" y2="{y + 4}" stroke="var(--muted)"/>'
                     f'<text class="lbl" x="{x(pos) - (24 if k == 5 else 0):.1f}" y="{y + 15}">{pos / 1000:,.0f}k</text>')
    y += 20
    return (f'<svg width="{GUTTER + WIDTH + 10}" height="{y}" xmlns="http://www.w3.org/2000/svg">'
            + "".join(parts) + "</svg>")


_SEG = [(re.compile(r"^art(\d+\w*)$"), "Art. {}"), (re.compile(r"^neu(\d+\w*)$"), "Art. {} (neu)"),
        (re.compile(r"^nr(\d+\w*)$"), "Nr. {}"), (re.compile(r"^§(.+)$"), "§ {}"),
        (re.compile(r"^abs(\d+\w*)$"), "Abs. {}")]


_KIND = {"vorblatt": "Vorblatt", "begruendung": "Begründung", "beschluss": "Beschlussempfehlung",
         "synopse": "Zusammenstellung", "bericht": "Bericht"}


def short(node: dict) -> str:
    """A node's name as a reader says it: "Art. 1", "Nr. 5", "Zu Art. 3", "Buchst. a)"."""
    seg = node["id"].rsplit("/", 1)[-1].split("~")[0]
    name = next((fmt.format(m.group(1)) for rx, fmt in _SEG if (m := rx.match(seg))), None)
    if name is None and node["kind"] == "buchstabe":
        name = f"Buchst. {seg})"
    if name is None:
        return _KIND.get(node["kind"]) or node["label"].split(" (")[0][:40]
    return f"Zu {name}" if node["kind"] == "zu" else name


def _doc_name(doc: dict) -> str:
    return "Entwurf" if doc["typ"] == "gesetzentwurf" else f"Bempf {doc['drucksache']}"


def _overlap(a: int, b: int, ranges: list[tuple[int, int]]) -> int:
    return sum(max(0, min(b, y) - max(a, x)) for x, y in ranges)


def _ranges(it: dict, doc_id: str, focus: bool) -> list[tuple[int, int]]:
    return [(sp["start"], sp["end"]) for sp in it["spans"] if sp["doc"] == doc_id and sp["focus"] == focus]


def describe(doc: dict, ranges: list[tuple[int, int]]) -> list[str]:
    """The parts of ``doc`` that ``ranges`` hold, as reader-facing lines: whole parts
    as runs of siblings ("Art. 1 › Nr. 5 – Nr. 22"), cut parts with their share."""
    found = []  # (path, parent id, sibling index, name, chars or None for whole)

    def visit(nodes, path, parent):
        for i, n in enumerate(nodes):
            size = n["end"] - n["start"]
            got = _overlap(n["start"], n["end"], ranges)
            if not got:
                continue
            if got >= 0.95 * size:
                found.append((path, parent, i, short(n), None))
            elif n["children"] and _overlap(n["children"][0]["start"], n["end"], ranges):
                visit(n["children"], path + [short(n)], n["id"])
            else:
                found.append((path, parent, i, short(n), ("Überschrift" if n["children"] else "Teil", got)))
    visit(doc["entries"], [], doc["id"])
    lines, k = [], 0
    while k < len(found):
        path, parent, _, name, part = found[k]
        j = k
        while (part is None and j + 1 < len(found) and found[j + 1][1] == parent
               and found[j + 1][2] == found[j][2] + 1 and found[j + 1][4] is None):
            j += 1
        head = " › ".join(path + [name if j == k else f"{name} – {found[j][3]}"])
        lines.append(head + (f" ({part[0]}, {part[1]:,} Z.)" if part is not None else ""))
        k = j + 1
    return lines


def _cell(node: dict, f: int, c: int) -> str:
    size = max(1, node["end"] - node["start"])
    if f >= 0.95 * size:
        return '<td class="c f" title="prüft">●</td>'
    if f:
        return f'<td class="c p" title="prüft {100 * f // size} %">◑</td>'
    return '<td class="c x" title="liest mit">○</td>' if c else "<td></td>"


def _outline(m: dict) -> str:
    """The structure as a collapsible table of contents × batches."""
    batches = m["batches"]
    big = 0.25 * (m["window_chars"] or 120_000)
    head = "".join(f'<th class="col" data-col="{k}" title="{_e(it["key"])}">B{k + 1}</th>'
                   for k, it in enumerate(batches))
    rows = []
    for doc in m["documents"]:
        spans = [(k, _ranges(it, doc["id"], True), _ranges(it, doc["id"], False)) for k, it in enumerate(batches)]
        spans = [s for s in spans if s[1] or s[2]]
        rows.append(f'<tr class="doc" data-id="{_e(doc["id"])}"><td class="l"><span class="tg">▾</span>'
                    f'<b>{_e(_doc_name(doc))}</b> <span class="muted">Drucksache {_e(doc["drucksache"])}</span></td>'
                    f'<td>{doc["chars"]:,}</td><td></td>' + "<td></td>" * len(batches) + "</tr>")
        for node, depth in _walk(doc["entries"]):
            cov = {k: (_overlap(node["start"], node["end"], fr), _overlap(node["start"], node["end"], cr))
                   for k, fr, cr in spans}
            cov = {k: v for k, v in cov.items() if v[0] or v[1]}
            holders = sum(1 for f, _ in cov.values() if f)
            size = node["end"] - node["start"]
            warn = [w for w, cond in (("in keinem Batch", not cov),
                                      (f"ungeteilt {size // 1000}k", not node["children"] and size > big),
                                      ("doppelte Überschrift", "~" in node["id"].rsplit("/", 1)[-1])) if cond]
            open_ = node["children"] and holders > 1
            toggle = f'<span class="tg">{"▾" if open_ else "▸"}</span>' if node["children"] else '<span class="tg"></span>'
            label = node["label"]
            cells = "".join(_cell(node, *cov[k]) if k in cov else "<td></td>" for k in range(len(batches)))
            rows.append(f'<tr data-id="{_e(node["id"])}"{" data-open" if open_ else ""}>'
                        f'<td class="l" style="padding-left:{8 + 16 * (depth + 1)}px" title="{_e(node["id"])}">'
                        f'{toggle}{_e(label[:90])}</td><td>{size:,}</td>'
                        f'<td class="l bad">{_e(" · ".join(warn))}</td>{cells}</tr>')
    legend = ('<p class="muted">● prüft (Fokus) · ◑ prüft einen Teil · ○ liest mit (Kontext: Begründung, '
              'Ausschussfassung, Überschriften). ▸ klappt auf; aufgeklappt sind die Teile, die über mehrere '
              'Batches verteilt sind. Ein Klick auf B… springt zur Karte.</p>')
    return (legend + '<div class="scroll"><table class="outline"><thead><tr><th class="l">Gliederung</th>'
            f'<th>Zeichen</th><th class="l">Hinweis</th>{head}</tr></thead><tbody>' + "".join(rows)
            + "</tbody></table></div>")


def _cards(m: dict) -> str:
    """One card per batch: what it checks, what it reads alongside, how it fills the window."""
    window = m["window_chars"]
    docs = {d["id"]: d for d in m["documents"]}
    existing = {u["id"]: u for u in m["existing"]}
    out = []
    for k, it in enumerate(m["batches"]):
        color = _hue(k)
        context = it["chars"] - it["focus_chars"]
        scale = max(window or 0, it["total_chars"]) or 1
        segs = [(it["focus_chars"], color, 1, "prüft"), (context, color, .35, "liest mit"),
                (it["existing_chars"], "var(--muted)", .6, "Bestandsrecht")]
        bar = "".join(f'<span style="width:{100 * n / scale:.2f}%;background:{c};opacity:{o}" '
                      f'title="{t}: {n:,} Z."></span>' for n, c, o, t in segs if n)
        checks, reads = [], []
        for doc_id in dict.fromkeys(sp["doc"] for sp in it["spans"]):
            doc = docs[doc_id]
            for focus, target in ((True, checks), (False, reads)):
                lines = describe(doc, _ranges(it, doc_id, focus))
                target += [f"{_doc_name(doc)}: {line}" for line in lines]

        def lst(lines: list[str]) -> str:
            shown = "".join(f"<li>{_e(x)}</li>" for x in lines[:12])
            more = f'<li class="muted">… {len(lines) - 12} weitere</li>' if len(lines) > 12 else ""
            return f"<ul>{shown}{more}</ul>" if lines else '<p class="muted">—</p>'

        def law_list(ids: list[str]) -> str:
            return _e(", ".join(f'{existing[i]["gesetz"]} {existing[i]["enbez"]}' for i in ids)) or "—"
        fill = (f'{it["total_chars"]:,} von {window:,} Zeichen ({100 * it["total_chars"] / window:.0f} %)'
                if window else f'{it["total_chars"]:,} Zeichen')
        out.append(
            f'<div class="card" id="card-{k}" data-col="{k}"><div class="ch"><span class="sw" style="background:{color}">'
            f'</span><b>B{k + 1}</b> {_e(it["key"])} <span class="muted">· {fill}</span></div>'
            f'<div class="stack{" over" if window and it["total_chars"] > window else ""}">{bar}</div>'
            f'<div class="muted small">prüft {it["focus_chars"]:,} · liest mit {context:,} · '
            f'Bestandsrecht {it["existing_chars"]:,}</div>'
            f'<h4>Prüft</h4>{lst(checks)}<h4>Liest mit</h4>{lst(reads)}'
            f'<h4>Bestandsrecht</h4><details><summary>{len(it["existing_fed"])} gesendet'
            f'{f", <span class=bad>{len(it["existing_dropped"])} kein Platz</span>" if it["existing_dropped"] else ""}</summary>'
            f'<p>{law_list(it["existing_fed"])}</p>'
            f'{f"<p class=bad>kein Platz: {law_list(it["existing_dropped"])}</p>" if it["existing_dropped"] else ""}</details></div>')
    return '<div class="cards">' + "".join(out) + "</div>"


SCRIPT = """
const rows = [...document.querySelectorAll('table.outline tbody tr')];
const open = new Set(rows.filter(r => r.classList.contains('doc') || r.hasAttribute('data-open')).map(r => r.dataset.id));
function refresh() {
  for (const r of rows) {
    const parts = r.dataset.id.split('/');
    let shown = true;
    for (let k = 1; k < parts.length; k++) if (!open.has(parts.slice(0, k).join('/'))) { shown = false; break; }
    r.style.display = shown ? '' : 'none';
    const tg = r.querySelector('.tg');
    if (tg && tg.textContent) tg.textContent = open.has(r.dataset.id) ? '▾' : '▸';
  }
}
for (const r of rows) r.querySelector('.tg').addEventListener('click', () => {
  const id = r.dataset.id; open.has(id) ? open.delete(id) : open.add(id); refresh(); });
function mark(col) {
  document.querySelectorAll('.hl').forEach(e => e.classList.remove('hl'));
  if (col === null) return;
  document.querySelectorAll('table.outline tr').forEach(r => {
    const cell = r.children[3 + Number(col)]; if (cell) cell.classList.add('hl'); });
  document.getElementById('card-' + col).classList.add('hl');
}
document.querySelectorAll('th.col').forEach(th => th.addEventListener('click', () => {
  mark(th.dataset.col); document.getElementById('card-' + th.dataset.col).scrollIntoView({behavior: 'smooth', block: 'center'}); }));
document.querySelectorAll('.card').forEach(c => c.addEventListener('click', () => mark(c.dataset.col)));
refresh();
"""


def _law_grid(m: dict) -> str:
    if not m["existing"]:
        return '<p class="muted">Kein Bestandsrecht in diesen Batches.</p>'
    keys = [it["key"] for it in m["batches"] if it["existing_fed"] or it["existing_dropped"]]
    head = "".join(f'<th title="{_e(k)}">{i + 1}</th>' for i, k in enumerate(keys))
    rows = []
    for u in sorted(m["existing"], key=lambda u: (bool(u["fed_in"]), u["id"])):
        cells = "".join("<td>●</td>" if k in u["fed_in"] else
                        '<td class="bad">○</td>' if k in u["dropped_in"] else "<td></td>" for k in keys)
        flags = []
        if not u["fed_in"] and not u["dropped_in"]:
            flags.append("in keinem Batch" + ("" if u["cited_from"] else " (Beleg nicht im Entwurf gefunden)"))
        elif not u["fed_in"]:
            flags.append("nie gesendet")
        if u["truncated"]:
            flags.append(f"gekürzt {u['chars']:,} → {m['existing_section_chars']:,}")
        cls = ' class="unassigned"' if not u["fed_in"] else ""
        rows.append(f'<tr{cls}><td class="l" title="zitiert aus: {_e(", ".join(u["cited_from"]) or "—")}">'
                    f'{_e(u["gesetz"])} {_e(u["enbez"])} <span class="muted">{_e(u["id"])} · {_e(u["rolle"])}</span>'
                    f'</td><td>{u["chars"]:,}</td><td class="l bad">{_e("; ".join(flags))}</td>{cells}</tr>')
    legend = " · ".join(f"{i + 1} = {_e(k)}" for i, k in enumerate(keys))
    return ('<p class="muted">● gesendet · ○ berührt, aber nicht ins Fenster gepasst. Spalten: '
            f'{legend or "—"}</p><div class="scroll"><table class="grid"><tr><th class="l">Einheit</th>'
            f'<th>Zeichen</th><th class="l">Befund</th>{head}</tr>' + "".join(rows) + "</table></div>")


def render(m: dict, depth: int = DEPTH) -> str:
    """The manifest ``m`` as an HTML page."""
    c = m["check"]
    colors = {it["key"]: _hue(i) for i, it in enumerate(m["batches"])}

    def badge(label: str, value, bad: bool = False) -> str:
        return f'<div class="badge"><b class="{"bad" if bad else ""}">{_e(value)}</b>{_e(label)}</div>'
    badges = "".join([
        badge("Prüfung", "ok" if c["ok"] else "nicht ok", not c["ok"]),
        badge("Batches", len(m["batches"])),
        badge("Zeichen in keinem Batch", f'{c["uncovered_chars"]:,}', c["uncovered_chars"] > 0),
        badge("Fokus doppelt (Zeichen)", f'{c["focus_overlap_chars"]:,}', c["focus_overlap_chars"] > 0),
        badge("gesendet / Dokumente", f'×{c["redundancy"]}'),
        badge("Batches über dem Fenster", len(c["over_window"]), bool(c["over_window"])),
        badge("Geltende §§", c["existing"]),
        badge("davon nie gesendet", len(c["existing_never_fed"]), bool(c["existing_never_fed"])),
        badge("davon in keinem Batch", len(c["existing_unassigned"]), bool(c["existing_unassigned"])),
        badge("gekürzt", len(c["existing_truncated"]), bool(c["existing_truncated"])),
    ])
    window = f'{m["window_chars"]:,}' if m["window_chars"] is not None else "—"
    docs = []
    for doc in m["documents"]:
        docs.append(f'<h3>{_e(_doc_name(doc))} · Drucksache {_e(doc["drucksache"])} '
                    f'<span class="muted">{doc["chars"]:,} Zeichen</span></h3>'
                    f'<div class="scroll">{_doc_svg(doc, m["batches"], colors, c, depth)}</div>')
    legend = ('<p class="legend muted"><span><span class="sw" style="background:var(--band-b)"></span>Gliederung nach Tiefe</span>'
              '<span><span class="sw" style="background:var(--gap)"></span>in keinem Batch</span>'
              '<span><span class="sw" style="background:var(--overlap)"></span>Fokus in mehreren Batches</span>'
              '<span><span class="sw" style="background:hsl(210,58%,52%)"></span>prüft</span>'
              '<span><span class="sw" style="background:hsl(210,58%,52%);opacity:.3"></span>liest mit</span>'
              'Darüberfahren zeigt Bereich und Zeichen.</p>')
    return (f'<!doctype html><html lang="de"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>Batches {_e(m["doc"])}</title><style>{CSS}</style></head><body>'
            f'<h1>Batches {_e(m["doc"])}</h1><div class="muted">{_e(m["titel"])}</div>'
            f'<div class="muted">{len(m["batches"])} Batches (je ein Lektor-Aufruf) · Batch-Größe {m["batch_chars"]:,} · '
            f'Fenster {window} Zeichen · Bestandsrecht je Einheit höchstens {m["existing_section_chars"]:,}</div>'
            f'<div class="badges">{badges}</div>'
            f'<h2>Gliederung × Batches</h2>{_outline(m)}'
            f'<h2>Batches</h2>{_cards(m)}'
            f'<h2>Übersicht auf der Zeichenachse</h2>{legend}{"".join(docs)}'
            f'<h2>Bestandsrecht × Batches</h2>{_law_grid(m)}<script>{SCRIPT}</script></body></html>')
