### Security — the docs say what the CSV formula guard leaves out

XLSX → CSV and JSON → CSV put the apostrophe in front of formula text at the
start of each cell, as the file's commas separate the cells. Text inside a
cell stays as it is, so a list or a smiley in a cell is not changed; a test
pins that.

`docs/security-overview.md` now says so, among its known limitations too:
Excel under regional settings with the semicolon as list separator, the
default in Germany and most regions that write decimals with a comma, splits
a CSV at semicolons when it opens it by double-click and then reads cells the
guard does not cover, so formula text at their start can run as a formula.
`docs/formats.md` recommends opening such a file through Data → From Text/CSV
with Comma as the delimiter.
