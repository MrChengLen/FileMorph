### Changed — admin cockpit: shared building blocks, a real edit dialog, a user table that scrolls in its own box

The admin cockpit (`/cockpit`) now uses the same building blocks as the rest
of the site:

- The head is the shared page head: "← Back to FileMorph" sits above the
  heading as a 14 px link (it was 12 px at the far right), the heading grows
  with the screen like on the other pages (26 to 36 px; it was 24 px), and the
  line with the admin address is 14 px instead of 12 px and wraps instead of
  widening the page on a phone.
- "Overview" sits in a card like the other sections, with two tiles per row
  on a phone, three from 640 px and five from 1024 px (it jumped from two to
  five at 768 px). The numbers are 24 px on a phone and 30 px from 640 px
  (30 px everywhere before), and a label keeps its number and unit on one
  line ("24 h"). Section headings are 16 px instead of 14 px, and
  "Overview" is no longer in small grey capitals.
- Both "7 d / 30 d / 90 d" switches are the shared switch: 44 px high on a
  phone, 14 px text instead of 12 px, and screen readers hear which range is
  selected (the signups switch did not say).
- Anonymous analytics: "Tracking disabled" and the load error are the shared
  message boxes at 14 px instead of 12 px; "last 7 d" under each card is
  12 px instead of 10 px. The loading placeholders are as high as the cards
  that replace them, so the section no longer jumps when the numbers arrive,
  and when the analytics are switched off or fail to load, no blank strip
  is left under the message.
- Users: the search field and the three filters have visible labels (they
  had only their placeholder or first option) and are the shared form
  fields. The table keeps its columns and scrolls sideways inside its card on
  a narrow screen, now also with the keyboard. Head, rows and pager line up
  on the card's insets (16 px on a phone, 24 px from 640 px; the cells were
  24 px everywhere). "Edit", "Deactivate", "← Prev" and "Next →" are the
  small buttons (38 px high instead of 26 and 34 px) with the shared
  disabled look; the "Showing …" line is 14 px instead of 12 px and "(you)"
  12 px instead of 10 px.
- "Edit user" is a real dialog: the page behind it is out of reach, Esc
  closes it, and the focus moves into it and back to "Edit" afterwards. On a
  short screen or at 200 % zoom it scrolls, so "Save" stays in reach (the old
  overlay could not scroll). Its field labels are 14 px instead of 12 px
  capitals, and an error shows in the shared error box. "Save" is greyed out
  while it saves, and an answer that arrives after the dialog was closed or
  opened for another user no longer acts on it.
- "Admin access required" is the shared card (no longer framed in red) with
  the shared button.

Texts are unchanged; the filters show the column names as their labels.
Under the hood: a `select` component (the dropdown sibling of `text_input`),
`card(padded='none')` for content that runs to the card's edge,
`tests/test_layout_standards.py` now covers every template and script, and
`tests/test_cockpit_layout.py` keeps the cockpit on the components.
