### Security — Document conversions: tighter limits, clear refusals for damaged Word files

- The HTML that WeasyPrint renders in the app process (HTML → PDF, EML → PDF,
  Markdown → PDF, DOCX → PDF through mammoth) is capped at 10 MB, a few
  thousand pages of text: past it the file gets a `400` (`file_too_complex`)
  before WeasyPrint renders it. The cap used to be the upload or output cap,
  up to 500 MB. Mammoth no longer inlines a document's images into that
  HTML; the PDF looks as before (only their alt text shows).
- Markdown → HTML, the mammoth step and DOCX → TXT write their output in the
  child process only up to the cap, instead of writing all of it first.
- A Word file whose ZIP directory is over 1 MB (tens of thousands of parts)
  is refused before that directory is read, one with an encrypted part
  before anything is unpacked (`400`, `file_too_complex`).
- DOCX → PDF and DOCX → TXT refuse a file that isn't a ZIP or whose ZIP
  lists no Word main part (a renamed RTF or DOC, a Word file protected with a
  password) with a `400` and the new code `docx_unreadable`; LibreOffice no
  longer gets a renamed file of another format. A damaged `.docx` that can't
  be read gets the same `400` instead of a `500`; one nested too deeply for
  mammoth, or whose parts link in too long a chain for python-docx, gets a
  `400` with `file_too_complex`.
- The API's answer to a document conversion (from DOCX, TXT, PDF, Markdown,
  HTML or EML) past the output cap now suggests splitting the document
  instead of image and audio formats.
