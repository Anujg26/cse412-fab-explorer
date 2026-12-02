# Fab Explorer

A small local web app for the CSE 412 semiconductor fab database.

- `index.html`: the interface (plain HTML, CSS and JavaScript)
- `server.py`: a small Python server that serves the page and runs the SQL queries through `psql`

No extra packages are needed, only Python 3 and PostgreSQL.

## How to run

1. Make sure the database server is running:
   ```
   pg_ctl -D ~/cse412/data -l ~/cse412/logfile start
   ```
2. Start the app from this folder:
   ```
   python3 server.py
   ```
3. Open http://localhost:8000 in your browser.
4. Press `Ctrl+C` in the terminal to stop it.

By default the app uses the full `fab_agent` database. To use another one,
pass its name, for example `python3 server.py fab_sample`.

## Pages

| Page | What it does |
|---|---|
| Experiments | List all experiments; add, edit and delete them; click one to see its components and files |
| Analysis | Run the analysis questions from the proposal (machine load share, turnaround, throughput, data-quality check) |
| Wafer Trace | Follow one wafer through every machine and coordinator, in time order |
| Browse Data | See every table with its row count and view its rows |

## How it works

The page sends the name of a query plus its parameters to `/api/query`.
`server.py` only runs queries from its fixed list (`QUERIES`), passing the
parameters to `psql` as variables (`:'name'`), so user input is never
pasted into the SQL text.
