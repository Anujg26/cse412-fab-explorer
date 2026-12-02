-- =====================================================================
-- CSE 412 Phase 2 - DEMO PART 3b: application SELECT queries
-- Each query answers one of the example questions in the proposal.
-- Run one at a time in psql (or: psql -d fab_agent -f queries.sql)
--
-- How metrics are stored: transducers (trd = Diffusion, tri = Implantation,
-- trl = Lithography, tr = whole Mini-Fab) keep running state variables
-- compute_TA_<X> (average turnaround) and compute_Thru_<X> (throughput).
-- The value at the LAST observation of a run is the final result for that
-- experiment; it matches the simulator's log.txt.
-- =====================================================================
\x off

-- ---------------------------------------------------------------------
-- Q1. "Which machine spends the largest share of its cycle in the load
--      phase vs. the processing phase?"
-- Operations: time-interval arithmetic (LEAD), grouped aggregation,
--             conditional aggregation, join, ranking
-- ---------------------------------------------------------------------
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
SELECT component_name, stage,
       ROUND((100 * SUM(total_time) FILTER (WHERE phase_group = 'loading')
                  / SUM(total_time))::NUMERIC, 1) AS pct_loading,
       ROUND((100 * SUM(total_time) FILTER (WHERE phase_group = 'processing')
                  / SUM(total_time))::NUMERIC, 1) AS pct_processing,
       ROUND((SUM(total_time) FILTER (WHERE phase_group = 'loading')
            / SUM(total_time) FILTER (WHERE phase_group = 'processing'))::NUMERIC, 3) AS load_to_process_ratio,
       RANK() OVER (ORDER BY SUM(total_time) FILTER (WHERE phase_group = 'loading')
                           / SUM(total_time) FILTER (WHERE phase_group = 'processing') DESC) AS rank
FROM per_machine
GROUP BY component_name, stage
ORDER BY rank;

-- ---------------------------------------------------------------------
-- Q2. "What's the average turnaround time for machine E across the six
--      experiments with the highest Tw wafer counts?"
-- Operations: ranking (RANK), filtering on experiment configuration,
--             multi-table join, grouped aggregation
-- Note: experiments tied at rank 6 are all kept (RANK), so 7 rows qualify.
-- ---------------------------------------------------------------------
WITH ranked AS (
    SELECT experiment_code, num_tw,
           RANK() OVER (ORDER BY num_tw DESC) AS tw_rank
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
ORDER BY r.tw_rank, r.experiment_code;

-- Same question, collapsed to the single averages
WITH top_tw AS (
    SELECT experiment_code FROM experiment
    ORDER BY num_tw DESC
    FETCH FIRST 6 ROWS WITH TIES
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
SELECT f.stage, COUNT(*) AS experiments,
       ROUND(AVG(f.avg_turnaround)::NUMERIC, 2) AS avg_turnaround_machine_e
FROM final_ta f
JOIN top_tw USING (experiment_code)
GROUP BY f.stage
ORDER BY f.stage;

-- ---------------------------------------------------------------------
-- Q3. "Compare throughput of coordinator CoAB vs. CoE for the 6-9-3-701
--      experiment."
-- CoAB is measured by the Diffusion transducer (steps 1 and 5),
-- CoE by the Lithography transducer (steps 3 and 6).
-- Operations: filtering on experiment, join, lookup of final values
-- ---------------------------------------------------------------------
SELECT stage, coordinator, step, throughput_wafers_per_min,
       ROUND((throughput_wafers_per_min * 60 * 24)::NUMERIC, 3) AS wafers_per_day
FROM (
    SELECT DISTINCT ON (c.stage, pv.variable_name)
           c.stage,
           CASE WHEN c.segment = 'Diffusion' THEN 'CoAB' ELSE 'CoE' END AS coordinator,
           'step ' || substring(pv.variable_name FROM '[0-9]+$') AS step,
           pv.numeric_value AS throughput_wafers_per_min
    FROM port_value pv
    JOIN component c USING (component_id)
    WHERE pv.experiment_code = '6-9-3-701'
      AND c.category = 'transducer'
      AND c.segment IN ('Diffusion', 'Lithography')
      AND pv.variable_name LIKE 'compute_Thru_coo%'
    ORDER BY c.stage, pv.variable_name, pv.obs_seq DESC
) final_values
ORDER BY stage, coordinator, step;

-- ---------------------------------------------------------------------
-- Q4. "How does turnaround time change as the number of Pb wafers
--      increases across experiments?"
-- Uses the whole-factory (Mini-Fab) transducer.
-- Operations: cross-experiment comparison, grouped aggregation
-- ---------------------------------------------------------------------
WITH factory_ta AS (
    SELECT DISTINCT ON (pv.experiment_code)
           pv.experiment_code, pv.numeric_value AS avg_turnaround
    FROM port_value pv
    WHERE pv.component_id = 'tr' AND pv.variable_name = 'compute_TA'
    ORDER BY pv.experiment_code, pv.obs_seq DESC
)
SELECT e.num_pb,
       COUNT(*) AS experiments,
       STRING_AGG(e.experiment_code, ', ' ORDER BY e.experiment_code) AS experiment_codes,
       ROUND(AVG(f.avg_turnaround)::NUMERIC, 1) AS avg_factory_turnaround,
       ROUND(MIN(f.avg_turnaround)::NUMERIC, 1) AS min_ta,
       ROUND(MAX(f.avg_turnaround)::NUMERIC, 1) AS max_ta
FROM experiment e
JOIN factory_ta f USING (experiment_code)
GROUP BY e.num_pb
ORDER BY e.num_pb;

-- ---------------------------------------------------------------------
-- Q5. "For stage-2's Lithography segment, what's the turnaround time
--      compared to stage-1's?"
-- Operations: SELF-JOIN (stage 1 row vs stage 2 row), arithmetic
-- ---------------------------------------------------------------------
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
       ROUND(s1.ta::NUMERIC, 1)             AS stage1_ta,
       ROUND(s2.ta::NUMERIC, 1)             AS stage2_ta,
       ROUND((s2.ta - s1.ta)::NUMERIC, 1)   AS difference,
       ROUND((s2.ta / NULLIF(s1.ta, 0))::NUMERIC, 2) AS ratio
FROM litho s1
JOIN litho s2 ON s1.experiment_code = s2.experiment_code
             AND s1.stage = 1 AND s2.stage = 2
ORDER BY ratio DESC;

-- ---------------------------------------------------------------------
-- Q6. "Show me the throughput trajectory over simulated time for
--      machine A in experiment 12-18-6-1541."
-- Only the points where the value changes (a piecewise-constant trajectory).
-- NOTE: this experiment has no trd1.csv in the dataset, so only the stage-2
-- trajectory exists (see Q9). Change the code to e.g. '6-9-3-701' to see both.
-- Operations: join to OBSERVATION for time, window function (LAG)
-- ---------------------------------------------------------------------
WITH series AS (
    SELECT c.stage, o.simulation_time, pv.numeric_value AS throughput,
           LAG(pv.numeric_value) OVER (PARTITION BY c.stage ORDER BY pv.obs_seq) AS prev_value
    FROM port_value pv
    JOIN observation o USING (experiment_code, component_id, obs_seq)
    JOIN component c   USING (component_id)
    WHERE pv.experiment_code = '12-18-6-1541'
      AND c.category = 'transducer' AND c.segment = 'Diffusion'
      AND pv.variable_name = 'compute_Thru_A'
)
SELECT stage, ROUND(simulation_time::NUMERIC, 2) AS sim_time_min, throughput
FROM series
WHERE prev_value IS DISTINCT FROM throughput
ORDER BY stage, simulation_time;

-- ---------------------------------------------------------------------
-- Q7. trace_lot: "Where did wafer Pb0 go in experiment 6-9-3-701?"
-- Every port event (input/output) that carried the wafer, in time order.
-- Operations: 4-table join, pattern matching, filtering
-- ---------------------------------------------------------------------
SELECT ROUND(o.simulation_time::NUMERIC, 2) AS sim_time_min,
       c.stage, c.segment, c.component_name,
       cv.variable_type AS direction, pv.variable_name AS port,
       o.phase AS phase_after_event,
       pv.raw_value AS lot_contents
FROM port_value pv
JOIN component_variable cv USING (component_id, variable_name)
JOIN component c          USING (component_id)
JOIN observation o        USING (experiment_code, component_id, obs_seq)
WHERE pv.experiment_code = '6-9-3-701'
  AND pv.raw_value LIKE '%{Pb0}%'
  AND cv.variable_type IN ('input', 'output')
  AND c.category IN ('machine', 'coordinator')
ORDER BY o.simulation_time, pv.obs_seq, c.stage;

-- ---------------------------------------------------------------------
-- Q8. Data-file / metadata lookup: "Which files make up experiment
--      12-24-0-1417, and which components does each describe?"
-- ---------------------------------------------------------------------
SELECT d.file_name, d.file_format, d.num_rows, d.num_columns,
       c.component_name, c.category, c.segment, c.stage
FROM data_file d
LEFT JOIN component c USING (component_id)
WHERE d.experiment_code = '12-24-0-1417'
ORDER BY c.category NULLS FIRST, c.stage, d.file_name;

-- ---------------------------------------------------------------------
-- Q9. Data-quality lookup: "Which experiments are missing a component
--      file that the other experiments have?"
-- Operations: CROSS JOIN + NOT EXISTS (anti-join)
-- ---------------------------------------------------------------------
SELECT e.experiment_code, c.component_id, c.component_name, c.stage
FROM experiment e
CROSS JOIN component c
WHERE c.category <> 'generator'
  AND NOT EXISTS (SELECT 1 FROM component_run r
                  WHERE r.experiment_code = e.experiment_code
                    AND r.component_id = c.component_id)
ORDER BY e.experiment_code, c.component_id;
