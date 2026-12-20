#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Convert files to Markdown, to hand them to an LLM with fewer tokens.

Usage:
    uv run docs/tomd.py [--fast | --precise] [-o FILE | --stdout] [-f] FILE [FILE ...]

PDFs (by extension, any case, or by the %PDF magic bytes when the file has no extension) go
to Docling, accurate on layout and tables; every other file goes to MarkItDown, fast and broad.
--fast forces MarkItDown for PDFs too; --precise forces Docling for the document formats it
supports (DOCUMENT_FORMATS below). Both converters are external `uv tool`s, called as
commands: this script has no Python dependency. The Markdown is written next to the source
with the .md extension unless -o or --stdout is given; an existing output is kept unless -f.
Docling writes into a temporary directory that is always removed; images are never extracted.
On macOS Docling's OCR is the native Vision engine (ocrmac), installed with Docling.
Output messages are in Italian.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

MARKITDOWN = "markitdown"
DOCLING = "docling"
# Docling's automatic OCR engine is RapidOCR on PyTorch, whose bundled detection weights are a
# legacy pickle that PyTorch >= 2.6 refuses to load (UnpicklingError, #24). On macOS the native
# Vision OCR (ocrmac) has no PyTorch weights at all; it must be installed into Docling's tool.
IS_MACOS = sys.platform == "darwin"
OCR_ARGS = ["--ocr-engine", "ocrmac"] if IS_MACOS else []
INSTALL = {
    MARKITDOWN: "uv tool install 'markitdown[all]'",
    DOCLING: "uv tool install docling --with ocrmac" if IS_MACOS else "uv tool install docling",
}

# Formats `docling convert` accepts that --precise allows, from docling's FormatToExtensions
# (docling 2.159). Left out on purpose: audio and video (speech recognition, not a document),
# json (Docling's own format) and xml (patent and article schemas, ambiguous).
DOCUMENT_FORMATS = frozenset(
    """
    pdf docx dotx docm dotm doc dot rtf pptx potx ppsx pptm potm ppsm ppt pot pps
    html htm xhtml mhtml mht md markdown txt text qmd rmd adoc asciidoc asc csv
    xlsx xlsm xltx xltm xls xlt odt ott ods ots odp otp
    jpg jpeg png tif tiff bmp webp gif tex latex eml msg epub pages key numbers vtt
    """.split()
)

PDF_MAGIC = b"%PDF"

HELP_EXAMPLES = """\
esempi:
  tomd report.pdf                 report.md accanto al PDF (Docling)
  tomd --fast report.pdf          stesso PDF con MarkItDown, più veloce
  tomd --precise slides.pptx      PPTX con Docling
  tomd -o note.md appunti.docx    output con un nome scelto
  tomd --stdout pagina.html | pbcopy
  tomd -f *.docx                  converte tutti, sovrascrive i .md esistenti
"""


class UsageError(Exception):
    """Wrong arguments: reported with exit code 2, before any conversion."""


@dataclass(frozen=True)
class Job:
    source: Path
    converter: str  # MARKITDOWN or DOCLING
    output: Path | None  # None = stdout


def extension(path: Path) -> str:
    """Lowercase extension without the dot; '' when there is none."""
    return path.suffix[1:].lower()


def has_pdf_magic(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(len(PDF_MAGIC)) == PDF_MAGIC
    except OSError:
        return False


def is_pdf(path: Path) -> bool:
    ext = extension(path)
    if ext:
        return ext == "pdf"
    return has_pdf_magic(path)


def choose_converter(path: Path, fast: bool, precise: bool) -> str:
    """Route one file. Raises UsageError when --precise meets a format Docling cannot read."""
    pdf = is_pdf(path)
    if fast:
        return MARKITDOWN
    if precise:
        if pdf or extension(path) in DOCUMENT_FORMATS:
            return DOCLING
        shown = f".{extension(path)}" if extension(path) else "senza estensione"
        raise UsageError(f"{path}: formato {shown} non supportato da Docling (--precise)")
    return DOCLING if pdf else MARKITDOWN


def default_output(source: Path) -> Path:
    return source.with_suffix(".md")


def plan(files: list[str], fast: bool, precise: bool, output: str | None,
         to_stdout: bool) -> list[Job]:
    """Check the arguments together and build one job per file. Pure except for reading the
    first bytes of files without extension."""
    if fast and precise:
        raise UsageError("--fast e --precise si escludono a vicenda")
    if output and to_stdout:
        raise UsageError("-o e --stdout si escludono a vicenda")
    if output and len(files) != 1:
        raise UsageError("-o vale solo con un singolo file in input")
    jobs = []
    for name in files:
        source = Path(name)
        converter = choose_converter(source, fast, precise)
        if to_stdout:
            target = None
        elif output:
            target = Path(output)
        else:
            target = default_output(source)
        jobs.append(Job(source, converter, target))
    return jobs


def missing_tools(jobs: list[Job], which=shutil.which) -> list[str]:
    needed = sorted({job.converter for job in jobs})
    return [tool for tool in needed if which(tool) is None]


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")


class ConversionError(Exception):
    pass


def tail(text: str, lines: int = 5) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def run_markitdown(source: Path) -> str:
    result = subprocess.run([MARKITDOWN, str(source)], capture_output=True, text=True)
    if result.returncode != 0:
        raise ConversionError(f"markitdown è uscito con codice {result.returncode}\n"
                              f"{tail(result.stderr)}")
    return result.stdout


def run_docling(source: Path) -> str:
    """Docling names its output after the input and needs the extension to pick the format:
    the input is linked into the temporary directory as <stem>.pdf when it has none."""
    with tempfile.TemporaryDirectory(prefix="tomd-") as tmp:
        work = Path(tmp)
        target = source.resolve()
        if not extension(source):
            link = work / "in" / f"{source.name}.pdf"
            link.parent.mkdir()
            link.symlink_to(target)
            target = link
        out_dir = work / "out"
        result = subprocess.run(
            [DOCLING, "convert", "--to", "md", "--image-export-mode", "placeholder", *OCR_ARGS,
             "--output", str(out_dir), str(target)],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            raise ConversionError(f"docling è uscito con codice {result.returncode}\n"
                                  f"{tail(result.stderr or result.stdout)}")
        produced = sorted(out_dir.glob("*.md")) if out_dir.is_dir() else []
        if not produced:
            raise ConversionError("docling non ha prodotto nessun file .md")
        return produced[0].read_text(encoding="utf-8")


CONVERTERS = {MARKITDOWN: run_markitdown, DOCLING: run_docling}


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tomd-tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def convert(job: Job, force: bool, err=None, out=None) -> bool:
    """Convert one file and report on stderr. Returns True on success."""
    err = err or sys.stderr
    out = out or sys.stdout
    if not job.source.is_file():
        print(f"✗ {job.source}: file non trovato", file=err)
        return False
    if job.output is not None:
        if job.output.resolve() == job.source.resolve():
            print(f"✗ {job.source}: l'output coinciderebbe con l'input, usa -o o --stdout",
                  file=err)
            return False
        if job.output.exists() and not force:
            print(f"! {job.source}: {job.output} esiste già, saltato (usa -f per sovrascrivere)",
                  file=err)
            return False
    start = time.monotonic()
    try:
        text = CONVERTERS[job.converter](job.source)
    except (ConversionError, OSError) as exc:
        print(f"✗ {job.source} [{job.converter}]: {exc}", file=err)
        return False
    if not text.strip():
        print(f"✗ {job.source} [{job.converter}]: output vuoto", file=err)
        return False
    if job.output is None:
        out.write(text if text.endswith("\n") else text + "\n")
        destination = "stdout"
    else:
        write_atomic(job.output, text)
        destination = str(job.output)
    elapsed = time.monotonic() - start
    size_in = human_size(job.source.stat().st_size)
    size_out = human_size(len(text.encode("utf-8")))
    print(f"✓ {job.source} → {destination} [{job.converter}, {elapsed:.1f}s, "
          f"{size_in} → {size_out}]", file=err)
    return True


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="tomd",
        description="Converte file in Markdown: PDF con Docling, il resto con MarkItDown.",
        epilog=HELP_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("files", nargs="+", metavar="FILE", help="file da convertire")
    parser.add_argument("--fast", action="store_true", help="forza MarkItDown anche per i PDF")
    parser.add_argument("--precise", action="store_true",
                        help="forza Docling anche per gli altri formati che supporta")
    parser.add_argument("-o", dest="output", metavar="FILE",
                        help="file di output (solo con un singolo file)")
    parser.add_argument("--stdout", action="store_true",
                        help="stampa il Markdown su stdout invece di scrivere un file")
    parser.add_argument("-f", dest="force", action="store_true",
                        help="sovrascrive l'output se esiste")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        jobs = plan(args.files, args.fast, args.precise, args.output, args.stdout)
    except UsageError as exc:
        print(f"tomd: {exc}", file=sys.stderr)
        return EXIT_USAGE
    missing = missing_tools(jobs)
    if missing:
        for tool in missing:
            print(f"tomd: {tool} non è nel PATH. Installalo con: {INSTALL[tool]}",
                  file=sys.stderr)
        return EXIT_FAILED
    results = [convert(job, args.force) for job in jobs]
    failed = results.count(False)
    if len(jobs) > 1:
        print(f"Riepilogo: {len(jobs) - failed} convertiti, {failed} falliti", file=sys.stderr)
    return EXIT_FAILED if failed else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
