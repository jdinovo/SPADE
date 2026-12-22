#!/usr/bin/env bash
# run_spade.sh - run every SPADE scenario x class x seed x visibility x density
# through Eclipse MOSAIC, then collect each run's output into
#   data/<scenario>/<class>/<seed>/<density>-den_<visibility>-vis/
# Run from the repo root (the directory containing the scenario folders).
#
# Scenario folders are discovered automatically. Folders ending in "-test"
# use held-out seeds by default; SPADE_SEED_MODE=cross crosses both seed
# groups with all scenario folders.
#
# Usage:  ./run_spade.sh                 # build the jar, then regenerate every run
#         DRY_RUN=1 ./run_spade.sh       # generate configs to a temp file, print plan, run nothing
#         ./run_spade.sh test            # low density, first seed of each applicable group
#         ./run_spade.sh density-test [scenario] # compare all densities across scenarios or one selected scenario
#         python3 prepare_route_schedules.py   # precompute scenario route schedules
#         ./run_spade.sh build           # compile application/ and copy the jar into every <scenario>/application/
#         SKIP_BUILD=1 ./run_spade.sh    # run without rebuilding the jar first
#         ./run_spade.sh clean           # restore configs and delete .orig files

set -uo pipefail

MODE="${1:-run}"
REPO_ROOT="$(pwd)"
SCENARIO_ROOT="$REPO_ROOT/scenarios"
MOSAIC="${MOSAIC:-../eclipse-mosaic-25.2/mosaic.sh}"
DRY_RUN="${DRY_RUN:-0}"
SKIP_BUILD="${SKIP_BUILD:-0}"
MVN_DIR="application"
STATE_DIR="${SPADE_STATE_DIR:-.run_state}"
if [[ ! "$STATE_DIR" =~ ^[a-zA-Z0-9._-]+$ || "$STATE_DIR" == "." || "$STATE_DIR" == ".." ]]; then
  echo "ERROR: SPADE_STATE_DIR must be a single directory name" >&2
  exit 1
fi
DATA_DIR="data"
declare -A ARRIVAL_WINDOWS=( [low]=30 [medium]=30 [high]=30 )
LOGGING_RADIUS_M=100
ESTIMATED_SPEED_MPS=13.9
SIMULATION_CLEARANCE_SECONDS=180
BASE_OUTPUT_DATA_DIR="${SPADE_DATA_DIR:-$DATA_DIR}"
OUTPUT_DATA_DIR="$BASE_OUTPUT_DATA_DIR"
if [[ "$MODE" == "density-test" ]]; then
  OUTPUT_DATA_DIR="$OUTPUT_DATA_DIR/density-test"
fi

SCENARIOS=()
shopt -s nullglob
for config in "$SCENARIO_ROOT"/*/scenario_config.json; do
  scenario_dir="${config%/scenario_config.json}"
  [[ -f "$scenario_dir/mapping/mapping_config.json" ]] || continue
  SCENARIOS+=("${scenario_dir##*/}")
done
shopt -u nullglob
if [[ ${#SCENARIOS[@]} -eq 0 ]]; then
  echo "ERROR: no scenario folders found under $SCENARIO_ROOT" >&2
  exit 1
fi
if [[ "$MODE" == "density-test" ]]; then
  density_scenario="${2:-}"
  if [[ -n "$density_scenario" ]]; then
    if [[ ! " ${SCENARIOS[*]} " =~ " ${density_scenario} " ]]; then
      echo "ERROR: scenario '$density_scenario' not found under $SCENARIO_ROOT" >&2
      exit 1
    fi
    SCENARIOS=("$density_scenario")
  fi
fi
python3 "$REPO_ROOT/prepare_route_schedules.py" --check "${SCENARIOS[@]}" || exit 1

SEED_MODE="${SPADE_SEED_MODE:-legacy}"
if [[ "$SEED_MODE" != "legacy" && "$SEED_MODE" != "cross" ]]; then
  echo "ERROR: SPADE_SEED_MODE must be legacy or cross" >&2
  exit 1
fi
if [[ "$SEED_MODE" == "cross" && -z "${SPADE_HOLDOUT_SEEDS:-}" ]]; then
  echo "ERROR: cross mode requires explicitly selected fresh SPADE_HOLDOUT_SEEDS" >&2
  exit 1
fi
read -r -a SEEDS <<< "${SPADE_DEVELOPMENT_SEEDS:-956060311 441439018 326601683 950894839}"
read -r -a TEST_SEEDS <<< "${SPADE_HOLDOUT_SEEDS:-561603393}"
declare -A seen_seeds=()
for seed in "${SEEDS[@]}" "${TEST_SEEDS[@]}"; do
  if [[ ! "$seed" =~ ^(0|[1-9][0-9]*)$ || -n "${seen_seeds[$seed]:-}" ]]; then
    echo "ERROR: seed groups must contain distinct non-negative integer seeds without leading zeros" >&2
    exit 1
  fi
  seen_seeds[$seed]=1
done
if [[ ${#SEEDS[@]} -eq 0 || ${#TEST_SEEDS[@]} -eq 0 ]]; then
  echo "ERROR: both seed groups must be nonempty" >&2
  exit 1
fi
VISIBILITIES=(0.95 0.6 0.1)
DENSITIES=(low medium high)
declare -A VIS_LABEL=( [0.95]=high [0.6]=medium [0.1]=low )

declare -A CLASSES=(
  [BENIGN]="org.example.RsuSpatApp"
  [FALSE_STATE]="org.example.attacks.TamperSpatApp"
  [REPLAY]="org.example.attacks.ReplaySpatApp"
  [TIMING_MANIP]="org.example.attacks.TimingSpatApp"
  [SYBIL]="org.example.attacks.SybilSpatApp"
  [DOS]="org.example.attacks.DosSpatApp"
  [IMPERSONATION]="org.example.attacks.ImpersonationSpatApp"
)
ORDER=(BENIGN FALSE_STATE REPLAY TIMING_MANIP SYBIL DOS IMPERSONATION)

# Smoke-test one run for every scenario/class combination, using the first
# seed for each scenario type and the first configured visibility.
if [[ "$MODE" == "test" ]]; then
  SEEDS=("${SEEDS[0]}")
  TEST_SEEDS=("${TEST_SEEDS[0]}")
  VISIBILITIES=("${VISIBILITIES[0]}")
  DENSITIES=(low)
elif [[ "$MODE" == "density-test" ]]; then
  SEEDS=("${SEEDS[0]}")
  TEST_SEEDS=("${TEST_SEEDS[0]}")
  VISIBILITIES=("${VISIBILITIES[0]}")
  ORDER=(BENIGN)
fi

# ---------------------------------------------------------------------------
# restore / cleanup helpers
# ---------------------------------------------------------------------------
# Put every config back and re-enable visualization.
restore_configs() {
  for s in "${SCENARIOS[@]}"; do
    for f in mapping/mapping_config.json scenario_config.json; do
      [[ -f "$SCENARIO_ROOT/$s/$f.orig" ]] && cp "$SCENARIO_ROOT/$s/$f.orig" "$SCENARIO_ROOT/$s/$f"
    done
    [[ -f "$SCENARIO_ROOT/$s/sumo/sumo_config.json.disabled" ]] && \
      mv -f "$SCENARIO_ROOT/$s/sumo/sumo_config.json.disabled" "$SCENARIO_ROOT/$s/sumo/sumo_config.json"
  done
}

# Delete the .orig backups (only call after restore_configs).
remove_orig() {
  for s in "${SCENARIOS[@]}"; do
    rm -f "$SCENARIO_ROOT/$s/mapping/mapping_config.json.orig" "$SCENARIO_ROOT/$s/scenario_config.json.orig"
  done
}

# "clean" command: restore, then remove .orig files.
if [[ "$MODE" == "clean" ]]; then
  restore_configs
  remove_orig
  echo "Cleaned: configs restored and .orig files removed; run state and logs retained."
  exit 0
fi

# ---------------------------------------------------------------------------
# jar build
# ---------------------------------------------------------------------------
# build_jar: compile the Java project and copy the jar into every scenario's application dir
build_jar() {
  command -v mvn >/dev/null || { echo "ERROR: mvn not found"; return 1; }
  [[ -f "$REPO_ROOT/$MVN_DIR/pom.xml" ]] || { echo "ERROR: $MVN_DIR/pom.xml missing"; return 1; }

  echo "Building $MVN_DIR ..."
  ( cd "$REPO_ROOT/$MVN_DIR" && mvn clean package ) \
    || { echo "ERROR: maven build failed"; return 1; }

  local jars=() j
  for j in "$REPO_ROOT/$MVN_DIR"/target/*.jar; do
    [[ -f "$j" ]] || continue
    [[ "$(basename "$j")" == original-* ]] && continue   # shade plugin's unshaded copy
    jars+=("$j")
  done
  if [[ ${#jars[@]} -ne 1 ]]; then
    echo "ERROR: expected exactly one jar in $MVN_DIR/target/, found ${#jars[@]}:"
    printf '  %s\n' "${jars[@]}"
    return 1
  fi

  local s
  for s in "${SCENARIOS[@]}"; do
    [[ -d "$SCENARIO_ROOT/$s/application" ]] || { echo "ERROR: $SCENARIO_ROOT/$s/application missing"; return 1; }
    cp -f "${jars[0]}" "$SCENARIO_ROOT/$s/application/"
  done
  echo "Copied $(basename "${jars[0]}") to ${#SCENARIOS[@]} scenario application directories."
}

if [[ "$MODE" == "build" ]]; then
  build_jar
  exit $?
fi

# ---------------------------------------------------------------------------
# startup checks
# ---------------------------------------------------------------------------
command -v python3 >/dev/null || { echo "ERROR: python3 is required"; exit 1; }
[[ -f "$MOSAIC" ]] || { echo "ERROR: $MOSAIC not found"; exit 1; }
MOSAIC_DIR="$(cd "$(dirname "$MOSAIC")" && pwd)"   # mosaic.sh must run from here
MOSAIC_BIN="./$(basename "$MOSAIC")"
[[ -x "$MOSAIC_DIR/$(basename "$MOSAIC")" ]] || { echo "ERROR: $MOSAIC is not executable"; exit 1; }

LOG_SOURCES=("$MOSAIC_DIR/logs" "$REPO_ROOT/logs")

mkdir -p "$STATE_DIR" "$OUTPUT_DATA_DIR"
OUTPUT_DATA_DIR="$(cd "$OUTPUT_DATA_DIR" && pwd -P)" || exit 1
BASE_OUTPUT_DATA_DIR="$(cd "$BASE_OUTPUT_DATA_DIR" && pwd -P)" || exit 1
if [[ "$BASE_OUTPUT_DATA_DIR" == "/" ]]; then
  echo "ERROR: SPADE_DATA_DIR must not be the filesystem root" >&2
  exit 1
fi
BACKUP_DIR="${BASE_OUTPUT_DATA_DIR}.previous"

if [[ "$DRY_RUN" == "1" ]]; then
  echo "Dry run: skipping jar build."
elif [[ "$SKIP_BUILD" == "1" ]]; then
  echo "WARNING: SKIP_BUILD=1 uses existing application jars; verify they match the current source."
elif [[ "$SKIP_BUILD" != "1" ]]; then
  build_jar || exit 1          # fail before any config is modified
fi

seeds_for() {
  if [[ "$SEED_MODE" == "cross" ]]; then
    echo "${SEEDS[@]} ${TEST_SEEDS[@]}"
  elif [[ "$1" == *-test ]]; then
    echo "${TEST_SEEDS[@]}"
  else
    echo "${SEEDS[@]}"
  fi
}

# If a previous run crashed before restoring, put things back first so the
# new backups are taken from the true originals.
restore_configs

# Back up the original configs once
for s in "${SCENARIOS[@]}"; do
  scenario_path="$SCENARIO_ROOT/$s"
  for f in mapping/mapping_config.json scenario_config.json; do
    [[ -f "$scenario_path/$f" ]] || { echo "ERROR: $scenario_path/$f missing"; exit 1; }
    [[ -f "$scenario_path/$f.orig" ]] || cp "$scenario_path/$f" "$scenario_path/$f.orig"
  done
  [[ -f "$scenario_path/mapping/routes.txt" ]] || { echo "ERROR: $scenario_path/mapping/routes.txt missing"; exit 1; }
done

on_exit() {
  echo "Restoring original configs and re-enabling visualization..."
  restore_configs
  remove_orig
  if [[ "$DRY_RUN" == "1" ]]; then
    rm -f "$REPO_ROOT/$STATE_DIR/dryrun_mapping.json"
  fi
}
failed=(); empty=()
trap on_exit EXIT

# Disable visualization for the duration of the batch (restored in on_exit)
if [[ "$DRY_RUN" != "1" ]]; then
  for s in "${SCENARIOS[@]}"; do
    [[ -f "$SCENARIO_ROOT/$s/sumo/sumo_config.json" ]] && \
      mv -f "$SCENARIO_ROOT/$s/sumo/sumo_config.json" "$SCENARIO_ROOT/$s/sumo/sumo_config.json.disabled"
  done
fi

# gen_mapping <scenario> <class> <visibility> <density> <out_file>
# Builds mapping_config.json from <scenario>/mapping/mapping_config.json.orig:
#   - sets the RSU application class
#   - sets VehicleApp("<orig first arg>", <visibility>)
#   - replaces the vehicles array using route ids from mapping/routes.txt
# Traffic counts and routes are deterministic per scenario and density, so
# attack classes, seeds, and visibilities use matching density schedules.
set_seed() {    # $1=scenario $2=seed
  local file="$1/scenario_config.json"
  sed -E -i "s/(\"randomSeed\"[[:space:]]*:[[:space:]]*)-?[0-9]+/\1$2/" "$file"
  grep -Eq "\"randomSeed\"[[:space:]]*:[[:space:]]*$2" "$file" || {
    echo "ERROR: could not set randomSeed in $file"; return 1; }
}

set_duration() {    # $1=scenario $2=duration in seconds
  local file="$1/scenario_config.json"
  sed -E -i "s/(\"duration\"[[:space:]]*:[[:space:]]*\")[0-9]+s/\1${2}s/" "$file"
  grep -Eq "\"duration\"[[:space:]]*:[[:space:]]*\"${2}s\"" "$file" || {
    echo "ERROR: could not set simulation duration in $file"; return 1; }
}

move_file() {
  local f="$1" root="$2" dest="$3" rel
  rel="${f#"$root"/}"
  mkdir -p "$dest/$(dirname "$rel")"
  mv -f "$f" "$dest/$rel"
}

# Move the current run's MOSAIC logs out of the shared log roots.
capture_mosaic_logs() {
  local destination="$1" index src entry
  local -a labels=(mosaic repo)
  mkdir -p "$destination" || return 1
  for index in "${!LOG_SOURCES[@]}"; do
    src="${LOG_SOURCES[$index]}"
    [[ -d "$src" ]] || continue
    mkdir -p "$destination/${labels[$index]}" || return 1
    while IFS= read -r -d '' entry; do
      mv -- "$entry" "$destination/${labels[$index]}/" || return 1
    done < <(find "$src" -mindepth 1 -maxdepth 1 -print0)
  done
}

preserve_existing() {
  local source="$1" tag="$2" backup
  [[ -e "$source" || -L "$source" ]] || return 0
  mkdir -p "$BACKUP_DIR" || return 1
  backup="$(mktemp -d "$BACKUP_DIR/${tag}.XXXXXXXX")" || return 1
  mv -- "$source" "$backup/$(basename "$source")" || return 1
  echo "  preserved previous $source -> $backup" >&2
}

preserve_prior_logs() {
  local tag="$1" src backup
  for src in "${LOG_SOURCES[@]}"; do
    [[ -d "$src" ]] || continue
    if [[ -n "$(find "$src" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
      mkdir -p "$BACKUP_DIR" || return 1
      backup="$(mktemp -d "$BACKUP_DIR/${tag}-prior-logs.XXXXXXXX")" || return 1
      capture_mosaic_logs "$backup" || return 1
      echo "  preserved prior MOSAIC logs -> $backup" >&2
      return 0
    fi
  done
}

# Captured logs already live in the run output; leave them there on errors.
preserve_mosaic_logs() {
  local logs="$1"
  [[ -d "$logs" ]] || return 0
  echo "  preserved MOSAIC logs -> $logs"
}

# collect_outputs <scenario> <seed> <dest_dir>  -> prints number of files moved
collect_outputs() {
  local scen="$1" seed="$2" dest="$3" count=0 f
  local csvsrc="$scen/application/logs_${seed}"
  mkdir -p "$dest"

  if [[ -d "$csvsrc" ]]; then
    while IFS= read -r -d '' f; do
      move_file "$f" "$csvsrc" "$dest/csv"; count=$((count+1))
    done < <(find "$csvsrc" -type f -print0)
    find "$csvsrc" -depth -type d -empty -delete 2>/dev/null
  fi

  echo "$count"
}

total=0
for s in "${SCENARIOS[@]}"; do
  read -r -a _sd <<< "$(seeds_for "$s")"
  total=$(( total + ${#ORDER[@]} * ${#_sd[@]} * ${#VISIBILITIES[@]} * ${#DENSITIES[@]} ))
done
n=0

for scen in "${SCENARIOS[@]}"; do
  scenario_path="$SCENARIO_ROOT/$scen"
  read -r -a scen_seeds <<< "$(seeds_for "$scen")"
  for label in "${ORDER[@]}"; do
    for seed in "${scen_seeds[@]}"; do
      for vis in "${VISIBILITIES[@]}"; do
        for dens in "${DENSITIES[@]}"; do
          n=$((n+1))
          vlabel="${VIS_LABEL[$vis]}"
          arrival_window="${ARRIVAL_WINDOWS[$dens]}"
          tag="${scen}_${label}_${seed}_${dens}-den_${vlabel}-vis"
          if [[ "$MODE" == "density-test" ]]; then
            tag="density-test_${tag}"
          fi
          dest="$OUTPUT_DATA_DIR/$scen/$label/$seed/${dens}-den_${vlabel}-vis"
          calibration_dir="$dest"
          low_calibration_dir="$OUTPUT_DATA_DIR/$scen/$label/$seed/low-den_${vlabel}-vis"
          echo "[$n/$total] $tag"

          if [[ "$DRY_RUN" == "1" ]]; then
            summary=$(python3 "$REPO_ROOT/run_spade_helpers.py" generate-mapping "$scenario_path" "${CLASSES[$label]}" "$vis" "$dens" "$STATE_DIR/dryrun_mapping.json" "$arrival_window" "$LOGGING_RADIUS_M" "$ESTIMATED_SPEED_MPS" "$SIMULATION_CLEARANCE_SECONDS" "$calibration_dir" "$low_calibration_dir" --placement-seed "$seed") \
              || { echo "  GENERATION FAILED"; echo "$summary"; exit 1; }
            echo "  would run: $summary (visibility $vis) -> $dest"
            continue
          fi

          preserve_existing "$dest" "$tag" || exit 1
          summary=$(python3 "$REPO_ROOT/run_spade_helpers.py" generate-mapping "$scenario_path" "${CLASSES[$label]}" "$vis" "$dens" "$scenario_path/mapping/mapping_config.json" "$arrival_window" "$LOGGING_RADIUS_M" "$ESTIMATED_SPEED_MPS" "$SIMULATION_CLEARANCE_SECONDS" "$calibration_dir" "$low_calibration_dir" --placement-seed "$seed") \
            || { echo "$summary"; exit 1; }
          run_duration="${summary##*duration=}"
          run_duration="${run_duration%%s*}"
          if [[ ! "$run_duration" =~ ^[0-9]+$ ]]; then
            echo "ERROR: could not determine run duration from mapping generation: $summary" >&2
            exit 1
          fi
          set_seed "$scenario_path" "$seed" || exit 1
          set_duration "$scenario_path" "$run_duration" || exit 1
          echo "  $summary (visibility $vis)"

          stale="$scenario_path/application/logs_${seed}"
          preserve_existing "$stale" "$tag-stale" || exit 1
          mkdir -p "$dest" || exit 1
          git -C "$REPO_ROOT" rev-parse HEAD > "$dest/generator_revision.txt" || exit 1
          git -C "$REPO_ROOT" status --porcelain=v1 --untracked-files=normal > "$dest/generator_status.txt" || exit 1
          git -C "$REPO_ROOT" --no-pager diff --binary HEAD -- application run_spade.sh run_spade_helpers.py prepare_route_schedules.py scenarios > "$dest/generator_changes.patch" || exit 1
          git -C "$REPO_ROOT" ls-files --others --exclude-standard -z -- 'application/src/main/**/*.java' > "$dest/generator_untracked_sources.list0" || exit 1
          while IFS= read -r -d '' source_file; do
            mkdir -p "$dest/generator_untracked/$(dirname "$source_file")" || exit 1
            cp "$REPO_ROOT/$source_file" "$dest/generator_untracked/$source_file" || exit 1
          done < "$dest/generator_untracked_sources.list0"
          cp "$scenario_path/scenario_config.json" "$dest/scenario_config.used.json" || exit 1
          cp "$scenario_path/application/application_config.json" "$dest/application_config.used.json" || exit 1
          for jar in "$scenario_path"/application/*.jar; do
            [[ -f "$jar" ]] || continue
            sha256sum "$jar" >> "$dest/generator_jars.sha256" || exit 1
          done
          printf 'seed=%s\nscenario=%s\nclass=%s\nvisibility=%s\ndensity=%s\nplacement_seed=%s\nseed_mode=%s\ndevelopment_seeds=%s\nholdout_seeds=%s\n' \
            "$seed" "$scen" "$label" "$vis" "$dens" "$seed" "$SEED_MODE" \
            "${SEEDS[*]}" "${TEST_SEEDS[*]}" > "$dest/generator_parameters.txt" || exit 1

          if ! preserve_prior_logs "$tag"; then
            echo "  ERROR: could not preserve prior MOSAIC logs before run" >&2
            exit 1
          fi

          ( cd "$MOSAIC_DIR" && "$MOSAIC_BIN" -c "$scenario_path/scenario_config.json" ) \
            > "$dest/console.log" 2>&1
          rc=$?

          pending_logs="$dest/mosaic_logs/attempt_${tag}_$(date +%s%N)"
          if ! capture_mosaic_logs "$pending_logs"; then
            echo "  ERROR: could not capture MOSAIC logs after run" >&2
            rc=1
          fi

          moved=$(collect_outputs "$scenario_path" "$seed" "$dest")
          cp "$scenario_path/mapping/mapping_config.json" "$dest/mapping_config.used.json"

          if [[ $rc -ne 0 ]]; then
            preserve_mosaic_logs "$pending_logs" || \
              echo "  ERROR: could not preserve MOSAIC logs in $dest" >&2
            echo "  FAILED rc=$rc (partial output and console in $dest)"
            failed+=("$tag")
          elif [[ "$moved" -eq 0 ]]; then
            preserve_mosaic_logs "$pending_logs" || \
              echo "  ERROR: could not preserve MOSAIC logs in $dest" >&2
            echo "  WARNING: run succeeded but no output files were found to collect"
            empty+=("$tag")
          else
            if ! vehicle_summary=$(python3 "$REPO_ROOT/run_spade_helpers.py" validate-vehicle-logs "$dest/csv"); then
              preserve_mosaic_logs "$pending_logs" || \
                echo "  ERROR: could not preserve MOSAIC logs in $dest" >&2
              echo "  ERROR: no usable vehicle logs for $tag"
              echo "  $vehicle_summary"
              failed+=("$tag")
              continue
            fi
            if [[ "$dens" != "low" ]]; then
              if ! balance_summary=$(python3 "$REPO_ROOT/run_spade_helpers.py" balance-vehicle-logs "$dest/csv" "$low_calibration_dir/csv" "$dest" "$seed" "$dens"); then
                preserve_mosaic_logs "$pending_logs" || \
                  echo "  ERROR: could not preserve MOSAIC logs in $dest" >&2
                echo "  ERROR: could not balance vehicle logs for $tag"
                echo "$balance_summary"
                failed+=("$tag")
                continue
              fi
              echo "  $balance_summary"
            fi
            [[ "$dens" == "low" ]] && echo "  $vehicle_summary"
            echo "  collected $moved file(s) -> $dest"
          fi
        done
      done
    done
  done
done

echo "Finished. ${#failed[@]} failed, ${#empty[@]} produced no collectable output."
printf '  failed: %s\n' "${failed[@]}"
printf '  empty:  %s\n' "${empty[@]}"
if [[ "$MODE" == "density-test" && ${#failed[@]} -eq 0 && ${#empty[@]} -eq 0 ]]; then
  echo "Density test outputs: $OUTPUT_DATA_DIR/<scenario>/BENIGN/"
  echo "Process for record totals: python3 process_spade.py --input $OUTPUT_DATA_DIR --output processed/density-test_records"
fi
if [[ ${#failed[@]} -gt 0 || ${#empty[@]} -gt 0 ]]; then
  exit 1
fi
