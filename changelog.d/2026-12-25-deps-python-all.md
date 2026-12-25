### Security — dependency batch: qpdf 12.4.4, Starlette 1.11.2, pypdf 7.4.2, python-multipart 0.0.37

Dependabot's weekly `python-all` group (#395) lands in one pull request, with
`requirements.lock` recompiled. Four of the new versions fix published
advisories, most of them about crafted PDFs and form data that crash a server
or keep it busy. If you host FileMorph yourself, update soon:

- **pikepdf 10.19.0** (from 10.18.4) bundles qpdf 12.4.4 instead of 12.4.2.
  That fixes the twelve advisories published for qpdf from 2026-12-05 to
  2026-12-20, among them GHSA-8gqx-h23j-2xx8, GHSA-3v42-h8mj-8q3h and
  GHSA-qm2v-vcc2-w352 (all high). The critical one, GHSA-m6gh-7c39-8qc3, needs
  qpdf's recovery of damaged files switched off; FileMorph leaves it on. The
  update also fixes pikepdf's own GHSA-49mv-rr6v-2684, in a function FileMorph
  does not use.
- **pypdf 7.4.2** (from 7.3.1) fixes three about large memory use:
  GHSA-897p-rv66-3vvf, GHSA-rvrg-hgq3-7xhv and GHSA-rv89-cpj4-746j. PDF to TXT
  now also reads text in LZW streams with a predictor, which came out empty or
  garbled before.
- **python-multipart 0.0.37** (from 0.0.34) fixes GHSA-qj86-fwff-p8c8 (crafted
  form data that is slow to read), GHSA-2mhv-3mch-9wvq and
  GHSA-v2qr-c7qm-5hwr (Windows only, in an option FileMorph does not use).
- **Starlette 1.11.2** (from 1.10.0) fixes GHSA-g2cf-gvmv-xqv6 (high: a request
  picks a slow text codec for its form data), GHSA-r9ph-x68w-rx5r,
  GHSA-c375-xmjr-3hg8 and GHSA-x93w-7jmp-whwp (Windows only). FileMorph already
  refused form data in any encoding but UTF-8.

`requirements.txt` asks for at least these versions of pikepdf, pypdf and
Starlette, so an installation without the lockfile gets the fixes too. For
python-multipart its floor is 0.0.36, which has all three. pikepdf 10.19.0 was
published on 2026-12-23, inside the three-day cooldown in
`.github/dependabot.yml`; it is the first release with qpdf 12.4.4.

The image also ships FastAPI 0.168.4 (from 0.168.1), uvicorn 0.58.0 (from
0.56.0), prometheus-client 0.27.0 (from 0.26.0) and OpenTelemetry API 1.46.2
(from 1.46.1); nothing changes for users. Development tools: ruff 0.17.8 and
uv 0.14.0 (`requirements-uv.lock` regenerated).
