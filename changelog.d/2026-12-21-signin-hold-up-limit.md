### Security — failed sign-ins: the hold-up of new sign-ins is an accepted limit

Failed sign-ins count per email address, so whoever keeps guessing at an
address holds up its owner's new sign-ins while they go on and for up to
15 minutes after. The security overview, the threat model and the API
reference now list this as a limit accepted on purpose: telling the
owner's browser apart from a guesser's would take a sign-in marker that
stays in the browser after sign-out, and FileMorph keeps none.

- The threat model and the API reference also say that a sign-in still
  ends 30 days after login and that a password reset ends every existing
  sign-in.
- The API usage guide no longer says that the sign-in's `429` lasts 15
  minutes at most.
