#!/bin/sh
# Runs only when bootstrapping an empty MySQL data volume.
# The migration account is created by the official entrypoint.
set -eu
case "$DESK_DB_PASSWORD" in
    ''|*[!0-9a-f]*) echo "Invalid database password format" >&2; exit 1 ;;
esac
MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --protocol=socket -uroot <<SQL
CREATE USER 'desk'@'%' IDENTIFIED BY '$DESK_DB_PASSWORD';
GRANT SELECT, INSERT, UPDATE ON helpdesk.* TO 'desk'@'%';
SQL
