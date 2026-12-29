### Changed — CI: a slow package download is retried on another mirror after a minute

The test run downloads ffmpeg, Ghostscript and the PDF libraries from an
Ubuntu mirror. In 22 of the 315 runs from 2026-09-28 to 2026-12-28 that took
minutes instead of seconds, and four runs were cancelled at the 30-minute
limit. A download attempt now gets a minute; then the step connects again, to
another mirror, and keeps what it already has. The weekly run against the
newest releases does the same.
