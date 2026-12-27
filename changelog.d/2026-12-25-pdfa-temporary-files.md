### Security — PDF → PDF/A limits the disk space of Ghostscript's temporary files

Ghostscript unpacks the PDFs in a PDF portfolio into its temp folder. Each file
there had a size limit, all of them together had none, so the disk space a
conversion could take had no upper bound.

- On Linux Ghostscript's temporary files are now capped at 2 GiB together and
  at 10,000 files per conversion, however many PDFs a portfolio holds, itself
  or in portfolios inside it. Ghostscript is stopped past either cap. A
  portfolio of scans the size of the largest upload (500 MB) took 1.5 GiB, so
  usual portfolios convert as before.
- A portfolio that Ghostscript fails on, at the new caps or for any other
  reason, gets a `400` with `file_too_complex` that says to save the files in
  it separately and convert them one by one. Until now the answer was a PDF/A
  with the portfolio's cover alone. Any other PDF still takes the markup-only
  path.
- `docs/self-hosting.md` now says how much disk space running conversions can
  need.
