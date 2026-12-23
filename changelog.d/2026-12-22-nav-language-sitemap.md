### Changed — Navigation bar stays on screen, a flag list picks the language, the sitemap is split in three

- The navigation bar scrolled away with the page, so reaching it again meant
  scrolling all the way up. It now stays at the top with its own background.
  An in-page link such as "Self-host" lands below it, and on phones and
  tablets the menu opens inside the bar, scrolls on its own when it is taller
  than the screen and closes when one of its links is followed or the
  keyboard focus leaves the bar. Nothing lies over the open menu, not even
  the cookie notice.
- The "DE | EN" text links are replaced by a button with a round flag that
  opens a short list naming each language in its own words (Deutsch,
  English). It sits in the bar at every width; on phones it used to be hidden
  in the menu. The flags are drawn as SVG, since Windows shows no flag emoji.
  Escape, a tap outside the list or moving the focus on closes it.
- `/sitemap.xml` is now a sitemap index of `/sitemap-pages.xml`,
  `/sitemap-tools.xml` and `/sitemap-conversions.xml`, so a search console
  reports each group of pages on its own. Every URL keeps its `hreflang`
  alternates and its priority, and `robots.txt` still names `/sitemap.xml`.
  None of the sitemaps counts as a page view, and
  `scripts/audit_seo_basics.py` follows the index.
