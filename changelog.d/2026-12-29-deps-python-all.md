### Changed — dependency batch: Markdown 3.11.5, reportlab 5.2.0, FastAPI 0.168.5 and smaller updates

Dependabot's weekly `python-all` group (#413) lands in one pull request, with
`requirements.lock` recompiled. What the image ships now:

- **Markdown 3.11.5** (from 3.11.4) fixes a regression of 3.11.4, in the image
  since 2026-12-09: the time to convert a Markdown file grew with the square
  of the number of its links and images.
- **FastAPI 0.168.5** (from 0.168.4) finds the route for a request faster.
- **reportlab 5.2.0** (from 5.1.3), which FileMorph uses for TXT to PDF, limits
  the resources its expression evaluator can use. FileMorph does not use that
  part.
- **aiosmtplib 5.1.5** (from 5.1.3) fixes GHSA-p4vr-36jw-r774 (low) and two
  more security bugs. None of them affects the mails FileMorph sends: it
  passes no ESMTP options, always names the mail server, and sets its
  headers as plain strings. A refused login and a failed STARTTLS now show
  up as such in the log.
- **python-dotenv 1.2.5** (from 1.2.4) fixes GHSA-3f4c-pq79-c39p (high) in its
  `dotenv list` command, which FileMorph does not use.

The floor for python-multipart rises to 0.0.37, the version the image already
ships. FastAPI 0.169 and 0.170 came out on 2026-12-27 and 2026-12-28, inside
the three-day cooldown in `.github/dependabot.yml`. The lockfile leaves them
out; a later batch brings them.
