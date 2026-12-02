
-- show nulls as (null)
\pset null '(null)'

-- the tables and the data loaded by sample_data.sql
\echo '>>> PART 2 - the loaded tables'
\dt
SELECT * FROM experiment;
SELECT * FROM component;             -- machines, coordinators etc
SELECT * FROM component_run;         -- Which comp ran in which exp
SELECT * FROM observation;
SELECT * FROM component_variable;
SELECT * FROM port_value;            -- wafer moves + turnaround vals
SELECT * FROM data_file;
SELECT * FROM wafer;


-- 1. INSERT: register a new experiment, its component runs, and its
--    first two observations for machine A (stage 1)
\echo '>>> 1. INSERT - new rows added'
INSERT INTO experiment (experiment_code, num_pa, num_pb, num_tw, num_rows)
VALUES ('3-6-3-400', 3, 6, 3, 400)                                          -- 3 Pa, 6 Pb, 3 Tw
RETURNING *;

INSERT INTO component_run (experiment_code, component_id)
VALUES ('3-6-3-400', 'a1'), ('3-6-3-400', 'ab1'), ('3-6-3-400', 'trd1')     -- machine A, CoAB, transducer
RETURNING *;

INSERT INTO observation (experiment_code, component_id, obs_seq, simulation_time,
                         phase, sigma, t_last, t_next)
VALUES ('3-6-3-400', 'a1', 0, 0.0, 'idle', 'Infinity', 0.0, 'Infinity'),           -- starts idle
       ('3-6-3-400', 'a1', 1, 0.0, 'loading', 20.0, 0.0, 20.0)                     -- then loading 20 min
RETURNING *;

-- 2. UPDATE: the plan changes to 6 Tw wafers, and the loading phase
--    took 21.5 minutes instead of 20
\echo '>>> 2. UPDATE - before'
SELECT * FROM experiment  WHERE experiment_code = '3-6-3-400';
SELECT * FROM observation WHERE experiment_code = '3-6-3-400' ORDER BY obs_seq;

-- after the change, RETURNING shows only the changed rows
\echo '>>> 2. UPDATE - after (changed rows)'
UPDATE experiment
SET    num_tw = 6                               -- Tw 3 -> 6
WHERE  experiment_code = '3-6-3-400'
RETURNING *;

UPDATE observation
SET    sigma = 21.5,                            -- 20 -> 21.5
       t_next = simulation_time + 21.5          -- Next event moves too
WHERE  experiment_code = '3-6-3-400' AND component_id = 'a1' AND phase = 'loading'
RETURNING *;

-- 3. DELETE: remove the experiment; ON DELETE CASCADE removes its
--    component runs and observations automatically
\echo '>>> 3. DELETE - rows that will be deleted'
SELECT * FROM experiment    WHERE experiment_code = '3-6-3-400';
SELECT * FROM component_run WHERE experiment_code = '3-6-3-400';
SELECT * FROM observation   WHERE experiment_code = '3-6-3-400' ORDER BY obs_seq;

DELETE FROM experiment WHERE experiment_code = '3-6-3-400'      -- cascade does the rest
RETURNING *;

-- check nothing is left
\echo '>>> 3. DELETE - rows left'
SELECT (SELECT COUNT(*) FROM experiment    WHERE experiment_code = '3-6-3-400') AS experiments_left,
       (SELECT COUNT(*) FROM component_run WHERE experiment_code = '3-6-3-400') AS runs_left,
       (SELECT COUNT(*) FROM observation   WHERE experiment_code = '3-6-3-400') AS observations_left;

-- 4. SELECT (Q1): "Which machine spends the largest share of its cycle in the load
--  phase vs. the processing phase?"
\echo '>>> 4. SELECT Q1 - load vs processing share per machine'

WITH intervals AS (                                                                     -- time spent per phase
    SELECT o.component_id,
           CASE WHEN o.phase LIKE 'busy%' THEN 'processing' ELSE o.phase END AS phase_group,   -- busy_1, busy_2.. = processing
           LEAD(o.simulation_time) OVER (PARTITION BY o.experiment_code, o.component_id
                                         ORDER BY o.obs_seq) - o.simulation_time AS duration   -- next time minus this time
    FROM observation o
    JOIN component c USING (component_id)
    WHERE c.category = 'machine'                                                        -- Machines only
),
per_machine AS (                                                                        -- totals per machine
    SELECT c.component_name, c.stage, i.phase_group, SUM(i.duration) AS total_time
    FROM intervals i
    JOIN component c USING (component_id)
    WHERE i.phase_group <> 'idle' AND i.duration > 0                                    -- skip idle
    GROUP BY c.component_name, c.stage, i.phase_group
)
SELECT component_name, stage,
       ROUND((100 * SUM(total_time) FILTER (WHERE phase_group = 'loading')
                  / SUM(total_time))::NUMERIC, 1) AS pct_loading,
       ROUND((100 * SUM(total_time) FILTER (WHERE phase_group = 'processing')
                  / SUM(total_time))::NUMERIC, 1) AS pct_processing,
       ROUND((SUM(total_time) FILTER (WHERE phase_group = 'loading')
            / SUM(total_time) FILTER (WHERE phase_group = 'processing'))::NUMERIC, 3) AS load_to_process_ratio,
       RANK() OVER (ORDER BY SUM(total_time) FILTER (WHERE phase_group = 'loading')     -- Rank by ratio
                           / SUM(total_time) FILTER (WHERE phase_group = 'processing') DESC) AS rank
FROM per_machine
GROUP BY component_name, stage
ORDER BY rank;

-- 5. SELECT (Q2): "What's the average turnaround time for machine E across the six experiments with the highest Tw wafer counts?"
\echo '>>> 5. SELECT Q2 - machine E turnaround, top Tw experiments'
WITH ranked AS (
    SELECT experiment_code, num_tw,
           RANK() OVER (ORDER BY num_tw DESC) AS tw_rank                -- Most Tw = rank 1
    FROM experiment
),
final_ta AS (                                                           -- last turnaround value
    SELECT DISTINCT ON (pv.experiment_code, c.stage)
           pv.experiment_code, c.stage, pv.numeric_value AS avg_turnaround
    FROM port_value pv
    JOIN component c USING (component_id)
    WHERE c.category = 'transducer' AND c.segment = 'Lithography'
      AND pv.variable_name = 'compute_TA_E'                             -- machine E turnaround
    ORDER BY pv.experiment_code, c.stage, pv.obs_seq DESC               -- latest row first
)
SELECT r.tw_rank, r.experiment_code, r.num_tw,
       ROUND(MAX(f.avg_turnaround) FILTER (WHERE f.stage = 1)::NUMERIC, 2) AS machine_e_stage1,
       ROUND(MAX(f.avg_turnaround) FILTER (WHERE f.stage = 2)::NUMERIC, 2) AS machine_e_stage2
FROM ranked r
JOIN final_ta f USING (experiment_code)
WHERE r.tw_rank <= 6                                                    -- Top 6 only (ties kept)
GROUP BY r.tw_rank, r.experiment_code, r.num_tw
ORDER BY r.tw_rank, r.experiment_code;
