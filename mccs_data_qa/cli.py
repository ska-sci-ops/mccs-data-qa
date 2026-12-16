""" spider.py -- create a CSV of single-station observation metadata. """

import argparse
import os
import subprocess
import sys
import re
import glob
import pandas as pd
import tqdm
import numpy as np
from astropy.time import Time
from astropy.coordinates import EarthLocation
import h5py
import yaml
from dataclasses import dataclass
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from loguru import logger

from . import db_sync, obslog, scan_test_executions

# Map of all station IDs
from .station_ids import sid_map


# Set SKA-Low Earth Location
eloc = EarthLocation(x=-2561290.83467119, y=5085918.51537833, z=-2864050.87177975, unit='m')

# Define a dataclass to store metadata in
@dataclass
class ObservationMetadata:
    """ Simple dataclass to store observation metadata. """
    obs_id: str
    pb_id: str=''
    station: str=''
    mode: str=''
    sub_mode: str=''
    intent: str=''
    notes: str=''
    observer: str=''
    reference: str=''
    utc_start: str=''
    obs_duration: str=''
    loop_duration: str=''
    loop_rest_interval: str=''
    lst_start: float=''
    start_channel: int=''
    n_channel: int=''
    start_frequency: float=''
    obs_bandwidth: float=''
    samples_per_frame: int=''
    time_resolution: float=''
    n_timesteps: int=''
    tracking: str=''
    source_name: str=''
    right_ascension: str=''
    declination: str=''
    altitude: float=''
    azimuth: float=''
    obs_date: str=''
    n_files: int=0
    size_mb: float=0.0
    qa: str=''
    error: str=''

# Convert HDF5 name to a mode and submode
obs_types = {
    'stationbeam_integ': ['beamformer', 'power'],
    'channel_burst': ['channel-voltages', 'sweep'],
    'channel_integ': ['antenna-bandpass', ' '],
    'channel_cont': ['channel-voltages', 'fixed'],
    'correlation_burst': ['correlator', 'sweep'], # NOTE: Could be fixed submode too
    'raw_burst': ['adc-samples', 'synchronous'],  # NOTE: Could be asynchronous submode too
    'beamformed_burst': ['beamformer', 'voltages'],
}

###################
## Metadata readers
###################

def get_md_corr(filelist: list, obs_md: ObservationMetadata) -> ObservationMetadata:
    """ Get correlator metadata from filelist. """

    dirname = os.path.dirname(filelist[0])

    # Map (channel, sequence) -> actual path. Filenames are opened from this map,
    # never rebuilt: the date/seconds fields can differ between files (e.g. a
    # sweep crossing midnight), so a reconstructed name may not exist.
    files = {}
    for f in sorted(filelist):
        parts = os.path.basename(f).replace('.hdf5', '').split('_')
        if len(parts) != 6 or '_'.join(parts[:2]) != 'correlation_burst':
            logger.warning(f"{obs_md.obs_id}/{obs_md.pb_id} - Mixed HDF5 file types in {dirname}: skipping {os.path.basename(f)}")
            continue
        files.setdefault((int(parts[2]), int(parts[5])), f)
    if not files:
        raise RuntimeError("There are no parseable correlation_burst files")

    # Get unique channels and sequence IDs (timesteps)
    chans = sorted({c for c, _ in files})
    tsteps = sorted({t for _, t in files})

    n_chan = len(chans)
    n_step = len(tsteps)

    obs_md.n_channel     = n_chan
    obs_md.n_timesteps   = n_step
    obs_md.start_channel = np.min(chans)
    obs_md.start_frequency = 0.78125 * obs_md.start_channel
    obs_md.obs_bandwidth   = 0.78125 * obs_md.n_channel

    # Figure out if sweep mode (n_step == 1) or fixed mode (n_chan == 1)
    try:
        assert n_chan == 1 or n_step == 1
    except AssertionError:
        raise RuntimeError(f"Cannot determine the mode from n_chan {n_chan} and n_step {n_step}")

    obs_md.sub_mode = 'fixed' if n_chan == 1 else 'sweep'

    # Find first file, extract metadata
    first_file = files[(chans[0], tsteps[0])]
    with h5py.File(first_file, mode='r') as h:
        t0 = Time(h['sample_timestamps']['data'][0, 0], format='unix')
        obs_md.time_resolution = np.round( h['root'].attrs['tsamp'], 11)
        obs_md.utc_start = t0.iso
        obs_md.n_timesteps *= h['sample_timestamps']['data'].shape[0]

    # Get last timestamp: in sweep mode, use last channel
    if obs_md.sub_mode == 'sweep':
        with h5py.File(files[(chans[-1], tsteps[0])], mode='r') as h:
            t1 = Time(h['sample_timestamps']['data'][0, 0] + obs_md.time_resolution, format='unix')

    # Get last timestamp: in fixed mode, this will be last file in sequence
    elif n_step > 1:
        with h5py.File(files[(chans[0], tsteps[-1])], mode='r') as h:
            t1 = Time(h['sample_timestamps']['data'][-1, -1] + obs_md.time_resolution, format='unix')
    else:
        with h5py.File(first_file, mode='r') as h:
            rr = h['root'].attrs
            t1 = Time(rr['ts_start'] + rr['tsamp'], format='unix')

    obs_md.obs_duration = np.round((t1 - t0).sec, 11)

    return obs_md


def get_md_adc(filelist: list, obs_md: ObservationMetadata) -> ObservationMetadata:
    """ Get ADC sample metadata from filelist. """
    with h5py.File(filelist[0], mode='r') as h:

        # ADC dataset is always 32768 in size. Here we check if data > 4096 are zeros,
        # which indicates synchronous mode was used
        dcount = np.sum(h['raw_']['data'][:][4096:])
        obs_md.sub_mode = 'synchronous' if dcount == 0 else 'asynchronous'
        obs_md.time_resolution = np.round(1 / 800e6, 11)
        n_samp = 4096 if dcount == 0 else 32768
        obs_md.obs_duration = n_samp * obs_md.time_resolution
        obs_md.n_timesteps  = n_samp

    return obs_md

def get_md_power_beam(filelist: list, obs_md: ObservationMetadata) -> ObservationMetadata:
    """ Get station beamformer (power) metadata from filelist. """
    # This will sort files in time order
    # Files appear to follow stationbeam_integ_0_20240918_11242_0.hdf5 (X and SEQ zero)
    filelist = sorted(filelist)


    with h5py.File(filelist[0], mode='r') as h:
        obs_md.time_resolution = h['root'].attrs['tsamp']
        obs_md.n_timesteps  = h['root'].attrs['n_blocks']
        obs_md.n_channel    = h['root'].attrs['n_chans']

        t0 = h['root'].attrs['ts_start']
        t1 = h['root'].attrs['ts_end']

    if len(filelist) > 1:
        with h5py.File(filelist[-1], mode='r') as h:
            t1 = h['root'].attrs['ts_end']
    obs_md.obs_duration = np.round(t1 - t0, 11)
    obs_md.n_timesteps *= len(filelist)

    return obs_md


######################
## Per-observation work
######################

def _read_header(fh, obs_md: ObservationMetadata) -> None:
    """ Read start time and station ID from an open HDF5 file. """
    t = Time(fh['root'].attrs['ts_start'], format='unix', location=eloc)
    obs_md.utc_start = t.iso
    obs_md.lst_start = np.round(t.sidereal_time('apparent').value, 3)

    if fh['root'].attrs['station_id'] != 0:
        station_id = str(fh['root'].attrs['station_id'])

        # As of Jan 2025 some stations have integer IDs. This fixes 'em
        # station_id in
        # https://gitlab.com/ska-telescope/ska-telmodel-data/-/blob/main/tmdata/instrument/ska1_low/layout/data.json
        obs_md.station = sid_map.get(station_id, station_id)
    else:
        # Station ID is sometimes stored in description field
        # e.g. "s10-3, sun SFT" or "s9-2 CAL TEST"
        description = _description(fh).split(', ')
        description = description[0].split(' ')
        if description[0].lower().startswith('s'):
            obs_md.station = description[0].upper()
        if len(description) > 1:
            obs_md.intent = description[1]


def _description(fh) -> str:
    """ observation_info description attribute, decoded if stored as bytes. """
    description = fh['observation_info'].attrs['description']
    return description.decode() if isinstance(description, bytes) else str(description)


def _read_description(fh, obs_md: ObservationMetadata) -> None:
    """ Sometimes the source RA/DEC or name is in the description field. """
    description = _description(fh)
    paren_match = re.search(r"\(([^)]+)\)", description)
    if not paren_match:
        return
    paren_value = paren_match.group(1)
    if paren_value == "NAMED":
        target_match = re.search(r"pointing at ([A-Z0-9_-]+) \(NAMED\)", description)
        obs_md.source_name = target_match.group(1) if target_match else ''
        return
    radec_match = re.search(r"\[([^\]]+)\]", description)
    if not radec_match:
        return
    ra, dec = [float(x.strip()) for x in radec_match.group(1).split(",")]
    if paren_value == "ALT_AZ":
        obs_md.altitude = ra
        obs_md.azimuth = dec
    else:
        obs_md.right_ascension = ra
        obs_md.declination = dec
    obs_md.source_name = f"{paren_value} [{ra:.3f}, {dec:.3f}]"


def _read_yaml(yaml_path: str, obs_md: ObservationMetadata) -> None:
    """ Override metadata with values from obs_metadata.yaml (missing keys keep HDF5 values). """
    with open(yaml_path, 'r') as fh:
        log = yaml.safe_load(fh) or {}
    if not isinstance(log, dict):
        raise ValueError(f"{yaml_path} is not a mapping")
    keymap = {'station': 'station', 'intent': 'intent', 'observer': 'observer',
              'reference': 'reference', 'notes': 'notes', 'qa': 'qa', 'tracking': 'tracking',
              'source_name': 'source_name', 'ra': 'right_ascension', 'dec': 'declination',
              'alt': 'altitude', 'az': 'azimuth'}
    for key, attr in keymap.items():
        setattr(obs_md, attr, log.get(key, getattr(obs_md, attr)))


def _fill_md(h5list: list, dirs: list, obs_md: ObservationMetadata) -> None:
    """ Fill obs_md from the HDF5 files (and YAML) of one processing block.

    Optional metadata (header, description, YAML) is read in its own try block so a
    bad attribute is logged without losing the rest. Errors in the mode-specific
    readers propagate to the caller, which records them in obs_md.error.
    """
    tag = f"{obs_md.obs_id}/{obs_md.pb_id}"
    with h5py.File(h5list[0], 'r') as fh:
        for reader in (_read_header, _read_description):
            try:
                reader(fh, obs_md)
            except Exception as exc:
                logger.warning(f"{tag} - {reader.__name__}: {type(exc).__name__}: {exc} ({h5list[0]})")

    for d in dirs:
        yaml_path = os.path.join(d, "obs_metadata.yaml")
        if os.path.exists(yaml_path):
            try:
                _read_yaml(yaml_path, obs_md)
            except Exception as exc:
                logger.warning(f"{tag} - bad YAML: {type(exc).__name__}: {exc} ({yaml_path})")
            break

    # Get mode and submode from HDF5 filename
    obstype = "_".join(os.path.basename(h5list[0]).split('_')[:2])
    if obstype not in obs_types:
        obs_md.mode = 'unknown'
        obs_md.error = f"unknown file type {obstype}"
        logger.warning(f"{tag} - {obs_md.error} ({h5list[0]})")
        return

    obs_md.mode, obs_md.sub_mode = obs_types[obstype]
    if obs_md.mode == 'correlator':
        get_md_corr(h5list, obs_md)
    elif obs_md.mode == 'adc-samples':
        get_md_adc(h5list, obs_md)
    elif obs_md.mode == 'beamformer' and obs_md.sub_mode == 'power':
        get_md_power_beam(h5list, obs_md)


def _process_obs(obs: str, done_pbs: frozenset = frozenset()) -> list:
    """ Build ObservationMetadata record(s) for a single eb-* folder.

    Pulled out of the main loop so it can be dispatched to a thread pool --
    the work here is almost entirely I/O (HDF5 reads, YAML reads, stat
    calls), so running several observations concurrently overlaps that I/O
    instead of waiting on it one folder at a time.

    An execution block can hold several processing blocks
    (ska-low-mccs/<pb-id>/...), with HDF5 files either directly in the PB
    directory or nested deeper (e.g. <pb-id>/OSODriftScan/SUN/). One row is
    returned per directory of HDF5 files. A row is always kept, even if its
    metadata can't be read: the reason goes in the 'error' column.
    PBs in done_pbs were spidered on an earlier run and are skipped.
    """
    obs_id = os.path.basename(obs)
    mccs_dir = os.path.join(obs, "ska-low-mccs")
    try:
        pb_ids = sorted(os.listdir(mccs_dir))
    except OSError as exc:
        logger.warning(f"{obs_id} - cannot list {mccs_dir}: {exc}")
        return []

    results = []
    for pb_id in pb_ids:
        pb_dir = os.path.join(mccs_dir, pb_id)
        if pb_id in done_pbs or not os.path.isdir(pb_dir):
            continue
        for dirpath, _, filenames in os.walk(pb_dir, onerror=lambda e: logger.warning(f"{obs_id}/{pb_id} - {e}")):
            names = sorted(f for f in filenames if f.endswith('.hdf5'))
            if not names:
                continue
            obs_md = ObservationMetadata(obs_id, pb_id=pb_id)
            h5list = [os.path.join(dirpath, f) for f in names]
            try:
                obs_md.n_files = len(h5list)
                obs_md.size_mb = np.round(sum(os.path.getsize(f) for f in h5list) / 1e6, 2)
                # YAML may sit beside the HDF5 files or at the top of the PB directory
                _fill_md(h5list, [dirpath, pb_dir], obs_md)
            except Exception as exc:
                obs_md.error = f"{type(exc).__name__}: {exc}"
                logger.warning(f"{obs_id}/{pb_id} - {obs_md.error} ({dirpath})")
            results.append(obs_md)

    return results


##############
## Main loop
##############

def obs_paths(df: pd.DataFrame, datapath: str) -> list:
    """ Folder of each row's files: <datapath>/<obs_id>/ska-low-mccs/<pb-id>, or the EB's ska-low-mccs
    folder for rows spidered before pb-id was recorded. """
    pbs = df['pb-id'] if 'pb-id' in df else [None] * len(df)
    return [os.path.join(datapath, str(obs), 'ska-low-mccs', str(pb) if pd.notna(pb) and str(pb) else '')
            for obs, pb in zip(df['Observation ID'], pbs)]


def run_spider(datapath: str, outdir: str='db', skip_existing: bool=True, max_workers: int=8,
               spider: bool=True, check_exists: bool=True):
    """ Run the spider script to create the Parquet file.

    Loops through execution block directories in datapath.

    Args:
        datapath: Path to the directory containing eb-* observation folders.
        outdir: Output directory for the Parquet files.
        skip_existing: If True, read latest.parquet and skip any folders whose
                       obs_id is already present, appending new rows to the
                       existing records. Defaults to True.
        max_workers: Number of observation folders to process concurrently.
                     The per-observation work is I/O-bound (HDF5/YAML reads,
                     stat calls), so a thread pool overlaps that I/O instead
                     of processing one folder at a time. Defaults to 8.
        spider: If False, spider no new folders: only work on the rows of
                latest.parquet (e.g. to refresh on_disk) and re-save.
        check_exists: If False, skip re-checking which rows are still on disk:
                      new rows are marked on disk (they were just read) and
                      existing rows keep their last check.
    """
    skip_existing = skip_existing or not spider  # Without spidering, latest.parquet's rows are all there is
    logger.info(f"{'Spidering' if spider else 'Checking files in'} {datapath}...")
    # Match both the old eb-t<date>-<seq> folders and the newer
    # short-alphanumeric eb-<id> folders (e.g. eb-18jjem39q2h9).
    obslist = sorted(glob.glob(f"{datapath}/eb-*"))

    # Display-friendly names. Defined here (not just later, near the rename
    # of the newly-spidered df) so it can also be used to normalize whatever
    # column names happen to already be in latest.parquet when we load it below.
    col_names = {
        'lst_start': 'LST start (hr)',
        'obs_duration': 'Duration (s)',
        'obs_id': 'Observation ID',
        'mode': 'Mode',
        'station': 'Station ID',
        'sub_mode': 'Sub-mode',
        'utc_start': 'UTC Start',
        'qa': 'QA',
        'bandwidth': 'Bandwidth (MHz)',
        'observer': 'Observer',
        'pb_id': 'pb-id',
    }

    # Load existing records and build a set of already-spidered obs_ids
    existing_df = None
    done: dict = {}  # obs_id -> pb-ids already in latest.parquet ('' = row from before pb-id was recorded)
    if skip_existing:
        latest = obslog.latest(outdir)  # An old latest.csv is read once, then replaced by latest.parquet
        if latest.exists():
            try:
                existing_df = obslog.read(latest)
                # latest may have been written by an older version of this
                # script (raw dataclass field names) or a newer one (display
                # names). Normalize to display names either way -- rename()
                # silently leaves any column not in col_names untouched, so
                # this is a no-op for a file that's already in the new format.
                existing_df = existing_df.rename(columns=col_names)
                id_col = 'Observation ID' if 'Observation ID' in existing_df.columns else 'obs_id'
                pbs = existing_df['pb-id'] if 'pb-id' in existing_df else pd.Series('', index=existing_df.index)
                for obs_id, pb in zip(existing_df[id_col].astype(str), pbs.fillna('')):
                    done.setdefault(obs_id, set()).add(pb)
                logger.info(f"Loaded {len(existing_df)} existing records from {latest}; skipping those folders.")
            except Exception as exc:
                logger.warning(f"Could not read {latest}: {exc}. Spidering all folders.")

    # Filter out already-spidered folders up front (this is what actually
    # keeps a daily incremental run fast -- everything below only ever runs
    # against the handful of new folders, not the whole archive). Skip per PB,
    # not per EB: an EB keeps gaining PBs after it was first spidered.
    def new_pbs(obs):
        known = done.get(os.path.basename(obs), set())
        if '' in known:  # spidered before pb-id was recorded: can't tell its PBs apart, keep skipping
            return False
        try:
            return any(pb not in known for pb in os.listdir(os.path.join(obs, 'ska-low-mccs')))
        except OSError:
            return not known
    todo = [] if not spider else [obs for obs in obslist if new_pbs(obs)]
    n_skipped = len(obslist) - len(todo)
    if n_skipped:
        logger.debug(f"Skipping {n_skipped} already-spidered folders")

    obs_table = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_process_obs, obs, frozenset(done.get(os.path.basename(obs), ()))): obs
                   for obs in todo}
        for future in tqdm.tqdm(as_completed(futures), total=len(futures)):
            obs = futures[future]
            try:
                obs_mds = future.result()
            except Exception as exc:
                logger.warning(f"Unhandled error processing {os.path.basename(obs)}: {exc}")
                continue
            obs_table.extend(obs_mds)

    df = pd.DataFrame(obs_table)

    # Round the floats. Guard against an empty
    # DataFrame (e.g. every folder was already in latest.parquet, or none had
    # readable metadata) -- in that case pd.DataFrame([]) has no columns at
    # all, so df['lst_start'] would raise a KeyError.
    if not df.empty:
        df['lst_start']    = pd.to_numeric(df['lst_start'], errors='coerce').round(1)
        df['obs_duration'] = pd.to_numeric(df['obs_duration'], errors='coerce').round(3)

    # Rename to display-friendly names (col_names is defined earlier, where
    # it's also used to normalize existing_df loaded from latest.parquet).
    df = df.rename(columns=col_names)

    # Merge newly spidered rows with any existing records from latest.parquet
    if skip_existing and existing_df is not None and not df.empty:
        df = pd.concat([existing_df, df], ignore_index=True)
    elif skip_existing and existing_df is not None and df.empty:
        logger.info("No new observations found; latest.parquet is already up to date.")
        df = existing_df

    if df is None or df.empty:
        logger.warning("No observations found (new or existing); nothing to save.")
        return

    if check_exists or 'on_disk' not in df:
        # Which rows' files are still on the server (data gets deleted). One stat per row, threaded as above
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            df['on_disk'] = list(pool.map(os.path.isdir, obs_paths(df, datapath)))
    else:
        # New rows were just read off disk; old rows keep their last check until the next one
        df['on_disk'] = df['on_disk'].astype(object).fillna(True).astype(str).str.lower() == 'true'
    logger.info(f"{int(df['on_disk'].sum())} of {len(df)} rows are on disk")

    filename = datetime.now().strftime(f"{outdir}/%Y-%m-%d.parquet")
    logger.info(f"Saving to {filename}")
    obslog.write(df, filename)
    # Save to latest.parquet also
    obslog.write(df, f"{outdir}/{obslog.NAME}")

def main(argv=None):
    parser = argparse.ArgumentParser(description="Create a Parquet database of single-station observation metadata.")
    parser.add_argument("datapath", nargs="?", default="/home/jovyan/daq-data", help="directory that holds the eb-* folders")
    parser.add_argument("-o", "--outdir", default="db", help="directory to write the database to (default: db)")
    parser.add_argument("--no-skip-existing", dest="skip_existing", action="store_false",
                        help="re-spider every folder instead of skipping those already in latest.parquet")
    parser.add_argument("-j", "--max-workers", type=int, default=8, help="concurrent folders (default: 8)")
    parser.add_argument("--no-upload", dest="upload", action="store_false",
                        help="skip syncing with acacia (download, merge, rclone upload)")
    parser.add_argument("--scan-test-executions", action="store_true",
                        help="then fill intent, notes, Observer and reference from the test_executions notebook runs "
                             "(mccs-scan-test-executions; only on the MCCS server)")
    parser.add_argument("--test-executions-dir", default=scan_test_executions.ROOT,
                        help="the test_executions folder (default: %(default)s)")
    parser.add_argument("--on-conflict", choices=["ask", "local", "remote"], default="ask",
                        help="when this database and acacia's differ in a cell: ask on the terminal (or, with none, "
                             "stop with exit code 3 and list the conflicts in <outdir>/.sync for the report UI), or "
                             "keep the local or the remote value")
    parser.add_argument("--analyse", action="store_true",
                        help="then build the analysis and calibration_sets workbooks (mccs-analyse) before the upload")
    parser.add_argument("--no-spider", dest="spider", action="store_false",
                        help="spider no new folders: only work on the rows already in latest.parquet")
    parser.add_argument("--no-check-exists", dest="check_exists", action="store_false",
                        help="don't re-check which rows of latest.parquet are still on disk")
    args = parser.parse_args(argv)

    # Set up logging here, not on import: importing must not reset handlers other libraries keep ids for
    logger.remove()
    logger.add(sys.stderr, format="<level>{level}</level> | {message}", level="INFO")
    now_str = datetime.now().strftime("%Y-%m-%d")
    os.makedirs(args.outdir, exist_ok=True)
    logger.add(f"{args.outdir}/loguru_{now_str}.log", format="<level>{level}</level> | {message}", level="INFO")
    if args.spider or args.check_exists:  # Neither: only the scan, sync and upload are left to do
        run_spider(args.datapath, outdir=args.outdir, skip_existing=args.skip_existing, max_workers=args.max_workers,
                   spider=args.spider, check_exists=args.check_exists)

    try:
        if args.scan_test_executions:
            logger.info(scan_test_executions.run(args.test_executions_dir, args.outdir))
        if args.upload:  # Merge acacia's copy in first: the other server may have added to it
            if rc := db_sync.sync(args.outdir, args.on_conflict):
                sys.exit(rc)
    except (OSError, subprocess.CalledProcessError) as exc:
        logger.error(f"{type(exc).__name__}: {exc}")
        sys.exit(1)

    if args.analyse:
        from .analyse import main as analyse
        o = args.outdir
        analyse(f"{o}/{obslog.NAME}", f"{o}/observation_log_analysis.xlsx", f"{o}/calibration_sets.xlsx")

    if args.upload:
        logger.info("Updating database on acacia")
        try:
            db_sync.upload(args.outdir)
        except (OSError, subprocess.CalledProcessError) as exc:
            logger.error(f"Upload failed ({type(exc).__name__}: {exc}); {args.outdir} is up to date locally")
            sys.exit(1)


if __name__ == "__main__":
    main()
