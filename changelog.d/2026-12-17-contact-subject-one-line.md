### Fixed — contact form: a subject with a line break no longer loses the message

A line break inside the subject made the mail library refuse the Subject
header: `/api/v1/contact` answered `500`, and the message never reached the
operator. Browsers drop CR and LF from a text field but keep pasted U+2028,
NEL, vertical tabs and form feeds, and the API takes any of them. The subject
now goes out on one line: line breaks and runs of whitespace become a single
space.

The address check lets an RFC 2047 encoded word through as the part before
the `@`. The mail library refuses such an address when it decodes to CR or
LF, and Python 3.11 and 3.12 can fail on a malformed one. Every mail now
treats a header the library refuses or fails on like a failed delivery
instead of answering `500`: the contact form answers `502` and offers the
direct-email fallback; registration, account deletion and the cancellation
form carry on as they do when the mail server fails.
