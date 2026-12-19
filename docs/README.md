# Documents

## `filedot.py`

Converts one or more files to Markdown, so that they can be handed to an LLM with far fewer
tokens than the original PDF, DOCX or HTML. Two converters do the work, each the better choice
for part of the files:

| Converter | Used for | Strength |
|---|---|---|
| [Docling](https://github.com/docling-project/docling) | PDFs; other document formats with `--precise` | layout, reading order and tables; slower, loads local models |
| [MarkItDown](https://github.com/microsoft/markitdown) | everything else; PDFs with `--fast` | fast, many formats (Office, HTML, CSV, EPUB, ZIP…) |

```bash
uv run docs/filedot.py report.pdf               # report.md next to the PDF (Docling)
uv run docs/filedot.py --fast report.pdf        # same PDF with MarkItDown
uv run docs/filedot.py --precise slides.pptx    # PPTX with Docling
uv run docs/filedot.py -o notes.md draft.docx   # chosen output name
uv run docs/filedot.py --stdout page.html | pbcopy
uv run docs/filedot.py -f *.docx                # overwrite existing .md files
```

On the author's Mac the zsh function `filedot` (in the `dotfiles` repository) runs it.

### Requirements

`uv`, plus the two converters installed as isolated uv tools (the script calls them as
commands and has no Python dependency of its own):

```bash
uv tool install 'markitdown[all]'
uv tool install docling
```

When a converter that a file needs is missing, the script prints the exact install command and
exits with code 1 before converting anything. The first Docling run downloads its models
(about 20 seconds, into `~/.cache/huggingface`).

### Options

| Option | Effect |
|---|---|
| `--fast` | MarkItDown for PDFs too |
| `--precise` | Docling for the other document formats it supports (list below); any other format is an error |
| `-o FILE` | output file; only with a single input |
| `--stdout` | print the Markdown instead of writing a file |
| `-f` | overwrite an existing output |

`--fast` with `--precise`, and `-o` with `--stdout`, are rejected with exit code 2.

### Routing

- A file is a PDF when its extension is `.pdf` in any case. A file **without** an extension is a
  PDF when it starts with the `%PDF` magic bytes; an extension, when present, always wins.
- PDF → Docling, unless `--fast`. Everything else → MarkItDown, unless `--precise`.
- `--precise` accepts the document formats `docling convert` reads (from Docling's own
  extension table, version 2.159): Word (`docx`, `doc`, templates), PowerPoint, Excel, RTF,
  OpenDocument (`odt`, `ods`, `odp`), HTML and MHTML, Markdown and text, AsciiDoc, CSV, LaTeX,
  EPUB, e-mail (`eml`, `msg`), iWork (`pages`, `key`, `numbers`), WebVTT and images (`png`,
  `jpg`, `tiff`…). Left out on purpose: audio and video (Docling transcribes them, that is not
  a document conversion), `json` (Docling's own format) and `xml` (patent and article schemas).

### Output

- Default: same folder and name as the source, with `.md` (`scan` → `scan.md`).
- An existing output is never overwritten without `-f`: the file is skipped with a warning and
  counts as failed. A `.md` source would overwrite itself: rejected, use `-o` or `--stdout`.
- Docling writes into a temporary directory, from which only the `.md` is read; the directory
  is removed on success and on errors. Images are never extracted (Docling: placeholders;
  MarkItDown: data URIs truncated).
- The file is written atomically (temporary name, then rename): an interrupted run leaves no
  half-written Markdown. An empty conversion is a failure and writes nothing.

### Messages and exit code

Messages are in Italian and go to stderr, so `--stdout` output stays clean. One line per file:

```
✓ report.pdf → report.md [docling, 4.2s, 812.0 KB → 21.3 KB]
! notes.docx: notes.md esiste già, saltato (usa -f per sovrascrivere)
✗ ghost.pdf: file non trovato
Riepilogo: 1 convertiti, 2 falliti
```

The summary appears with more than one file. One failure never stops the others; the exit code
is 1 when at least one file failed, 2 for wrong options, 0 otherwise.

### Tests

`tests/test_filedot.py`, run by `./check.sh`:

- routing, argument checks and sizes as pure functions;
- the whole flow with fake `markitdown` and `docling` commands first on `PATH` (no real tool
  needed, as in CI): output naming, `-f`, `--stdout`, empty output, converter errors, temporary
  directory removed also on failure, missing tool, many files with one missing;
- eight end-to-end scenarios with the real converters on generated fixtures (a hand-built PDF,
  DOCX and HTML from macOS `textutil`): skipped when the tools, or `textutil`, are missing.
  They take about 25 seconds, mostly Docling loading its models.

```bash
python3 -m unittest tests.test_filedot -v
```

### Limitations

- Scanned PDFs rely on Docling's OCR (on by default); MarkItDown (`--fast`) reads only the text
  layer and returns nothing for a scan, which is reported as an empty output.
- Two inputs with the same name in the same folder (`doc.docx`, `doc.html`) map to the same
  `doc.md`: the second is skipped. Use `-o` for one of them.
- Password-protected PDFs are not supported.
