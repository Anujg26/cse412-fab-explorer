#!/usr/bin/env python3
"""
Generates load_data.sql: the sequence of SQL INSERT / \\copy statements that
fills the fab_agent database from the 450 simulation CSVs.

Usage (run from the folder that contains "Two-Stage Dataset"):
    python generate_load_sql.py "Two-Stage Dataset" > load_data.sql
    psql -d fab_agent -f load_data.sql

The script only writes SQL. All parsing of the CSV contents happens inside
PostgreSQL (see load_staged_file in the generated script).
"""
import os
import sys

DATASET_DIR = sys.argv[1] if len(sys.argv) > 1 else "Two-Stage Dataset"

# component_id -> (name, category, segment, stage, assigned_letter, has_down_port)
COMPONENTS = {}
for st in (1, 2):
    for L in "AB":
        COMPONENTS[f"{L.lower()}{st}"] = (f"Machine {L}", "machine", "Diffusion", st, L, False)
    for L in "CD":
        # only stage-1 C and D expose a 'down' input port
        COMPONENTS[f"{L.lower()}{st}"] = (f"Machine {L}", "machine", "Implantation", st, L, st == 1)
    COMPONENTS[f"ab{st}"] = ("Coordinator CoAB", "coordinator", "Diffusion", st, None, False)
    COMPONENTS[f"cd{st}"] = ("Coordinator CoCD", "coordinator", "Implantation", st, None, False)
    COMPONENTS[f"ee{st}"] = ("Coordinator CoE", "coordinator", "Lithography", st, None, False)
    COMPONENTS[f"trd{st}"] = ("Diffusion Transducer", "transducer", "Diffusion", st, None, False)
    COMPONENTS[f"tri{st}"] = ("Implantation Transducer", "transducer", "Implantation", st, None, False)
    COMPONENTS[f"trl{st}"] = ("Lithography Transducer", "transducer", "Lithography", st, None, False)
COMPONENTS["e1"] = ("Machine E", "machine", "Lithography", 1, "E", False)
COMPONENTS["f1"] = ("Machine F", "machine", "Lithography", 1, "F", False)
COMPONENTS["g1"] = ("Machine G", "machine", "Lithography", 1, "G", False)
COMPONENTS["e2"] = ("Machine E", "machine", "Lithography", 2, "E", False)
COMPONENTS["tr"] = ("Mini-Fab Transducer", "transducer", "Mini-Fab", None, None, False)
COMPONENTS["ga"] = ("Wafer Generator (ga)", "generator", None, None, None, False)
COMPONENTS["gpa"] = ("Wafer Generator (gpa)", "generator", None, None, None, False)
COMPONENTS["gtw"] = ("Wafer Generator (gtw)", "generator", None, None, None, False)


def q(v):
    """SQL literal."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


PROCEDURE = r"""
-- ---------------------------------------------------------------------
-- Staging table: each CSV is copied in line-by-line (one text column),
-- because the column set differs per file and every file ends with a
-- lone end-of-simulation timestamp. line_no -1 = header, 0 = initial state.
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS stg_line;
CREATE TABLE stg_line (
    line_no INTEGER GENERATED ALWAYS AS IDENTITY (START WITH -1 MINVALUE -1),
    line    TEXT
);

-- Moves the currently staged file into the normalized tables.
CREATE OR REPLACE PROCEDURE load_staged_file(p_exp VARCHAR, p_comp VARCHAR, p_file VARCHAR)
LANGUAGE plpgsql AS $$
DECLARE
    cols      TEXT[];
    ncols     INT;
    pos_phase INT; pos_sigma INT; pos_tl INT; pos_tn INT;
    v_cat     VARCHAR;
    v_rows    INT;
BEGIN
    SELECT string_to_array(line, ',') INTO cols FROM stg_line WHERE line_no = -1;
    ncols     := cardinality(cols);
    pos_phase := array_position(cols, 'Phase');
    pos_sigma := array_position(cols, 'Sigma');
    pos_tl    := array_position(cols, 'tL');
    pos_tn    := array_position(cols, 'tN');
    SELECT category INTO v_cat FROM component WHERE component_id = p_comp;

    -- M:N relationship row
    INSERT INTO component_run (experiment_code, component_id) VALUES (p_exp, p_comp);

    -- Variables of this component, classified by their position in the header
    -- (ports come before Phase, state variables after Sigma)
    INSERT INTO component_variable (component_id, variable_name, variable_type)
    SELECT p_comp, c.name,
           CASE WHEN c.i > pos_phase THEN 'state'
                WHEN c.name ~ '_in$' OR c.name IN ('down','start','stop')
                  OR c.name ~ '^(ariv|solved)'
                  OR (c.name ~ '^machineReady' AND v_cat = 'coordinator') THEN 'input'
                ELSE 'output' END
    FROM unnest(cols) WITH ORDINALITY AS c(name, i)
    WHERE c.i > 1 AND c.name NOT IN ('Phase','Sigma','tL','tN')
    ON CONFLICT DO NOTHING;

    -- One observation per data row
    INSERT INTO observation (experiment_code, component_id, obs_seq, simulation_time,
                             phase, sigma, t_last, t_next)
    SELECT p_exp, p_comp, s.line_no,
           COALESCE(NULLIF(btrim(s.f[1]), '')::DOUBLE PRECISION, 0),
           NULLIF(btrim(s.f[pos_phase]), ''),
           NULLIF(btrim(s.f[pos_sigma]), '')::DOUBLE PRECISION,
           NULLIF(btrim(s.f[pos_tl]), '')::DOUBLE PRECISION,
           NULLIF(btrim(s.f[pos_tn]), '')::DOUBLE PRECISION
    FROM (SELECT line_no, string_to_array(line, ',') AS f
          FROM stg_line WHERE line_no >= 0) s
    WHERE cardinality(s.f) = ncols;
    GET DIAGNOSTICS v_rows = ROW_COUNT;

    -- Unpivot every non-empty port / state cell into PORT_VALUE
    INSERT INTO port_value (experiment_code, component_id, obs_seq, variable_name,
                            raw_value, numeric_value)
    SELECT p_exp, p_comp, s.line_no, u.name, btrim(u.v),
           CASE WHEN btrim(u.v, '{} ') ~ '^([-+]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][-+]?[0-9]+)?|-?Infinity)$'
                THEN btrim(u.v, '{} ')::DOUBLE PRECISION END
    FROM (SELECT line_no, string_to_array(line, ',') AS f
          FROM stg_line WHERE line_no >= 0) s
    CROSS JOIN LATERAL unnest(cols, s.f) WITH ORDINALITY AS u(name, v, i)
    WHERE cardinality(s.f) = ncols
      AND u.i > 1
      AND u.name NOT IN ('Phase','Sigma','tL','tN')
      AND btrim(u.v) <> '';

    -- File metadata
    INSERT INTO data_file (experiment_code, file_name, component_id, file_format,
                           num_rows, num_columns)
    VALUES (p_exp, p_file, p_comp, 'csv', v_rows, ncols);
END $$;
"""

POST = r"""
-- ---------------------------------------------------------------------
-- Post-processing
-- ---------------------------------------------------------------------
-- Classify what kind of values each variable carries
UPDATE component_variable cv
SET value_kind = k.kind
FROM (SELECT component_id, variable_name,
             CASE WHEN bool_and(numeric_value IS NOT NULL) THEN 'numeric'
                  WHEN bool_and(raw_value ~ '^(\{(Pa|Pb|TW)[0-9]+\}\s*)+$') THEN 'wafers'
                  ELSE 'text' END AS kind
      FROM port_value GROUP BY component_id, variable_name) k
WHERE cv.component_id = k.component_id AND cv.variable_name = k.variable_name;

-- Every wafer that appears in any port event, e.g. {Pb7}
INSERT INTO wafer (experiment_code, wafer_label, product_type, wafer_no)
SELECT DISTINCT pv.experiment_code, m[1] || m[2], m[1], m[2]::INT
FROM port_value pv
CROSS JOIN LATERAL regexp_matches(pv.raw_value, '\{(Pa|Pb|TW)([0-9]+)\}', 'g') AS m
WHERE pv.raw_value LIKE '{P%' OR pv.raw_value LIKE '{T%';

DROP TABLE stg_line;
"""


def main():
    out = sys.stdout
    exps = sorted(d for d in os.listdir(DATASET_DIR)
                  if os.path.isdir(os.path.join(DATASET_DIR, d)))

    out.write("-- =====================================================================\n")
    out.write("-- CSE 412 Phase 2 - Data load (generated by generate_load_sql.py)\n")
    out.write("-- Run from the folder that contains the dataset directory:\n")
    out.write("--     psql -d fab_agent -f load_data.sql\n")
    out.write("-- =====================================================================\n")
    out.write("\\set ON_ERROR_STOP on\n\\timing on\nBEGIN;\n")
    out.write(PROCEDURE)

    out.write("\n-- EXPERIMENT rows (code = Pa-Pb-Tw-Rows)\n")
    for e in exps:
        pa, pb, tw, rows = (int(x) for x in e.split("-"))
        out.write(f"INSERT INTO experiment (experiment_code, num_pa, num_pb, num_tw, num_rows) "
                  f"VALUES ({q(e)}, {pa}, {pb}, {tw}, {rows});\n")

    out.write("\n-- COMPONENT rows\n")
    for cid, (name, cat, seg, st, letter, down) in COMPONENTS.items():
        out.write("INSERT INTO component (component_id, component_name, category, segment, "
                  "stage, assigned_letter, has_down_port) VALUES "
                  f"({q(cid)}, {q(name)}, {q(cat)}, {q(seg)}, {q(st)}, {q(letter)}, {q(down)});\n")

    for e in exps:
        out.write(f"\n-- ===== Experiment {e} =====\n")
        files = sorted(os.listdir(os.path.join(DATASET_DIR, e)))
        for f in files:
            path = f"{DATASET_DIR}/{e}/{f}"
            if f.endswith(".csv"):
                cid = f[:-4]
                if cid not in COMPONENTS:
                    raise SystemExit(f"Unknown component file {path}")
                out.write("TRUNCATE stg_line RESTART IDENTITY;\n")
                out.write(f"\\copy stg_line(line) FROM '{path}' WITH (FORMAT text, DELIMITER E'\\x01')\n")
                out.write(f"CALL load_staged_file({q(e)}, {q(cid)}, {q(f)});\n")
            elif f.endswith(".txt"):
                with open(os.path.join(DATASET_DIR, e, f), errors="replace") as fh:
                    n = sum(1 for _ in fh)
                out.write("INSERT INTO data_file (experiment_code, file_name, component_id, "
                          f"file_format, num_rows, num_columns) VALUES ({q(e)}, {q(f)}, NULL, 'txt', {n}, NULL);\n")

    out.write(POST)
    out.write("COMMIT;\nANALYZE;\n")


if __name__ == "__main__":
    main()
