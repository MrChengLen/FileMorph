# Supported Formats

A complete reference of all supported input and output formats, with notes on quality, limitations, and common use cases.

> **Related — PII redaction** (a structural *morph*, not a conversion): strip
> IBAN/email/phone/IPv4/card from TXT/DOCX/XLSX. Commercial add-on, separate from
> the conversions below. See [`pii-redaction.md`](pii-redaction.md).

---

## Images

### Conversions

| From | To | Notes |
|------|-----|-------|
| **HEIC / HEIF** | JPG, PNG, WebP, AVIF, BMP, TIFF, GIF, ICO, **PDF** | iPhone / Apple device photos. Decoded by the `pillow-heif` package (see the note below). |
| **JPG / JPEG** | PNG, WebP, AVIF, BMP, TIFF, GIF, ICO, **PDF** | Most common image format. Lossy — converting to PNG does not restore lost detail. |
| **PNG** | JPG, WebP, AVIF, BMP, TIFF, GIF, ICO, **PDF** | Lossless. Supports transparency (alpha channel). |
| **WebP** | JPG, PNG, AVIF, BMP, TIFF, GIF, ICO, **PDF** | Modern web format, excellent quality/size ratio. |
| **AVIF** | JPG, PNG, WebP, BMP, TIFF, GIF, ICO, **PDF** | AV1-based image format. Best-in-class compression; encode is more CPU-intensive than JPEG/WebP (see note below). |
| **BMP** | JPG, PNG, WebP, AVIF, TIFF, GIF, ICO, **PDF** | Uncompressed, large files. Rarely needed today. |
| **TIFF / TIF** | JPG, PNG, WebP, AVIF, BMP, GIF, ICO, **PDF** | Used in print and archiving. A multi-page TIFF becomes a PDF with a page each; as a picture format, its first page (the result says so). |
| **GIF** | JPG, PNG, WebP, AVIF, BMP, TIFF, ICO, **PDF** | Animated GIFs: only the first frame is converted. |
| **ICO** | JPG, PNG, WebP, AVIF, BMP, TIFF, GIF, **PDF** | Windows icons and favicons. From a multi-size icon, the largest image is converted. |

> **Image → PDF**: any supported image becomes a single-page PDF (handy for
> turning scans/photos into uniform documents), a multi-page TIFF a PDF with a
> page each — a black-and-white page stays black and white (CCITT Group 4 —
> about a tenth of its size as a colour page). Transparency is flattened onto a white
> background since PDF has no alpha channel; EXIF/GPS metadata is stripped.
> The page size comes from the resolution: an image becomes a page at 150 dpi
> (a camera's 72 dpi is a default, not a size), a TIFF page — a scan, a fax —
> gets the size its own resolution gives it, each page its own. A fax in
> normal mode (204 × 98 dpi, its pixels twice as tall as wide) comes out as
> the letter page it was, not a squat page on its side. A page that would be
> larger than 200 inches a side (what Acrobat shows) is made smaller, keeping
> its proportions.

> **Orientation**: phones store a photo as the sensor saw it and note the turn
> in its EXIF data. Every image conversion and compression applies that turn
> to the pixels before the metadata is stripped, so a portrait photo comes back
> (and lands on a PDF page) upright.

> **Colour profile**: the ICC profile stays —
> it says which colours the pixel values mean (an iPhone photo's Display P3,
> Adobe RGB). Image conversions and compressions write it into JPEG, WebP,
> AVIF, PNG and TIFF results; BMP, GIF, ICO and PDF results never carry one.
> It goes when it no longer fits the pixels as written (a CMYK profile after
> the conversion to RGB, a greyscale one in a WebP, which is always colour),
> when it is over 4 MB (RGB profiles take a few KB, print profiles up to about
> 2 MB), and in target-size
> compression when it alone would take more than a quarter of the target.

> **Resolution**: the resolution (dpi) stays too — how large the picture is
> on paper, not who took it or where. PNG, JPEG, TIFF and BMP results keep
> it, compressed or converted — every page of a multi-page TIFF its own, a
> fax's 204 × 98 dpi included; WebP, AVIF, GIF and ICO have no place for it.
> It is swapped when the picture is turned by a quarter, and drops with the
> pixels when target-size compression scales an image down, so the page
> keeps its size. A value below 10 or above 10 000 dpi is no measurement
> (a TIFF without one reads as 1 dpi) and is dropped. When compressing hands
> back the original instead (see below), a JPEG keeps the resolution in its
> JFIF header; one held only in its EXIF block goes with the block.

> **Note**: HEIC/HEIF input needs only the `pillow-heif` Python package, which
> `requirements.txt` installs; its binary wheels bundle libheif, so no ffmpeg and
> no system package is needed. There are wheels for 64-bit x86 and ARM on Linux,
> macOS and Windows. Only if pip has to build `pillow-heif` from source (no wheel
> for your platform) does it need libheif from the system, and `pillow-heif`
> 1.9.0, the version FileMorph pins, requires libheif 1.23.7 or newer — against
> an older one the build stops with an error. Debian 13 has 1.23.7 from a
> security update (DSA-6706-1, 2026-12-11): install `build-essential`,
> `python3-dev`, `libheif-dev` and `pkg-config`, through which the build finds
> libheif. Many distributions package an older libheif (check with
> `apt-cache policy libheif-dev` on Debian/Ubuntu). Where yours is older, build
> libheif from source first, and keep that build patched yourself: it parses
> every uploaded HEIC file.
> Without `pillow-heif`, HEIC/HEIF are not offered as input formats.

> **Quality of a conversion (Web UI)**: converting has no quality setting in
> the web UI. JPG, WebP and AVIF (and video, see below) are saved at quality
> 85, the API's default, which a request's `quality` changes. For a smaller
> file, compress the result afterwards: JPEG, WebP and AVIF by quality or to a
> target size, MP4, MOV, AVI, MKV and WebM by quality (FLV and WMV can't be
> compressed). After converting one file to one of these formats, the result
> points to Compress.

### Compression

Re-encode an image at a lower quality to reduce file size without changing format.

| Format | Compression method | Notes |
|--------|--------------------|-------|
| JPG | Lossy (JPEG quality 1–100) | Most effective. Quality 75–85 is a good balance. |
| PNG | Lossless (zlib, highest level) | Always lossless, and `quality` changes nothing: the file is repacked as tightly as zlib allows. Saves little on an already optimised PNG — as WebP or JPG it gets much smaller. |
| WebP | Lossy (quality 1–100) | Excellent compression. Comparable to JPEG but 25–35% smaller. |
| AVIF | Lossy (quality 1–100) | Best compression ratio of the lossy formats; **target-size** supported (binary search on quality). Encode is more CPU-intensive than JPEG/WebP. |
| TIFF | Lossless (Deflate with the horizontal predictor; black and white: Group 4 or Deflate, whichever is smaller) | `quality` changes nothing. A TIFF holding JPEG data can come out larger. A multi-page TIFF keeps all its pages — up to 1 000, taking together as much memory as one colour image at the size limit (about forty black-and-white A4 pages at 300 dpi). |

> **Never larger than the original**: a photo from the web or a messenger is
> often compressed harder already than the chosen quality. When compressing
> would not make a JPEG, PNG or WebP smaller, you get your original back with
> its metadata cut out (location, camera, names, comments, thumbnails — the
> image data is not touched; colour profile and orientation stay), and the
> download says so. A PNG or WebP that is turned or animated, TIFF, AVIF and
> video keep the re-encode; the result then says how much larger it is.

> **Target-size compression** (`target_size_kb`) is supported for **JPEG, WebP and
> AVIF** — the lossy formats where quality controls output size. PNG/TIFF are
> lossless and come out the same whatever the `quality`. Video (`compress_video()`)
> only takes a quality/CRF re-encode — there is no target-size mode for video.

**Web UI:** the dedicated landing page for this is `/compress` — ungated,
bilingual (DE/EN), the same embedded Convert/Compress tool as the homepage,
pre-set to Compress mode. Its target-size mode toggle covers the same
formats as the API (JPEG, WebP, AVIF); with an AVIF file in target-size mode
it notes that this takes noticeably longer. A video file always uses
quality-based compression there. For PNG and TIFF the quality slider hides
(it would change nothing) and a note points to WebP or JPG instead.

**Size estimate (Web UI):** with one JPEG in quality mode, the line under the
slider shows the result's size before anything is uploaded — the browser
encodes the picture itself. It does so only where a probe picture proves the
browser's JPEG encoder writes the server's bytes at the chosen quality
(Chromium-based browsers today; Safari and Firefox encode differently and
get a pointer to target-size mode instead), and only up to 16 megapixels
(25 on devices with 8 GB or more). The result card then shows the real size.

> **Note on AVIF / AV1 encode cost**: AVIF uses the AV1 codec, which is
> significantly more CPU-intensive to encode than JPEG or WebP — a single image
> can take noticeably longer, and target-size compression runs several encode
> passes (binary search on quality). Decoding and converting *from* AVIF is cheap;
> the cost is on the encode (`*→avif`) side. The encoder uses a balanced
> speed setting to keep request-thread latency reasonable.

**Typical size reduction (JPG at different quality levels)**:

| Original | Quality 90 | Quality 80 | Quality 70 | Quality 60 |
|----------|-----------|-----------|-----------|-----------|
| 5 MB | ~4 MB | ~3 MB | ~2.2 MB | ~1.7 MB |

---

## Documents

### Conversions

| From | To | Notes |
|------|-----|-------|
| **DOCX** | PDF | Two-engine routing — see [Notes on DOCX → PDF](#notes-on-docx--pdf) below. Word-grade fidelity in the `filemorph:office` image; pure-Python fallback in the slim image. |
| **DOCX** | TXT | Extracts plain text from all paragraphs. Formatting (bold, tables) is lost. A document over 300 MB unpacked, packed in a way Word doesn't use, or with a ZIP directory over 1 MB (tens of thousands of parts) or a chain of about a thousand linked parts gets a `400` (`file_too_complex`); a file that isn't a `.docx` or is damaged gets a `400` (`docx_unreadable`). |
| **TXT** | PDF | Creates a clean PDF with Helvetica font, A4 page size. |
| **PDF** | TXT | Extracts text from each page using PyPDF. Complex layouts (columns, forms) may not extract cleanly. Up to 10 000 pages; the extraction runs in its own process and is stopped after 30 seconds — a PDF too large or complex for that gets a `400`: extract fewer pages with `/api/v1/pdf/extract` and convert them in parts. |
| **PDF** | PDF/A-2b | Archival PDF (`target_format=pdfa`; the result is still a `.pdf`, named `<name>_pdfa.pdf`). Full conformance (passes [veraPDF](https://verapdf.org/) validation) needs Ghostscript, which the Docker image bundles; without it, output from the markup-only fallback can fail veraPDF, e.g. when the source PDF has unembedded fonts. Either way the conversion removes the active content PDF/A-2 forbids: JavaScript and the other forbidden action types on the document, its links and bookmarks, every action of form fields, additional actions (`/AA`) and presentation steps, XFA forms, files attached to the document, its pages and annotations, and the file-attachment, sound, movie, screen, 3D and rich-media annotations on its pages. Links and page navigation stay, without actions chained after them. A PDF with an extreme number of annotations, form fields and bookmarks gets a `400` (`file_too_complex`) instead of a half-checked PDF/A. So does a PDF too large or complex for the processes that check and mark it (stopped after 10 and 20 seconds). Ghostscript is stopped after 60 seconds and, on Linux, at its limits on memory, file size and temporary files; the conversion then uses the markup-only fallback. The fallback also takes over when pages or images are missing from Ghostscript's result, as with some damaged PDFs or an image too large for its memory limit, because it works on the original PDF. A PDF portfolio that Ghostscript fails on, for example because the PDFs in it take more than 2 GiB or 10,000 files of temporary space, gets a `400` (`file_too_complex`) instead, because the fallback would keep the portfolio's cover alone: save the files in it separately and convert them one by one. A PDF without pages, or one too damaged to read, gets a `400` (`invalid_pdf`). |
| **Markdown (.md)** | HTML | Converts Markdown to a complete HTML document. Supports tables and fenced code blocks. The file must be UTF-8 text. |
| **Markdown (.md)** | PDF | Renders Markdown via HTML to PDF using WeasyPrint. Styled with a clean sans-serif font. The file must be UTF-8 text. Markdown that makes HTML over 10 MB (a few thousand pages of text) gets a `400` (`file_too_complex`): split it. |
| **HTML / HTM** | PDF | Renders an HTML file to PDF via WeasyPrint. External resources (remote CSS/images, `file://`) are **never fetched** (`url_fetcher` SSRF guard). HTML over 10 MB (a few thousand pages of text) gets a `400` (`file_too_complex`): split it. |
| **EML (email)** | PDF | Renders an `.eml` email to PDF: common headers (From / To / Cc / Date / Subject) plus the body (the first HTML part of the mail's own text — attachments and attached mails don't count — else the first plain-text part). Text is decoded in the character set the mail names if it is one of the character sets mail is written in (UTF-8/16/32, ISO-8859, Windows-125x, KOI8, the Japanese, Chinese and Korean mail sets, …); anything else is read as UTF-8. Very long header lines (a huge recipient list, say) are shortened and end in `[…]`. Remote tracking pixels / images are not fetched. A mail whose HTML comes to over 10 MB gets a `400` (`file_too_complex`). `.msg` (Outlook) is not yet supported. |

### Notes on DOCX → PDF

DOCX → PDF runs through a **complexity router** that picks one of two
engines per conversion. Routing is controlled by the
`FILEMORPH_OFFICE_ENGINE` environment variable; the default is `auto`.
The older unprefixed name `OFFICE_ENGINE` is still accepted; set only one
of the two (if both are set in the same place, `FILEMORPH_OFFICE_ENGINE`
wins).

#### Two engines

| Engine | Library | Image variant | Fidelity | Speed |
|---|---|---|---|---|
| **High-fidelity** | LibreOffice headless (`soffice --convert-to pdf`) | `filemorph:office` | Word-grade — preserves footnotes, headers / footers, multi-section layout, table-of-contents fields, multi-level numbered lists, OLE objects, equations | Slower (cold ~3–5 s, subsequent ~1–2 s) |
| **Pure-Python** | `mammoth` (DOCX → HTML) + `WeasyPrint` (HTML → PDF) | Either — runs everywhere | Best-effort — strips footnotes / headers / footers / OLE / images (their alt text stays), multi-level numbering flattens to nested lists, multi-section layout collapses to the document defaults | Fast (~0.5–1 s) |

A DOCX over 300 MB unpacked, packed in a way Word doesn't use, or with a
ZIP directory over 1 MB (tens of thousands of parts) gets a `400`
(`file_too_complex`) before either engine runs. So does a file that isn't a
ZIP or whose ZIP lists no Word main part — a renamed RTF or DOC, a Word file
protected with a password — with `docx_unreadable`, as does one whose ZIP
directory or `word/document.xml` is damaged; damage the pure-Python engine
meets later gets the same `400`, content nested deeper than it can follow
(from about 50 tables one inside the other) a `400` with
`file_too_complex`. On the pure-Python path, a document that makes HTML
over 10 MB (a few thousand pages of text) gets a `400` (`file_too_complex`)
before WeasyPrint renders it.

#### How routing works (`auto` mode)

1. The router opens the DOCX as an OPC ZIP and probes for the features
   `mammoth` would silently lose: `word/footnotes.xml`,
   `word/endnotes.xml`, any `word/header*.xml` / `word/footer*.xml`,
   anything under `word/embeddings/`, two-or-more `<w:sectPr>` in
   `word/document.xml`, `<m:oMath>` (equations), `<w:ilvl w:val="N">` for
   N≥1 (multi-level numbered lists).
2. If any complex feature is present **and** `soffice` (or `libreoffice`)
   is on PATH, the router invokes LibreOffice.
3. If complex features are present **but** `soffice` is missing (running
   the slim image), the router falls back to `mammoth + WeasyPrint` and
   surfaces an `X-FileMorph-Warnings` response header so the caller knows
   fidelity was reduced — e.g.
   `X-FileMorph-Warnings: engine=mammoth_fallback,reason=soffice_unavailable,simplified=footnotes,simplified=headers`
   (every token: [`api-reference.md`](api-reference.md#conversion-warnings)).
4. Simple DOCX with no complex features always takes the fast pure-Python
   path, regardless of which image is running.

To force a specific engine, set `FILEMORPH_OFFICE_ENGINE=libreoffice`
(fails loud if `soffice` is missing — recommended in the office image
when you never want the fallback) or `FILEMORPH_OFFICE_ENGINE=mammoth`
(always pure-Python; useful for A/B comparing the two engines on the
office image, or for self-hosters who explicitly accept the fidelity
ceiling for predictability).

#### Which image to pull

- **`ghcr.io/mrchenglen/filemorph:latest`** (slim, ~150 MB) — for
  self-hosters who don't run DOCX conversions or accept the
  pure-Python fidelity ceiling.
- **`ghcr.io/mrchenglen/filemorph:office`** (~430 MB) — adds
  LibreOffice + OFL Calibri/Arial/Times-metric fonts on top of the
  slim image. Recommended for Compliance Edition deployments, and for
  any deployment where Behörden / Kanzlei / Klinik Word documents flow
  through.

Both images are
[cosign-signed](release-signing.md). See
[`docs/self-hosting.md`](self-hosting.md) for the compose recipes.

#### Security

The pure-Python pipeline runs `WeasyPrint` with `_deny_url_fetcher`,
blocking any external resource load that a malformed DOCX might attempt;
the regression guards are
`tests/test_to_pdf_converters.py::test_no_fetch_slips_past_the_guard` (its
`docx` case) and `test_every_weasyprint_render_passes_the_deny_fetcher`.

The LibreOffice path runs `soffice --headless` with `--nolockcheck`,
`--norestore`, a per-conversion `UserInstallation` profile (so two
parallel conversions can't clobber each other's lockfiles), and a
60-second hard timeout. It runs as the same non-root `appuser` as the
rest of the container; the subprocess inherits the container's
`no-new-privileges` and dropped capability set from
`docker-compose.yml`.

### PDF structural operations

Four *morph* operations that reshape an existing PDF rather than convert
between formats — pure Python (pypdf / pikepdf); only inserting a Word file
needs LibreOffice.

| Operation | Endpoint | Input → Output | Notes |
|---|---|---|---|
| **Page extract** | `POST /api/v1/pdf/extract` | PDF → PDF | Keep a 1-based page selection, e.g. `pages=1-3,5`. Text, fonts and vector content are copied byte-for-byte. |
| **Split** | `POST /api/v1/pdf/split` | PDF → ZIP | One single-page PDF per page (`page_1.pdf`, …, zero-padded to the page count's width), bundled as a ZIP. |
| **Compress to target** | `POST /api/v1/pdf/compress` | PDF → PDF | Shrink to at most a `target_kb` budget by recompressing embedded raster images, scaling them down if needed. Page count, layout and every glyph are preserved. |
| **Insert pages** | `POST /api/v1/pdf/insert` | PDF + PDF / DOCX / image → PDF | Put a whole second file into the PDF — at the start, after page N (`after_page`) or at the end. An image becomes one page in its neighbour's size (a multi-page TIFF a page each); a `.docx` is converted with LibreOffice. The PDF keeps its bookmarks, links and form fields. |

**Web UI:** each operation also has a dedicated, bilingual (DE/EN) page —
`/pdf/split`, `/pdf/extract`, `/pdf/compress`, `/pdf/insert` — ungated, same
as the main Convert/Compress tool.

Note: the registry's internal `pdf → pdf` identity pair (the page-extract
engine) is deliberately omitted from the `/api/v1/formats` listing and the
formats page — it is plumbing, not a conversion a user picks.
`POST /api/v1/convert` still accepts it (whole-document pass-through, up to
10 000 pages).

**Honest limits**

- **Compress only shrinks image-heavy PDFs.** The lever is the embedded
  photos (RGB/grayscale image XObjects re-encoded as JPEG); text, fonts and
  vector paths are left intact. A text/vector-only PDF — or one whose images
  are all masks / palette / alpha-bearing — has nothing to grab, so it comes
  back valid and unchanged-in-content with `0` recompressible images, reported
  as *converged* only if it already fits (never a fake compression claim). Images
  carrying transparency (`/SMask`), stencil/image masks and indexed-palette
  images are deliberately skipped (JPEG can't carry them faithfully), and so
  are JPEG 2000 images and images over the image size limit
  (`FILEMORPH_IMAGE_MAX_MEGAPIXELS`): they stay as they are. A document whose
  images are too large in aggregate to decode safely is also left unchanged
  rather than risking the worker (a denial-of-service guard). The compression
  runs in its own process with memory, time and file size limits; a PDF too
  large or complex for them gets a `400` (`pdf_too_complex`): extract fewer pages with
  `/api/v1/pdf/extract` and compress them in parts.
- **Split is capped at 10 000 pages.** A larger document is rejected with a
  clean `400` before any work — splitting it would explode into too many
  output files. The single-page PDFs must fit your tier's output cap; the
  split stops with a `413` as soon as they pass it.
- **Extract** rejects an empty / reversed / out-of-range / non-numeric page
  selection with a `400`; a selection can resolve to at most 10 000 pages
  (a page selected twice counts once) and be at most 65 536 characters long.
- **Extract, split and PDF → PDF** run in their own process with memory, time
  and file size limits. A PDF too large or complex for them gets a `400` that
  names the next step: `pdf_too_complex` for extract (select fewer pages) and
  split (extract fewer pages, then split them), `file_too_complex` for PDF → PDF.
- **No password-protected PDFs.** FileMorph never asks for a password, so a
  PDF that needs one to open is rejected with a `400` and
  `X-FileMorph-Error-Code: pdf_encrypted` here and on PDF → TXT / PDF/A;
  remove the password first. A PDF encrypted with a certificate (or with a
  method the PDF libraries don't implement) is rejected the same way with
  `pdf_encryption_unsupported`.
- **Insert takes the whole file and counts from the first page.** `after_page`
  counts the PDF file's pages from 1, not its printed page numbers; printed
  numbers and a table of contents in the text stay as they are, and page
  labels (i, ii, 1, …) survive only when the pages are appended. Both files
  together may have at most 10 000 pages. A Word file is converted with
  LibreOffice only — the pure-Python engine drops images and layout — so a
  server without it answers a `.docx` with `word_not_converted`: save the
  document as a PDF in Word and insert that. A signature on the PDF becomes
  invalid, as with any change, and a PDF/A mark stays although the inserted
  pages need not meet it: convert the result to PDF/A again to be sure. The
  files are combined in their own process with memory, time and file size
  limits (`pdf_too_complex` past them).

---

## Spreadsheets & Data

| From | To | Notes |
|------|-----|-------|
| **XLSX** | CSV | Exports the active sheet (the first worksheet when a chart sheet is active). Only cell values — no formatting, formulas, charts or images. Text starting with `=`, `+`, `-`, `@`, a tab or a carriage return gets an apostrophe in front, so a spreadsheet program shows it as text instead of running it as a formula. Stops at your tier's output cap (`413`). |
| **CSV** | XLSX | All data imported into a single sheet. No type detection — all values are stored as text, those starting with `=` too (never as a formula). The file must be UTF-8 text. |
| **CSV** | JSON | Headers become keys. Result is a JSON array of objects. The file must be UTF-8 text. Stops at your tier's output cap (`413`). |
| **JSON** | CSV | Input must be a JSON array of objects with consistent keys. Nested values are flattened as strings. Text starting with `=`, `+`, `-`, `@`, a tab or a carriage return gets an apostrophe in front, as with XLSX → CSV. The file must be UTF-8 text. Stops at your tier's output cap (`413`). |

All four run in their own process with memory, time and file size limits; a
table too large or complex for them gets a `400` (`file_too_complex`): split it
into smaller files.

**A CSV in Excel**: Excel under regional settings with the semicolon as list
separator, the default in Germany and most regions that write decimals with a
comma, splits a CSV at semicolons, not commas, when it opens it by
double-click. The columns then come out wrong, and the apostrophe, which marks
the start of each comma-separated cell, no longer sits at the start of every
cell Excel makes, so formula text there can run as a formula. Open the file
through Data → From Text/CSV instead and check that the delimiter says Comma.

**Common use cases**:
- Export Excel data for Python/pandas analysis (XLSX → CSV)
- Import data from APIs into spreadsheets (JSON → CSV → XLSX)
- Share structured data between systems (CSV ↔ JSON)

---

## Audio

All audio conversions invoke **ffmpeg** directly — streaming with constant
memory, with a per-codec quality mapping (VBR for MP3/Vorbis, bitrate for
AAC/Opus).

An audio output keeps the source's music tags — title, artist and album
artist, album, track number, genre, and the year of its date — and nothing
else: other tags (such as the recording time, the device or comments),
embedded cover art and chapters are dropped. An AAC (ADTS) output carries
no tags, a WAV output no album artist. Surround (5.1) sound is mixed down to
stereo for MP3, Opus and WMA (whose encoders take it as stereo) and kept for
AAC, Vorbis, FLAC and WAV.

### Conversions

| Format | Description | Common use case |
|--------|-------------|-----------------|
| **MP3** | Lossy, universal | Most compatible. Share and stream. |
| **WAV** | Lossless, uncompressed | Studio quality, editing. Large files. |
| **FLAC** | Lossless, compressed | Archiving. Same quality as WAV, ~50% smaller. |
| **OGG** | Lossy, open standard | Streaming, games. |
| **M4A / AAC** | Lossy, Apple format | iPhone recordings, iTunes. |
| **WMA** | Lossy, Microsoft format | Old Windows Media files. |
| **Opus** | Lossy, modern | Best quality at low bitrates (voice, streaming). |

Any of the above can be converted to any other format.

**Common conversions**:
- M4A → MP3 (iPhone voice memos → universal)
- FLAC → MP3 (archive → streaming)
- WAV → MP3 (reduce file size after recording)

> **Requires**: ffmpeg installed on the system. A request's audio and video
> work is stopped after `MEDIA_SUBPROCESS_TIMEOUT_SECONDS` (default 85 s,
> shared by the files of a batch). ffmpeg reads an upload only with the
> demuxers for the audio and video formats listed on this page and the
> decoders for their common codecs, and only as a local file.

---

## Video

All video conversions invoke **ffmpeg** (via ffmpeg-python), with codecs
picked per target container: H.264 + AAC for MP4, MOV, MKV and FLV; VP9 +
Opus for WebM; MPEG-4 Part 2 + MP3 for AVI; WMV2 + WMA for WMV.

A video output — converted or compressed — carries no metadata from the
source: none of its tags (such as where, when and with which device a clip
was filmed) and none of its chapters, the same default as the metadata
strip for images. Portrait clips stay upright: their rotation is applied to
the frames. Surround (5.1) sound is kept where the container's audio codec
takes it (MP4, MOV, MKV, FLV — AAC) and mixed down to stereo otherwise
(WebM, WMV, AVI).

### Conversions

| Format | Description |
|--------|-------------|
| **MP4** | Universal, best compatibility. Recommended target. |
| **MOV** | Apple QuickTime. iPhone and macOS default. |
| **AVI** | Older Microsoft format. Wide software support. |
| **MKV** | Matroska. Open, supports multiple audio/subtitle tracks. |
| **WebM** | Browser-native video (Chrome, Firefox). Good for web embedding. |
| **FLV** | Flash Video. Legacy format. |
| **WMV** | Windows Media Video. Legacy Microsoft format. |

Any of the above can be converted to any other format. In the web UI a
conversion has no quality setting: the video is encoded at quality 85, the
API's default. Compress makes an MP4, MOV, AVI, MKV or WebM smaller
afterwards, by quality.

**Common conversions**:
- MOV → MP4 (iPhone video → universal)
- AVI / MKV → MP4 (compatibility for phones, tablets, TVs)
- MP4 → WebM (web embedding without Flash)

### Video → GIF

| From | To | Notes |
|------|----|-------|
| MP4 / MOV / AVI / MKV / WebM / FLV / WMV | GIF | Animated GIF of a short clip: up to 30 s, 10 frames per second, endless loop, no sound |

A GIF suits short clips — for a chat, a ticket or a README. The result fits
into 480 × 480 pixels (a 1920 × 1080 video becomes 480 × 270, a portrait clip
270 × 480; a smaller video keeps its size) and carries no metadata from the
video — no location, device or recording date. ffmpeg makes it in two passes:
the first picks one 256-colour palette for the whole clip, the second maps
every frame onto it with ordered dithering, so areas that don't change stay
identical from frame to frame and the file stays small. `quality` doesn't
apply: frame size and frame rate are fixed.

**Web UI:** the dedicated, bilingual (DE/EN) page is `/convert/video-to-gif` —
ungated, the same embedded Convert/Compress tool as the homepage, pre-set to
GIF.

These are answered with `400` and a `detail` that names the next step:

- a video longer than 30 seconds (`X-FileMorph-Error-Code: video_too_long`).
  It is refused, not cut short — shorten it first, or convert it to MP4 or
  WebM instead;
- a video of more than 4096 × 2160 pixels, or one that can't be turned into a
  GIF within 85 seconds (`video_too_complex`) — use a shorter clip or a lower
  resolution;
- a file without a video picture (`no_video_picture`).

A GIF over your tier's output cap is answered with `413`
(`output_cap_exceeded`); a shorter clip makes it smaller. The 85 seconds cover
all steps together — or `MEDIA_SUBPROCESS_TIMEOUT_SECONDS`, if that is lower —
and stay under the 100 seconds a CDN in front of the server may wait for an
answer.

Known limit: a video whose frame size changes partway through — a browser
screen recording of a window that was resized, for example — may come out
incomplete or fail. Save it again at one size first, then convert it.

### Video → audio

| From | To | Notes |
|------|----|-------|
| MP4 / MOV / AVI / MKV / WebM / FLV / WMV | MP3, M4A, WAV, FLAC, OGG, AAC, Opus, WMA | The sound of the video: its first audio track, without the picture |

Saves the sound of a video — a talk, a lecture, a voice note recorded as a
video — as an audio file, in any of the audio formats above. Only the first
audio track is kept (a video with one track per language gives its first);
the picture, further tracks, subtitles, chapters and cover art are left out,
and so is every tag of the video: where, when and with which device it was
filmed, and also a title or artist, which audio → audio keeps as music tags.
The codecs and the `quality` mapping are those of the audio conversions
above; surround (5.1) sound is mixed down to stereo for MP3, Opus and WMA and
kept for AAC, Vorbis, FLAC and WAV. A video whose picture or subtitles are in
a codec FileMorph doesn't read still gives its sound, as long as the sound is
in one it reads.

**Web UI:** the dedicated, bilingual (DE/EN) page is `/convert/video-to-mp3` —
ungated, the same embedded Convert/Compress tool as the homepage, pre-set to
MP3; the other audio formats are in its list. As for every conversion, the
web UI has no quality setting: the sound gets the API's default quality.

A video without sound is answered with `400`
(`X-FileMorph-Error-Code: no_audio_track`) and a `detail` that names the next
step. An audio file over your tier's output cap — a long video saved as WAV,
for example — is answered with `413` (`output_cap_exceeded`) and a tip: MP3
or M4A, a fraction of the size of WAV or FLAC, or for a compressed format a
shorter video.

### Compression

Video compression re-encodes the video and **keeps its container**: an MP4
stays MP4, an MKV stays MKV, a WebM stays WebM. The codecs are the ones a
conversion into that container uses — H.264 + AAC for MP4, MOV and MKV;
VP9 + Opus for WebM; MPEG-4 Part 2 + MP3 for AVI — but compression
re-encodes the audio at 128 kbit/s (a conversion uses 192 kbit/s). FLV and
WMV can be converted (above) but not compressed; the API answers `422`, and
in a batch that file fails.

`quality` (1–100, default 85) maps linearly onto each encoder's own scale —
H.264 **CRF** (Constant Rate Factor) 40 → 18, VP9 CRF 45 → 18, MPEG-4
qscale 31 → 2. A lower value means better quality and a larger file:

| Quality setting | H.264 CRF (MP4, MOV, MKV) | VP9 CRF (WebM) | MPEG-4 qscale (AVI) | Visual result (H.264) |
|-----------------|---------------------------|----------------|---------------------|-----------------------|
| 100 | 18 | 18 | 2 | Near-lossless |
| 85 (default) | 21 | 22 | 6 | High quality |
| 80 | 22 | 23 | 8 | High quality |
| 70 | 25 | 26 | 11 | Good quality, moderate size |
| 60 | 27 | 29 | 14 | Acceptable, noticeable on large screens |
| 40 | 31 | 34 | 20 | Low quality, small file (previews, thumbnails) |

> **Requires**: ffmpeg installed on the system. A request's audio and video
> work — conversion or compression — is stopped after
> `MEDIA_SUBPROCESS_TIMEOUT_SECONDS` (default 85 s, shared by the files of a
> batch), and the file gets a `400` whose message names the next step; raise
> the value if you process long or HD footage and no CDN or proxy in front of
> FileMorph stops waiting sooner. A video larger than 4K (4096 × 2160 pixels
> per frame) gets a `400` too. ffmpeg reads an upload only with the demuxers
> for the audio and video formats listed on this page and the decoders for
> their common codecs, and only as a local file.

---

## Format not listed?

If you need a format that FileMorph does not yet support, you can:
1. [Open an issue](https://github.com/MrChengLen/FileMorph/issues) on GitHub
2. Add the converter yourself — see [Development Guide](development.md)
