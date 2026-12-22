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
Every invocation reprocesses its inputs rather than using completion caches.
For each run, generated files are staged before replacing that run's existing
processor-owned files. Stale processor-owned vehicle files and dictionaries
for runs no longer in the input are removed; unrelated filenames are retained.
If ownership of a processor-like filename cannot be established from its
dictionary or old completion metadata, processing stops without removing it.
Input and output directories must not overlap. Raw `_stale` directories are excluded.

- Records are generated at 10 Hz with vehicle, perception, and received-message data.
- Vehicle, traffic-light, and intersection/RSU identifiers are replaced with deterministic pseudonyms scoped to each run. Reprocessing the same run produces the same identifiers, while identifiers differ across runs; references in CAM, shared-perception, SPaT, and MAP data stay consistent.
- The latest CAM snapshot per transmitting vehicle is retained for 2 seconds by default (`--message-ttl-seconds` or `--cam-message-ttl-seconds`). The latest shared-perception snapshot per peer is retained for 1 second by default (`--shared-perception-ttl-seconds`); reports are kept grouped by peer rather than pooled across peers.
- Vehicle logs record `TL_PERCEPTION_ABSENT` whenever no relevant traffic light is perceived, preventing the processor from carrying an old camera observation forward as if it were current.
- Vehicle CSV logging starts within 100 m of the nearest MAP intersection and continues until the vehicle has passed it and is more than 100 m away.
- Attack schedules use randomized starts, durations, and cooldowns. The
  processor reports attack shares but does not assume a fixed share. It warns
  for attack labels in a BENIGN run, or an attack run with no observed active
  labels. An expected share can be checked explicitly using
  `--expected-attack-share 0.2 --split-tolerance 0.05`; `--strict-split`
  makes diagnostics fatal.
- Replay, Sybil, and Impersonation use standalone RSUs; other attacks replace the traffic-light app.
- The processed record `label` is the active attack from `attack_labels.csv` at
  that simulation timestamp. Receipt-derived and send-derived targets are
  separate; none of these labels may be used as predictive input.

### Processed Data Format

The processor writes one compact JSON array per vehicle, under directories
organized by scenario, attack class, seed, and condition. Each array entry is a
10 Hz record containing the vehicle state, onboard camera perception, shared
peer perception, MAP and SPaT data, arrival events, and targets.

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

### Message arrivals and targets

Processor version 8 retains the per-vehicle JSON array. Snapshot entries have
`record_kind: "snapshot"` and contain a `message_events` list of arrivals
in `(previous_tick, simulation_time_ns]`; the first snapshot also includes
earlier arrivals. Predictive event entries contain `receive_time_ns`, `message_type`, `message_id`,
`claimed_sender` (a run-scoped `kind` and pseudonymous `id`, or null), `payload`,
`payload_format`, and `association`. Multiple arrivals remain
separate even when their timestamps are equal. Identifiers are claims, not
authenticated physical transmitters. Use only arrivals received at or before
the prediction time.
For new raw logs, `payload_format: "full_content_v1"` means `payload` is a
one-element list containing the structured content recorded at receipt:

- `FullSpatm`: `message_time` and `intersections`, each with `intersection_id`,
  `status`, and `movements`. Movements include `signal_id`, `signal_state`, and
  `timing` with start, minimum, maximum, likely and next times and confidence.
- `CoopPercepMessage`: `message_time`, `vehicle_id`, latitude, longitude and
  `perceptions`. Each perception contains its time, signal ID, original XY and
  3D vector position, signal state and one-hot array, lane, distance, angle,
  camera confidence, visibility, and visibility-weighted confidence.
- `Cam`: `message_time`, `unit_id`, latitude/longitude/altitude `position`,
  base64 user-tag bytes, and complete exposed vehicle, RSU, or traffic-light
  awareness. Traffic-light awareness includes its group, lights and programs.
- `MapDataMessage`: `message_time` and intersection geometry including
  reference position, lane map keys, lane attributes and connections.

Each structured object also contains `type`. Fields exposed as null remain null;
non-finite floating values are strings (`"NaN"`, `"Infinity"`, or
`"-Infinity"`). Signal, vehicle, and intersection identifiers use the same
run-scoped pseudonyms as snapshots. A CAM source with non-vehicle or unknown
awareness uses the separate `unit` pseudonym namespace. A single intersection
claim is retained even when its movement or lane list is empty; multiple or
absent claims yield null. These identities are message claims, not proof of
physical transmission.

`payload_format: "logged_rows"` denotes older raw logs, where the available
fields remain in the previous list-of-rows form; fields that were not logged
are absent, rather than filled in with assumed values. Signal rows are retained
individually, including duplicates. `association: explicit_message_id` means
the logger explicitly recorded the ID with its content or payload rows.
`message_only` is a receipt header without linked content. Legacy rows without
explicit IDs remain separate as `legacy_unassociated_payload` with null ID.
Timestamp coincidence alone is not evidence of a link. Unknown message types
have header metadata only. Routing metadata, authenticated transmitter
identity, and encoded wire bytes are not part of this content representation.

Each snapshot's `targets.message_targets` aligns with `message_events` by
index. The matching target entry contains `received_malicious` and
`received_attack_type` from simulator receipt metadata, nullable
`sent_malicious` and `sent_attack_type`, and nullable
`receiver_observed_disagreement`. Null means unavailable, not false. The
per-receipt sent fields are currently always null: a run-wide attack-send ID
alone does not establish a unique send-to-receive association.
The disagreement is whether at least one comparable SPaT or shared-perception
signal phase disagrees with the observer's latest preceding onboard traffic
light observation for the same signal; null means none is comparable. It is an
observable inconsistency, not evidence that a message is malicious. Simulator
labels and target fields must never be supplied as model features. `run_id`
contains the run's attack-class directory and is an identifier, not a feature;
exclude it from predictive input. Entity and message identifiers also require
careful handling to avoid memorizing run-specific identities.

The existing snapshot `label` remains the attack-active timeline target.
The old `received_messages` field is replaced by the logically separated
`message_events` and `targets`. `targets.sent_attacks` lists attack send API
returns in the snapshot interval (including earlier sends in the first
snapshot), or null if no sent log exists. These are run-level events, not
observations of this vehicle; sends after the vehicle's last record are not
included. They do not establish delivery, and absence is not a benign-message
label. Existing CSVs cannot recover payload IDs
or source metadata that the logger did not record; regenerate runs to obtain
the explicit associations.

If arrivals occur after the last 10 Hz tick, one final `record_kind: "event_tail"`
entry holds them with their exact receive times. Its `simulation_time_ns` is the
last such receive time, `label` is null, and vehicle/snapshot fields are absent.
It is not a snapshot and cannot be fed to a 10 Hz model as one. Process its
events by individual receive time; none was observable at the last snapshot.

Generated attacks use a common 100 ms scheduler with random initial delay
(0–5 s), attack duration (0.1–0.4 s), and cooldown (0.4–1.6 s). Replay selects
the latest available captured SPaT at least 5–60 s old, retaining at most 61 s
and 20,000 captures. An attempt is skipped if its selected age has no eligible
capture. Impersonation modifies a random subset of a recent template, always
changing at least one red/green movement; it skips templates without eligible
movements. Sybil uses one to three persistent claimed
identities and approximate moving reported positions. These are simulation
approximations, not authenticated identities or physical vehicle trajectories.
Benign SPaT scheduling independently skips 5% of emissions and uses a recent
older SPaT for 5%; skips are transmitter-side omissions, not a radio-loss model.
Natural camera/message disagreement is not a malicious label.

The runner regenerates every selected run; old `.done` markers are ignored.
Before replacing a run, it moves its previous directory, including any
additional files it contains, into a unique directory under
`<SPADE_DATA_DIR>.previous` (default `data.previous`), outside the raw input
tree. Existing MOSAIC log-root contents and stale run logs are also preserved
there. The runner does not resume a partially completed batch, so restarting
regenerates runs already completed in that batch. Set `SPADE_DATA_DIR` and
`SPADE_STATE_DIR` to choose output and state locations. Each run records the
Git revision, working-tree status and tracked generator patch,
run parameters, used scenario/application/mapping configs, and available
application JAR hashes alongside each run.
The same code, dependencies, configuration and seeds are required to reproduce
a run; preserve the hashed JARs and external simulator dependencies separately.
Untracked Java sources under `application/src/main` are copied alongside the
tracked patch; other untracked dependencies must be archived separately.
Existing outputs require no migration. Processor v8 changes record
contents, so older notebook consumers must be adapted before using new output.
Compressed size depends on the generated data and has not been guaranteed.

Set `SPADE_SEED_MODE=cross` to run both development and held-out seeds on every
scenario, rather than coupling seed group to the `-test` suffix. The default
development seeds are `956060311 441439018 326601683 950894839`. Legacy mode
defaults to held-out seed `561603393`, which has already been used in prior
test runs. Cross mode requires `SPADE_HOLDOUT_SEEDS` explicitly: choose seeds
not used for development or previous evaluations. Override the development
group with `SPADE_DEVELOPMENT_SEEDS`; both space-separated groups must be
nonempty, disjoint non-negative integers without leading zeros. For example,
after setting `FRESH_HOLDOUT_SEED` to a seed that has not been used:

```sh
SPADE_DATA_DIR=data-cross SPADE_STATE_DIR=.run-state-cross \
  SPADE_SEED_MODE=cross SPADE_HOLDOUT_SEEDS="$FRESH_HOLDOUT_SEED" ./run_spade.sh
```

The resulting scenario and seed directories support separate development-map /
development-seed, development-map / held-out-seed, held-out-map /
development-seed, and held-out-map / held-out-seed evaluations. The groups
must still be assigned deliberately during model splitting; the `-test` suffix
alone does not establish that the maps are statistically independent. In
`test` and `density-test` modes, only the first seed from each group is used.

Standalone attack RSU positions vary by seed within 20 m of the intersection
independently of attack class. Replacement attacks remain attached to the
traffic light, while replay, Sybil and impersonation use standalone RSUs; this
remaining placement difference can correlate with attack class.
