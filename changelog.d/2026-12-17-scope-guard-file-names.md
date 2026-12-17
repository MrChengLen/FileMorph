### Fixed — the scope guard checks moved files, files git takes for binary, and names with spaces, tabs, quotes or umlauts

The commit hooks and the scope-guard workflow read git's plain list of
changed files, which puts a name with a tab, a double quote or an umlaut in
quotes with escape codes, and the hooks also split names at spaces. Such a
file passed unchecked: no path rule matched the quoted spelling, and the
content checks found no file by that name to read.

- Both hooks and the workflow now read the names as git stores them
  (`git diff -z`), so the path rules and the content checks see a file
  whatever its name. A name with a line break, another control character
  (also one beyond ASCII, U+0080 to U+009F) or a backslash blocks before any
  message prints it: a carriage return or an escape sequence would rewrite
  the terminal or the log, and Git for Windows reads a backslash as a slash,
  so the hooks there would read another file. The message lists the name as
  git quotes it, also where `core.quotePath` is off.
- The hooks no longer pass names and added lines through `echo`, which in the
  `sh` of Debian, Ubuntu and macOS turns backslash sequences into control
  codes: after a `\c`, nothing more got checked.
- The hooks read a file's added lines with git's colors and external diff
  tools switched off, so these two settings can no longer hide them. Where
  text conversion fails, as Git for Windows' converter does for an ending in
  mixed case such as `.Pdf`, they read the diff without it, and they block
  only when git cannot show it at all.
- All three layers read the added lines byte by byte, and as text where git
  takes a file for binary. grep left lines out: in a UTF-8 locale one that is
  not UTF-8, such as one saved in Latin-1, and the lines of a diff with a NUL
  byte. git showed no line at all of UTF-16 text, as Windows PowerShell 5.1
  writes it, of a file with a NUL byte in its first 8,000 bytes, and of one
  marked `-diff`.
- All three layers count added lines from a file's first hunk on. They
  dropped every line that starts with `+++`, as the line that names the file
  does, and with it an added line whose text starts with `++`, such as an
  AsciiDoc passthrough.
- A moved file counts as added under its new name. git lists it as a rename,
  which the lists of added, copied and modified files left out, so a file
  moved to a forbidden name passed both hooks and the workflow, and the hooks
  and the advisory review read none of its lines. Now the path rules apply to
  the new name, and the hooks and the review read all its lines; the
  workflow reads the lines it adds, or all of them when it comes from a path
  that its content check exempts. A symlink that became a regular file was
  left out the same way and is checked now, too.
- The advisory review names the file of an added line as git stores it,
  whatever the diff settings in the user's git config, and keeps an added
  line that starts with `++` or holds a form feed.
- The private-identifier check turns a shell trace off before it reads its
  local list, so running a hook with `sh -x` no longer prints the entries.
- The workflow's list of changed files puts a dash before each name, as the
  runner reads a log line that starts with `::` as a command.
- Both hooks are executable in git now. On Linux and macOS, git skips a hook
  that is not, so after a clone the hooks were skipped there.
- `tests/test_scope_guard_file_names.py` runs both hooks and the workflow's
  steps in throwaway repositories.
