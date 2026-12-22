# [SPADE](https://spade.jamesdinovo.com/)

***SP**aT **A**ttack **D**etection and **E**valuation dataset*


## Requirements

- Java 17
- Maven 4.0.0
- [Eclipse MOSAIC 25.2](https://eclipse.dev/mosaic/docs/getting_started/)
- [SUMO 1.28.0](https://eclipse.dev/sumo/)
- Python 3 with `pyproj`

*Ensure Eclipse MOSAIC folder is placed next to the SPADE project folder as shown*
```
├── SPADE
│   ...
│   ├── application
│   ├── scenarios
│   │   ├── 2lane3way
│   │   ├── 2lane3way-test
│   │   └── ...
│   ├── README.md
│   └── run_spade.sh
├── eclipse-mosaic-25.2
│   ...
│   └── mosaic.sh
```

MOSAIC scenarios are each within their respective folders under `scenarios/`.
Java application code is contained within the `application` folder.
`run_spade.sh` discovers scenario folders in `scenarios/` by their
`scenario_config.json` and `mapping/mapping_config.json` files. The default
legacy seed assignment uses held-out seeds only for `-test` folders and
development seeds only for other folders.

## Execution

1. Make the runner executable: `chmod +x ./run_spade.sh`
2. Precompute route schedules for all scenarios: `python3 prepare_route_schedules.py`.
   This writes deterministic density-specific route lists to each scenario's
   `mapping/route_schedule.json`, balancing vehicles across available incoming
   approaches and distinct starting points. Rerun it if a scenario's routes,
   application database, or schedule generator changes.
3. Build and distribute the application jar: `./run_spade.sh build`
4. Preview the generated run plan: `DRY_RUN=1 ./run_spade.sh`
5. Run a smoke test with one low-density run per scenario and attack/benign class,
   using the first seed: `./run_spade.sh test`
6. Generate the full dataset: `./run_spade.sh`
7. Optionally compare density levels across scenarios with
   `./run_spade.sh density-test` or one scenario with
   `./run_spade.sh density-test 4lane4way`.
8. Clean up script metadata files: `./run_spade.sh clean`

## Processing Generated Data

After generating runs under `data/`, convert their application CSV logs into
SPADE records with:

```sh
python3 process_spade.py
```

By default, the script reads `data/` and writes per-vehicle JSON files to
`processed/spade_records/`. Use `--input` and `--output` to change these paths.
Each run is reprocessed on every invocation; input and output directories must
not overlap, and raw `_stale` directories are excluded.

- Output is organized by scenario, attack class, seed, and condition, with one
  10 Hz JSON record array per vehicle. Shared-perception arrays use a
  run-specific dictionary sidecar.
- Entity identifiers are deterministic pseudonyms within a run. Message
  arrivals and their receipt targets are kept separate; attack labels and
  target fields are for evaluation, not predictive input.
- Message snapshots expire after 2 seconds for CAM and 1 second for shared
  perception by default. Options are available to change these intervals.
- Attacks use randomized schedules and are simulation approximations.
  Attack/benign labels describe simulator state, not proof of malicious
  transmission or radio delivery.
- The runner regenerates selected runs and preserves replaced output under
  `<SPADE_DATA_DIR>.previous` (default `data.previous`). Set `SPADE_DATA_DIR`
  and `SPADE_STATE_DIR` to choose locations; runs include configuration and
  revision metadata for reproducibility.
- By default, `-test` scenarios use held-out seeds and other scenarios use
  development seeds. `SPADE_SEED_MODE=cross` runs both groups on every
  scenario; set `SPADE_HOLDOUT_SEEDS` explicitly and keep seed groups
  disjoint when evaluating models.
