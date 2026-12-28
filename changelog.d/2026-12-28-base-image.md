### Security — Docker image: Debian and Python updates through a newer base image

The image now builds on `python:3.14-slim-trixie` of 2026-12-19 (until now: the
build of 2026-10-21). `apt` does not update what the base image already holds,
so these fixes come only with a newer base. If you use the published Docker
image, pull it again and recreate the container; if you build it yourself, as
`docker-compose.yml` does, update your checkout, run `docker compose build` and
then `docker compose up -d`:

- **Python 3.14.11** (from 3.14.8), whose bundled libexpat 2.11.0 (from 2.8.5)
  fixes CVE-2026-115506 (high) and others.
- **OpenSSL 3.5.10** (from 3.5.7, DSA-6682-1): 13 CVEs, all rated low by
  OpenSSL. GitHub lists eight of them as high and one, CVE-2026-107494, as
  critical; the critical one is in QUIC, which FileMorph does not use.
- **glibc** (DSA-6693-1), **zlib** (DSA-6613-1), **Zstandard** (DSA-6657-1),
  **shadow** (DSA-6661-1, DSA-6714-1) and **apt** (DSA-6607-1).

Dependabot had stopped proposing new builds for two reasons: a pull request
closed unmerged (#118) blocked the old tag, `python:3.14-slim`, and its weekly
run mostly fell into the three days it waits after a tag was last pushed. The
new tag lifts the first; for the second, it now checks the base image every
weekday. The tag also names the Debian release, so moving to the next one is a
change of its own instead of a new digest. `scripts/check_python_version.py`,
which CI runs, requires such a tag and the same image in every stage of the
Dockerfile.

Debian 13 now has libheif 1.23.7 (DSA-6706-1), so where there is no
`pillow-heif` wheel, pip can build it against Debian's package. That needs
`pkg-config`, which the image's builder stage now installs. Images for amd64
and arm64 use the wheel and don't change here.
