"""FlexiSIGN (.fs) binary container, palette, pen, and cubic Bezier parser."""

from dataclasses import dataclass, field
import os
import re
import struct
import zlib

try:
    import olefile
except ImportError:
    olefile = None

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
FRAME_MAGIC = b"\x02\x02"
FRAME_HEADER_SIZE = 18
SUBPATH_OPCODE = b"\x0d\x90"
NODE_BYTE_SIZE = 49
POINTS_PER_INCH = 72.0

REF_STREAM_HEADER = (
    b"\x03\x00\x05\x00\x00\x00\x01\x0d\x00\x00\x00\x00\x00\x00\x00"
    b"\x0a\x00\x00\x00\x02"
)


class FsError(Exception):
    """Raised when a .fs file is missing, invalid, or corrupted."""


@dataclass
class BezierNode:
    flag: int
    anchor: tuple[float, float]
    handle_in: tuple[float, float]
    handle_out: tuple[float, float]


@dataclass
class VectorSubpath:
    offset: int
    nodes: list[BezierNode]
    fill_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0)
    has_fill: bool = True
    color_name: str = "Black"
    stroke_rgb: tuple[float, float, float] | None = None
    stroke_width: float = 0.0



@dataclass
class EmbeddedImage:
    offset: int
    name: str
    bounds: dict[str, float]
    image: object


@dataclass
class LiveTextBlock:
    offset: int
    end_offset: int
    label: str
    text: str
    font_family: str
    font_style: str
    font_size_pt: float
    position: tuple[float, float]
    fill_rgb: tuple[float, float, float]
    has_fill: bool
    color_name: str
    stroke_rgb: tuple[float, float, float] | None = None
    stroke_width: float = 0.0


def _extract_embedded_images(ole, page_data: bytes) -> list[EmbeddedImage]:
    try:
        import io
        from PIL import Image
    except ImportError:
        return []

    images: list[EmbeddedImage] = []

    # 1. Collect all bitmap/PNG/JPEG payloads from OLE Contents (supporting multiple AOleObject pictures)
    ole_bitmaps: list[Image.Image] = []
    if ole.exists("OLE Contents"):
        oc = ole.openstream("OLE Contents").read()
        if len(oc) > 30 and oc[26:30] == b"\xd0\xcf\x11\xe0":
            try:
                sub_ole = olefile.OleFileIO(io.BytesIO(oc[26:]))
                for s in sorted(sub_ole.listdir(streams=True)):
                    sd = sub_ole.openstream(s).read()
                    for sig in (b"BM", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"):
                        sig_idx = sd.find(sig)
                        if sig_idx != -1:
                            try:
                                pil_im = Image.open(io.BytesIO(sd[sig_idx:])).convert("RGB")
                                ole_bitmaps.append(pil_im)
                                break
                            except Exception:
                                pass
            except Exception:
                pass

    if ole_bitmaps:
        pic_boxes: list[tuple[int, str, dict[str, float]]] = []
        for m in re.finditer(b"(?:Picture|AOleObject)[^\x00-\x1f]{0,20}", page_data):
            idx = m.start()
            sl = page_data[max(0, idx - 80) : idx + 220]
            b_idx = sl.find(b"\x01\x25\x00\x00\x00")
            if b_idx != -1 and b_idx + 37 <= len(sl):
                x0, y0, x1, y1 = struct.unpack_from("<4d", sl, b_idx + 5)
                if all(-1e4 <= v <= 1e4 and v == v for v in (x0, y0, x1, y1)) and abs(x1 - x0) > 1e-4:
                    pic_boxes.append((
                        idx,
                        m.group().decode("latin1"),
                        {"min_x": min(x0, x1) * 72.0, "min_y": min(y0, y1) * 72.0, "max_x": max(x0, x1) * 72.0, "max_y": max(y0, y1) * 72.0},
                    ))
                    continue
            m_idx = sl.find(b"\x01\x35\x00\x00\x00")
            if m_idx != -1 and m_idx + 53 <= len(sl):
                m11, m12, m21, m22, tx, ty = struct.unpack_from("<6d", sl, m_idx + 5)
                if all(-1e4 <= v <= 1e4 and v == v for v in (m11, m12, m21, m22, tx, ty)) and (abs(m11) > 1e-4 or abs(m22) > 1e-4):
                    corners = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
                    gxs = [(m11 * lx + m21 * ly + tx) * 72.0 for lx, ly in corners]
                    gys = [(m12 * lx + m22 * ly + ty) * 72.0 for lx, ly in corners]
                    pic_boxes.append((
                        idx,
                        m.group().decode("latin1"),
                        {"min_x": min(gxs), "min_y": min(gys), "max_x": max(gxs), "max_y": max(gys)},
                    ))
        for pil_im, (idx, name, bnds) in zip(ole_bitmaps, pic_boxes):
            images.append(EmbeddedImage(offset=idx, name=name, bounds=bnds, image=pil_im))

    # 2. Native ABitmap records (bottom-up BGR pixel buffer)
    for m in re.finditer(b"Bitmap[^\x00-\x1f]{0,20}", page_data):
        idx = m.start()
        sl = page_data[idx : idx + 280]
        m_idx = sl.find(b"\x01\x35\x00\x00\x00")
        w_idx = sl.find(b"\x04\x09\x00\x00\x00")
        h_idx = sl.find(b"\x05\x09\x00\x00\x00")
        d_idx = sl.find(b"\x0c\x09\x00\x00\x00\x00\x00\x00\x00\x0d")
        if m_idx != -1 and w_idx != -1 and h_idx != -1 and d_idx != -1:
            m11, m12, m21, m22, tx, ty = struct.unpack_from("<6d", sl, m_idx + 5)
            dx_idx, dy_idx = sl.find(b"\x02\x0d\x00\x00\x00"), sl.find(b"\x03\x0d\x00\x00\x00")
            dpi_x = struct.unpack_from("<d", sl, dx_idx + 5)[0] if dx_idx != -1 else 72.0
            dpi_y = struct.unpack_from("<d", sl, dy_idx + 5)[0] if dy_idx != -1 else 72.0
            w, h = struct.unpack_from("<I", sl, w_idx + 5)[0], struct.unpack_from("<I", sl, h_idx + 5)[0]
            blen = struct.unpack_from("<I", sl, d_idx + 10)[0]
            pix_start, rgb_bytes = idx + d_idx + 14, w * h * 3
            if 0 < w <= 10000 and 0 < h <= 10000 and pix_start + rgb_bytes <= len(page_data) and blen >= rgb_bytes:
                win_in, hin_in = w / (dpi_x or 72.0), h / (dpi_y or 72.0)
                corners = [(0.0, 0.0), (win_in, 0.0), (win_in, hin_in), (0.0, hin_in)]
                gxs = [(m11 * lx + m21 * ly + tx) * 72.0 for lx, ly in corners]
                gys = [(m12 * lx + m22 * ly + ty) * 72.0 for lx, ly in corners]
                pil_im = Image.frombytes("RGB", (w, h), page_data[pix_start : pix_start + rgb_bytes], "raw", "BGR", 0, -1)
                images.append(EmbeddedImage(
                    offset=idx, name=m.group().decode("latin1"),
                    bounds={"min_x": min(gxs), "min_y": min(gys), "max_x": max(gxs), "max_y": max(gys)},
                    image=pil_im,
                ))
    return images

@dataclass
class FsDocument:
    path: str
    streams: list[tuple[str, int]] = field(default_factory=list)
    app_version: str | None = None
    icc_profiles: list[str] = field(default_factory=list)
    layers: list[str] = field(default_factory=list)
    palette: dict[int, dict] = field(default_factory=dict)
    brushes: dict[int, int] = field(default_factory=dict)
    pens: dict[int, dict] = field(default_factory=dict)
    preview: dict = field(default_factory=dict)
    objects: list[dict] = field(default_factory=list)
    subpaths: list[VectorSubpath] = field(default_factory=list)
    bounds: dict[str, float] | None = None
    images: list[EmbeddedImage] = field(default_factory=list)
    live_texts: list[LiveTextBlock] = field(default_factory=list)


def open_fs_container(path: str):
    if olefile is None:
        raise FsError("The 'olefile' package is required (pip install olefile).")
    if not os.path.isfile(path):
        raise FsError(f"File not found: {path}")
    if os.path.getsize(path) == 0:
        raise FsError(f"Empty file (0 bytes): {path}")
    with open(path, "rb") as fh:
        if fh.read(8) != OLE_MAGIC:
            raise FsError(f"Not a valid OLE2 compound file: {path}")
    try:
        return olefile.OleFileIO(path)
    except Exception as exc:
        raise FsError(f"Cannot open OLE container ({exc}): {path}")


def read_ole_stream(ole, stream_path: str) -> bytes:
    parts = tuple(stream_path.split("/"))
    if not ole.exists(parts):
        raise FsError(f"Missing stream: {stream_path}")
    return ole.openstream(parts).read()


def decompress_object_stream(ole, stream_path: str) -> bytes:
    raw = read_ole_stream(ole, stream_path)
    if len(raw) < FRAME_HEADER_SIZE or raw[:2] != FRAME_MAGIC:
        raise FsError(f"Invalid '02 02' object stream header in {stream_path}")
    _, declared_a, declared_b, _ = struct.unpack("<4I", raw[2:FRAME_HEADER_SIZE])
    declared_size = declared_a or declared_b
    decompressor = zlib.decompressobj()
    try:
        payload = decompressor.decompress(raw[FRAME_HEADER_SIZE:])
    except zlib.error as exc:
        raise FsError(f"Corrupt deflate data in {stream_path}: {exc}")
    if not decompressor.eof:
        raise FsError(f"Truncated stream in {stream_path}: got {len(payload)} of {declared_size} bytes")
    return payload

def _split_reference_records(raw: bytes) -> list[tuple[int, bytes]]:
    if not raw or len(raw) < 30:
        return []
    starts = [26]
    pos = 26
    while True:
        idx = raw.find(SUBPATH_OPCODE, pos)
        if idx == -1 or idx + 6 > len(raw):
            break
        starts.append(idx)
        pos = idx + 6
    records = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(raw)
        chunk = raw[start:end]
        rec_id = 1 if start == 26 else struct.unpack_from("<I", raw, start + 2)[0]
        records.append((rec_id, chunk))
    return records


def parse_color_table(raw: bytes) -> dict[int, dict]:
    palette = {1: {"name": "Black", "rgb": (0.0, 0.0, 0.0)}}
    for cid, chunk in _split_reference_records(raw):
        name = f"Color {cid}"
        for match in re.finditer(rb"([\x02-\x20])([A-Za-z0-9 _.-]{2,32})", chunk):
            length = match.group(1)[0]
            candidate = match.group(2)[:length]
            if len(candidate) == length and re.fullmatch(rb"[A-Za-z0-9 _.-]+", candidate):
                decoded = candidate.decode("ascii").strip()
                if decoded not in ("Default", "Enhanced"):
                    name = decoded
                    break
        rgb = (0.0, 0.0, 0.0)
        rgb_tag = chunk.find(b"\x0b\x08\x00\x00\x00")
        cmyk_tag = chunk.find(b"\x02\x25\x00\x00\x00\x00")
        if rgb_tag != -1 and rgb_tag + 8 <= len(chunk):
            r, g, b = chunk[rgb_tag + 5 : rgb_tag + 8]
            rgb = (round(r / 255.0, 6), round(g / 255.0, 6), round(b / 255.0, 6))
        elif cmyk_tag != -1 and cmyk_tag + 38 <= len(chunk):
            c, m, y, k = struct.unpack_from("<4d", chunk, cmyk_tag + 6)
            if all(0.0 <= val <= 255.0 for val in (c, m, y, k)):
                r = (1.0 - c / 255.0) * (1.0 - k / 255.0)
                g = (1.0 - m / 255.0) * (1.0 - k / 255.0)
                b = (1.0 - y / 255.0) * (1.0 - k / 255.0)
                rgb = (round(r, 6), round(g, 6), round(b, 6))
        palette[cid] = {"name": name, "rgb": rgb}
    return palette


def parse_brush_table(raw: bytes) -> dict[int, int]:
    brushes = {}
    for start_id, chunk in _split_reference_records(raw):
        bid = struct.unpack_from("<I", chunk, 0)[0] if start_id == 1 else start_id
        refs = list(re.finditer(b"\x01\x09\x00\x00\x00(....)", chunk, re.DOTALL))
        if refs:
            brushes[bid] = struct.unpack("<I", refs[-1].group(1))[0]
    return brushes


def parse_pen_table(raw: bytes) -> dict[int, dict]:
    pens = {}
    for start_id, chunk in _split_reference_records(raw):
        pid = struct.unpack_from("<I", chunk, 0)[0] if start_id == 1 else start_id
        c_match = re.search(b"\x01\x09\x00\x00\x00(....)", chunk, re.DOTALL)
        cid = struct.unpack("<I", c_match.group(1))[0] if c_match else 1
        width_pt = 0.0
        w_match = re.search(b"\x02\x0d\x00\x00\x00(........)", chunk, re.DOTALL)
        if w_match:
            w_in = struct.unpack("<d", w_match.group(1))[0]
            if 0.0 <= w_in <= 100.0 and w_in == w_in:
                width_pt = round(w_in * POINTS_PER_INCH, 4)
        pens[pid] = {"color_id": cid, "width_pt": width_pt}
    return pens


def parse_layer_names(raw: bytes) -> list[str]:
    if not raw or len(raw) < 26:
        return []
    pos = 26 if raw.startswith(REF_STREAM_HEADER) else 0
    layers, seen = [], set()
    while pos < len(raw) - 1:
        length = raw[pos]
        if 2 <= length <= 48 and pos + 1 + length <= len(raw):
            cand = raw[pos + 1 : pos + 1 + length]
            if re.fullmatch(rb"[A-Za-z0-9 _.-]+", cand):
                name = cand.decode("ascii").strip()
                if name and name not in seen:
                    seen.add(name)
                    layers.append(name)
                pos += 1 + length
                continue
        pos += 1
    return layers


def extract_preview_info(ole) -> dict:
    try:
        raw = read_ole_stream(ole, "FlexiSIGN Contents/Preview")
    except FsError as exc:
        return {"format": "missing", "image": None, "label": None, "size": 0, "error": str(exc)}
    label = None
    for off in range(min(len(raw), 64)):
        n = raw[off]
        if 1 <= n <= 32 and off + 1 + n < len(raw):
            cand = raw[off + 1 : off + 1 + n]
            if re.fullmatch(rb"[\x20-\x7e]+", cand or b"x"):
                label = cand.decode("ascii")
                break
    return {"format": "proprietary", "image": None, "label": label, "size": len(raw)}


EXT_SUBPATH_OPCODE = b"\x0d\x90\x01\x0d\x00\x00\x00"


def _decode_extended_subpaths(data: bytes, palette: dict, brushes: dict, pens: dict) -> list[VectorSubpath]:
    """Decode mixed-segment (0x0d90010d000000) subpaths used by live text, rectangles, and dimensions."""
    subpaths: list[VectorSubpath] = []
    active_fill: tuple[float, float, float] | None = (0.0, 0.0, 0.0)
    active_name = "Black"
    active_stroke: tuple[float, float, float] | None = None
    active_stroke_w = 0.0

    pos = 0
    while True:
        idx = data.find(EXT_SUBPATH_OPCODE, pos)
        if idx == -1 or idx + 20 > len(data):
            break
        ncount, ecount, marker, blen = struct.unpack_from("<IIBI", data, idx + 7)
        end_offset = idx + 20 + blen
        if 2 <= ncount <= 10000 and marker == 0x02 and end_offset <= len(data) and blen >= 21:
            p = idx + 20
            x0, y0 = struct.unpack_from("<2d", data, p)
            p += 16
            if not all(-1e4 <= v <= 1e4 and v == v for v in (x0, y0)):
                pos = idx + 7
                continue
            p0 = (x0 * POINTS_PER_INCH, y0 * POINTS_PER_INCH)
            nodes: list[BezierNode] = [BezierNode(flag=0, anchor=p0, handle_in=p0, handle_out=p0)]
            valid = True
            for _ in range(ecount):
                if p + 4 > end_offset:
                    valid = False
                    break
                seg_type = struct.unpack_from("<I", data, p)[0]
                if seg_type == 2 and p + 20 <= end_offset:
                    x, y = struct.unpack_from("<2d", data, p + 4)
                    p += 20
                    if not all(-1e4 <= v <= 1e4 and v == v for v in (x, y)):
                        valid = False
                        break
                    pt = (x * POINTS_PER_INCH, y * POINTS_PER_INCH)
                    nodes.append(BezierNode(flag=0, anchor=pt, handle_in=pt, handle_out=pt))
                elif seg_type == 4 and p + 52 <= end_offset:
                    x, y, cx1, cy1, cx2, cy2 = struct.unpack_from("<6d", data, p + 4)
                    p += 52
                    if not all(-1e4 <= v <= 1e4 and v == v for v in (cx1, cy1, cx2, cy2, x, y)):
                        valid = False
                        break
                    nodes[-1].handle_out = (cx1 * POINTS_PER_INCH, cy1 * POINTS_PER_INCH)
                    hin = (cx2 * POINTS_PER_INCH, cy2 * POINTS_PER_INCH)
                    pt = (x * POINTS_PER_INCH, y * POINTS_PER_INCH)
                    nodes.append(BezierNode(flag=0, anchor=pt, handle_in=hin, handle_out=pt))
                else:
                    valid = False
                    break

            if valid and len(nodes) >= 2:
                header_slice = data[max(0, idx - 360) : idx]
                refs = list(re.finditer(b"\x01\x09\x00\x00\x00(....)\x02\x09\x00\x00\x00", header_slice, re.DOTALL))
                if refs:
                    bid = struct.unpack("<I", refs[0].group(1))[0]
                    if bid == 0:
                        active_fill, active_name = None, "None"
                    else:
                        entry = palette.get(brushes.get(bid, bid))
                        if entry:
                            active_fill, active_name = entry["rgb"], entry["name"]
                    if len(refs) >= 2:
                        pid = struct.unpack("<I", refs[-1].group(1))[0]
                        p_info = pens.get(pid)
                        if p_info and p_info["width_pt"] > 0:
                            p_col = palette.get(p_info["color_id"])
                            active_stroke = p_col["rgb"] if p_col else (0.0, 0.0, 0.0)
                            active_stroke_w = p_info["width_pt"]
                        else:
                            active_stroke, active_stroke_w = None, 0.0
                subpaths.append(VectorSubpath(
                    offset=idx, nodes=nodes,
                    fill_rgb=active_fill if active_fill is not None else (0.0, 0.0, 0.0),
                    has_fill=active_fill is not None, color_name=active_name,
                    stroke_rgb=active_stroke, stroke_width=active_stroke_w,
                ))
                pos = end_offset
                continue
        pos = idx + 7
    return subpaths



RECT_OPCODE = b"\x0d\x90\x01\x69\x00\x00\x00"

def _decode_rectangles(data: bytes, palette: dict, brushes: dict, pens: dict) -> list[VectorSubpath]:
    """Decode ARectangle (0x0d900169000000) objects with their 2x3 transform matrix."""
    subpaths: list[VectorSubpath] = []
    pos = 0
    while True:
        idx = data.find(RECT_OPCODE, pos)
        if idx == -1 or idx + 72 > len(data):
            break
        if data[idx + 50 : idx + 55] == b"\x01\x15\x00\x00\x00":
            w, h = struct.unpack_from("<2d", data, idx + 55)
            header_slice = data[max(0, idx - 160) : idx]
            m_idx = header_slice.rfind(b"\x01\x35\x00\x00\x00")
            if m_idx != -1 and m_idx + 53 <= len(header_slice) and 0 < w < 1e4 and 0 < h < 1e4:
                m11, m12, m21, m22, tx, ty = struct.unpack_from("<6d", header_slice, m_idx + 5)
                corners_local = [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h)]
                nodes: list[BezierNode] = []
                for lx, ly in corners_local:
                    gx = (m11 * lx + m21 * ly + tx) * POINTS_PER_INCH
                    gy = (m12 * lx + m22 * ly + ty) * POINTS_PER_INCH
                    pt = (gx, gy)
                    nodes.append(BezierNode(flag=0, anchor=pt, handle_in=pt, handle_out=pt))

                active_fill: tuple[float, float, float] | None = (0.0, 0.0, 0.0)
                active_name = "Black"
                active_stroke: tuple[float, float, float] | None = None
                active_stroke_w = 0.0
                refs = list(re.finditer(b"\x01\x09\x00\x00\x00(....)\x02\x09\x00\x00\x00", header_slice, re.DOTALL))
                if refs:
                    bid = struct.unpack("<I", refs[0].group(1))[0]
                    if bid == 0:
                        active_fill, active_name = None, "None"
                    else:
                        entry = palette.get(brushes.get(bid, bid))
                        if entry:
                            active_fill, active_name = entry["rgb"], entry["name"]
                    if len(refs) >= 2:
                        pid = struct.unpack("<I", refs[0].group(1))[0]
                        p_info = pens.get(pid)
                        if p_info and p_info["width_pt"] > 0:
                            p_col = palette.get(p_info["color_id"])
                            active_stroke = p_col["rgb"] if p_col else (0.0, 0.0, 0.0)
                            active_stroke_w = p_info["width_pt"]

                subpaths.append(VectorSubpath(
                    offset=idx, nodes=nodes,
                    fill_rgb=active_fill if active_fill is not None else (0.0, 0.0, 0.0),
                    has_fill=active_fill is not None, color_name=active_name,
                    stroke_rgb=active_stroke, stroke_width=active_stroke_w,
                ))
        pos = idx + 7
    return subpaths


def _extract_live_texts(data: bytes, palette: dict, brushes: dict, pens: dict) -> list[LiveTextBlock]:
    obj_pat = re.compile(rb"\x02[\x0f-\x16]\x00\x00\x00([\x04-\x28])((?:Group|Text|Dimension|Rectangle|Compound|Path|Bitmap) [^\x00-\x1f]{1,28})")
    headers = list(obj_pat.finditer(data))
    blocks: list[LiveTextBlock] = []
    for i, m in enumerate(headers):
        lbl = m.group(2)[: m.group(1)[0]].decode("latin1", errors="ignore")
        if not lbl.startswith("Text "):
            continue
        start = max(0, m.start() - 32)
        end = headers[i + 1].start() - 32 if i + 1 < len(headers) else len(data)
        chunk = data[start:end]
        glyphs = list(re.finditer(b"\x0d\x90\x01\x07\x00\x00\x00", chunk))
        if not glyphs:
            continue
        chars = [(chr(10) if c == 13 else chr(c)) for gm in glyphs if gm.end() + 2 <= len(chunk) for c in (struct.unpack_from("<H", chunk, gm.end())[0],) if c == 13 or 32 <= c <= 0xFFFD]
        text_str = "".join(chars).strip("\x00\n")
        if not text_str.strip():
            continue
        tx_pt, ty_pt = 0.0, 0.0
        m_idx = chunk.find(b"\x01\x35\x00\x00\x00")
        if m_idx != -1 and m_idx + 53 <= len(chunk):
            _, _, _, _, tx_in, ty_in = struct.unpack_from("<6d", chunk, m_idx + 5)
            if all(-1e4 <= v <= 1e4 and v == v for v in (tx_in, ty_in)):
                tx_pt, ty_pt = tx_in * POINTS_PER_INCH, ty_in * POINTS_PER_INCH
        font_family, font_style = "Arial", "Regular"
        fm = re.search(b"\x02\x14\x00\x00\x00([\x02-\x30])([\x20-\x7e]{2,48})", chunk)
        if fm:
            flen = fm.group(1)[0]
            raw_fam = fm.group(2)[:flen].decode("latin1", errors="ignore").strip()
            if raw_fam:
                font_family = raw_fam
            rest = chunk[fm.start() + 6 + flen :]
            if len(rest) >= 2 and 2 <= rest[0] <= 32 and 1 + rest[0] <= len(rest):
                raw_sty = rest[1 : 1 + rest[0]].decode("latin1", errors="ignore").strip()
                if raw_sty and all(32 <= ord(c) < 127 for c in raw_sty):
                    font_style = raw_sty
        fill_rgb, has_fill, color_name, stroke_rgb, stroke_w = (0.0, 0.0, 0.0), True, "Black", None, 0.0
        for r in re.finditer(b"\x01\x09\x00\x00\x00(....)\x02\x09\x00\x00\x00", chunk, re.DOTALL):
            bid = struct.unpack("<I", r.group(1))[0]
            if bid in brushes or bid in palette:
                entry = palette.get(brushes.get(bid, bid))
                if entry:
                    fill_rgb, color_name = entry["rgb"], entry["name"]
                    break
        g_sps = _decode_extended_subpaths(chunk, palette, brushes, pens)
        lines_n = max(1, len(text_str.splitlines()))
        font_size_pt = 36.0
        if g_sps:
            ys = [nd.anchor[1] for sp in g_sps for nd in sp.nodes]
            xs = [nd.anchor[0] for sp in g_sps for nd in sp.nodes]
            if ys and max(ys) > min(ys):
                sp_heights = sorted(max(nd.anchor[1] for nd in sp.nodes) - min(nd.anchor[1] for nd in sp.nodes) for sp in g_sps if len(sp.nodes) >= 3)
                cap_h = sp_heights[-1] if (lines_n > 1 and sp_heights) else ((max(ys) - min(ys)) / lines_n)
                font_size_pt = max(6.0, cap_h * 1.12)
                tx_pt, ty_pt = min(xs), max(ys) - (font_size_pt * 0.78)
            if g_sps[-1].has_fill:
                fill_rgb, color_name = g_sps[-1].fill_rgb, g_sps[-1].color_name
            stroke_rgb, stroke_w = g_sps[0].stroke_rgb, g_sps[0].stroke_width
        blocks.append(LiveTextBlock(start, end, lbl, text_str, font_family, font_style, font_size_pt, (tx_pt, ty_pt), fill_rgb, has_fill, color_name, stroke_rgb, stroke_w))
    return blocks


def _decode_bezier_subpaths(data: bytes, palette: dict, brushes: dict, pens: dict):
    subpaths: list[VectorSubpath] = []
    active_fill: tuple[float, float, float] | None = (0.0, 0.0, 0.0)
    active_name = "Black"
    active_stroke: tuple[float, float, float] | None = None
    active_stroke_w = 0.0

    pos = 0
    while True:
        idx = data.find(SUBPATH_OPCODE, pos)
        if idx == -1 or idx + 6 > len(data):
            break
        node_count = struct.unpack_from("<I", data, idx + 2)[0]
        end_offset = idx + 6 + node_count * NODE_BYTE_SIZE
        if 2 <= node_count <= 10000 and end_offset <= len(data):
            nodes: list[BezierNode] = []
            valid = True
            for i in range(node_count):
                off = idx + 6 + i * NODE_BYTE_SIZE
                flag = data[off]
                ax, ay, ix, iy, ox, oy = struct.unpack_from("<6d", data, off + 1)
                if not all(-1e4 <= v <= 1e4 and v == v for v in (ax, ay, ix, iy, ox, oy)):
                    valid = False
                    break
                nodes.append(BezierNode(
                    flag=flag,
                    anchor=(ax * POINTS_PER_INCH, ay * POINTS_PER_INCH),
                    handle_in=((ax + ix) * POINTS_PER_INCH, (ay + iy) * POINTS_PER_INCH),
                    handle_out=((ax + ox) * POINTS_PER_INCH, (ay + oy) * POINTS_PER_INCH),
                ))
            if valid and nodes:
                header_slice = data[max(0, idx - 75) : idx]
                refs = list(re.finditer(b"\x01\x09\x00\x00\x00(....)\x02\x09\x00\x00\x00", header_slice, re.DOTALL))
                if refs:
                    bid = struct.unpack("<I", refs[0].group(1))[0]
                    if bid == 0:
                        active_fill, active_name = None, "None"
                    else:
                        entry = palette.get(brushes.get(bid, bid))
                        if entry:
                            active_fill, active_name = entry["rgb"], entry["name"]
                    if len(refs) >= 2:
                        pid = struct.unpack("<I", refs[1].group(1))[0]
                        p_info = pens.get(pid)
                        if p_info and p_info["width_pt"] > 0:
                            p_col = palette.get(p_info["color_id"])
                            active_stroke = p_col["rgb"] if p_col else (0.0, 0.0, 0.0)
                            active_stroke_w = p_info["width_pt"]
                        else:
                            active_stroke, active_stroke_w = None, 0.0
                subpaths.append(VectorSubpath(
                    offset=idx, nodes=nodes,
                    fill_rgb=active_fill if active_fill is not None else (0.0, 0.0, 0.0),
                    has_fill=active_fill is not None, color_name=active_name,
                    stroke_rgb=active_stroke, stroke_width=active_stroke_w,
                ))
                pos = end_offset
                continue
        pos = idx + 2

    subpaths.extend(_decode_extended_subpaths(data, palette, brushes, pens))
    subpaths.extend(_decode_rectangles(data, palette, brushes, pens))
    subpaths.sort(key=lambda sp: sp.offset)

    all_x = [x for sp in subpaths for nd in sp.nodes for x in (nd.anchor[0], nd.handle_in[0], nd.handle_out[0])]
    all_y = [y for sp in subpaths for nd in sp.nodes for y in (nd.anchor[1], nd.handle_in[1], nd.handle_out[1])]
    if not all_x or not all_y:
        return subpaths, None

    min_x, min_y = min(all_x), min(all_y)
    for sp in subpaths:
        for nd in sp.nodes:
            nd.anchor = (nd.anchor[0] - min_x, nd.anchor[1] - min_y)
            nd.handle_in = (nd.handle_in[0] - min_x, nd.handle_in[1] - min_y)
            nd.handle_out = (nd.handle_out[0] - min_x, nd.handle_out[1] - min_y)
    setattr(_decode_bezier_subpaths, "_last_shift", (min_x, min_y))
    return subpaths, {"min_x": 0.0, "min_y": 0.0, "max_x": max(all_x) - min_x, "max_y": max(all_y) - min_y}


def parse_fs(path: str) -> FsDocument:
    ole = open_fs_container(path)
    try:
        streams = [("/".join(e), ole.get_size(e)) for e in sorted(ole.listdir(streams=True))]
        app_version = None
        if ole.exists(("FlexiSIGN Contents", "Header")):
            hdr = read_ole_stream(ole, "FlexiSIGN Contents/Header")
            strs = [m.group().decode("latin1").strip() for m in re.finditer(rb"[\x20-\x7e]{4,}", hdr)]
            app_version = " ".join(strs[:2]) if strs else None

        icc_profiles = []
        if ole.exists(("FlexiSIGN Contents", "Document Contents")):
            doc_bytes = read_ole_stream(ole, "FlexiSIGN Contents/Document Contents")
            icc_profiles = sorted({m.group().decode("ascii") for m in re.finditer(rb"[A-Za-z0-9_.-]+\.icc", doc_bytes)})

        palette = parse_color_table(read_ole_stream(ole, "FlexiSIGN Contents/Reference/AColorItem Data")) if ole.exists(("FlexiSIGN Contents", "Reference", "AColorItem Data")) else {1: {"name": "Black", "rgb": (0.0, 0.0, 0.0)}}
        brushes = parse_brush_table(read_ole_stream(ole, "FlexiSIGN Contents/Reference/ASolidBrushItem Data")) if ole.exists(("FlexiSIGN Contents", "Reference", "ASolidBrushItem Data")) else {}
        pens = parse_pen_table(read_ole_stream(ole, "FlexiSIGN Contents/Reference/APenItem Data")) if ole.exists(("FlexiSIGN Contents", "Reference", "APenItem Data")) else {}
        layers = parse_layer_names(read_ole_stream(ole, "FlexiSIGN Contents/Reference/ALayerItem Data")) if ole.exists(("FlexiSIGN Contents", "Reference", "ALayerItem Data")) else []

        objects, subpaths, bounds = [], [], None
        page_streams = [
            "/".join(e) for e in sorted(ole.listdir(streams=True))
            if len(e) == 3 and e[0] == "FlexiSIGN Contents" and e[1].startswith("Page ") and e[2] == "Objects"
        ]
        page_data = b"".join(decompress_object_stream(ole, sp_name) for sp_name in page_streams)
        if page_data:
            for m in re.finditer(rb"([\x04-\x20])((?:Group|Bitmap|Text|Path|Curve|Rect|Poly)[A-Za-z0-9 _-]{1,30})", page_data):
                n = m.group(1)[0]
                lbl = m.group(2)[:n]
                if len(lbl) == n and re.fullmatch(rb"[\x20-\x7e]+", lbl):
                    objects.append({"offset": m.start(), "label": lbl.decode("ascii")})
            subpaths, bounds = _decode_bezier_subpaths(page_data, palette, brushes, pens)

        images = _extract_embedded_images(ole, page_data) if page_data else []
        if images and bounds:
            sx0, sy0 = getattr(_decode_bezier_subpaths, "_last_shift", (0.0, 0.0))
            for im in images:
                im.bounds["min_x"] -= sx0; im.bounds["max_x"] -= sx0
                im.bounds["min_y"] -= sy0; im.bounds["max_y"] -= sy0
        if images:
            xs = [v for im in images for v in (im.bounds["min_x"], im.bounds["max_x"])]
            ys = [v for im in images for v in (im.bounds["min_y"], im.bounds["max_y"])]
            if bounds:
                sx, sy = min(0.0, min(xs)), min(0.0, min(ys))
                if sx < 0 or sy < 0:
                    for sp in subpaths:
                        for nd in sp.nodes:
                            nd.anchor = (nd.anchor[0] - sx, nd.anchor[1] - sy)
                            nd.handle_in = (nd.handle_in[0] - sx, nd.handle_in[1] - sy)
                            nd.handle_out = (nd.handle_out[0] - sx, nd.handle_out[1] - sy)
                    for im in images:
                        im.bounds["min_x"] -= sx; im.bounds["max_x"] -= sx
                        im.bounds["min_y"] -= sy; im.bounds["max_y"] -= sy
                    bounds["max_x"] -= sx; bounds["max_y"] -= sy
                bounds["max_x"] = max(bounds["max_x"], max(im.bounds["max_x"] for im in images))
                bounds["max_y"] = max(bounds["max_y"], max(im.bounds["max_y"] for im in images))
            else:
                mx, my = min(xs), min(ys)
                for im in images:
                    im.bounds["min_x"] -= mx; im.bounds["max_x"] -= mx
                    im.bounds["min_y"] -= my; im.bounds["max_y"] -= my
                bounds = {"min_x": 0.0, "min_y": 0.0, "max_x": max(xs) - mx, "max_y": max(ys) - my}
        live_texts = _extract_live_texts(page_data, palette, brushes, pens) if page_data else []
        if live_texts and bounds:
            sx0, sy0 = getattr(_decode_bezier_subpaths, '_last_shift', (0.0, 0.0))
            for lt in live_texts:
                lt.position = (lt.position[0] - sx0, lt.position[1] - sy0)
        return FsDocument(
            path=path, streams=streams, app_version=app_version, icc_profiles=icc_profiles,
            layers=layers, palette=palette, brushes=brushes, pens=pens,
            preview=extract_preview_info(ole), objects=objects, subpaths=subpaths, bounds=bounds, images=images, live_texts=live_texts,
        )
    finally:
        ole.close()