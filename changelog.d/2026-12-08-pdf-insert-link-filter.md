### Fixed — Inserting pages drops more jumps that would lead into the PDF

`POST /api/v1/pdf/insert` drops a link on an inserted page that would lead
into the PDF, such as one to a destination name the PDF uses as well. It now
also catches buttons and other annotations, links whose type is stored as a
reference, jumps chained after a web link, jumps a page makes as it opens or
closes, names that viewers look up in places pypdf does not read, and names
that aren't plain ASCII text, which viewers may read differently. A PDF whose
destination list isn't the dictionary or list it must be no longer stops the
insertion.
