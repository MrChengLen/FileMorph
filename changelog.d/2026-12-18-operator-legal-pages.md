### Changed — each instance brings its own imprint, privacy policy and terms of use

FileMorph no longer ships filemorph.io's imprint, privacy policy and terms of
use. They named filemorph.io's operator, and a self-hosted instance served
them as if they were its own. The pages now show the texts of whoever runs
the instance: a new setting, `OPERATOR_PAGES_DIR`, names a folder with one
HTML file per page and language. Without it `/impressum`, `/privacy` and
`/terms` answer 404, and the footer, the sign-up, contact and cancellation
forms, the cookie notice and the note under each upload button no longer
link to them. filemorph.io keeps its texts, unchanged, in its own
deployment. `docs/self-hosting.md` ("Add your legal pages") describes the
format.
