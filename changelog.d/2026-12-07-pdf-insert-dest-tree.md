### Fixed — Inserting pages keeps a LaTeX PDF's links working with pypdf 7.2 and later

pdfTeX keeps a PDF's link targets in a tree once there are more than six of
them, so most LaTeX PDFs with links have one. From 7.2, pypdf folds that tree
into a single list when it merges in the file to insert, and
`POST /api/v1/pdf/insert` then removed that list: every internal link of the
PDF led nowhere. The list is now removed only where pypdf leaves the tree as
it was (before 7.2). With pypdf 7.2 and later, the inserted file's named links
keep working as well. Only installs that took pypdf 7.2 or later through
`requirements.txt` were affected; the Docker image, built from
`requirements.lock`, was not.
