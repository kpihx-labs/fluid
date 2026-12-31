"""Idempotent per-service PostgreSQL and MongoDB TLS provisioning."""

from __future__ import annotations

import subprocess
from pathlib import Path

from fluid.core import logging as fluidlog
from fluid.core.paths import ROOT, parse_env_file


def _container_running(name: str) -> bool:
    r = subprocess.run(
        ["docker", "ps", "--format", "{{.Names}}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        return False
    return name in r.stdout.splitlines()


def _sql_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _sql_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def ensure_postgres_db(stack: str, compose_dir: Path) -> None:
    """Provision dedicated non-superuser role + owned DB(s) in shared postgres."""
    if stack == "postgres":
        return
    env = parse_env_file(compose_dir / ".env")
    app_user = env.get("POSTGRES_USER", "").strip()
    app_pass = env.get("POSTGRES_PASSWORD", "").strip()
    app_db = env.get("POSTGRES_DB", "").strip()
    app_dbs = env.get("POSTGRES_DBS", "").strip()
    if not (app_user and app_pass and (app_db or app_dbs)):
        return
    if not _container_running("postgres"):
        return

    pg_env = parse_env_file(ROOT / "assets" / "compose" / "postgres" / ".env")
    pg_admin = pg_env.get("POSTGRES_USER", "").strip() or "postgres"

    role_sql = (
        "DO $$ BEGIN\n"
        f"  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {_sql_lit(app_user)}) THEN\n"
        f"    CREATE ROLE {_sql_ident(app_user)} WITH LOGIN PASSWORD {_sql_lit(app_pass)} "
        "NOSUPERUSER NOCREATEDB NOCREATEROLE;\n"
        "  ELSE\n"
        f"    ALTER ROLE {_sql_ident(app_user)} WITH PASSWORD {_sql_lit(app_pass)};\n"
        "  END IF;\n"
        "END $$;"
    )
    r = subprocess.run(
        ["docker", "exec", "-i", "postgres", "psql", "-v", "ON_ERROR_STOP=1", "-U", pg_admin, "-d", "postgres"],
        input=role_sql,
        text=True,
        stdout=subprocess.DEVNULL,
        check=False,
    )
    if r.returncode != 0:
        raise RuntimeError(f"postgres role provisioning failed for stack={stack}")

    dbs = [d.strip() for d in (app_dbs or app_db).split(",") if d.strip()]
    for db in dbs:
        chk = subprocess.run(
            [
                "docker", "exec", "-i", "postgres", "psql",
                "-U", pg_admin, "-d", "postgres", "-tAc",
                f"SELECT 1 FROM pg_database WHERE datname={_sql_lit(db)}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if chk.stdout.strip() != "1":
            ddl = f"CREATE DATABASE {_sql_ident(db)} OWNER {_sql_ident(app_user)};"
        else:
            ddl = f"ALTER DATABASE {_sql_ident(db)} OWNER TO {_sql_ident(app_user)};"
        res = subprocess.run(
            ["docker", "exec", "-i", "postgres", "psql", "-v", "ON_ERROR_STOP=1", "-U", pg_admin, "-d", "postgres", "-c", ddl],
            stdout=subprocess.DEVNULL,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"postgres db provisioning failed for stack={stack} db={db}")

        grant = subprocess.run(
            [
                "docker", "exec", "-i", "postgres", "psql",
                "-v", "ON_ERROR_STOP=1", "-U", pg_admin, "-d", db,
                "-c", f"GRANT ALL ON SCHEMA public TO {_sql_ident(app_user)};",
            ],
            stdout=subprocess.DEVNULL,
            check=False,
        )
        if grant.returncode != 0:
            raise RuntimeError(f"postgres schema grant failed for stack={stack} db={db}")

    fluidlog.info("postgres provisioned stack=%s user=%s dbs=%s", stack, app_user, ",".join(dbs))


def ensure_mongo_db(stack: str, compose_dir: Path) -> None:
    """Provision dedicated readWrite user on MONGODB_DATABASE in shared TLS mongo."""
    if stack == "mongo":
        return
    env = parse_env_file(compose_dir / ".env")
    app_user = env.get("MONGODB_USER", "").strip()
    app_pass = env.get("MONGODB_PASSWORD", "").strip()
    app_db = env.get("MONGODB_DATABASE", "").strip()
    if not (app_user and app_pass and app_db):
        return
    if not _container_running("mongo"):
        return

    mongo_env = parse_env_file(ROOT / "assets" / "compose" / "mongo" / ".env")
    root_user = mongo_env.get("MONGO_INITDB_ROOT_USERNAME", "").strip()
    root_pass = mongo_env.get("MONGO_INITDB_ROOT_PASSWORD", "").strip()
    if not (root_user and root_pass):
        return

    js = (
        'const dbApp = db.getSiblingDB(process.env.APP_DB);'
        'const u = dbApp.getUser(process.env.APP_USER);'
        'if (!u) {'
        '  dbApp.createUser({ user: process.env.APP_USER, pwd: process.env.APP_PASS, roles: [{ role: "readWrite", db: process.env.APP_DB }] });'
        '} else {'
        '  dbApp.updateUser(process.env.APP_USER, { pwd: process.env.APP_PASS, roles: [{ role: "readWrite", db: process.env.APP_DB }] });'
        '}'
    )
    r = subprocess.run(
        [
            "docker", "exec", "-i",
            "-e", f"APP_USER={app_user}",
            "-e", f"APP_PASS={app_pass}",
            "-e", f"APP_DB={app_db}",
            "mongo", "mongosh", "--quiet",
            "--tls", "--tlsAllowInvalidCertificates",
            "--authenticationDatabase", "admin",
            "-u", root_user, "-p", root_pass,
            "--eval", js,
        ],
        stdout=subprocess.DEVNULL,
        check=False,
    )
    if r.returncode != 0:
        raise RuntimeError(f"mongo provisioning failed for stack={stack} db={app_db}")
    fluidlog.info("mongo provisioned stack=%s user=%s db=%s", stack, app_user, app_db)
