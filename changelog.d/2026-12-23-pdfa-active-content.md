### Security — PDF → PDF/A removes active content from more places

The conversion removes the active content PDF/A-2 forbids (JavaScript, actions
that open programs, attached files and the like). Some of it could stay in
places Chrome's or Firefox's viewer still reads, and now goes too:

- When Ghostscript rendered the PDF: an action set to run when the PDF is
  opened, and a bookmark's additional actions (`/AA`).
- When Ghostscript failed or was not installed, in PDFs that put it where the
  PDF specification doesn't: active content in a stream in place of a
  dictionary, in a page's or the catalog's `/A` or what their `/Parent` leads
  to, in the `/Dest` of a link, form field or bookmark, in a bookmark's `/AA`,
  under a damaged name, or on a page the document doesn't list.
