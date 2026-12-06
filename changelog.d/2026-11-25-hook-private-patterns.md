### Changed — the scope-guard hooks read private identifiers from a local, untracked list

The commit hooks spell out only public identifiers (the Impressum contact and
address). Private ones come from a local list,
`.git/info/scope-guard-private-patterns`: inside the git directory, so it is
never committed, and every worktree of a clone shares it. The scope-guard
workflow cannot see that list, because a pull-request job holds no secret;
it says so in its log. So commits that never run the hooks, such as those
made in GitHub's web editor or through its API, are not checked against it.

- One extended regex per line, saved as UTF-8: an e-mail address works as it
  is, though a `+` in it must be written `\+` or `[+]` (a bare one blocks);
  other values may need regex characters escaped. Case is ignored for ASCII
  letters. `#` starts a comment at the start of a line or after a space.
  Windows and old Mac line endings, and a missing final newline, are fine.
- The check reads the whole diff at once: added lines, binary and UTF-16
  content, and the names of added, changed or renamed files, including the
  files `ALLOW_RE` exempts from the other checks. Each line counts as it is
  and once more without backslashes and square brackets, so escaped spellings
  count too. A NUL byte or a line in another encoding no longer hides the
  lines after it. Encoded text (`%40`, base64) is not decoded, and compressed
  content, as inside office files, stays unreadable.
- Before a push, the hook checks every commit being sent, one by one: side
  branches, what a merge commit adds itself, and the first commit of a branch
  with its own, unrelated history included, plus their authors, committers,
  messages and other headers (such as a merged signed tag), the name the
  remote gets for each ref, and the tagger and message of annotated tags, a
  tag inside a tag included. A value added and removed again is still public
  history. The user's `log.diffMerges`, `log.showRoot` and
  `i18n.logOutputEncoding` settings, a commit's own encoding and local
  replace refs (`git replace`) change nothing. A ref or tag that points to a
  tree or blob blocks, as the check reads commits only. Commits the target
  remote already has (by its remote-tracking refs, as last fetched, or its
  old tip) are not sent again, and those on origin are public anyway: both
  are skipped.
- Without a list, only this check is skipped, with a notice; every other
  check runs as before. An unusable list (unreadable, not UTF-8 text, an
  invalid regex, or an entry that matches an empty or one-letter line, ends
  in an unescaped backslash or holds a bare `+`) blocks instead of passing
  silently, and so does a step of the check that fails, such as a `git`
  call that cannot read an object or a `grep` that crashes.
- The check lives once, in `.githooks/private-identifiers.sh`, which both
  hooks source. `tests/test_hook_private_identifiers.py` runs both hooks in
  throwaway repositories.
