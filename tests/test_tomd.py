"""Tests of docs/tomd.py.

Unit tests use fake `markitdown` and `docling` commands put first on PATH (CI has neither).
End-to-end tests run the real tools on generated fixtures (a hand-built PDF, DOCX and HTML made
with macOS `textutil`) and are skipped when the tools are missing.
"""

import contextlib
import importlib.util
import io
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).parent.parent
SCRIPT = ROOT / "docs" / "tomd.py"

spec = importlib.util.spec_from_file_location("tomd", SCRIPT)
fd = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fd  # dataclasses look the module up (Python 3.9)
spec.loader.exec_module(fd)


def make_pdf(text: str) -> bytes:
    """Smallest valid one-page PDF with a line of Helvetica text."""
    return make_pdf_lines([text], size=24)


def make_pdf_lines(lines: list[str], size: int = 22) -> bytes:
    """One-page PDF with lines of Helvetica text."""
    shown = " ".join(f"({line}) '" for line in lines)
    stream = f"BT /F1 {size} Tf 72 {744 - size} Td {size + 8} TL {shown} ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, xref)
    return out


# Fake converters: they print which tool ran, so routing is visible in the output.
FAKE_MARKITDOWN = """#!/bin/sh
case "$1" in *empty*) exit 0;; *broken*) echo "boom" >&2; exit 3;; esac
echo "# markitdown: $(basename "$1")"
"""
FAKE_DOCLING = """#!/bin/sh
# docling convert ... --output DIR SRC: DIR follows --output, SRC is the last argument
while [ "$#" -gt 1 ]; do [ "$1" = "--output" ] && out="$2"; shift; done
src="$1"
mkdir -p "$out"
name=$(basename "$src"); stem="${name%.*}"
echo "# docling: $name" > "$out/$stem.md"
"""


class FakeTools:
    """Context manager: a directory with fake converters, first on PATH."""

    def __init__(self, markitdown=True, docling=True, docling_body=FAKE_DOCLING):
        self.tools = {"markitdown": FAKE_MARKITDOWN if markitdown else None,
                      "docling": docling_body if docling else None}

    def __enter__(self):
        self.dir = tempfile.TemporaryDirectory()
        bin_dir = pathlib.Path(self.dir.name)
        for name, body in self.tools.items():
            if body:
                path = bin_dir / name
                path.write_text(body)
                path.chmod(path.stat().st_mode | stat.S_IEXEC)
        # keep /bin and /usr/bin for sh, basename, mkdir; nothing else
        self.patch = mock.patch.dict(os.environ, {"PATH": f"{bin_dir}:/usr/bin:/bin"})
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()
        self.dir.cleanup()


def run_main(args):
    err, out = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
        try:
            code = fd.main(args)
        except SystemExit as exc:  # argparse
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class Workdir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def file(self, name, data=b"hello"):
        path = self.dir / name
        path.write_bytes(data)
        return path


class Routing(Workdir):
    def test_pdf_any_case_goes_to_docling(self):
        for name in ["a.pdf", "b.PDF", "c.Pdf"]:
            with self.subTest(name=name):
                self.assertEqual(fd.choose_converter(self.file(name), False, False), fd.DOCLING)

    def test_other_formats_go_to_markitdown(self):
        for name in ["a.docx", "b.html", "c.xlsx", "d.txt"]:
            with self.subTest(name=name):
                self.assertEqual(fd.choose_converter(self.file(name), False, False),
                                 fd.MARKITDOWN)

    def test_extensionless_pdf_detected_by_magic_bytes(self):
        path = self.file("scan", make_pdf("x"))
        self.assertEqual(fd.choose_converter(path, False, False), fd.DOCLING)

    def test_extensionless_non_pdf_goes_to_markitdown(self):
        self.assertEqual(fd.choose_converter(self.file("notes", b"plain"), False, False),
                         fd.MARKITDOWN)

    def test_pdf_named_file_is_trusted_by_extension(self):
        # a .txt that starts with %PDF is still a .txt: the extension wins when present
        self.assertEqual(fd.choose_converter(self.file("x.txt", b"%PDF-1.4"), False, False),
                         fd.MARKITDOWN)

    def test_fast_forces_markitdown(self):
        self.assertEqual(fd.choose_converter(self.file("a.pdf"), True, False), fd.MARKITDOWN)

    def test_precise_forces_docling_on_supported_formats(self):
        for name in ["a.docx", "b.pptx", "c.HTML", "d.xlsx", "e.png"]:
            with self.subTest(name=name):
                self.assertEqual(fd.choose_converter(self.file(name), False, True), fd.DOCLING)

    def test_precise_rejects_unsupported_formats(self):
        for name in ["a.zip", "b.mp3", "c.json", "noext"]:
            with self.subTest(name=name):
                with self.assertRaisesRegex(fd.UsageError, "non supportato da Docling"):
                    fd.choose_converter(self.file(name), False, True)

    def test_missing_extensionless_file_is_not_a_pdf(self):
        self.assertFalse(fd.is_pdf(self.dir / "ghost"))


class Planning(Workdir):
    def test_default_output_next_to_source(self):
        src = self.file("Report.PDF")
        [job] = fd.plan([str(src)], False, False, None, False)
        self.assertEqual(job.output, self.dir / "Report.md")

    def test_extensionless_output_gets_md(self):
        self.assertEqual(fd.default_output(pathlib.Path("d/scan")), pathlib.Path("d/scan.md"))

    def test_fast_and_precise_rejected(self):
        with self.assertRaisesRegex(fd.UsageError, "escludono"):
            fd.plan(["a.pdf"], True, True, None, False)

    def test_output_needs_single_file(self):
        with self.assertRaisesRegex(fd.UsageError, "singolo file"):
            fd.plan(["a.pdf", "b.pdf"], False, False, "x.md", False)

    def test_output_and_stdout_rejected(self):
        with self.assertRaisesRegex(fd.UsageError, "escludono"):
            fd.plan(["a.pdf"], False, False, "x.md", True)

    def test_stdout_has_no_output_path(self):
        [job] = fd.plan(["a.docx"], False, False, None, True)
        self.assertIsNone(job.output)

    def test_missing_tools_only_those_needed(self):
        jobs = fd.plan(["a.docx"], False, False, None, False)
        self.assertEqual(fd.missing_tools(jobs, which=lambda _: None), ["markitdown"])


class HumanSize(unittest.TestCase):
    def test_units(self):
        self.assertEqual(fd.human_size(0), "0 B")
        self.assertEqual(fd.human_size(1023), "1023 B")
        self.assertEqual(fd.human_size(1536), "1.5 KB")
        self.assertEqual(fd.human_size(5 * 1024 ** 3), "5.0 GB")


class MainWithFakes(Workdir):
    def test_pdf_converted_by_docling_and_reported(self):
        src = self.file("doc.pdf", make_pdf("x"))
        with FakeTools():
            code, _, err = run_main([str(src)])
        self.assertEqual(code, 0)
        self.assertEqual((self.dir / "doc.md").read_text(), "# docling: doc.pdf\n")
        self.assertIn("[docling,", err)
        self.assertIn("→", err)

    def test_extensionless_pdf_passed_to_docling_with_pdf_name(self):
        src = self.file("scan", make_pdf("x"))
        with FakeTools():
            code, _, _ = run_main([str(src)])
        self.assertEqual(code, 0)
        self.assertEqual((self.dir / "scan.md").read_text(), "# docling: scan.pdf\n")

    def run_with_tmpdir(self, args, **tools):
        """Run main with TMPDIR inside the work dir, to see what temporary dirs are left."""
        tmp = self.dir / "tmp"
        tmp.mkdir()
        with FakeTools(**tools), mock.patch.object(fd.tempfile, "tempdir", str(tmp)):
            result = run_main(args)
        return result, list(tmp.iterdir())

    def test_docling_temp_dir_removed(self):
        src = self.file("doc.pdf", make_pdf("x"))
        (code, _, _), left = self.run_with_tmpdir([str(src)])
        self.assertEqual(code, 0)
        self.assertEqual(left, [])

    def test_docling_failure_cleans_up_and_fails(self):
        src = self.file("doc.pdf", make_pdf("x"))
        failing = ('#!/bin/sh\nwhile [ "$#" -gt 1 ]; do [ "$1" = "--output" ] && out="$2"; shift; done\n'
                   'mkdir -p "$out"; echo "# half" > "$out/doc.md"; echo rotto >&2; exit 1\n')
        (code, _, err), left = self.run_with_tmpdir([str(src)], docling_body=failing)
        self.assertEqual(code, 1)
        self.assertIn("rotto", err)
        self.assertEqual(left, [])
        self.assertFalse((self.dir / "doc.md").exists())

    def test_docling_without_md_output_fails(self):
        src = self.file("doc.pdf", make_pdf("x"))
        (code, _, err), left = self.run_with_tmpdir([str(src)], docling_body="#!/bin/sh\nexit 0\n")
        self.assertEqual(code, 1)
        self.assertIn("nessun file .md", err)
        self.assertEqual(left, [])

    def test_existing_output_not_overwritten_without_force(self):
        src = self.file("a.docx")
        (self.dir / "a.md").write_text("old")
        with FakeTools():
            code, _, err = run_main([str(src)])
        self.assertEqual(code, 1)
        self.assertEqual((self.dir / "a.md").read_text(), "old")
        self.assertIn("esiste già", err)

    def test_force_overwrites(self):
        src = self.file("a.docx")
        (self.dir / "a.md").write_text("old")
        with FakeTools():
            code, _, _ = run_main(["-f", str(src)])
        self.assertEqual(code, 0)
        self.assertEqual((self.dir / "a.md").read_text(), "# markitdown: a.docx\n")

    def test_stdout_writes_no_file(self):
        src = self.file("a.html")
        with FakeTools():
            code, out, _ = run_main(["--stdout", str(src)])
        self.assertEqual(code, 0)
        self.assertEqual(out, "# markitdown: a.html\n")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["a.html"])

    def test_custom_output(self):
        src = self.file("a.docx")
        with FakeTools():
            code, _, _ = run_main(["-o", str(self.dir / "x.md"), str(src)])
        self.assertEqual(code, 0)
        self.assertTrue((self.dir / "x.md").exists())

    def test_empty_output_is_failure(self):
        src = self.file("empty.docx")
        with FakeTools():
            code, _, err = run_main([str(src)])
        self.assertEqual(code, 1)
        self.assertIn("output vuoto", err)
        self.assertFalse((self.dir / "empty.md").exists())

    def test_converter_error_reported(self):
        src = self.file("broken.docx")
        with FakeTools():
            code, _, err = run_main([str(src)])
        self.assertEqual(code, 1)
        self.assertIn("codice 3", err)
        self.assertIn("boom", err)

    def test_markdown_input_does_not_overwrite_itself(self):
        src = self.file("note.md", b"# hi")
        with FakeTools():
            code, _, err = run_main(["-f", str(src)])
        self.assertEqual(code, 1)
        self.assertEqual(src.read_text(), "# hi")
        self.assertIn("coinciderebbe", err)

    def test_many_files_one_missing(self):
        good = [self.file("a.docx"), self.file("b.html")]
        with FakeTools():
            code, _, err = run_main([str(good[0]), str(self.dir / "ghost.docx"), str(good[1])])
        self.assertEqual(code, 1)
        self.assertTrue((self.dir / "a.md").exists())
        self.assertTrue((self.dir / "b.md").exists())
        self.assertIn("file non trovato", err)
        self.assertIn("Riepilogo: 2 convertiti, 1 falliti", err)

    def test_fast_and_precise_exit_2(self):
        with FakeTools():
            code, _, err = run_main(["--fast", "--precise", "a.pdf"])
        self.assertEqual(code, 2)
        self.assertIn("escludono", err)

    def test_docling_called_with_native_ocr_on_macos(self):
        calls = []
        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            out = pathlib.Path(cmd[cmd.index("--output") + 1])
            out.mkdir(parents=True)
            (out / "doc.md").write_text("# ok")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        src = self.file("doc.pdf", make_pdf("x"))
        with mock.patch.object(fd, "OCR_ARGS", ["--ocr-engine", "ocrmac"]), \
                mock.patch.object(fd.subprocess, "run", fake_run):
            self.assertEqual(fd.run_docling(src), "# ok")
        self.assertEqual(calls[0][calls[0].index("--ocr-engine") + 1], "ocrmac")
        self.assertEqual(calls[0][-1], str(src.resolve()))

    def test_macos_flags_follow_platform(self):
        if sys.platform == "darwin":
            self.assertEqual(fd.OCR_ARGS, ["--ocr-engine", "ocrmac"])
            self.assertIn("--with ocrmac", fd.INSTALL[fd.DOCLING])
        else:
            self.assertEqual(fd.OCR_ARGS, [])
            self.assertEqual(fd.INSTALL[fd.DOCLING], "uv tool install docling")

    def test_missing_tool_prints_install_command(self):
        src = self.file("a.pdf", make_pdf("x"))
        with FakeTools(docling=False):
            code, _, err = run_main([str(src)])
        self.assertEqual(code, 1)
        self.assertIn("uv tool install docling", err)
        self.assertFalse((self.dir / "a.md").exists())

    def test_missing_markitdown_prints_install_command(self):
        with FakeTools(markitdown=False):
            code, _, err = run_main([str(self.file("a.docx"))])
        self.assertEqual(code, 1)
        self.assertIn("uv tool install 'markitdown[all]'", err)

    def test_help_has_examples(self):
        code, out, _ = run_main(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("esempi:", out)


REAL_TOOLS = shutil.which("markitdown") and shutil.which("docling")
TEXTUTIL = shutil.which("textutil")
SIPS = shutil.which("sips")

SCAN_LINES = [
    "Meeting notes",
    "The project starts on Monday morning.",
    "Bring the signed contract and two copies.",
    "The budget stays the same this quarter.",
    "Next meeting is on Friday.",
]


def make_scanned_pdf(directory: pathlib.Path) -> pathlib.Path:
    """A PDF whose only content is a picture of text, as a scanner makes it: a text PDF
    rasterized with macOS `sips` (PDF -> PNG -> PDF). Docling needs OCR to read it."""
    text_pdf = directory / "text-source.pdf"
    text_pdf.write_bytes(make_pdf_lines(SCAN_LINES))
    png = directory / "page.png"
    for args in (["-s", "format", "png", "-Z", "2200", str(text_pdf), "--out", str(png)],
                 ["-s", "format", "pdf", str(png), "--out", str(directory / "scan.pdf")]):
        subprocess.run(["sips", *args], check=True, capture_output=True)
    text_pdf.unlink()
    png.unlink()
    return directory / "scan.pdf"


@unittest.skipUnless(REAL_TOOLS, "markitdown e docling non installati")
class EndToEnd(Workdir):
    """The 8 required scenarios with the real converters. Slow: Docling loads its models."""

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args],
                              capture_output=True, text=True, cwd=self.dir)

    def test_1_pdf_with_docling(self):
        self.file("doc.pdf", make_pdf("Hello tomd"))
        result = self.run_cli("doc.pdf")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Hello tomd", (self.dir / "doc.md").read_text())
        self.assertIn("[docling,", result.stderr)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["doc.md", "doc.pdf"])

    def test_2_pdf_fast_with_markitdown(self):
        self.file("doc.pdf", make_pdf("Hello tomd"))
        result = self.run_cli("--fast", "doc.pdf")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Hello tomd", (self.dir / "doc.md").read_text())
        self.assertIn("[markitdown,", result.stderr)

    @unittest.skipUnless(TEXTUTIL, "textutil (macOS) non disponibile")
    def test_3_docx_and_html_with_markitdown(self):
        (self.dir / "src.txt").write_text("Ciao tomd\n")
        for fmt in ("docx", "html"):
            subprocess.run(["textutil", "-convert", fmt, "-output", f"doc.{fmt}", "src.txt"],
                           cwd=self.dir, check=True)
        (self.dir / "doc.html").rename(self.dir / "page.html")
        result = self.run_cli("doc.docx", "page.html")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("[markitdown,"), 2)
        self.assertIn("Ciao tomd", (self.dir / "doc.md").read_text())
        self.assertIn("Ciao tomd", (self.dir / "page.md").read_text())

    def test_4_extensionless_pdf(self):
        self.file("scan", make_pdf("Hello tomd"))
        result = self.run_cli("scan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[docling,", result.stderr)
        self.assertIn("Hello tomd", (self.dir / "scan.md").read_text())

    def test_5_existing_output_kept(self):
        self.file("doc.pdf", make_pdf("Hello tomd"))
        (self.dir / "doc.md").write_text("old")
        result = self.run_cli("--fast", "doc.pdf")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.dir / "doc.md").read_text(), "old")

    def test_6_stdout_creates_no_file(self):
        self.file("doc.pdf", make_pdf("Hello tomd"))
        result = self.run_cli("--fast", "--stdout", "doc.pdf")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Hello tomd", result.stdout)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["doc.pdf"])

    def test_7_many_files_one_missing(self):
        self.file("a.pdf", make_pdf("Primo"))
        self.file("b.txt", b"Secondo\n")
        result = self.run_cli("--fast", "a.pdf", "ghost.pdf", "b.txt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Primo", (self.dir / "a.md").read_text())
        self.assertIn("Secondo", (self.dir / "b.md").read_text())
        self.assertIn("Riepilogo: 2 convertiti, 1 falliti", result.stderr)

    def test_8_fast_and_precise_rejected(self):
        self.file("doc.pdf", make_pdf("x"))
        result = self.run_cli("--fast", "--precise", "doc.pdf")
        self.assertEqual(result.returncode, 2)
        self.assertIn("escludono", result.stderr)
        self.assertFalse((self.dir / "doc.md").exists())


@unittest.skipUnless(REAL_TOOLS and SIPS and sys.platform == "darwin",
                     "markitdown, docling o sips (macOS) non disponibili")
class EndToEndOcr(Workdir):
    """A scanned PDF (picture only, no text layer). Docling's automatic OCR engine, RapidOCR
    on PyTorch, failed on it with UnpicklingError (#24); on macOS tomd uses ocrmac."""

    def test_9_scanned_pdf_read_with_ocr(self):
        scan = make_scanned_pdf(self.dir)
        self.assertNotIn(b"contract", scan.read_bytes())  # no text layer: OCR is needed
        result = subprocess.run([sys.executable, str(SCRIPT), "scan.pdf"],
                                capture_output=True, text=True, cwd=self.dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("signed contract", (self.dir / "scan.md").read_text())


if __name__ == "__main__":
    unittest.main()
