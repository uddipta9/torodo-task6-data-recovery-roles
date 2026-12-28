# Task 6: Data Recovery, Roles and Restore Drill

**Courtline** extends the batch booking app with hashed-password login, CSV-backed permissions, booking archives, an owner-readable activity log, and a witnessed SQLite restore process.

## Roles and access

`roles.csv` is the permission source. `task6_security.may()` reads the action/role cell and applies its limits such as ownership, venue, cancellation time, reason, price change, or a second person. Protected routes call this same function and return HTTP 403 when a role is not allowed.

- **Customer** can book and cancel their own booking. A customer cancellation must be at least six hours before the batch.
- **Desk** can book or cancel for anyone. Staff cancellations need a reason. Desk phone access is limited to batches running today.
- **Owner** can manage staff, view all phone numbers and the activity log, export bookings, change any price, and restore a backup with another account holder.
- **Visitor** can view free slots and sign in, but cannot book or inspect staff data.

Passwords are hashed with bcrypt (12 rounds) before they reach SQLite. Sessions use random, HttpOnly, SameSite cookies and are revoked at logout. Passwords are not written to the audit log.

## Run locally

Requires Python 3.11 or newer.

```powershell
python -m pip install -r requirements.txt
python scripts/create_user.py
python app.py
```

The user setup script asks for a username, one of the three task roles, an optional phone/venue, and a password. Open `http://127.0.0.1:8765/`; use `/login` to sign in. The first launch creates `booking.sqlite3` and loads the six batches from `batches.json`.

## Protected routes

| Route | Access rule |
| --- | --- |
| `GET /`, `GET /api/courses` | All roles, including visitors, can see free slots. |
| `POST /login`, `POST /logout` | Login is public; logout revokes the current session. |
| `POST /api/join` | Customer's own phone, desk any phone, or owner any phone. |
| `POST /api/leave` | Customer's own booking at least six hours before; staff must give a reason. |
| `GET /office` | Desk sees today's full numbers; owner sees all full numbers. |
| `POST /api/entries/{id}/archive` | Authorized cancellation; stores an archived row and promotes the next waiter. |
| `POST /api/entries/{id}/restore` | A permitted account can bring the archived row back; full batches restore it to the queue. |
| `GET /api/audit` | Owner can read the activity log. |
| `POST /api/prices`, `GET /api/export` | Price and venue rules come from `roles.csv`. |
| `POST /api/staff`, `DELETE /api/staff/{username}` | Owner only. |
| `POST /api/restore` | Owner plus a different existing account holder. Reads `backups/booking-backup.sqlite3`. |

Every booking row remains in SQLite when archived. The `archived` status and `archived_from_status` column make it possible to restore the original row.

## Backup and restore

Create a consistent backup using SQLite's backup API, which includes committed WAL data:

```powershell
python scripts/backup_db.py
```

The command asks for the owner account name and records the backup in the audit log.

To restore from that copy, run the script and enter two different account names:

```powershell
python scripts/restore_db.py
```

The restore script checks the owner and second account against the live user table, then saves a timestamped pre-restore copy beside the live database. The web restore route applies the same checks and helper.

Run the loss-and-restore drill on a disposable database:

```powershell
python scripts/backup_restore_drill.py
```

The drill backs up a sample booking, deletes every booking from its temporary database, restores the backup, compares counts, and writes the elapsed time to `restore_drill_report.json`. The recorded run restored one member booking in **0.097 seconds (0.0016 minutes)**.

## Tests

```powershell
python -m unittest discover -s tests -v
```

Six HTTP tests send requests as the wrong role and expect 403. Recovery tests check that archived rows can return and that a backup restores deleted bookings only after a second-person confirmation.

## Project files

- `app.py` — SQLite booking rules and parent/office views.
- `task6_server.py` — login, logout, API routes, and permission checks.
- `task6_security.py` — bcrypt accounts, sessions, CSV permissions, and audit events.
- `roles.csv` — supplied role/action matrix.
- `scripts/backup_db.py`, `scripts/restore_db.py` — backup and witnessed restore commands.
- `scripts/backup_restore_drill.py` — disposable loss-and-restore exercise.
- `restore_drill_report.json` — recorded recovery time and restored booking counts.
- `tests/test_access_control.py` — six wrong-role HTTP tests.
- `tests/test_recovery.py` — archive and restore tests.
