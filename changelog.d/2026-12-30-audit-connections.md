### Fixed — audit entries no longer compete with requests for database connections

An entry in the audit log is written over a database connection of its own,
while the request it belongs to may still hold one. Under load it had to wait
for one that other requests held. Audit entries and the daily usage counters
now have connections of their own, up to 5. For operators: an instance opens at
most 20 connections to PostgreSQL instead of 15.
