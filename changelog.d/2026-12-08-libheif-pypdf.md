### Security — FastAPI 0.165.2, libheif 1.23.7 through pillow-heif 1.9.0, pypdf 7.3.1

- FastAPI 0.165.2 (from 0.162.7) fixes GHSA-f56c-v883-vx8r, rated high, a
  denial of service through the processing of request parameters. It
  affects FastAPI from 0.123.2 up to 0.163.2, which fixes it, and in
  FileMorph the form and upload endpoints. FastAPI published it on
  2026-11-17 in its own repository; as of 2026-12-08 pip-audit does not
  list it. Every deployment should update.
- pillow-heif 1.9.0 bundles libheif 1.23.7 (was 1.23.6), a security release
  that fixes 14 advisories rated high. Seven concern files FileMorph opens: a
  use-after-free that affects only libheif 1.23.6, the version pillow-heif
  1.8.1 bundled (GHSA-35mc-3887-rr37), and six denial-of-service advisories
  (GHSA-rcqc-842v-m26h, GHSA-74mj-m37q-h3q9, GHSA-hhg3-fxg7-3gxw,
  GHSA-2g6j-vhr6-6wrj, GHSA-48p4-gj45-w9v6, GHSA-7qm8-hj35-269r). The other
  fixes are in decoders the pillow-heif wheels leave out (AV1, H.264), in
  image sequences, which pillow-heif does not decode, in encoding, which
  FileMorph does not do with HEIC, or in libheif's own tools and its
  gdk-pixbuf loader. The wheels bring no new decoder. Every deployment with
  pillow-heif installed should update. Images built from the Dockerfile for
  amd64 or arm64 install the wheel, which bundles libheif 1.23.7. Where pip
  has to build pillow-heif from source (no wheel for the platform), it now
  needs libheif 1.23.7: as of 2026-12-08, Debian 13 has 1.23.6 (DSA-6583-1,
  2026-10-24), and the Debian security tracker lists these advisories as open
  there, while testing and unstable have 1.23.7. Until Debian 13 brings it,
  build libheif from source (see the HEIC note in `docs/formats.md`).
- pypdf 7.3.1 (from 7.1.0) fixes three medium denial-of-service advisories
  pypdf published on 2026-12-08. Two concern files FileMorph opens: named
  destinations (GHSA-qhwx-25gm-r8w7), which the page tools read, and
  `/ToUnicode` CMaps (GHSA-q6rc-4jr6-xr5p), which PDF → TXT reads. The third
  needs a PDF merged or appended with its outline (GHSA-cqgj-xrgp-fjxw), and
  FileMorph merges PDFs without their outlines. Coming from 7.1.0, it also
  brings the fixes for eight more medium advisories of that kind, published on
  2026-11-18 and 2026-11-26: cross-reference streams (GHSA-5chg-c4f3-fw2p,
  GHSA-p3v2-r3fx-qpm6), `ASCIIHexDecode` (GHSA-cqpq-3wwr-f5p2), inline images
  (GHSA-7f8r-xhw3-553h), page labels (GHSA-j9r2-rv26-5qv2), embedded files
  (GHSA-8228-3pmm-p2wh), CMaps (GHSA-vxwm-8m4v-3m2w) and `/Indexed` colour
  spaces (GHSA-q8xc-gmv4-62h9). pypdf publishes its advisories in its own
  repository, and as of 2026-12-08 pip-audit lists none of the eleven.
  PDF → TXT can now give different, more correct text for some fonts: pypdf
  7.3.1 looks up each character code in the font's `/ToUnicode` map instead of
  text it had already decoded (pypdf pull request 4602). The new limits also
  refuse a few unusual but valid PDFs, which FileMorph then reports as
  unreadable: in PDF → TXT, a font whose `/ToUnicode` map lists tens of
  thousands of codes one by one, and in the page tools, a PDF with about
  100,000 named destinations or more.
