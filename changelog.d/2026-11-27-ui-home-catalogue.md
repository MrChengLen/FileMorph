### Changed — homepage, /tools and /formats: readable text, one section look, bigger format chips

The homepage and the two catalogue pages now read like the tool and text
pages:

- Homepage: below the converter, the reading sections (self-hosting, the
  free offer or the plans where the commercial pages are on, for developers,
  the comparison, the questions) have no boxes any more but a line above
  each, like on the tool pages. Their text is 16 px and their lists, tiles
  and table 14 px — most of it was 12 px. All their headings look the same
  (the offer and developer headings were small grey capitals), and the
  "Self-hosting guide" is the shared button.
- Questions and answers on the homepage, the tool pages and the redaction
  page now follow /pricing: 24 px between the questions instead of 16 px,
  each answer right under its question.
- /tools and /formats: the same page header as the text pages (back link,
  a heading that grows with the screen), a 16 px introduction in a readable
  column, sections 48 px apart under a 24 px heading.
- /tools: the cards sit in two columns from 640 px instead of 768 px; the
  "Runs via our server" label is a pill.
- /formats: the format chips are 32 px high instead of 26 px at 14 px
  instead of 12 px text, with more room between them; the button and the
  link shown when nothing matches the search are 24 px targets, as are
  "All tools →" and "All formats →" on the homepage.
- Links in running text are underlined (they were told apart by colour
  alone).

Texts, headings and links are unchanged. Under the hood: `section(id=…)`;
`tests/test_layout_standards.py` covers the three pages, the format search
partial and `format-filter.js`.
