# generating-pdf-bookmarks

A [Claude Code](https://claude.com/claude-code) **skill** (plus a standalone CLI) for adding a multi-level
bookmark outline / table of contents to PDFs that have none — **especially scanned books with no text layer**,
where the TOC must be read visually and section headings located by OCR.

## Why

Most "add PDF bookmarks" tools assume a text layer. Scanned books don't have one, and three things make them hard:

1. **No text layer** — the table of contents must be read from page images, not extracted.
2. **Page-number offset** — the printed page number ≠ the physical PDF page index, and the offset must be found and verified.
3. **The MediaBox jump-position trap** — many scanned PDFs have a non-zero-origin MediaBox (e.g. `[0 495 515 1224]`). If the bookmark destination isn't computed against the real MediaBox top edge, clicking a bookmark lands in the *middle* of the page instead of the top.

This skill handles all three, and can optionally use OCR to land each section bookmark on its exact heading line
(not just the page top).

## Contents

| File | Purpose |
|------|---------|
| `SKILL.md` | The skill definition (workflow, pitfalls, usage). Written for Claude Code. |
| `pdf_bookmarks.py` | Standalone CLI: `info` / `render` / `extract` / `apply` / `refine`. |

## Install as a Claude Code skill

Copy the folder into your personal skills directory:

```
~/.claude/skills/generating-pdf-bookmarks/
```

Then just ask Claude Code: *"add bookmarks to this PDF"* and it will follow the skill.

## Standalone CLI usage

Requires `pymupdf`. OCR-based precise positioning additionally requires `rapidocr_onnxruntime`.

```bash
pip install pymupdf rapidocr_onnxruntime

# Inspect: page count, text layer?, MediaBox, existing bookmarks
python pdf_bookmarks.py info book.pdf

# Scanned PDF: render TOC pages to PNG so you can read them
python pdf_bookmarks.py render book.pdf 1-20

# Generate bookmarks from a TOC file (see format below)
python pdf_bookmarks.py apply book.pdf toc.txt --offset 15

# Precisely position section bookmarks on their heading line via OCR (resumable)
python pdf_bookmarks.py refine book.pdf --out precise.pdf --cache ocr.json
```

### TOC file format

One entry per line: `level|title|page`

```
1|Chapter 1 Introduction|1
2|1.1 Language Processors|1
3|1.2.1 Lexical Analysis|3
1|Appendix A|611
```

- `level`: 1 = chapter, 2 = section, 3 = subsection, …
- `page`: the **printed** page number; the script maps it to the physical page via `--offset`.
- `@N` as the page means an **absolute** 1-based physical page (ignores offset) — handy for cover/TOC/front matter.
- Lines starting with `#`, and blank lines, are ignored.

## Notes on OCR performance

- Thread count matters a lot: `--threads 4` is the sweet spot. Too many threads (e.g. 20) is an order of magnitude slower. Do **not** force `OMP_NUM_THREADS=1` — it serializes onnx matmuls.
- On CPU-quota-limited environments, running multiple OCR processes does **not** increase throughput; run a single process.
- `--cache` writes OCR results to disk so a long run can be resumed if interrupted.

## License

MIT — see [LICENSE](LICENSE).
