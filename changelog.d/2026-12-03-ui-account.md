### Changed — account pages, dashboard and cancellation page: one heading size, shared message boxes, no empty strips

Sign in, create account, forgot and new password, email confirmation, the
dashboard, the account-deleted page and "Cancel contracts here" now use the
same building blocks as the rest of the site:

- Every page heading grows with the screen like on the other pages (26 to
  36 px); they were 24 px.
- Form messages (errors, warnings, success lines, "Confirming your email…")
  are the shared message boxes with a small icon (!, ✓ or i). Errors are
  marked as alerts for screen readers, as on the tool pages.
- "Set a new password", "Confirm your email" and "Forgot password" after
  sending: the card no longer opens with an empty 16 px strip above the
  message. On "Set a new password" an error shows above the "Update password"
  button, as on the other forms, and after the change there is one "Back to
  Sign In" link instead of two. After confirming your email, "Open
  dashboard →" is underlined like the other links in running text (it was
  bold).
- Sign in: "Forgot password?" has its own line under "No account? Create
  one" (on a phone the line wrapped and left the "·" dangling).
- Dashboard: a column of at most 42rem instead of 56rem, like the text pages.
  Descriptions and status lines are 14 px instead of 12 px. A long email
  address wraps instead of ending in "…". Each API key sits in a framed row,
  and "Revoke" is the same small danger button as "Delete account" (38 px
  high instead of 30 px). A new key appears in the shared success box at
  14 px instead of 12 px, with the shared "Copy" button. The email-language
  list is as tall as the other form fields, and "Cancel contracts here" next
  to "Manage billing" is a 36 px target. The "Danger zone" card no longer
  ends with an empty 12 px strip under "Delete account"; a failed deletion
  shows its message above "Confirm deletion", as on the other forms.
- The round initial at the top right (signed in) is a 44 px target instead of
  32 px, with the same focus ring as the other buttons; the header keeps its
  height. Its menu stays open while the pointer moves down to it (the 8 px
  between the two could close it), and it shows the whole email address
  instead of cutting it off.
- "Cancel contracts here": the introduction is 16 px instead of 14 px, the
  privacy note 14 px instead of 12 px with its link underlined, and each
  choice is a 36 px row instead of 28 px. "This form needs JavaScript" is the
  shared error box. The receipt has the cards' padding (16 px on a phone,
  24 px from 640 px) and a 24 px heading instead of 20 px. The print colours
  (black on white) stay as they were.
- The account-deleted page's text is 16 px instead of 14 px.

Texts are unchanged. Under the hood: `tests/test_layout_standards.py` covers
the account pages, `auth.js` and `dashboard.js`; only the admin cockpit is
still to move to the design tokens.
