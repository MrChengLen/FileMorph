### Security — Word, text and Markdown conversions get limits; formula text starting a CSV cell stays text

- A Word file whose parts add up to more than 300 MB unpacked is refused
  before anything unpacks it (`400`, `file_too_complex`; inserted into a PDF:
  `word_not_converted`), and so is one with a part packed in a way Word
  doesn't use. A file of a megabyte could unpack to gigabytes.
- DOCX → TXT, TXT → PDF, the Markdown step of Markdown → HTML and → PDF and
  the mammoth step of DOCX → PDF run in a child process with the limits of
  the table conversions. A file past them gets a `400` with
  `file_too_complex` instead of holding the server: for some input
  python-markdown needs time that grows with the square of the text, over
  ten seconds for 40 KB. The HTML of the Markdown and mammoth steps comes
  back only up to the output cap (`413`, `output_cap_exceeded`). WeasyPrint
  still renders Markdown, DOCX, HTML and EML → PDF in the app process.
- XLSX → CSV and JSON → CSV put an apostrophe in front of text starting
  with `=`, `+`, `-`, `@`, a tab or a carriage return, so a spreadsheet
  program that opens the CSV shows it as text instead of running it as a
  formula. CSV → XLSX stores text starting with `=` as text instead of a
  formula.
- The DOCX → PDF router reads `word/document.xml` a megabyte at a time
  instead of whole, and its scan of it takes time in step with its size.
