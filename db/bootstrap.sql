-- Run once as a superuser. Two roles:
--   fxhub      owns the schema; the ingester and migrations connect as it.
--   fxhub_api  what the Java API connects as. Not the owner, so row-level security applies to it.
-- Passwords are for the local lab / kind only; real deployments take them from a secret.
create role fxhub login password 'fxhub';
create role fxhub_api login password 'fxhub_api';
create database fxhub owner fxhub;
