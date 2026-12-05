-- P3: learned ranking, conformal calibration, Korean<->code lexicon (P0 appendix C.3)

CREATE TABLE ranker_models (
  ranker_id TEXT PRIMARY KEY,
  model_type TEXT NOT NULL,                 -- linear | lgbm
  dataset TEXT NOT NULL,                    -- training data reference(s)
  status TEXT NOT NULL CHECK (status IN ('trained','promoted','rejected','retired')),
  n_train INTEGER NOT NULL,
  metrics TEXT NOT NULL,                    -- cross-validated metrics, rule baseline and delta
  feature_importance TEXT NOT NULL,
  path TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE calibrations (
  calibration_id TEXT PRIMARY KEY,
  ranker_id TEXT NOT NULL REFERENCES ranker_models(ranker_id),
  alpha REAL NOT NULL,
  threshold REAL NOT NULL,                  -- nonconformity quantile q-hat
  temperature REAL NOT NULL,                -- softmax temperature over candidate scores
  max_set_size INTEGER NOT NULL,
  n_calibration INTEGER NOT NULL,
  empirical_coverage REAL,                  -- held-out (and later lineage) coverage
  created_at TEXT NOT NULL
);

CREATE TABLE lexicon_candidates (
  term_ko TEXT NOT NULL,
  term_code TEXT NOT NULL,
  cooccurrence INTEGER NOT NULL,
  pmi REAL NOT NULL,
  evidence TEXT NOT NULL,                   -- JSON list of item / ticket ids
  origin TEXT NOT NULL,                     -- history | bench:<dataset>
  status TEXT NOT NULL CHECK (status IN ('candidate','approved','rejected')),
  updated_at TEXT NOT NULL,
  PRIMARY KEY (term_ko, term_code)
);
