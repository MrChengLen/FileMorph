### Security — a new verification email: counted per account, at most five a day

`POST /api/v1/auth/resend-verification`, the dashboard's "Send new
verification email", allowed 3 requests a minute per IP address and had no
daily cap. A signed-in user could have a mail sent every 20 seconds, all
day, to the account's address (which registering never proves to be their
own), and a new IP address started a new budget. It now counts per account,
from any IP address: at most 3 a minute and 5 a day (the 24 hours from the
first request). A click refused by the minute limit does not count toward
the day. Colleagues behind one office IP no longer share the budget. When
either limit is reached, the dashboard asks to check the inbox and the spam
folder or to try again later, instead of promising that a minute will do.
