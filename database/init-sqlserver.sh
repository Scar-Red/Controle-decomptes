#!/usr/bin/env bash
set -euo pipefail

if [[ ! "${CONTROLE_DB_PASSWORD:-}" =~ ^[A-Za-z0-9_@!#%+=.,-]{16,128}$ ]]; then
    printf '%s\n' 'CONTROLE_DB_PASSWORD doit contenir 16 à 128 caractères parmi les lettres, chiffres et _@!#%+=.,-.' >&2
    exit 1
fi

export SQLCMDPASSWORD="${MSSQL_SA_PASSWORD:?Mot de passe SQL Server manquant}"
/opt/mssql-tools18/bin/sqlcmd -S sqlserver -U sa -C -b -x <<SQL
IF DB_ID(N'controle_decomptes') IS NULL
    CREATE DATABASE [controle_decomptes];
GO
IF SUSER_ID(N'controle_app') IS NULL
    CREATE LOGIN [controle_app] WITH PASSWORD = '${CONTROLE_DB_PASSWORD}', CHECK_POLICY = ON;
GO
USE [controle_decomptes];
IF DATABASE_PRINCIPAL_ID(N'controle_app') IS NULL
    CREATE USER [controle_app] FOR LOGIN [controle_app];
IF IS_ROLEMEMBER(N'db_owner', N'controle_app') <> 1
    ALTER ROLE [db_owner] ADD MEMBER [controle_app];
GO
SQL
