"""Desktop GUI viewer and Adobe Illustrator (.ai) converter for FlexiSIGN (.fs) files."""
import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox

from ai_exporter import batch_convert, export_ai
from fs_parser import BezierNode, FsDocument, VectorSubpath, parse_fs

try:
    from PIL import Image, ImageDraw, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


def rgb_to_bytes(rgb: tuple[float, float, float]) -> tuple[int, int, int]:
    return tuple(max(0, min(255, int(round(c * 255)))) for c in rgb)


def rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    return "#%02x%02x%02x" % rgb_to_bytes(rgb)


def flatten_bezier_nodes(nodes: list[BezierNode], steps: int = 24) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    total = len(nodes)
    end_idx = (
        total - 1
        if (total > 2 and abs(nodes[-1].anchor[0] - nodes[0].anchor[0]) < 1e-3 and abs(nodes[-1].anchor[1] - nodes[0].anchor[1]) < 1e-3)
        else total
    )
    for i in range(end_idx):
        p0, c1, nxt = nodes[i].anchor, nodes[i].handle_out, nodes[(i + 1) % total]
        c2, p3 = nxt.handle_in, nxt.anchor
        is_line = abs(c1[0] - p0[0]) < 1e-6 and abs(c1[1] - p0[1]) < 1e-6 and abs(c2[0] - p3[0]) < 1e-6 and abs(c2[1] - p3[1]) < 1e-6
        seg_steps = 1 if is_line else steps
        for s in range(seg_steps):
            t = s / seg_steps
            mt = 1.0 - t
            points.append((
                (mt**3) * p0[0] + 3 * (mt**2) * t * c1[0] + 3 * mt * (t**2) * c2[0] + (t**3) * p3[0],
                (mt**3) * p0[1] + 3 * (mt**2) * t * c1[1] + 3 * mt * (t**2) * c2[1] + (t**3) * p3[1],
            ))
    return points


def _point_in_poly(px: float, py: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        if ((y1 > py) != (y2 > py)) and (px < (x2 - x1) * (py - y1) / (y2 - y1 + 1e-12) + x1):
            inside = not inside
    return inside


def build_render_polygons(subpaths: list[VectorSubpath], steps: int) -> list[dict]:
    items = []
    for sp in subpaths:
        pts = flatten_bezier_nodes(sp.nodes, steps=steps)
        if len(pts) < 2:
            continue
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        b = (min(xs), min(ys), max(xs), max(ys))
        area = (b[2] - b[0]) * (b[3] - b[1])
        items.append({
            "pts": pts,
            "box": b,
            "area": area,
            "fill_rgb": sp.fill_rgb,
            "has_fill": sp.has_fill,
            "stroke_rgb": sp.stroke_rgb,
            "stroke_width": sp.stroke_width,
            "is_line": len(pts) == 2 and ((pts[1][0] - pts[0][0]) ** 2 + (pts[1][1] - pts[0][1]) ** 2) > 0.25,
            "is_sliver": area < 0.01 and not (len(pts) == 2 and ((pts[1][0] - pts[0][0]) ** 2 + (pts[1][1] - pts[0][1]) ** 2) > 0.25),
            "is_hole": False,
            "depth": 0,
            "group_idx": len(items),
            "hole_rgb": (1.0, 1.0, 1.0),
        })
    for i, it in enumerate(items):
        if it["is_sliver"] or not it["has_fill"] or len(it["pts"]) < 3:
            continue
        px = sum(p[0] for p in it["pts"]) / len(it["pts"]); py = sum(p[1] for p in it["pts"]) / len(it["pts"])
        same_enclosing = []
        any_enclosing = []
        for j, outer in enumerate(items):
            if i != j and not outer["is_sliver"] and outer["has_fill"] and outer["area"] > it["area"] * 1.001:
                if it["box"][0] >= outer["box"][0] - 0.5 and it["box"][1] >= outer["box"][1] - 0.5 and it["box"][2] <= outer["box"][2] + 0.5 and it["box"][3] <= outer["box"][3] + 0.5:
                    if _point_in_poly(px, py, outer["pts"]):
                        any_enclosing.append((outer["area"], outer["fill_rgb"]))
                        if all(abs(a - b) < 0.02 for a, b in zip(it["fill_rgb"], outer["fill_rgb"])):
                            same_enclosing.append((outer["area"], outer["fill_rgb"], j))
        it["depth"] = len(same_enclosing)
        same_enclosing.sort(key=lambda x: x[0])
        it["group_idx"] = same_enclosing[-1][2] if same_enclosing else i
        if len(same_enclosing) % 2 == 1:
            any_enclosing.sort(key=lambda x: x[0])
            it["is_hole"] = True
            outermost_same_area = same_enclosing[-1][0]
            behind = [rgb for area, rgb in any_enclosing if area > outermost_same_area * 1.001]
            it["hole_rgb"] = behind[0] if behind else (1.0, 1.0, 1.0)
    return items

class FsToAiApp:
    def __init__(self, root: tk.Tk, initial_path: str | None = None) -> None:
        self.root = root
        self.root.title("FlexiSIGN (.fs) to Adobe Illustrator (.ai)")
        self.root.geometry("1160x740")
        self.doc: FsDocument | None = None
        self.zoom = 1.0
        self.pan_x = self.pan_y = 0.0
        self._drag_origin = None
        self._photo_ref = None
        self.editable_text_var = tk.BooleanVar(value=True)
        self._build_ui()
        if initial_path and os.path.isfile(initial_path):
            self.load_file(initial_path)

    def _build_ui(self) -> None:
        menubar = tk.Menu(self.root)
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Open .fs File...", command=self.open_dialog)
        file_menu.add_command(label="Export Adobe Illustrator (.ai)...", command=self.export_ai_dialog)
        file_menu.add_command(label="Batch Convert Folder to .ai...", command=self.batch_convert_dialog)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.root.quit)
        menubar.add_cascade(label="File", menu=file_menu)
        self.root.config(menu=menubar)

        toolbar = tk.Frame(self.root, bd=1, relief=tk.RAISED, padx=6, pady=4)
        toolbar.pack(side=tk.TOP, fill=tk.X)
        tk.Button(toolbar, text="Open .fs", command=self.open_dialog).pack(side=tk.LEFT, padx=3)
        tk.Button(toolbar, text="Export .ai", command=self.export_ai_dialog).pack(side=tk.LEFT, padx=3)
        tk.Button(toolbar, text="Batch Folder -> .ai", command=self.batch_convert_dialog).pack(side=tk.LEFT, padx=3)
        tk.Checkbutton(toolbar, text="Keep Live Editable Text in Illustrator (.ai)", variable=self.editable_text_var).pack(side=tk.LEFT, padx=14)
        tk.Button(toolbar, text="Reset View", command=self._reset_view).pack(side=tk.RIGHT, padx=3)

        pane = tk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        pane.pack(fill=tk.BOTH, expand=True)
        self.canvas = tk.Canvas(pane, bg="#f5f6f8", highlightthickness=0)
        pane.add(self.canvas, stretch="always")
        side_frame = tk.Frame(pane, width=320)
        pane.add(side_frame)
        self.info_box = tk.Text(side_frame, width=40, wrap=tk.WORD, font=("Consolas", 9), state=tk.DISABLED)
        self.info_box.pack(fill=tk.BOTH, expand=True)

        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<MouseWheel>", self._on_mouse_wheel)
        self.canvas.bind("<ButtonPress-1>", self._on_mouse_down)
        self.canvas.bind("<B1-Motion>", self._on_mouse_drag)

    def _reset_view(self) -> None:
        self.zoom, self.pan_x, self.pan_y = 1.0, 0.0, 0.0
        self.redraw()

    def open_dialog(self) -> None:
        path = filedialog.askopenfilename(title="Open FlexiSIGN File", filetypes=[("FlexiSIGN Files", "*.fs"), ("All Files", "*.*")])
        if path:
            self.load_file(path)

    def export_ai_dialog(self) -> None:
        if not self.doc:
            messagebox.showinfo("No File Loaded", "Open a .fs file before exporting to Adobe Illustrator (.ai).")
            return
        out_path = filedialog.asksaveasfilename(title="Save Adobe Illustrator File", initialfile=os.path.splitext(os.path.basename(self.doc.path))[0] + ".ai", defaultextension=".ai", filetypes=[("Adobe Illustrator (*.ai)", "*.ai"), ("All Files", "*.*")])
        if not out_path:
            return
        try:
            export_ai(self.doc, out_path, editable_text=self.editable_text_var.get())
            messagebox.showinfo("Export Complete", f"Saved Adobe Illustrator file:\n{out_path}")
        except Exception as exc:
            messagebox.showerror("Export Failed", str(exc))

    def batch_convert_dialog(self) -> None:
        in_dir = filedialog.askdirectory(title="Select Folder Containing .fs Files")
        if not in_dir:
            return
        out_dir = filedialog.askdirectory(title="Select Output Folder for .ai Files (Cancel = Same Folder)")
        recursive = messagebox.askyesno("Include Subfolders?", "Scan subdirectories recursively for .fs files?")
        self.root.config(cursor="watch")
        self.root.update_idletasks()
        try:
            ok, failed = batch_convert(in_dir, out_dir=out_dir or None, recursive=recursive, editable_text=self.editable_text_var.get())
        finally:
            self.root.config(cursor="")
        messagebox.showinfo("Batch Convert Complete", f"Converted {ok} file(s) to Adobe Illustrator (.ai).\nFailed: {failed}")

    def load_file(self, path: str) -> bool:
        try:
            self.doc = parse_fs(path)
        except Exception as exc:
            messagebox.showerror("Error Opening File", str(exc))
            return False
        self.zoom, self.pan_x, self.pan_y = 1.0, 0.0, 0.0
        self.root.title(f"FlexiSIGN (.fs) to Adobe Illustrator (.ai) - {os.path.basename(path)}")
        self._refresh_sidebar()
        self.redraw()
        return True

    def _refresh_sidebar(self) -> None:
        doc = self.doc
        if not doc:
            return
        pal = [f"#{cid}: {v['name']} ({rgb_to_hex(v['rgb'])})" for cid, v in sorted(doc.palette.items())]
        lines = [f"File: {os.path.basename(doc.path)}", f"App:  {doc.app_version or 'Unknown'}", f"Paths: {len(doc.subpaths)} | Photos: {len(doc.images)} | Live Text: {len(doc.live_texts)}", "", f"Editable Live Text Blocks ({len(doc.live_texts)}):"]
        lines.extend([f'  - "{lt.text}" [{lt.font_family} {lt.font_style}, ~{lt.font_size_pt:.1f}pt]' for lt in doc.live_texts] or ["  None detected (outlined vectors only)"])
        lines += ["", f"Layers ({len(doc.layers)}):", "  " + (", ".join(doc.layers) or "None"), "", f"Palette ({len(pal)}):", *(f"  {p}" for p in pal)]
        if doc.bounds:
            b = doc.bounds
            lines += ["", "Bounds:", f"  W: {b['max_x']:.2f} pt ({b['max_x']/72.0:.2f} in)", f"  H: {b['max_y']:.2f} pt ({b['max_y']/72.0:.2f} in)"]
        self.info_box.config(state=tk.NORMAL)
        self.info_box.delete("1.0", tk.END)
        self.info_box.insert("1.0", "\n".join(lines))
        self.info_box.config(state=tk.DISABLED)

    def redraw(self) -> None:
        c = self.canvas
        c.delete("all")
        w, h = max(c.winfo_width(), 200), max(c.winfo_height(), 200)
        if not self.doc:
            c.create_text(w // 2, h // 2, text="File -> Open (.fs) to inspect & export to Adobe Illustrator (.ai)", fill="#666666", font=("Segoe UI", 12))
            return
        b, subpaths = self.doc.bounds, self.doc.subpaths
        if b and b["max_x"] > b["min_x"] and b["max_y"] > b["min_y"]:
            scale = min((w * 0.82) / (b["max_x"] - b["min_x"]), (h * 0.82) / (b["max_y"] - b["min_y"])) * self.zoom
            mid_x, mid_y = (b["min_x"] + b["max_x"]) / 2.0, (b["min_y"] + b["max_y"]) / 2.0
            cx, cy = w / 2.0 + self.pan_x, h / 2.0 + self.pan_y
            polys = build_render_polygons(subpaths, steps=max(32, min(72, int(32 * (self.zoom**0.5)))))
            if HAS_PIL:
                ss = 4
                img = Image.new("RGB", (w * ss, h * ss), (255, 255, 255))
                for emb in getattr(self.doc, "images", []):
                    ib = emb.bounds
                    x0, y0 = int(round((cx + (ib["min_x"] - mid_x) * scale) * ss)), int(round((cy - (ib["max_y"] - mid_y) * scale) * ss))
                    x1, y1 = int(round((cx + (ib["max_x"] - mid_x) * scale) * ss)), int(round((cy - (ib["min_y"] - mid_y) * scale) * ss))
                    img.paste(emb.image.resize((max(1, x1 - x0), max(1, y1 - y0)), Image.Resampling.LANCZOS), (x0, y0))
                from itertools import groupby
                img_rgba = img.convert("RGBA")
                ordered_polys = sorted(polys, key=lambda p: (1 if not p["has_fill"] else 0, p["group_idx"], p["depth"], -p["area"] if p["has_fill"] else 0))
                for (_is_stroke, _gidx), grp_iter in groupby(ordered_polys, key=lambda p: (1 if not p["has_fill"] else 0, p["group_idx"])):
                    grp = [p for p in grp_iter if not p["is_sliver"]]
                    if not grp:
                        continue
                    has_holes = any(p["is_hole"] for p in grp)
                    target = Image.new("RGBA", img_rgba.size, (0, 0, 0, 0)) if has_holes else img_rgba
                    draw = ImageDraw.Draw(target)
                    for p in grp:
                        raw = [(int(round((cx + (x - mid_x) * scale) * ss)), int(round((cy - (y - mid_y) * scale) * ss))) for x, y in p["pts"]]
                        pts = [raw[0]] + [pt for i, pt in enumerate(raw[1:], 1) if ((pt[0] - raw[i - 1][0]) ** 2 + (pt[1] - raw[i - 1][1]) ** 2) > 0.15]
                        if p.get("is_line") and len(pts) == 2:
                            line_col = p["stroke_rgb"] if p["stroke_rgb"] is not None else p["fill_rgb"]
                            line_w = p["stroke_width"] if p["stroke_width"] > 0 else 0.75
                            draw.line(pts, fill=rgb_to_bytes(line_col) + (255,), width=max(1, int(round(line_w * scale * ss))))
                        elif len(pts) >= 3:
                            if p["is_hole"]:
                                draw.polygon(pts, fill=(0, 0, 0, 0))
                            elif p["has_fill"]:
                                draw.polygon(pts, fill=rgb_to_bytes(p["fill_rgb"]) + (255,))
                            if p["stroke_rgb"] and p["stroke_width"] > 0:
                                draw.line(pts + [pts[0]], fill=rgb_to_bytes(p["stroke_rgb"]) + (255,), width=max(1, int(round(p["stroke_width"] * scale * ss))))
                    if has_holes:
                        img_rgba = Image.alpha_composite(img_rgba, target)
                img = img_rgba.convert("RGB")
                self._photo_ref = ImageTk.PhotoImage(img.resize((w, h), Image.Resampling.LANCZOS))
                c.create_image(0, 0, anchor="nw", image=self._photo_ref)
        c.create_text(14, 14, anchor="nw", fill="#333333", font=("Consolas", 9), text=f"Zoom: {self.zoom * 100:.0f}% | Paths: {len(subpaths)} | Live Text: {len(self.doc.live_texts)} | Photos: {len(self.doc.images)}")

    def _on_mouse_wheel(self, event) -> None:
        self.zoom = max(0.1, min(20.0, self.zoom * (1.15 if event.delta > 0 else 1.0 / 1.15)))
        self.redraw()

    def _on_mouse_down(self, event) -> None:
        self._drag_origin = (event.x, event.y)

    def _on_mouse_drag(self, event) -> None:
        if self._drag_origin:
            self.pan_x += event.x - self._drag_origin[0]
            self.pan_y += event.y - self._drag_origin[1]
            self._drag_origin = (event.x, event.y)
            self.redraw()


def main(argv: list[str]) -> None:
    root = tk.Tk()
    FsToAiApp(root, initial_path=argv[1] if len(argv) > 1 else None)
    root.mainloop()


if __name__ == "__main__":
    main(sys.argv)
