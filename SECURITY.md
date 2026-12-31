# Security

**Do not open a public issue for a vulnerability.** Report it with GitHub's private form:
[Report a vulnerability](https://github.com/devgyurak/asyncopation/security/advisories/new). Only you and the
maintainer see the report until the advisory is published with the fix.

Say what an attacker can do, how to reproduce it, and which versions of Asyncopation, Django and the database
driver you use. For this library that is above all SQL injection, data of one request that reaches another
(connections, transactions, session state), and credentials in logs or errors.

Fixes go into the latest release only. A vulnerability in Django, psycopg, asyncmy or python-oracledb itself belongs to that project.
