# Booking, role, and recovery rules

1. A person is identified by the last ten digits of their phone number. Formatting and an Indian country code do not create a second person.
2. A join gets a member place only when capacity is available and nobody is waiting; otherwise it is appended to the end of the waiting list.
3. Active entries in batches that overlap on a shared day are rejected. An exact end-to-start boundary is allowed.
4. When an active member leaves or is archived, the first waiting person is promoted immediately.
5. An archived row remains in SQLite with its previous status. Restoring it reuses the row and sends it to the end of the queue when its previous place is no longer available.
6. Passwords use bcrypt hashes. The browser receives a random, revocable session token in an HttpOnly, SameSite cookie.
7. Every protected route checks the action in `roles.csv` through `task6_security.may()`. A denied role receives HTTP 403.
8. Booking changes, account changes, login/logout events, price edits, archives, and restores are written to the activity log.
9. A restore requires an owner and a different existing account holder. Restore creates a safety copy before replacing the live database.
