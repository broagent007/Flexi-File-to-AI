"""End-to-end regression suite for FlexiSIGN .fs parser, .ai exporter, and desktop viewer."""
import glob, os, tempfile, tkinter as tk
from ai_exporter import export_ai
from ai_viewer import FsToAiApp
from fs_parser import parse_fs

def run_tests() -> None:
    matches = {os.path.basename(p): p for p in glob.glob("reference/**/*.fs", recursive=True)}
    samples = [
        ("mugs.fs", 60, 0, 0),
        ("c50.fs", 40, 0, 1),
        ("door.fs", 75, 0, 1),
        ("classic dreams.fs", 100, 1, 1),
        ("biz letters.fs", 160, 1, 0),
        ("Text sample.fs", 20, 0, 1),
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        for name, min_sp, min_img, min_txt in samples:
            fp = matches.get(name)
            if not fp or not os.path.isfile(fp):
                continue
            doc = parse_fs(fp)
            assert len(doc.subpaths) >= min_sp, f"{name}: {len(doc.subpaths)} < {min_sp}"
            assert len(doc.images) >= min_img, f"{name}: {len(doc.images)} < {min_img}"
            assert len(doc.live_texts) >= min_txt, f"{name}: {len(doc.live_texts)} < {min_txt}"
            if min_txt > 0:
                print(f"Verified live text in {name}: {[(t.text, t.font_family, round(t.font_size_pt, 1)) for t in doc.live_texts]}")
            ai_path = os.path.join(tmpdir, name + ".ai")
            export_ai(doc, ai_path, editable_text=True)
            with open(ai_path, "rb") as fh:
                raw = fh.read()
            assert raw.startswith(b"%PDF-1.5") and b"/Type /Page" in raw
            if min_img > 0:
                assert b"/Subtype /Image" in raw
    sample_fs = matches.get("Text sample.fs") or matches.get("classic dreams.fs")
    if sample_fs and os.path.isfile(sample_fs):
        root = tk.Tk(); root.withdraw()
        app = FsToAiApp(root, initial_path=sample_fs)
        assert app.doc is not None
        root.destroy()
    print("All Flexi-File-to-AI regression tests passed!")

if __name__ == "__main__":
    run_tests()
