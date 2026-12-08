### Fixed — The tool pages word every refusal in the page's language

On a German page, the converter, the compressor, the PDF tools and the
redaction page still showed several refusals in the server's English: a text
file that isn't UTF-8, an image that can't be read, a damaged TIFF page, an
audio or video file FileMorph can't take, a file too large for redaction,
every reason in the list under a partly failed batch, and "Network error:
Failed to fetch" after a lost connection. The pages now show their own text
for each refusal, from the server's code and the numbers in its answer, and
never the server's English detail.

- Every refusal the server words for the user carries a code of its own in
  `X-FileMorph-Error-Code`, so a client can word it too. New codes:
  `file_too_complex`, `image_unreadable`, `json_not_table`,
  `media_out_of_time`, `media_too_complex`, `media_too_long`,
  `media_unsupported`, `no_video_picture`, `target_size_unsupported`,
  `text_not_utf8`, `tiff_damaged`, `video_too_large` and `workbook_empty`.
  `/convert` now also sends `invalid_pdf`, `pdf_too_many_pages` and
  `unsupported_format`, and `/compress` `unsupported_format`. These problems
  were `invalid_input` before, or had no code; a client that branches on
  `invalid_input` should check the new codes.
- `input_too_large`, `media_too_long` and `media_out_of_time` carry the
  number their text names in the JSON body as well (`max_size_mb`,
  `seconds`), as `request_too_large` already did; other refusals name their
  numbers only in `detail`. A size refusal now names the limit on every tool
  page.
- The batch routes give each failed file its code and numbers as
  `error_code` and `error_values` in `manifest.json` and the `422` body, and
  list them in the new header `X-FileMorph-Batch-Failure-Codes`, which comes
  first in the shared 4 KB; `X-FileMorph-Batch-Failures` keeps its form but is
  cut sooner in a very long batch.
- A new API key made on the dashboard is named in the page's language ("Mein
  API-Schlüssel" on German pages).
