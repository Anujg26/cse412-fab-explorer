# Fab Explorer: CSE 412 Semiconductor Fab Database

A PostgreSQL database and a small local web app for exploring a two-stage
semiconductor fab simulation (the ACIMS Two-Stage Dataset).

The app lets you manage experiments, run the analysis questions from the
project proposal, ask your own questions in plain English (a local LLM
writes the SQL), trace a wafer through the fab, and browse every table.

> "This data is provided by the Arizona Center for Integrative Modeling &
> Simulation for research and teaching purposes."

## What's in this repo

| Path | What it is |
|---|---|
| `app/` | The final application: `index.html` (interface) and `server.py` (local server) |
| `schema.sql` | Creates the 8 tables (ER-to-relational mapping) |
| `sample_data.sql` | Small sample of the data as plain INSERT statements (~350 rows) |
| `demo_5_queries.sql` | Phase 2 demo: SELECT * on every table, then INSERT, UPDATE, DELETE and two SELECT queries |
| `run_demo.sh` | Runs the whole Phase 2 demo with one command |
| `database/fab_agent.dump` | Full database dump (2.3 million rows), PostgreSQL custom format |
| `database/load_data.sql` | The script that originally loaded the full dataset from the CSV files |
| `database/generate_load_sql.py` | Generates `load_data.sql` from the dataset folder |
| `database/queries.sql` | All 9 analysis queries from Phase 2 |

## Requirements

- PostgreSQL (tested on 18)
- Python 3 (no extra packages needed)
- [Ollama](https://ollama.com) for the "Ask in your own words" feature, with the model pulled once:
  ```
  ollama pull qwen2.5-coder:7b
  ```

## Setup

1. Restore the full database from the dump:
   ```
   createdb fab_agent
   pg_restore -d fab_agent --no-owner database/fab_agent.dump
   ```
2. Start the app:
   ```
   cd app
   python3 server.py
   ```
3. Open http://localhost:8000

`server.py` uses the `fab_agent` database by default. Pass another name to
use a different one, e.g. `python3 server.py fab_sample`. Connection
settings come from the usual `PGHOST` / `PGPORT` environment variables.

## The app

| Tab | Features |
|---|---|
| Experiments | List experiments; add, edit and delete them; click one to see its components and files |
| Analysis | Ask a question in your own words (LLM writes the SQL, shown above the results), or pick one of the preset proposal questions |
| Wafer Trace | Follow one wafer through every machine and coordinator, in time order |
| Browse Data | Every table with its row count; click one to view its rows |

LLM-generated queries only ever read data: they run in a read-only
transaction, with a 20-second time limit and a 200-row cap.

## Phase 2 demo (sample database)

```
./run_demo.sh
```
This rebuilds the `fab_sample` database from `schema.sql` and `sample_data.sql`,
then runs `demo_5_queries.sql`, colouring inserted, updated and deleted rows.
