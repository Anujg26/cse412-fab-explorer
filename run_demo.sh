

# postgres settings (same as in ~/.zshrc)
export PATH="/Library/PostgreSQL/18/bin:$PATH"
export PGPORT=8888
export PGHOST="$HOME/cse412/socket"
DATA_DIR="$HOME/cse412/data"
DB=fab_sample

# run from the folder this script is in
cd "$(dirname "$0")" || exit 1

# start the server if its not running
if ! pg_ctl -D "$DATA_DIR" status > /dev/null 2>&1; then
    echo "starting postgres..."
    pg_ctl -D "$DATA_DIR" -l "$HOME/cse412/logfile" start -w || exit 1
fi

# rebuild the db from scratch
echo "rebuilding $DB..."
dropdb --force --if-exists "$DB" || exit 1
createdb "$DB" || exit 1
psql -d "$DB" -q -v ON_ERROR_STOP=1 -f schema.sql 2>&1 | grep -v NOTICE
psql -d "$DB" -v ON_ERROR_STOP=1 -f sample_data.sql || exit 1

# run the demo (tables + 5 queries)
echo
echo "running demo..."
# colors: green = inserted, yellow = updated, red = deleted
psql -d "$DB" -P pager=off -v ON_ERROR_STOP=1 -f demo_5_queries.sql 2>&1 | awk '
    BEGIN { G="\033[1;32m"; Y="\033[1;33m"; R="\033[1;31m"; B="\033[1;36m"; X="\033[0m"; c="" }
    /^>>>/ {                                        # section label
        if      ($0 ~ /INSERT/)              c = G
        else if ($0 ~ /UPDATE - after/)      c = Y
        else if ($0 ~ /DELETE - rows that/)  c = R
        else                                 c = ""
        print ""; print B "==================== " substr($0, 5) " ====================" X
        next
    }
    c != "" && (/3-6-3-400/ || /^(INSERT|UPDATE|DELETE) [0-9]/) { print c $0 X; next }   # changed rows
    { print }
'
