### Fixed — PDF → PDF/A keeps the pages and images Ghostscript leaves out

Ghostscript goes on after most errors in a PDF and reports success, even with
pages or images missing from its result. The PDF/A then lacked them without a
word to the user.

- When Ghostscript reports a missing page or image, or its result has fewer
  pages than the PDF or can't be read, the conversion now takes the
  markup-only path, which works on the original PDF. That happens with some
  damaged PDFs and, at Ghostscript's memory limit, with very large JPEG 2000
  images (14,000 x 14,000 pixels in colour, for one). As always on that path,
  the PDF/A can fail veraPDF, e.g. when the PDF has unembedded fonts.
- Ghostscript's result is still used when it has more pages than the PDF
  shows, as for most PDF portfolios, where it renders the embedded PDFs. A
  portfolio with more pages than its embedded PDFs have together now keeps its
  own.
- A PDF without pages, or one too damaged to read, now gets a `400` with
  `invalid_pdf` instead of a blank or empty PDF/A or a `500`. That includes a
  PDF only Ghostscript can open, when it reports content missing from its
  result.
- The log line `ghostscript left content out (<reason>)` names Ghostscript's
  message, or `pages` when its result has fewer pages than the PDF or can't be
  read, and says if the original can't be used either.
- In a damaged PDF, content can still go missing unnoticed: what Ghostscript
  leaves out of a page without one of these messages, such as a single damaged
  element, or, on the markup-only path, a page, its content or an image that
  can't be read.
