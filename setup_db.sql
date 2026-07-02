-- ScalpSignal database setup
-- Run as postgres superuser

-- Create role (ignore error if exists)
CREATE ROLE scalp WITH LOGIN PASSWORD 'scalp';

-- Create database owned by scalp
CREATE DATABASE scalpsignal OWNER scalp;

-- Grant privileges
GRANT ALL PRIVILEGES ON DATABASE scalpsignal TO scalp;
