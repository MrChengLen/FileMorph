### Security — PDF → PDF/A parses the PDF only in child processes, and Ghostscript runs with limits

PDF → PDF/A opened and wrote the PDF with pikepdf in the app process, and
Ghostscript's re-render had a time limit but no memory or file size limit. A
PDF built to be expensive could hold the app process's memory and time.

- pikepdf now opens the PDF only in two child processes with time, memory and
  file size limits, like the other PDF tools: one checks that it opens before
  Ghostscript runs (stopped after 10 seconds), one writes the PDF/A markers
  after it (stopped after 20 seconds), both capped on Linux at 3 GiB of
  address space and 1 GiB per file written. With Ghostscript's 60 seconds a
  conversion takes at most 90 seconds. A PDF past these limits gets a `400`
  with `file_too_complex`, the answer the other isolated conversions give.
  PDFs as large as the largest upload (500 MB, 10,000 pages), whole or cut
  off like an interrupted download, took at most 1.5 seconds to check and
  9 seconds to mark. A file that is no PDF gets `invalid_pdf` as before, now
  before the check, so a large one cannot run into the check's time limit.
- On Linux Ghostscript starts as ffmpeg does: capped at 2 GiB of address
  space, 1 GiB per file written and slightly more CPU time than its time
  limit, without a core dump, and stopped when the app process ends. When
  it stops at one of these limits, the conversion takes the markup-only
  path, as on any other failure.
- The log line for that path now says how Ghostscript ended (its exit
  status, the signal that stopped it or the time limit) and no longer names
  the temporary files. At the memory limit an allocation fails, which
  Ghostscript handles like any other error: it stops with an exit status, or
  it gets past it, as on a page it fails to draw, and the PDF/A may then lack
  that content. Ghostscript reads no stdin, and what it writes, which a
  damaged PDF can fill with megabytes of warnings, is discarded instead of
  kept in memory; only a debugging instance (`APP_DEBUG`) still reads its
  error messages.
- All other answers stay the same, including `invalid_pdf`, `pdf_encrypted`,
  the `400` for a PDF with an extreme number of annotations, form fields and
  bookmarks and the `413` at the output cap. Two exceptions: an encrypted
  PDF with other bytes before its `%PDF-` header now gets `invalid_pdf`, as
  the same file unencrypted always did, instead of `pdf_encrypted`; and a
  PDF/A that would come out larger than 1 GiB, past every output cap, now
  gets the `400` with `file_too_complex` instead of the `413`.
