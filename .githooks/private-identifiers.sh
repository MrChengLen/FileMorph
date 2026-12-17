# FileMorph scope guard: the private-identifier check, sourced by pre-commit
# and pre-push (one copy, so the two cannot drift).
#
# Private identifiers (a personal e-mail address, say) must never appear in a
# tracked file, this one included, or the public repo would publish them. They
# live in a local list inside the git directory, so the list is never
# committed and every worktree of the clone shares it:
#   "$(git rev-parse --git-common-dir)/info/scope-guard-private-patterns"
# The scope-guard workflow cannot see the list (a pull-request job holds no
# secret), so this check runs locally only.
#
# The list: one extended regex per line, saved as UTF-8. An e-mail address
# works as it is, but a '+' in it must be written '\+' or '[+]'; other values
# may need regex characters escaped. Matching is unanchored and byte-wise, so
# case is ignored for ASCII letters only. '#' starts a comment at the start of
# a line or after a space. Every scanned line is matched as it is and once
# more without backslashes and square brackets, so escaped spellings such as
# jane\.doe or jane[.]doe count too. Encoded text (%40, &#64;, base64) is not
# decoded, and compressed content (office files, compressed PDF streams) stays
# unreadable to the scan. No list: only this check is skipped, with a notice.
# An unusable list (unreadable, not UTF-8 text, an invalid regex, or an entry
# that matches an empty or one-letter line, ends in an unescaped backslash or
# holds a '+' after anything but '[', ']', ')', '.' or a backslash) blocks
# instead of passing silently, and so do a step of the check that fails and a
# pushed ref to a tree or blob, which the check cannot read.

# A trace (sh -x, or xtrace from the environment) prints every command with its
# values, the list's entries among them: it stays off from here on.
set +x

# git replace works locally only: a push sends the original objects, so the
# hook reads those.
GIT_NO_REPLACE_OBJECTS=1
export GIT_NO_REPLACE_OBJECTS

# A step that fails (git, tr, sed, grep) would leave the scan partial or empty
# input, which passes. So the steps write to files, not pipes (a pipe hides a
# failing step), and each failure blocks.
_private_failed() {
  echo "BLOCK: the private-identifier check could not run: one of its steps failed (see above)." >&2
  exit 1
}

PRIVATE_LIST="$(git rev-parse --git-common-dir)/info/scope-guard-private-patterns"
PRIVATE_PATTERNS=''
# Set below if there is a list. A hook that sets its own exit trap removes
# this directory too.
PRIVATE_TMP=''
if [ -e "$PRIVATE_LIST" ]; then
  if [ ! -f "$PRIVATE_LIST" ] || [ ! -r "$PRIVATE_LIST" ]; then
    echo "BLOCK: $PRIVATE_LIST cannot be read." >&2
    exit 1
  fi
  # NUL bytes (UTF-16) or invalid UTF-8 (a Windows code page) would make
  # entries that never match.
  if ! LC_ALL=C tr -d '\000' < "$PRIVATE_LIST" | cmp -s - "$PRIVATE_LIST" ||
    { command -v iconv > /dev/null 2>&1 && ! iconv -f UTF-8 -t UTF-8 "$PRIVATE_LIST" > /dev/null 2>&1; }; then
    echo "BLOCK: $PRIVATE_LIST is not UTF-8 text. Save it as UTF-8." >&2
    exit 1
  fi
  PRIVATE_TMP=$(mktemp -d) || _private_failed
  trap 'rm -rf "$PRIVATE_TMP"' EXIT
  trap 'exit 1' HUP INT TERM
  BOM=$(printf '\357\273\277')
  # Old Mac line endings (CR only) would make the whole list one line, and
  # without a final newline the check below would skip the last entry.
  { LC_ALL=C tr '\r' '\n' < "$PRIVATE_LIST" && echo; } > "$PRIVATE_TMP/list" || _private_failed
  sed -e "1s/^$BOM//" -e 's/[[:space:]]#.*$//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/^#/d' -e '/^$/d' "$PRIVATE_TMP/list" > "$PRIVATE_TMP/entries" || _private_failed
  PRIVATE_PATTERNS=$(paste -sd '|' "$PRIVATE_TMP/entries") || _private_failed
fi
if [ -z "$PRIVATE_PATTERNS" ]; then
  echo "NOTICE: no private-identifier list (or an empty one) at $PRIVATE_LIST - that one check is skipped, all other checks run." >&2
else
  # Each entry on its own, as one ending in a backslash would swallow the '|'
  # that joins it to the next. A bare '+' is a quantifier: jane+news@... would
  # never match the address it spells. grep runs exactly as in the scan below,
  # so a grep that cannot run the scan fails here (and one that cannot run the
  # entries joined fails the scan itself, which blocks).
  if ! (
    while IFS= read -r entry; do
      RC=0
      printf '%s\n' "$entry" | LC_ALL=C grep -Eq '(^|[^][\).])[+]' || RC=$?
      [ "$RC" = 1 ] || exit 1
      RC=0
      printf '\n+x\n+++ b/x\n' | LC_ALL=C grep -aEiq -e "$entry" 2>/dev/null || RC=$?
      [ "$RC" = 1 ] || exit 1
    done < "$PRIVATE_TMP/entries"
  ); then
    echo "BLOCK: $PRIVATE_LIST is unusable: an invalid regex, or an entry that matches an empty or one-letter line, ends in an unescaped backslash or holds a bare '+' (write '\+')." >&2
    exit 1
  fi
fi

# _private_scan <file>: succeeds when a line of the file matches the list,
# taken as it is or without backslashes and square brackets. Byte-wise
# (LC_ALL=C, -a; in a UTF-8 locale BSD tools stop at the first invalid byte),
# so a NUL byte or a line in another encoding cannot hide the lines after it;
# NUL bytes go first, so text stored as UTF-16 counts too. Only grep's "no
# match" (exit 1) passes.
_private_scan() {
  LC_ALL=C tr -d '\000' < "$1" > "$PRIVATE_TMP/scan" || _private_failed
  LC_ALL=C sed -e p -e 's/\\//g' -e 's/\[//g' -e 's/]//g' "$PRIVATE_TMP/scan" > "$PRIVATE_TMP/variants" || _private_failed
  SCAN_RC=0
  LC_ALL=C grep -aEiq -e "$PRIVATE_PATTERNS" "$PRIVATE_TMP/variants" || SCAN_RC=$?
  [ "$SCAN_RC" -le 1 ] || _private_failed
  [ "$SCAN_RC" = 0 ]
}

# _added_lines <diff file>: adds its added lines to the scan input (grep's
# exit 1: there are none).
_added_lines() {
  LC_ALL=C grep -a '^[+]' "$1" >> "$PRIVATE_TMP/input" || [ $? = 1 ] || _private_failed
}

# private_identifier_added <git diff arguments>: succeeds when that diff adds
# a private identifier, in an added line (binary files included) or in the
# name of an added, changed or renamed file. The whole diff at once, not file
# by file, so renames and file names with spaces or umlauts count too.
private_identifier_added() {
  [ -n "$PRIVATE_PATTERNS" ] || return 1
  git -c core.quotePath=false diff --no-renames --name-only --diff-filter=d "$@" -- > "$PRIVATE_TMP/input" || _private_failed
  git -c core.quotePath=false diff --no-renames --no-color --no-ext-diff --no-textconv --text -U0 "$@" -- > "$PRIVATE_TMP/diff" || _private_failed
  _added_lines "$PRIVATE_TMP/diff"
  _private_scan "$PRIVATE_TMP/input"
}

# private_identifier_pushed <git log revision arguments>: the same for every
# commit they select, one by one and side branches included (a value added and
# removed again is still public history), plus each commit's raw headers and
# message: author, committer, and the tagger and message of a signed tag that a
# merge embeds (mergetag). -m with log.diffMerges pinned shows what a merge
# commit adds itself, and log.showRoot pinned what a first commit adds,
# whatever the user has set for these two. The headers have their own log:
# --diff-filter would also drop commits without file changes. It reads them
# as stored: git log re-encodes a commit, headers included, into the encoding
# the user or the commit names. --no-show-signature keeps gpg's output (a
# signer's address) out of the scan.
private_identifier_pushed() {
  [ -n "$PRIVATE_PATTERNS" ] || return 1
  git log --no-show-signature --encoding=none --format=raw "$@" -- > "$PRIVATE_TMP/input" || _private_failed
  git -c core.quotePath=false -c log.diffMerges=separate -c log.showRoot=true log --no-show-signature -m --no-renames --name-only --diff-filter=d --format= "$@" -- >> "$PRIVATE_TMP/input" || _private_failed
  git -c core.quotePath=false -c log.diffMerges=separate -c log.showRoot=true log --no-show-signature -m -p --format= --no-renames --no-color --no-ext-diff --no-textconv --text -U0 "$@" -- > "$PRIVATE_TMP/diff" || _private_failed
  _added_lines "$PRIVATE_TMP/diff"
  _private_scan "$PRIVATE_TMP/input"
}

# private_identifier_in_ref <remote ref> <object>: the same for the name a ref
# is pushed under (the local name is not sent) and, for an annotated tag, the
# tagger and message of the tag and of each tag it points to (sent as well).
# git log reads commits only, so a ref or tag that ends at a tree or blob
# blocks: what it holds would go unread.
private_identifier_in_ref() {
  [ -n "$PRIVATE_PATTERNS" ] || return 1
  printf '%s\n' "$1" > "$PRIVATE_TMP/input" || _private_failed
  OBJECT=$2
  OBJECT_TYPE=$(git cat-file -t "$OBJECT") || _private_failed
  while [ "$OBJECT_TYPE" = tag ]; do
    git cat-file tag "$OBJECT" > "$PRIVATE_TMP/tag" || _private_failed
    cat "$PRIVATE_TMP/tag" >> "$PRIVATE_TMP/input" || _private_failed
    OBJECT=$(sed -n '1s/^object //p' "$PRIVATE_TMP/tag") || _private_failed
    OBJECT_TYPE=$(git cat-file -t "$OBJECT") || _private_failed
  done
  if [ "$OBJECT_TYPE" != commit ]; then
    echo "BLOCK: a pushed ref points to a $OBJECT_TYPE, which the private-identifier check cannot read. Push commits or tags of commits only." >&2
    exit 1
  fi
  _private_scan "$PRIVATE_TMP/input"
}
