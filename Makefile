.PHONY: install run ingest build test model forecast report clean lint

install:
	python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"

run:        ; .venv/bin/vayu run
ingest:     ; .venv/bin/vayu ingest
build:      ; .venv/bin/vayu build
quality:    ; .venv/bin/vayu test
model:      ; .venv/bin/vayu model
forecast:   ; .venv/bin/vayu forecast
report:     ; .venv/bin/vayu report && open reports/dashboard.html

test:       ; .venv/bin/pytest

# Rebuild everything downstream of the raw Parquet without re-downloading.
refresh:    ; .venv/bin/vayu run --skip-ingest

clean:
	rm -rf data/warehouse/*.duckdb reports/*.html reports/*.csv reports/*.parquet reports/*.json
