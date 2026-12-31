# Flexi File to AI (`FStoAI`)

Standalone desktop viewer and batch **Adobe Illustrator (`.ai`)** converter for legacy and modern **FlexiSIGN (`.fs`)** files—preserving **editable live typography**, cubic Bézier vector paths, compound cutouts, and embedded photos without requiring FlexiSIGN.

## Features
- **Live Editable Typography in Adobe Illustrator:** Extracts FlexiSIGN `AText` / `AGlyph` Unicode text strings, font family & style (`AFontRun`), point size, fill/stroke colors, and placement into native Illustrator live text objects (`BT ... Tj ET`), with a one-click toggle to export outlined curves instead.
- **Full Cubic Bézier & Primitive Vector Support:** Decodes `0x0d90` cubic Bézier paths, `0x0d90010d` mixed-segment outlines, and `0x0d900169` `ARectangle` objects with Even-Odd compound cutouts (`f*`).
- **Embedded Photo Extraction:** Extracts `AOleObject` bitmaps and native `ABitmap` RGB images and embeds them directly inside the `.ai` file at full resolution.
- **Single-File & Batch Folder Conversion:** Preview artwork with zoom/pan controls or batch-convert entire folders of `.fs` files to `.ai`.

## Quick Start (Windows x64)
1. Download `FStoAI-win64.zip` from Releases and extract it.
2. Launch `FStoAI.exe`.
3. Click **Open .fs** to inspect live text, vectors, and photos, or **Export .ai / Batch Folder -> .ai** to convert files for Adobe Illustrator.

## Running from Source
```bash
pip install olefile pillow
python ai_viewer.py
```

## Support
If this tool saves you time working with legacy FlexiSIGN `.fs` archives in Adobe Illustrator, you can support ongoing development via PayPal:
- **PayPal:** [paypal.me/JVBRYAN](https://paypal.me)

## License & Disclaimer
Released under the **MIT License** (see `LICENSE`).
This is an independent open-source utility and is not affiliated with, endorsed by, or sponsored by SA International (SAi) or Adobe Inc. FlexiSIGN is a trademark of SA International, and Adobe Illustrator is a trademark of Adobe Inc.
