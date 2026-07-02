@echo off
set PGPASSWORD=postgres
set PSQL="C:\Program Files\PostgreSQL\16\bin\psql.exe"

echo === Creating database user and database ===
%PSQL% -U postgres -h localhost -p 5432 -f setup_db.sql

echo === Verifying roles ===
%PSQL% -U postgres -h localhost -p 5432 -c "SELECT rolname FROM pg_roles WHERE rolname='scalp';"

echo === Verifying databases ===
%PSQL% -U postgres -h localhost -p 5432 -c "SELECT datname, pg_catalog.pg_get_userbyid(datdba) as owner FROM pg_database WHERE datname='scalpsignal';"

echo === Done ===
