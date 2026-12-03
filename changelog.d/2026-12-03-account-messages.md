### Fixed — account pages: a way to a new verification email, a word when an action fails, texts in the page's language, successes read out

- "Confirm your email" told visitors without a valid link to request a new
  verification email from the dashboard, but the dashboard had no such
  button. While the address is unconfirmed, the account card now offers
  "Send new verification email" (only on servers that can send mail). It
  shows "Sending…" while the mail server works and says "Sent" only once
  the mail went out; otherwise it says the mail could not be sent. If the
  address was confirmed meanwhile (in another tab), the box says so and the
  button goes away. `GET /api/v1/auth/me` reports `email_verified`, and
  `POST /api/v1/auth/resend-verification` answers `503` instead of "sent"
  when the mail did not go out (no SMTP, or delivery failed); its `200`
  carries `email_verified`.
- Dashboard: when the server refused to revoke an API key, nothing happened
  and the key stayed in the list without a word. A status line above the
  list now says so. A key revoked meanwhile (in another tab) simply drops
  out of the list. When the connection drops, "Revoke", "+ New Key", the
  email language and "Confirm deletion" now say so instead of ending in
  silence, and "+ New Key" no longer stays disabled on "Creating…". A
  second deletion attempt within the minute (after a mistyped password or
  address) now says to wait a minute instead of "Something went wrong on
  our end",
  and an expired session on the email language leads to sign-in instead of
  an endless "Could not save".
- "Forgot password": an address the browser accepts but the server does not
  (such as "max@gmail"), or too many attempts, said "Something went wrong.
  Please try again.", which could not help. Both now say what to do.
- German pages showed English: on "Sign in" and "Create account" the
  server's refusals ("Invalid email or password.", "Email already
  registered.", "Invalid request parameters."); on "Set a new password" the
  checks ("at least 8 characters", "do not match"), the button while saving
  and the server's refusals; on "Confirm your email" the server's refusals;
  on the dashboard the question before the delete form opens. These now
  come in the page's language, and an expired link names the way to a new
  one. A password the server refuses for its length now gets "Your password
  must be 8 to 128 characters long." instead of "Invalid request
  parameters.". "Member since" on the English dashboard showed a German date.
- Pressing Enter again while "Sign in", "Create account", "Send Reset Link"
  or "Update password" was still sending sent the form a second time; it is
  now sent once.
- Screen readers heard nothing after "Send Reset Link" and "Update password":
  the form and the button that had focus disappeared. Focus now moves to the
  success message, as on the cancellation page. On "Confirm your email" the
  success is read out.
