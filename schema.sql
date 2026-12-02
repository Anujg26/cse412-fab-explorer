

DROP TABLE IF EXISTS wafer, data_file, port_value, component_variable,
                     observation, component_run, component, experiment CASCADE;
CREATE TABLE experiment (
    experiment_code  VARCHAR(20) PRIMARY KEY,
    num_pa           INTEGER NOT NULL CHECK (num_pa >= 0),
    num_pb           INTEGER NOT NULL CHECK (num_pb >= 0),
    num_tw           INTEGER NOT NULL CHECK (num_tw >= 0),
    num_rows         INTEGER NOT NULL CHECK (num_rows > 0)
);

CREATE TABLE component (
    component_id     VARCHAR(10) PRIMARY KEY,      
    component_name   VARCHAR(40) NOT NULL,             
    category         VARCHAR(12) NOT NULL
                     CHECK (category IN ('machine','coordinator','transducer','generator')),
    segment          VARCHAR(12)
                     CHECK (segment IN ('Diffusion','Implantation','Lithography','Mini-Fab')),
    stage            SMALLINT CHECK (stage IN (1, 2)),  -- NULL = factory-wide component
    assigned_letter  CHAR(1),                           -- machine letter A..G, NULL otherwise
    has_down_port    BOOLEAN NOT NULL DEFAULT FALSE,
    CHECK (category <> 'machine' OR assigned_letter IS NOT NULL)
);

CREATE TABLE component_run (
    experiment_code  VARCHAR(20) NOT NULL REFERENCES experiment ON DELETE CASCADE,
    component_id     VARCHAR(10) NOT NULL REFERENCES component  ON DELETE CASCADE,
    PRIMARY KEY (experiment_code, component_id)
);


CREATE TABLE observation (
    experiment_code  VARCHAR(20) NOT NULL,
    component_id     VARCHAR(10) NOT NULL,
    obs_seq          INTEGER     NOT NULL CHECK (obs_seq >= 0),
    simulation_time  DOUBLE PRECISION NOT NULL CHECK (simulation_time >= 0),
    phase            VARCHAR(20),                      
    sigma            DOUBLE PRECISION,                  
    t_last           DOUBLE PRECISION,                  
    t_next           DOUBLE PRECISION,                  
    PRIMARY KEY (experiment_code, component_id, obs_seq),
    FOREIGN KEY (experiment_code, component_id)
        REFERENCES component_run ON DELETE CASCADE
);

CREATE TABLE component_variable (
    component_id     VARCHAR(10) NOT NULL REFERENCES component ON DELETE CASCADE,
    variable_name    VARCHAR(40) NOT NULL,
    variable_type    VARCHAR(6)  NOT NULL CHECK (variable_type IN ('input','output','state')),
    value_kind       VARCHAR(7)  CHECK (value_kind IN ('numeric','wafers','text')),
    PRIMARY KEY (component_id, variable_name)
);


CREATE TABLE port_value (
    experiment_code  VARCHAR(20) NOT NULL,
    component_id     VARCHAR(10) NOT NULL,
    obs_seq          INTEGER     NOT NULL,
    variable_name    VARCHAR(40) NOT NULL,
    raw_value        TEXT        NOT NULL,
    numeric_value    DOUBLE PRECISION,
    PRIMARY KEY (experiment_code, component_id, obs_seq, variable_name),
    FOREIGN KEY (experiment_code, component_id, obs_seq)
        REFERENCES observation ON DELETE CASCADE,
    FOREIGN KEY (component_id, variable_name)
        REFERENCES component_variable ON DELETE CASCADE
);


CREATE TABLE data_file (
    experiment_code  VARCHAR(20) NOT NULL REFERENCES experiment ON DELETE CASCADE,
    file_name        VARCHAR(40) NOT NULL,
    component_id     VARCHAR(10),
    file_format      VARCHAR(4)  NOT NULL CHECK (file_format IN ('csv','txt')),
    num_rows         INTEGER     NOT NULL CHECK (num_rows >= 0),
    num_columns      SMALLINT    CHECK (num_columns > 0),
    PRIMARY KEY (experiment_code, file_name),
    FOREIGN KEY (experiment_code, component_id)
        REFERENCES component_run ON DELETE CASCADE
);


CREATE TABLE wafer (
    experiment_code  VARCHAR(20) NOT NULL REFERENCES experiment ON DELETE CASCADE,
    wafer_label      VARCHAR(8)  NOT NULL,              -- 'Pb7'
    product_type     VARCHAR(2)  NOT NULL CHECK (product_type IN ('Pa','Pb','TW')),
    wafer_no         INTEGER     NOT NULL CHECK (wafer_no >= 0),
    PRIMARY KEY (experiment_code, wafer_label)
);

CREATE INDEX idx_run_component   ON component_run (component_id);
CREATE INDEX idx_obs_time        ON observation (experiment_code, simulation_time);
CREATE INDEX idx_obs_component   ON observation (component_id, phase);
CREATE INDEX idx_pv_variable     ON port_value (component_id, variable_name);
