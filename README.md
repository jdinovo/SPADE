# SPADE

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
`scenario_config.json` and `mapping/mapping_config.json` files. Folders whose
names end in `-test` use `TEST_SEEDS`; other folders use `SEEDS`.

## Execution

1. Make the runner executable: `chmod +x ./run_spade.sh`
2. Precompute route schedules for all scenarios: `python3 prepare_route_schedules.py`.
   This writes deterministic density-specific route lists to each scenario's
   `mapping/route_schedule.json`, balancing vehicles across available incoming
   approaches and distinct starting points. Rerun it if a scenario's routes or
   application database changes.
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

- Records are generated at 10 Hz with vehicle, perception, and received-message data.
- Vehicle, traffic-light, and intersection/RSU identifiers are replaced with deterministic pseudonyms scoped to each run. Reprocessing the same run produces the same identifiers, while identifiers differ across runs; references in CAM, shared-perception, SPaT, and MAP data stay consistent.
- The latest CAM snapshot per transmitting vehicle is retained for 2 seconds by default (`--message-ttl-seconds` or `--cam-message-ttl-seconds`). The latest shared-perception snapshot per peer is retained for 1 second by default (`--shared-perception-ttl-seconds`); reports are kept grouped by peer rather than pooled across peers.
- Vehicle logs record `TL_PERCEPTION_ABSENT` whenever no relevant traffic light is perceived, preventing the processor from carrying an old camera observation forward as if it were current.
- Vehicle CSV logging starts within 100 m of the nearest MAP intersection and continues until the vehicle has passed it and is more than 100 m away.
- Attack schedules emit one attack tick in every five-second block with a randomized run phase; the processor checks for a 20% attack split (default tolerance: 5 percentage points).
- Replay, Sybil, and Impersonation use standalone RSUs; other attacks replace the traffic-light app.
- The processed record `label` is the active attack from `attack_labels.csv` at that simulation timestamp (timeline ground truth). `received_messages` separately records malicious messages received during the tick. These are different targets: an attack can remain active between message arrivals, and a message can be received on a tick boundary after the schedule changes. Use timeline labels to classify whether an attack is active; use receipt-derived labels only for the distinct task of detecting malicious-message arrivals.

### Processed Data Format

The processor writes one compact JSON array per vehicle, under directories
organized by scenario, attack class, seed, and condition. Each array entry is a
10 Hz record containing the vehicle state, onboard camera perception, shared
peer perception, MAP and SPaT data, received-message metadata, and the label.

Shared perceptions are encoded as positional arrays to avoid repeating long
vehicle, signal, and lane identifiers in every record. Each scenario run
contains a `_shared_perception_dictionary.dict` JSON sidecar with the run-scoped
identifier lists and the perception field order. In each record,
`shared_perceptions_by_peer` is a list of peers encoded as:

```text
[vehicle_index, vehicle_position, perceptions, age_seconds]
```

Each perception is an array whose fields, in order, are:

```text
[signal_index, lane_index, distance, angle_off_center,
 signal_red, signal_yellow, signal_green, camera_conf,
 cur_vis_score, conf_vis_weighted, report_count]
```

The indices refer to the `vehicles`, `signals`, and `lanes` lists in the
sidecar. A peer entry represents that peer's latest shared-perception snapshot;
its `perceptions` list contains the signal/lane reports in that snapshot.
`age_seconds` is the elapsed time since the snapshot was received by the
vehicle, bounded by the configured shared-perception freshness limit.
Consumers must read the sidecar and use the field order above to decode the
arrays.
