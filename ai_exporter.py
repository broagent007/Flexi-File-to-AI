"""Native PDF-backed Adobe Illustrator (.ai) exporter with live editable typography."""
import os, zlib
from fs_parser import BezierNode, FsDocument, parse_fs

def _pdf_escape(text: str) -> str:
    return text.encode("latin1", errors="replace").decode("latin1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

def _map_pdf_font_name(family: str, style: str) -> str:
    fam = family.strip().replace(" ", "") or "Helvetica"
    sty = style.strip().lower()
    if "bold" in sty and "italic" in sty: return f"{fam}-BoldItalic"
    if "bold" in sty: return f"{fam}-Bold"
    if "italic" in sty or "oblique" in sty: return f"{fam}-Italic"
    return fam

def _seg_count(nodes: list[BezierNode]) -> int:
    n = len(nodes)
    if n > 2 and abs(nodes[-1].anchor[0] - nodes[0].anchor[0]) < 1e-3 and abs(nodes[-1].anchor[1] - nodes[0].anchor[1]) < 1e-3:
        return n - 1
    return n

def _emit_subpath(nodes: list[BezierNode], ops: list[str]) -> None:
    ops.append(f"{nodes[0].anchor[0]:.4f} {nodes[0].anchor[1]:.4f} m")
    tot, segs = len(nodes), _seg_count(nodes)
    for i in range(segs):
        c1, nxt = nodes[i].handle_out, nodes[(i + 1) % tot]
        c2, p3 = nxt.handle_in, nxt.anchor
        ops.append(f"{c1[0]:.4f} {c1[1]:.4f} {c2[0]:.4f} {c2[1]:.4f} {p3[0]:.4f} {p3[1]:.4f} c")
    ops.append("h")

def _flatten(nodes: list[BezierNode], steps: int = 16) -> list[tuple[float, float]]:
    pts, tot, segs = [], len(nodes), _seg_count(nodes)
    for i in range(segs):
        p0, c1, nxt = nodes[i].anchor, nodes[i].handle_out, nodes[(i + 1) % tot]
        c2, p3 = nxt.handle_in, nxt.anchor
        for s in range(steps):
            t = s / steps; mt = 1.0 - t
            pts.append(((mt**3)*p0[0] + 3*(mt**2)*t*c1[0] + 3*mt*(t**2)*c2[0] + (t**3)*p3[0],
                        (mt**3)*p0[1] + 3*(mt**2)*t*c1[1] + 3*mt*(t**2)*c2[1] + (t**3)*p3[1]))
    return pts

def _in_poly(px: float, py: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    for i in range(len(poly)):
        x1, y1 = poly[i]; x2, y2 = poly[(i + 1) % len(poly)]
        if ((y1 > py) != (y2 > py)) and (px < (x2 - x1) * (py - y1) / (y2 - y1 + 1e-12) + x1):
            inside = not inside
    return inside

def _group_subpaths(subpaths) -> list[list]:
    if not subpaths: return []
    polys = [_flatten(sp.nodes) for sp in subpaths]
    boxes = [(min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)) if pts else (0.0, 0.0, 0.0, 0.0) for pts in polys]
    areas = [(b[2] - b[0]) * (b[3] - b[1]) for b in boxes]
    n = len(subpaths); parent = [-1] * n
    for i in range(n):
        if not polys[i] or not subpaths[i].has_fill: continue
        px = sum(p[0] for p in polys[i]) / len(polys[i]); py = sum(p[1] for p in polys[i]) / len(polys[i]); best_j, best_a = -1, float("inf")
        for j in range(n):
            if i != j and polys[j] and subpaths[j].has_fill and areas[j] > areas[i] * 1.001:
                same_col = all(abs(a - b) < 0.02 for a, b in zip(subpaths[i].fill_rgb, subpaths[j].fill_rgb))
                if same_col and boxes[i][0] >= boxes[j][0] - 0.5 and boxes[i][1] >= boxes[j][1] - 0.5 and boxes[i][2] <= boxes[j][2] + 0.5 and boxes[i][3] <= boxes[j][3] + 0.5:
                    if _in_poly(px, py, polys[j]) and areas[j] < best_a:
                        best_a, best_j = areas[j], j
        parent[i] = best_j
    children: dict[int, list[int]] = {}
    for i, p in enumerate(parent):
        if p != -1: children.setdefault(p, []).append(i)
    vis, groups = set(), []
    for i in range(n):
        if i in vis: continue
        r = i
        while parent[r] != -1 and parent[r] not in vis: r = parent[r]
        grp = [subpaths[r]]; vis.add(r)
        for ch in children.get(r, []):
            if ch not in vis: grp.append(subpaths[ch]); vis.add(ch)
        groups.append(grp)
    return groups

def export_ai(doc: FsDocument, out_path: str, editable_text: bool = True) -> None:
    b = doc.bounds or {"min_x": 0.0, "min_y": 0.0, "max_x": 612.0, "max_y": 792.0}
    w_pt, h_pt = max(1.0, float(b["max_x"])), max(1.0, float(b["max_y"]))
    live_texts = doc.live_texts if editable_text else []
    active_sps = [sp for sp in doc.subpaths if not any(lt.offset <= sp.offset <= lt.end_offset for lt in live_texts)]
    objects: dict[int, bytes] = {}; next_obj = 6
    xobj_entries, img_ops = [], []
    for idx, emb in enumerate(doc.images, 1):
        rgb_im = emb.image.convert("RGB"); iw, ih = rgb_im.size
        comp = zlib.compress(rgb_im.tobytes(), level=6)
        oid = next_obj; next_obj += 1
        objects[oid] = f"<< /Type /XObject /Subtype /Image /Width {iw} /Height {ih} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length {len(comp)} >>\nstream\n".encode("ascii") + comp + b"\nendstream"
        xobj_entries.append(f"/Im{idx} {oid} 0 R")
        ib = emb.bounds
        img_ops.append(f"q {max(1e-3, ib['max_x']-ib['min_x']):.4f} 0 0 {max(1e-3, ib['max_y']-ib['min_y']):.4f} {ib['min_x']:.4f} {ib['min_y']:.4f} cm /Im{idx} Do Q")
    font_entries, font_map = [], {}
    for lt in live_texts:
        key = (lt.font_family, lt.font_style)
        if key not in font_map:
            f_res = f"F{len(font_map) + 1}"; font_map[key] = f_res
            oid = next_obj; next_obj += 1
            objects[oid] = f"<< /Type /Font /Subtype /Type1 /BaseFont /{_map_pdf_font_name(*key)} /Encoding /WinAnsiEncoding >>".encode("ascii")
            font_entries.append(f"/{f_res} {oid} 0 R")
    ops = ["1 J 1 j"] + img_ops
    for grp in _group_subpaths(active_sps):
        outer = grp[0]
        if len(outer.nodes) < 2: continue
        if len(grp) == 1 and len(outer.nodes) == 2:
            p0, p1 = outer.nodes[0].anchor, outer.nodes[1].anchor
            sr, sg, sb = outer.stroke_rgb if outer.stroke_rgb is not None else outer.fill_rgb
            sw = outer.stroke_width if outer.stroke_width > 0 else 0.75
            ops.extend(["q", f"{sr:.4f} {sg:.4f} {sb:.4f} RG {sw:.4f} w", f"{p0[0]:.4f} {p0[1]:.4f} m {p1[0]:.4f} {p1[1]:.4f} l S", "Q"])
            continue
        r, g, bl = outer.fill_rgb; has_s = outer.stroke_rgb is not None and outer.stroke_width > 0
        ops.append("q")
        if outer.has_fill: ops.append(f"{r:.4f} {g:.4f} {bl:.4f} rg")
        if has_s: sr, sg, sb = outer.stroke_rgb; ops.append(f"{sr:.4f} {sg:.4f} {sb:.4f} RG {outer.stroke_width:.4f} w")
        for sp in grp:
            if len(sp.nodes) >= 2: _emit_subpath(sp.nodes, ops)
        ops.append("B*" if (outer.has_fill and has_s) else ("f*" if outer.has_fill else ("S" if has_s else "n")))
        ops.append("Q")
    for lt in live_texts:
        f_res = font_map[(lt.font_family, lt.font_style)]; r, g, bl = lt.fill_rgb; x, y = lt.position; sz = max(6.0, lt.font_size_pt)
        lines = lt.text.splitlines() or [lt.text]
        ops.extend(["q", "BT", f"/{f_res} {sz:.2f} Tf", f"{sz * 1.18:.2f} TL", f"{r:.4f} {g:.4f} {bl:.4f} rg"])
        if lt.stroke_rgb and lt.stroke_width > 0:
            sr, sg, sb = lt.stroke_rgb; ops.append(f"{sr:.4f} {sg:.4f} {sb:.4f} RG {lt.stroke_width:.4f} w 2 Tr")
        else:
            ops.append("0 Tr")
        ops.append(f"1 0 0 1 {x:.4f} {y:.4f} Tm")
        for li, line in enumerate(lines):
            ops.append(f"({_pdf_escape(line)}) Tj" if li == 0 else f"T* ({_pdf_escape(line)}) Tj")
        ops.extend(["ET", "Q"])
    comp_s = zlib.compress(("\n".join(ops) + "\n").encode("latin1"), level=6)
    objects[5] = f"<< /Length {len(comp_s)} /Filter /FlateDecode >>\nstream\n".encode("ascii") + comp_s + b"\nendstream"
    res = ["/ProcSet [/PDF /Text /ImageC]"]
    if font_entries: res.append(f"/Font << {' '.join(font_entries)} >>")
    if xobj_entries: res.append(f"/XObject << {' '.join(xobj_entries)} >>")
    objects[4] = f"<< {' '.join(res)} >>".encode("ascii")
    objects[3] = f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w_pt:.4f} {h_pt:.4f}] /ArtBox [0 0 {w_pt:.4f} {h_pt:.4f}] /Resources 4 0 R /Contents 5 0 R >>".encode("ascii")
    objects[2] = b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    out_dir = os.path.dirname(os.path.abspath(out_path))
    if out_dir: os.makedirs(out_dir, exist_ok=True)
    buf = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n"); max_id = max(objects); offsets = {}
    for oid in range(1, max_id + 1):
        offsets[oid] = len(buf); buf.extend(f"{oid} 0 obj\n".encode("ascii") + objects[oid] + b"\nendobj\n")
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {max_id + 1}\n0000000000 65535 f \n".encode("ascii"))
    for oid in range(1, max_id + 1): buf.extend(f"{offsets[oid]:010d} 00000 n \n".encode("ascii"))
    buf.extend(f"trailer\n<< /Size {max_id + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    with open(out_path, "wb") as fh: fh.write(buf)

def batch_convert(input_path: str, out_dir: str | None = None, recursive: bool = False, editable_text: bool = True) -> tuple[int, int]:
    ok = failed = 0; files = [input_path] if os.path.isfile(input_path) else []
    if not files:
        for root, _, names in os.walk(input_path):
            files.extend(os.path.join(root, n) for n in sorted(names) if n.lower().endswith(".fs"))
            if not recursive: break
    for fp in files:
        try:
            doc = parse_fs(fp); base = os.path.splitext(os.path.basename(fp))[0] + ".ai"
            export_ai(doc, os.path.join(out_dir, base) if out_dir else os.path.join(os.path.dirname(fp), base), editable_text=editable_text)
            ok += 1
        except Exception: failed += 1
    return ok, failed
