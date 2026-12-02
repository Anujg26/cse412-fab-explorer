"""
Fab Explorer - small local web server for the CSE 412 fab database.

Serves index.html and runs a fixed set of SQL queries against PostgreSQL
through the psql command line tool (no extra Python packages needed).

The "Ask in your own words" feature sends the question to a local LLM
(Ollama), which writes a SELECT query that is then run read-only.

Run:   python3 server.py            (uses the fab_agent database)
       python3 server.py fab_sample (or any other database name)
Then open http://localhost:8000
"""
import csv
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB = sys.argv[1] if len(sys.argv) > 1 else "fab_agent"
PORT = 8000
HERE = os.path.dirname(os.path.abspath(__file__))

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:7b")
MAX_ROWS = 200          # cap on rows returned for LLM queries
TIMEOUT_MS = 20000      # cap on how long an LLM query may run

# same postgres settings as ~/.zshrc, unless already set
os.environ["PATH"] = "/Library/PostgreSQL/18/bin:" + os.environ.get("PATH", "")
os.environ.setdefault("PGPORT", "8888")
os.environ.setdefault("PGHOST", os.path.expanduser("~/cse412/socket"))

TABLES = ["experiment", "component", "component_run", "observation",
          "component_variable", "port_value", "data_file", "wafer"]

# ---------------------------------------------------------------------
# Every query the app can run. Parameters are passed to psql as
# variables and quoted with :'name', so user input is never pasted
# into the SQL text.
# ---------------------------------------------------------------------
QUERIES = {
    # ----- experiments page -----
    "experiments": """
        SELECT e.experiment_code, e.num_pa, e.num_pb, e.num_tw, e.num_rows,
               (SELECT COUNT(*) FROM component_run r WHERE r.experiment_code = e.experiment_code) AS components,
               (SELECT COUNT(*) FROM wafer w WHERE w.experiment_code = e.experiment_code) AS wafers_found
        FROM experiment e
        ORDER BY e.num_pa, e.num_pb, e.num_tw""",

    "experiment_files": """
        SELECT d.file_name, c.component_name, c.category, c.segment, c.stage,
               d.num_rows, d.num_columns
        FROM data_file d
        LEFT JOIN component c USING (component_id)
        WHERE d.experiment_code = :'exp'
        ORDER BY c.category NULLS FIRST, c.stage, d.file_name""",

    "add_experiment": """
        INSERT INTO experiment (experiment_code, num_pa, num_pb, num_tw, num_rows)
        VALUES (:'pa' || '-' || :'pb' || '-' || :'tw' || '-' || :'rows',
                :'pa'::INT, :'pb'::INT, :'tw'::INT, :'rows'::INT)
        RETURNING *""",

    "update_experiment": """
        UPDATE experiment
        SET num_pa = :'pa'::INT, num_pb = :'pb'::INT, num_tw = :'tw'::INT, num_rows = :'rows'::INT
        WHERE experiment_code = :'exp'
        RETURNING *""",

    "delete_experiment": """
        DELETE FROM experiment WHERE experiment_code = :'exp'
        RETURNING *""",

    # ----- analysis page (the questions from the proposal) -----
    "q_load_vs_processing": """
        WITH intervals AS (
            SELECT o.component_id,
                   CASE WHEN o.phase LIKE 'busy%' THEN 'processing' ELSE o.phase END AS phase_group,
                   LEAD(o.simulation_time) OVER (PARTITION BY o.experiment_code, o.component_id
                                                 ORDER BY o.obs_seq) - o.simulation_time AS duration
            FROM observation o
            JOIN component c USING (component_id)
            WHERE c.category = 'machine'
        ),
        per_machine AS (
            SELECT c.component_name, c.stage, i.phase_group, SUM(i.duration) AS total_time
            FROM intervals i
            JOIN component c USING (component_id)
            WHERE i.phase_group <> 'idle' AND i.duration > 0
            GROUP BY c.component_name, c.stage, i.phase_group
        )
        SELECT RANK() OVER (ORDER BY SUM(total_time) FILTER (WHERE phase_group = 'loading')
                                   / SUM(total_time) FILTER (WHERE phase_group = 'processing') DESC) AS rank,
               component_name AS machine, stage,
               ROUND((100 * SUM(total_time) FILTER (WHERE phase_group = 'loading')
                          / SUM(total_time))::NUMERIC, 1) AS pct_loading,
               ROUND((100 * SUM(total_time) FILTER (WHERE phase_group = 'processing')
                          / SUM(total_time))::NUMERIC, 1) AS pct_processing,
               ROUND((SUM(total_time) FILTER (WHERE phase_group = 'loading')
                    / SUM(total_time) FILTER (WHERE phase_group = 'processing'))::NUMERIC, 3) AS load_to_process_ratio
        FROM per_machine
        GROUP BY component_name, stage
        ORDER BY rank""",

    "q_machine_e_top_tw": """
        WITH ranked AS (
            SELECT experiment_code, num_tw, RANK() OVER (ORDER BY num_tw DESC) AS tw_rank
            FROM experiment
        ),
        final_ta AS (
            SELECT DISTINCT ON (pv.experiment_code, c.stage)
                   pv.experiment_code, c.stage, pv.numeric_value AS avg_turnaround
            FROM port_value pv
            JOIN component c USING (component_id)
            WHERE c.category = 'transducer' AND c.segment = 'Lithography'
              AND pv.variable_name = 'compute_TA_E'
            ORDER BY pv.experiment_code, c.stage, pv.obs_seq DESC
        )
        SELECT r.tw_rank, r.experiment_code, r.num_tw,
               ROUND(MAX(f.avg_turnaround) FILTER (WHERE f.stage = 1)::NUMERIC, 2) AS machine_e_stage1,
               ROUND(MAX(f.avg_turnaround) FILTER (WHERE f.stage = 2)::NUMERIC, 2) AS machine_e_stage2
        FROM ranked r
        JOIN final_ta f USING (experiment_code)
        WHERE r.tw_rank <= 6
        GROUP BY r.tw_rank, r.experiment_code, r.num_tw
        ORDER BY r.tw_rank, r.experiment_code""",

    "q_coab_vs_coe": """
        SELECT stage, coordinator, step, ROUND(throughput::NUMERIC, 5) AS wafers_per_min,
               ROUND((throughput * 60 * 24)::NUMERIC, 2) AS wafers_per_day
        FROM (
            SELECT DISTINCT ON (c.stage, pv.variable_name)
                   c.stage,
                   CASE WHEN c.segment = 'Diffusion' THEN 'CoAB' ELSE 'CoE' END AS coordinator,
                   'step ' || substring(pv.variable_name FROM '[0-9]+$') AS step,
                   pv.numeric_value AS throughput
            FROM port_value pv
            JOIN component c USING (component_id)
            WHERE pv.experiment_code = :'exp'
              AND c.category = 'transducer'
              AND c.segment IN ('Diffusion', 'Lithography')
              AND pv.variable_name LIKE 'compute_Thru_coo%'
            ORDER BY c.stage, pv.variable_name, pv.obs_seq DESC
        ) final_values
        ORDER BY stage, coordinator, step""",

    "q_turnaround_vs_pb": """
        WITH factory_ta AS (
            SELECT DISTINCT ON (pv.experiment_code)
                   pv.experiment_code, pv.numeric_value AS avg_turnaround
            FROM port_value pv
            WHERE pv.component_id = 'tr' AND pv.variable_name = 'compute_TA'
            ORDER BY pv.experiment_code, pv.obs_seq DESC
        )
        SELECT e.num_pb, COUNT(*) AS experiments,
               ROUND(AVG(f.avg_turnaround)::NUMERIC, 1) AS avg_turnaround,
               ROUND(MIN(f.avg_turnaround)::NUMERIC, 1) AS min_turnaround,
               ROUND(MAX(f.avg_turnaround)::NUMERIC, 1) AS max_turnaround,
               STRING_AGG(e.experiment_code, ', ' ORDER BY e.experiment_code) AS experiment_codes
        FROM experiment e
        JOIN factory_ta f USING (experiment_code)
        GROUP BY e.num_pb
        ORDER BY e.num_pb""",

    "q_litho_stage2_vs_stage1": """
        WITH litho AS (
            SELECT DISTINCT ON (pv.experiment_code, c.stage)
                   pv.experiment_code, c.stage, pv.numeric_value AS ta
            FROM port_value pv
            JOIN component c USING (component_id)
            WHERE c.category = 'transducer' AND c.segment = 'Lithography'
              AND pv.variable_name = 'compute_TA_E'
            ORDER BY pv.experiment_code, c.stage, pv.obs_seq DESC
        )
        SELECT s1.experiment_code,
               ROUND(s1.ta::NUMERIC, 1) AS stage1_turnaround,
               ROUND(s2.ta::NUMERIC, 1) AS stage2_turnaround,
               ROUND((s2.ta - s1.ta)::NUMERIC, 1) AS difference,
               ROUND((s2.ta / NULLIF(s1.ta, 0))::NUMERIC, 2) AS ratio
        FROM litho s1
        JOIN litho s2 ON s1.experiment_code = s2.experiment_code AND s1.stage = 1 AND s2.stage = 2
        ORDER BY ratio DESC""",

    "q_throughput_machine_a": """
        WITH series AS (
            SELECT c.stage, o.simulation_time, pv.numeric_value AS throughput,
                   LAG(pv.numeric_value) OVER (PARTITION BY c.stage ORDER BY pv.obs_seq) AS prev_value
            FROM port_value pv
            JOIN observation o USING (experiment_code, component_id, obs_seq)
            JOIN component c USING (component_id)
            WHERE pv.experiment_code = :'exp'
              AND c.category = 'transducer' AND c.segment = 'Diffusion'
              AND pv.variable_name = 'compute_Thru_A'
        )
        SELECT stage, ROUND(simulation_time::NUMERIC, 2) AS sim_time_min,
               ROUND(throughput::NUMERIC, 6) AS throughput_wafers_per_min
        FROM series
        WHERE prev_value IS DISTINCT FROM throughput
        ORDER BY stage, simulation_time""",

    "q_missing_files": """
        SELECT e.experiment_code, c.component_id, c.component_name, c.stage
        FROM experiment e
        CROSS JOIN component c
        WHERE c.category <> 'generator'
          AND NOT EXISTS (SELECT 1 FROM component_run r
                          WHERE r.experiment_code = e.experiment_code
                            AND r.component_id = c.component_id)
        ORDER BY e.experiment_code, c.component_id""",

    # ----- wafer trace page -----
    "wafers": """
        SELECT wafer_label FROM wafer
        WHERE experiment_code = :'exp'
        ORDER BY product_type, wafer_no""",

    "trace_wafer": """
        SELECT ROUND(o.simulation_time::NUMERIC, 2) AS sim_time_min,
               c.stage, c.segment, c.component_name AS component,
               cv.variable_type AS direction, pv.variable_name AS port,
               o.phase AS phase_after, pv.raw_value AS lot
        FROM port_value pv
        JOIN component_variable cv USING (component_id, variable_name)
        JOIN component c          USING (component_id)
        JOIN observation o        USING (experiment_code, component_id, obs_seq)
        WHERE pv.experiment_code = :'exp'
          AND pv.raw_value LIKE '%{' || :'wafer' || '}%'
          AND cv.variable_type IN ('input', 'output')
          AND c.category IN ('machine', 'coordinator')
        ORDER BY o.simulation_time, pv.obs_seq, c.stage""",

    # ----- browse page -----
    "table_counts": " UNION ALL ".join(
        f"SELECT '{t}' AS table_name, COUNT(*) AS row_count FROM {t}" for t in TABLES),
}


# ---------------------------------------------------------------------
# LLM prompt: the schema plus notes on where things are stored, and a few
# example questions with their SQL (taken from the queries above).
# ---------------------------------------------------------------------
LLM_PROMPT = """You write PostgreSQL queries for a semiconductor fab simulation database.
Answer with ONE read-only SELECT query (WITH ... SELECT is fine) inside a ```sql block, nothing else.

TABLES
experiment(experiment_code PK, num_pa, num_pb, num_tw, num_rows)
  -- code is 'Pa-Pb-Tw-Rows', e.g. '6-9-3-701' = 6 Pa, 9 Pb, 3 Tw wafers
component(component_id PK, component_name, category, segment, stage, assigned_letter, has_down_port)
  -- category: 'machine','coordinator','transducer','generator'
  -- segment: 'Diffusion','Implantation','Lithography','Mini-Fab'; stage: 1 or 2 (NULL = whole factory)
  -- machines: a1..g1 and a2..e2 (component_name 'Machine A'..'Machine G', assigned_letter 'A'..'G')
  -- coordinators: ab1/ab2 = 'Coordinator CoAB', cd1/cd2 = 'Coordinator CoCD', ee1/ee2 = 'Coordinator CoE'
  -- transducers (measure metrics): trd1/trd2 Diffusion (machines A,B), tri1/tri2 Implantation (C,D),
  --   trl1/trl2 Lithography (E,F,G), tr = whole Mini-Fab factory
component_run(experiment_code, component_id)  -- which components ran in which experiment
observation(experiment_code, component_id, obs_seq, simulation_time, phase, sigma, t_last, t_next)
  -- one row per simulation step; simulation_time in minutes
  -- phase: idle, loading, busy_1..busy_6 (= processing), unloading, transporting, setup, passive, active, sending, waiting
component_variable(component_id, variable_name, variable_type, value_kind)
  -- variable_type: 'input','output','state'
port_value(experiment_code, component_id, obs_seq, variable_name, raw_value, numeric_value)
  -- value of a variable at one observation; join to observation on (experiment_code, component_id, obs_seq)
  -- wafer movements: raw_value like '{Pb0} {Pa1} {TW2}' on input/output variables of machines and coordinators
data_file(experiment_code, file_name, component_id, file_format, num_rows, num_columns)
wafer(experiment_code, wafer_label, product_type, wafer_no)  -- product_type 'Pa','Pb','TW'; label e.g. 'Pb0'

METRICS (all in port_value.numeric_value, recorded by the transducers)
- compute_TA_<letter>  = average turnaround time (minutes) of machine <letter>, e.g. compute_TA_E in trl1/trl2
- compute_Thru_<letter> = throughput (wafers per minute) of machine <letter>
- compute_TA_coo<N> / compute_Thru_coo<N> = turnaround / throughput of coordinator step N
  (steps 1,5 = CoAB in trd; 2,4 = CoCD in tri; 3,6 = CoE in trl)
- compute_TA / compute_Thru in component 'tr' = whole-factory turnaround / throughput
- Which transducer holds which machine's metrics (the digit is the stage):
  A, B -> trd1, trd2    C, D -> tri1, tri2    E -> trl1, trl2    F, G -> trl1 only
- The FINAL value for an experiment is the row with the highest obs_seq:
  SELECT DISTINCT ON (pv.experiment_code, pv.component_id, pv.variable_name) ...
  ORDER BY pv.experiment_code, pv.component_id, pv.variable_name, pv.obs_seq DESC
- Time spent in a phase: LEAD(simulation_time) OVER (PARTITION BY experiment_code, component_id ORDER BY obs_seq) - simulation_time

RULES
1. For metrics, filter port_value by component_id and variable_name (e.g. pv.component_id = 'trd1'
   AND pv.variable_name = 'compute_TA_A'). Transducers have NO assigned_letter, so never filter
   transducers by assigned_letter or component_name.
2. When comparing several machines or steps, ALWAYS select pv.variable_name (or component_name) so
   each row says which one it is, and include it in DISTINCT ON.
3. For "which ... is highest / most" questions, return ALL candidates sorted best first. Do not use LIMIT 1.
4. Throughput values are tiny (about 0.001 wafers/min): round them to 5 decimals, not 2.
5. DISTINCT ON fixes the ORDER BY, so to sort final values wrap it: SELECT * FROM (... DISTINCT ON ...) m ORDER BY ...
6. If the question asks to change, add, delete or drop anything, or is not about this data, return exactly:
   SELECT 'Sorry, I can only answer questions that read the fab data.' AS message

EXAMPLES
Q: Machine E average turnaround in stage 1 and 2 for each experiment
```sql
SELECT DISTINCT ON (pv.experiment_code, pv.component_id)
       pv.experiment_code, c.stage, ROUND(pv.numeric_value::NUMERIC, 2) AS machine_e_turnaround
FROM port_value pv JOIN component c USING (component_id)
WHERE pv.component_id IN ('trl1', 'trl2') AND pv.variable_name = 'compute_TA_E'
ORDER BY pv.experiment_code, pv.component_id, pv.obs_seq DESC
```
Q: Which stage 1 Lithography machine has the highest throughput in experiment 6-9-3-701?
```sql
SELECT * FROM (
  SELECT DISTINCT ON (pv.variable_name)
         replace(pv.variable_name, 'compute_Thru_', 'Machine ') AS machine,
         ROUND(pv.numeric_value::NUMERIC, 5) AS throughput_wafers_per_min
  FROM port_value pv
  WHERE pv.experiment_code = '6-9-3-701' AND pv.component_id = 'trl1'
    AND pv.variable_name IN ('compute_Thru_E', 'compute_Thru_F', 'compute_Thru_G')
  ORDER BY pv.variable_name, pv.obs_seq DESC
) m
ORDER BY throughput_wafers_per_min DESC
```
Q: Delete experiment 6-9-3-701
```sql
SELECT 'Sorry, I can only answer questions that read the fab data.' AS message
```
Q: Where did wafer Pb0 go in experiment 6-9-3-701?
```sql
SELECT ROUND(o.simulation_time::NUMERIC, 2) AS sim_time_min, c.component_name, c.stage,
       cv.variable_type AS direction, pv.raw_value
FROM port_value pv
JOIN component_variable cv USING (component_id, variable_name)
JOIN component c USING (component_id)
JOIN observation o USING (experiment_code, component_id, obs_seq)
WHERE pv.experiment_code = '6-9-3-701' AND pv.raw_value LIKE '%{Pb0}%'
  AND cv.variable_type IN ('input', 'output')
ORDER BY o.simulation_time
```
Q: Whole-factory turnaround for each experiment
```sql
SELECT DISTINCT ON (pv.experiment_code)
       pv.experiment_code, ROUND(pv.numeric_value::NUMERIC, 2) AS factory_turnaround
FROM port_value pv
WHERE pv.component_id = 'tr' AND pv.variable_name = 'compute_TA'
ORDER BY pv.experiment_code, pv.obs_seq DESC
```
Q: Which machine spends the largest share of its time loading vs processing?
```sql
WITH t AS (
  SELECT o.component_id,
         CASE WHEN o.phase LIKE 'busy%' THEN 'processing' ELSE o.phase END AS phase_group,
         LEAD(o.simulation_time) OVER (PARTITION BY o.experiment_code, o.component_id ORDER BY o.obs_seq)
           - o.simulation_time AS duration
  FROM observation o JOIN component c USING (component_id)
  WHERE c.category = 'machine'
)
SELECT c.component_name, c.stage,
       ROUND((100 * SUM(t.duration) FILTER (WHERE phase_group = 'loading') / SUM(t.duration))::NUMERIC, 1) AS pct_loading,
       ROUND((100 * SUM(t.duration) FILTER (WHERE phase_group = 'processing') / SUM(t.duration))::NUMERIC, 1) AS pct_processing
FROM t JOIN component c USING (component_id)
WHERE t.phase_group <> 'idle' AND t.duration > 0
GROUP BY c.component_name, c.stage
ORDER BY pct_loading / NULLIF(pct_processing, 0) DESC
```
Q: Total minutes each machine spent loading in experiment 2-3-1-240
```sql
WITH t AS (
  SELECT o.component_id, o.phase,
         LEAD(o.simulation_time) OVER (PARTITION BY o.experiment_code, o.component_id ORDER BY o.obs_seq)
           - o.simulation_time AS duration
  FROM observation o JOIN component c USING (component_id)
  WHERE o.experiment_code = '2-3-1-240' AND c.category = 'machine'
)
SELECT c.component_name, c.stage, ROUND(SUM(t.duration)::NUMERIC, 1) AS loading_minutes
FROM t JOIN component c USING (component_id)
WHERE t.phase = 'loading'
GROUP BY c.component_name, c.stage
ORDER BY loading_minutes DESC
```
"""


def ask_llm(messages):
    """Send a chat to Ollama and return the reply text."""
    body = json.dumps({"model": MODEL, "messages": messages, "stream": False,
                       "options": {"temperature": 0}}).encode()
    req = urllib.request.Request(OLLAMA_URL + "/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as res:
            return json.load(res)["message"]["content"]
    except urllib.error.HTTPError as e:
        raise ValueError("Ollama error: " + json.loads(e.read() or "{}").get("error", str(e)))
    except urllib.error.URLError:
        raise ValueError(f"Could not reach Ollama at {OLLAMA_URL}. Start it with: ollama serve")


def extract_sql(reply):
    """Pull the SQL out of the model's reply and make sure it is one SELECT."""
    match = re.search(r"```(?:sql)?\s*(.*?)```", reply, re.S | re.I)
    sql = (match.group(1) if match else reply).strip().rstrip(";").strip()
    if not re.match(r"(?is)^(select|with)\b", sql):
        raise ValueError("the model did not return a SELECT query")
    if ";" in sql:
        raise ValueError("only one statement is allowed")
    return sql


def answer_question(question):
    """Ask the LLM for SQL, run it read-only, and retry once if it fails."""
    messages = [{"role": "system", "content": LLM_PROMPT},
                {"role": "user", "content": question}]
    sql = ""
    for attempt in (1, 2):
        reply = ask_llm(messages)
        try:
            sql = extract_sql(reply)
            # wrapping in a subquery caps the rows and blocks data-changing CTEs
            columns, rows = run_sql(f"SELECT * FROM (\n{sql}\n) AS answer LIMIT {MAX_ROWS}",
                                    {}, read_only=True)
            return {"sql": sql, "columns": columns, "rows": rows, "attempts": attempt}
        except ValueError as e:
            if attempt == 2:
                return {"sql": sql, "error": str(e)}
            # show the model its error and let it fix the query once
            messages += [{"role": "assistant", "content": reply},
                         {"role": "user", "content": f"That query failed: {e}\nReturn the corrected SQL only."}]


def run_sql(sql, params, read_only=False):
    """Run one SQL statement with psql and return (columns, rows)."""
    cmd = ["psql", "-X", "-q", "-d", DB, "--csv", "-v", "ON_ERROR_STOP=1"]
    for key, value in params.items():
        cmd += ["-v", f"{key}={value}"]
    env = dict(os.environ)
    if read_only:
        # the database itself refuses any write, and long queries are stopped
        env["PGOPTIONS"] = f"-c default_transaction_read_only=on -c statement_timeout={TIMEOUT_MS}"
    result = subprocess.run(cmd, input=sql + ";\n", capture_output=True, text=True, env=env)
    if result.returncode != 0:
        msg = result.stderr.strip().replace("psql:<stdin>:", "")
        raise ValueError(msg.split("\n")[0].split("ERROR:")[-1].strip() or "query failed")
    data = list(csv.reader(io.StringIO(result.stdout)))
    return (data[0], data[1:]) if data else ([], [])


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                self.send(200, f.read(), "text/html; charset=utf-8")
        else:
            self.send(404, b"not found", "text/plain")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or "{}")
        if self.path == "/api/ask":
            question = str(body.get("question", "")).strip()
            if not question:
                return self.send_json(400, {"error": "type a question first"})
            try:
                return self.send_json(200, answer_question(question))
            except ValueError as e:
                return self.send_json(400, {"error": str(e)})
        if self.path != "/api/query":
            return self.send(404, b"not found", "text/plain")
        name = body.get("query", "")
        params = {k: str(v).strip() for k, v in body.get("params", {}).items()}
        try:
            if name == "browse_table":
                # table names can't be psql variables, so only allow known tables
                table = params.pop("table", "")
                if table not in TABLES:
                    raise ValueError("unknown table")
                limit = int(params.pop("limit", "100"))
                sql = f"SELECT * FROM {table} LIMIT {max(1, min(limit, 1000))}"
            elif name in QUERIES:
                sql = QUERIES[name]
            else:
                raise ValueError("unknown query")
            columns, rows = run_sql(sql, params)
            self.send_json(200, {"columns": columns, "rows": rows})
        except ValueError as e:
            self.send_json(400, {"error": str(e)})

    def send_json(self, code, obj):
        self.send(code, json.dumps(obj).encode(), "application/json")

    def send(self, code, data, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass  # keep the terminal quiet


if __name__ == "__main__":
    print(f"Fab Explorer running on http://localhost:{PORT}  (database: {DB}, LLM: {MODEL})")
    print("Press Ctrl+C to stop.")
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        pass
