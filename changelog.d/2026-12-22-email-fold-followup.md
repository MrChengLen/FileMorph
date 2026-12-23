### Fixed — deleting an account confirms the address as signing in matches it

The email address typed to confirm an account deletion is now matched the
way signing in matches it: upper and lower case of A–Z count as one.
Before, other letters before the @ matched in either case too, so
`Ärger@example.com` confirmed deleting `ärger@example.com`, though signing
in treats the two as different accounts.
