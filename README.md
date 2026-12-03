# MCDA 5540 Team 3 — Portable Software Evaluation System

A private browser-based, single-operator Flask application. The original ten-table schema and the original project's table browser, rankings, comparison, search, add evaluation and add software operations are retained. No Node.js, separate manual SSH tunnel for database connectivity, MySQL Workbench or Mongo command-line tools are needed.

## Quick start (Windows PowerShell)

1. Extract this archive into a new folder, open it in VS Code, and open a terminal at the folder root. Install Python 3.11+ (3.12 or 3.13 recommended) if necessary.
2. Run:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\start.ps1
```

Alternatively:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r webapp/requirements.txt
.\.venv\Scripts\python.exe webapp/app.py
```

3. Open http://127.0.0.1:5000. Keep that terminal open. Stop with Ctrl+C. You may set `$env:APP_PORT="5001"` before starting if 5000 is occupied.

## Linux / macOS / SMU shell

From the extracted folder:

```bash
bash start.sh
```

Python 3.11+, Python venv support, and package-download access are required. If the server lacks venv support or package access, contact its administrator or run the app on your laptop instead. Use `APP_PORT=5001 bash start.sh` to choose a different port.

## Connection wizard

| Field | SMU from your laptop | Local MySQL | App running on SMU |
| --- | --- | --- | --- |
| Mode | SSH | Direct | Direct |
| SSH server | dbcourse.cs-smu.ca | — | — |
| SSH port | 22 | — | — |
| SSH user | your assigned uXX | — | — |
| MySQL host | 127.0.0.1 | 127.0.0.1 | 127.0.0.1 |
| MySQL port | 3306 | 3306 (or your configured port) | 3306 |
| MySQL user | your authorized uXX | your local user | your authorized uXX |
| Database | your authorized uXX schema | e.g. project5540 | your authorized uXX schema |

Enter the SSH and MySQL passwords separately. For SSH, known host keys are checked; if the host is unknown, obtain its SHA256 fingerprint through a trusted channel and enter it. A changed known host key is rejected; verify with your administrator before modifying known_hosts. The app creates its own loopback SSH forwarding ports, so 3307 and external SSH tunnel windows are unnecessary for DB connectivity.

For another server use its actual hostname, port and authorized credentials. MySQL and Mongo hosts are relative to the SSH server in SSH mode. Direct mode is suitable for local or trusted private networks, not arbitrary public DB connections. This version does not configure custom TLS certificates or managed-cloud database TLS policies.

## Database setup

The wizard checks whether the selected database is visible, which project tables exist, and whether required column names are present. It also reports counts in ProductType, Software and Evaluation if all required tables are present. This is a lightweight compatibility check, not a full constraint/type/schema migration validator.

- **Use existing:** no changes to tables or data, and no MongoDB credentials required.
- **Create:** create the database if needed and permitted, then create the ten tables. Available only if none of the project tables exist. Other table names are left alone.
- **Reset:** drop and recreate the original ten project tables only. Requires typing `RESET <database>`. All data in those project tables is permanently deleted. Back up first; do not reset a shared database without team authorization. Unexpected column layouts or views with matching names are blocked. MySQL DDL auto-commits and may partially succeed on errors; other tables referencing project tables can block a reset. No foreign key checks are disabled.

If you have an existing working u06 database, select **Use existing**. If setup was interrupted after creating a partial schema, inspect/back up the schema and use reset if appropriate. Do not run the legacy setup script.

## Optional data import

Create/reset can start with empty tables or import from MongoDB. If importing, enter Mongo credentials separately. On SMU, Mongo host is 127.0.0.1, port 27017, Mongo username/database are your authorized uXX, authentication database is admin. For local Mongo, adjust these settings; leave username/password blank for an explicitly configured unauthenticated local instance.

Sources:
- Existing `proj5540` collection: use cleaned documents from the original team pipeline.
- Server JSON: default SMU path `/home/u00/sk_public/mcda_files/project5540/2026/project.json`. In SSH mode this is downloaded in memory via SFTP; in direct mode this is a file on the app host. Change it for other servers.
- Upload JSON: choose a local dataset file from your browser. JSON arrays and newline-delimited JSON supported, 64 MB limit. The original dataset is not included in this archive.

The original data-cleaning logic is reproduced in Python: only software names, product types, four ratings, and per-product anonymous review identifiers are kept. For JSON imports, the cleaned data passes through a temporary uniquely named MongoDB collection, which is deleted afterwards (requires write/drop permission on that Mongo database); original Mongo collections are not replaced. If the app is forcibly terminated mid-import, a `setup_...` collection may remain and can be removed after checking it. The import validates names and integer ratings 1–10, before changing MySQL tables, then inserts data using a MySQL transaction. As in the original pipeline, Feature, Admin, RegisteredUser and Collection tables may initially be empty. An import error can leave newly created tables empty, because schema creation is not transactional. Reset again only if safe; existing data is not automatically restored.

## Access from another computer / host

The web server listens on `127.0.0.1` by design, with debug mode off. Run it on a laptop, SMU Linux machine or another Python host. To access a remotely running instance, open a separate terminal on your own computer:

```powershell
ssh -N -L 5000:127.0.0.1:5000 YOUR_SSH_USER@YOUR_APP_HOST
```

Then open http://127.0.0.1:5000 locally. Choose another local port if 5000 is occupied (e.g. `-L 5001:127.0.0.1:5000` and open port 5001). Server SSH access and port forwarding must be permitted. If the app itself runs on SMU, select Direct to reach SMU MySQL; no second DB SSH connection is needed.

This is not a public multi-user deployment: one running process shares one database connection profile. Keep it behind loopback / authorized SSH access. For a public service, implement independent per-user connection isolation, authenticated authorization, approved network destinations, HTTPS, rate limiting, timeouts and suitable infrastructure before deployment. Do not expose the private wizard directly to the internet. Credentials remain in server process memory only while connected; disconnect or stop the app to release the connection profile and tunnels. There is no application access code; anyone with access to the local listening port can use the app. Browser sessions contain no DB or SSH passwords. Use separate app processes for separate operators. Do not commit credentials.

## Files

- `start.ps1`, `start.sh`: cross-platform launcher
- `webapp/app.py`: web routes, setup wizard, original query functionality
- `webapp/connection.py`: SSH forwarding, MySQL schema inspection/setup, MongoDB and data import
- `webapp/templates/`, `webapp/static/`: simple responsive UI
- `create_tables.sql`: original schema, used by the wizard
- `legacy/`: original setup files for reference only

## Checks

Run `python -m compileall -q webapp` for syntax checking. After installing requirements, run `python -m unittest discover -s tests` for offline logic and Flask route checks. Live integration still needs your actual SMU or local MySQL/MongoDB and SSH services; test with a disposable database before using reset on real data.
